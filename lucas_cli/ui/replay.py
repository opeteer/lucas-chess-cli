"""Interactive & non-interactive terminal chess game replay."""

from __future__ import annotations

import os
import select
import sys
import termios
import time
import tty

from rich.console import Console
from rich.live import Live

from ..compat.game_codec import GameRecord
from .board_render import BOARD_SCALES, render_replay_panel


class KeyReader:
    """Non-blocking raw/cbreak POSIX terminal key reader with arrow-key decoding."""

    def __init__(self) -> None:
        self._fd: int | None = None
        self._old_settings = None

    def __enter__(self) -> "KeyReader":
        if sys.stdin.isatty():
            self._fd = sys.stdin.fileno()
            self._old_settings = termios.tcgetattr(self._fd)
            tty.setcbreak(self._fd)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._fd is not None and self._old_settings is not None:
            try:
                termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old_settings)
            except termios.error:
                pass
            self._fd = None
            self._old_settings = None

    def read_key(self, timeout: float = 0.05) -> str | None:
        if self._fd is None:
            time.sleep(timeout)
            return None
        rlist, _, _ = select.select([self._fd], [], [], timeout)
        if not rlist:
            return None
        ch = os.read(self._fd, 1)
        if not ch:
            return None
        if ch == b"\x1b":
            # Check for ANSI escape sequence (arrow keys, Home/End)
            r2, _, _ = select.select([self._fd], [], [], 0.02)
            if not r2:
                return "ESC"
            seq = ch + os.read(self._fd, 5)
            mapping = {
                b"\x1b[A": "UP",
                b"\x1b[B": "DOWN",
                b"\x1b[C": "RIGHT",
                b"\x1b[D": "LEFT",
                b"\x1b[H": "HOME",
                b"\x1b[F": "END",
                b"\x1bOH": "HOME",
                b"\x1bOF": "END",
                b"\x1b[1~": "HOME",
                b"\x1b[4~": "END",
            }
            for prefix, name in mapping.items():
                if seq.startswith(prefix):
                    return name
            return "ESC"
        if ch in (b"\r", b"\n"):
            return "ENTER"
        if ch == b"\x03":
            return "CTRL_C"
        try:
            return ch.decode("utf-8", errors="ignore")
        except Exception:
            return None


def run_replay(
    game: GameRecord,
    console: Console | None = None,
    start_ply: int | None = None,
    flipped: bool = False,
    ascii_mode: bool = False,
    non_interactive: bool = False,
) -> None:
    """Display an interactive step-by-step replay in the terminal (or print once if non-TTY)."""
    con = console or Console()
    total = len(game.moves)
    ply = total if start_ply is None else max(0, min(start_ply, total))

    if non_interactive or not sys.stdin.isatty() or not sys.stdout.isatty():
        con.print(
            render_replay_panel(
                game,
                ply=ply,
                flipped=flipped,
                ascii_mode=ascii_mode,
                panel_width=con.width,
                panel_height=con.height,
            )
        )
        return

    if start_ply is None:
        ply = 0

    autoplay = False
    board_zoom = 0
    last_size = (con.width, con.height)
    last_step = time.monotonic()

    with KeyReader() as keys, Live(
        render_replay_panel(
            game,
            ply=ply,
            flipped=flipped,
            ascii_mode=ascii_mode,
            autoplay=autoplay,
            panel_width=con.width,
            panel_height=con.height,
            zoom=board_zoom,
        ),
        console=con,
        auto_refresh=False,
        screen=True,
    ) as live:
        while True:
            key = keys.read_key(timeout=0.08)
            dirty = False
            cur_size = (con.width, con.height)
            if cur_size != last_size:
                last_size = cur_size
                dirty = True
            if key in ("q", "Q", "ESC", "CTRL_C"):
                break
            elif key in ("RIGHT", "l", "n"):
                autoplay = False
                if ply < total:
                    ply += 1
                    dirty = True
            elif key in ("LEFT", "h", "p"):
                autoplay = False
                if ply > 0:
                    ply -= 1
                    dirty = True
            elif key in ("HOME", "0"):
                autoplay = False
                ply = 0
                dirty = True
            elif key in ("END", "$"):
                autoplay = False
                ply = total
                dirty = True
            elif key == " ":
                autoplay = not autoplay
                last_step = time.monotonic()
                dirty = True
            elif key in ("f", "F"):
                flipped = not flipped
                dirty = True
            elif key in ("a", "A"):
                ascii_mode = not ascii_mode
                dirty = True
            elif key in ("z", "Z"):
                board_zoom = (board_zoom + 1) % (len(BOARD_SCALES) + 1)
                dirty = True
            elif key in ("+", "="):
                board_zoom = min(len(BOARD_SCALES), (board_zoom + 1) if board_zoom > 0 else len(BOARD_SCALES))
                dirty = True
            elif key in ("-", "_"):
                board_zoom = max(0, (board_zoom - 1) if board_zoom > 0 else len(BOARD_SCALES) - 1)
                dirty = True

            if autoplay and (time.monotonic() - last_step) >= 0.75:
                last_step = time.monotonic()
                if ply < total:
                    ply += 1
                    dirty = True
                else:
                    autoplay = False
                    dirty = True

            if dirty:
                live.update(
                    render_replay_panel(
                        game,
                        ply=ply,
                        flipped=flipped,
                        ascii_mode=ascii_mode,
                        autoplay=autoplay,
                        panel_width=con.width,
                        panel_height=con.height,
                        zoom=board_zoom,
                    ),
                    refresh=True,
                )
