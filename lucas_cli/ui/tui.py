"""Interactive Live TUI Dashboard, focused live board viewer, and terminal menu."""

from __future__ import annotations

import asyncio
import datetime
import sys
import threading
import time
from pathlib import Path
from typing import Any

from rich import box
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.prompt import Confirm, IntPrompt, Prompt
from rich.table import Table
from rich.text import Text

from ..catalog.engines import EngineCatalog
from ..models.league import LeagueModel
from ..models.swiss import SwissModel
from ..models.tournament import TournamentModel
from ..paths import LucasPaths
from ..runner.ipc import IPCClient, IPCServer, spawn_detached_daemon
from ..runner.orchestrator import TournamentOrchestrator
from .board_render import BOARD_SCALES, render_worker_panel
from .replay import KeyReader, run_replay
from .tables import (
    build_crosstable,
    build_engines_table,
    build_events_table,
    build_games_table,
    build_health_table,
    build_league_standings_tables,
    build_swiss_standings_table,
    build_termination_table,
    build_tournament_standings_table,
    build_workers_table,
)

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None


def parse_time_control(spec: str) -> tuple[float, float]:
    """Parse '3+0', '10+2', '0.5+0.2', or '5' into (minutes, increment_seconds)."""
    s = spec.strip()
    if "+" in s:
        m_s, inc_s = s.split("+", 1)
        return float(m_s), float(inc_s)
    return float(s), 0.0


def _format_eta(queued: int, rate_per_hour: float) -> str:
    if queued <= 0:
        return "Selesai"
    if rate_per_hour <= 0.01:
        return "menghitung..."
    hrs = queued / rate_per_hour
    if hrs < 1.0:
        mins = max(1, int(round(hrs * 60)))
        return f"~{mins}m"
    if hrs < 48.0:
        h = int(hrs)
        m = int(round((hrs - h) * 60))
        return f"~{h}j {m}m"
    days = hrs / 24.0
    return f"~{days:.1f} hari"


def _format_elapsed(sec: float) -> str:
    s = max(0, int(sec))
    h, rem = divmod(s, 3600)
    m, sec_i = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{sec_i:02d}"
    return f"{m:02d}:{sec_i:02d}"


def _load_event_model(paths: LucasPaths, kind: str, name: str) -> Any:
    k = kind.lower()
    if k == "tournament":
        return TournamentModel(paths, name)
    if k == "league":
        return LeagueModel(paths, name)
    if k == "swiss":
        return SwissModel(paths, name)
    raise ValueError(f"Tipe tidak dikenal: {kind}")


def _build_header(snap: dict[str, Any], cpu_pct: float, ram_pct: float, embedded: bool) -> Panel:
    kind = str(snap.get("kind", "")).upper()
    name = str(snap.get("name", ""))
    counts = snap.get("counts") or {}
    finished = int(counts.get("finished", 0))
    total = int(counts.get("total", 0))
    queued = int(counts.get("queued", 0))
    pct = (finished / total * 100.0) if total > 0 else 0.0
    rate = float(snap.get("rate_per_hour", 0.0))
    elapsed = float(snap.get("elapsed_sec", 0.0))
    workers = snap.get("workers") or []

    n_play = sum(1 for w in workers if w.get("status") == "PLAYING")
    n_pause = sum(1 for w in workers if w.get("status") == "PAUSED")
    n_grace = sum(1 for w in workers if w.get("status") == "GRACEFUL_PAUSING")

    line1 = Text()
    line1.append(" LUCAS CHESS CLI ", style="bold black on cyan")
    line1.append(f"  {kind}: ", style="bold magenta")
    line1.append(name, style="bold bright_white")
    if "round" in counts and counts.get("max_rounds"):
        line1.append(f"  (Ronde {counts['round']}/{counts['max_rounds']})", style="green")
    mode_tag = "FOREGROUND" if embedded else "DAEMON ATTACH"
    line1.append(f"  [{mode_tag}]", style="dim")

    line2 = Text()
    line2.append(f"Progress: ", style="dim")
    line2.append(f"{finished}/{total} ({pct:.1f}%)", style="bold green")
    line2.append(f"  •  Rate: ", style="dim")
    line2.append(f"{rate:.1f}/jam" if rate > 0 else "-", style="cyan")
    line2.append(f"  •  ETA: ", style="dim")
    line2.append(_format_eta(queued, rate), style="yellow")
    line2.append(f"  •  Durasi: {_format_elapsed(elapsed)}", style="dim")
    line2.append(f"  •  Workers: ", style="dim")
    line2.append(f"{n_play} main", style="green")
    if n_pause:
        line2.append(f"/{n_pause} jeda", style="yellow")
    if n_grace:
        line2.append(f"/{n_grace} graceful", style="magenta")
    if psutil is not None:
        line2.append(f"  •  CPU {cpu_pct:.0f}% RAM {ram_pct:.0f}%", style="dim")

    return Panel(Group(line1, line2), box=box.ROUNDED, border_style="cyan", padding=(0, 1))


def _build_right_panel(
    snap: dict[str, Any],
    tab: int,
    selected_wid: int,
    selected_game_pos: int,
    compact: bool,
) -> Panel:
    tabs = [
        (1, "Workers"),
        (2, "Standings"),
        (3, "Games"),
        (4, "Logs"),
    ]
    title = Text()
    for num, label in tabs:
        if num == tab:
            title.append(f" [{num}] {label} ", style="bold black on cyan")
        else:
            title.append(f" [{num}] {label} ", style="dim")

    if tab == 1:
        workers = snap.get("workers") or []
        body: Any = build_workers_table(workers, selected_wid=selected_wid, compact=compact)
    elif tab == 2:
        kind = str(snap.get("kind", ""))
        if kind == "league":
            divs = snap.get("standings_divisions") or []
            if divs:
                body = Group(
                    *build_league_standings_tables(
                        divs[:2],
                        title="",
                        compact=True,
                        division_names=snap.get("division_names"),
                        migrations=snap.get("migrations"),
                        show_weighted=bool(snap.get("elo_weighted", False)),
                    )
                )
            else:
                body = Text("Memuat klasemen liga...", style="dim")
        elif kind == "swiss":
            rows = snap.get("standings") or []
            body = build_swiss_standings_table(rows, title="", top=15, compact=True)
        else:
            rows = snap.get("standings") or []
            body = build_tournament_standings_table(rows, title="", top=15, compact=True)
    elif tab == 3:
        games = snap.get("recent_games") or []
        kind = str(snap.get("kind", "tournament"))
        if games:
            body = Group(
                build_games_table(
                    games,
                    kind=kind,
                    title="",
                    selected_idx=min(selected_game_pos, len(games) - 1),
                    compact=True,
                ),
                Text("↑/↓ pilih partai • Enter untuk replay", style="dim"),
            )
        else:
            body = Text("Belum ada partai selesai.", style="dim")
    else:
        logs = snap.get("logs") or []
        t = Text()
        if not logs:
            t.append("(belum ada log)", style="dim")
        else:
            for line in logs[-20:]:
                style = "green" if "DONE" in line else ("red" if "ERROR" in line else (
                    "yellow" if "pause" in line.lower() or "ABORT" in line else ""
                ))
                t.append(line + "\n", style=style)
        body = t

    return Panel(body, title=title, border_style="blue", box=box.ROUNDED, padding=(0, 1))


def _build_footer(toast: str, embedded: bool, confirm_stop: bool) -> Panel:
    q_label = "q:Quit+Stop" if embedded else "q:Detach(Daemon tetap jalan)"
    keys = (
        f"[bold cyan]←/→[/]:Worker  [bold cyan]1-4[/]:Tab  "
        f"[bold yellow]p[/]:Pause W#  [bold yellow]P[/]:Pause All  "
        f"[bold magenta]g[/]:Graceful Pause  [bold magenta]G[/]:Graceful Stop  "
        f"[bold red]x[/]:Stop Now  [bold cyan]f[/]:Flip  [bold cyan]a[/]:ASCII  "
        f"[bold cyan]z/+/- [/]:Zoom  [bold cyan]{q_label}[/]"
    )
    if confirm_stop:
        msg = "[bold red]Tekan 'x' sekali lagi dalam 3 detik untuk STOP PAKSA sekarang![/bold red]"
    elif toast:
        msg = f"[bold yellow]{toast}[/bold yellow]"
    else:
        msg = "[dim]True Mid-Game Pause membekukan jam & menghentikan search tanpa kalah waktu.[/dim]"
    return Panel(Group(Text.from_markup(keys), Text.from_markup(msg)), box=box.ROUNDED, border_style="dim", padding=(0, 1))


def _render_dashboard_layout(
    snap: dict[str, Any],
    selected_wid: int,
    tab: int,
    selected_game_pos: int,
    flipped: bool,
    ascii_mode: bool,
    cpu_pct: float,
    ram_pct: float,
    toast: str,
    embedded: bool,
    confirm_stop: bool,
    console_width: int,
    console_height: int = 30,
    board_zoom: int = 0,
) -> Any:
    workers = snap.get("workers") or []
    selected_w = next((w for w in workers if w.get("worker_id") == selected_wid), None)
    if selected_w is None and workers:
        selected_w = workers[0]
    if selected_w is None:
        selected_w = {"worker_id": selected_wid, "status": "IDLE"}

    compact = console_width < 110
    header = _build_header(snap, cpu_pct, ram_pct, embedded)
    right_panel = _build_right_panel(snap, tab, selected_wid, selected_game_pos, compact=compact)
    footer = _build_footer(toast, embedded, confirm_stop)

    if console_width < 94:
        board_panel = render_worker_panel(
            selected_w,
            flipped=flipped,
            ascii_mode=ascii_mode,
            compact=compact,
            panel_width=console_width,
            panel_height=max(14, console_height - 14),
            zoom=board_zoom,
        )
        return Group(header, board_panel, right_panel, footer)

    body_height = max(14, console_height - 8)
    board_ratio, right_ratio = 6, 5
    board_panel_w = max(44, (console_width * board_ratio) // (board_ratio + right_ratio))
    board_panel = render_worker_panel(
        selected_w,
        flipped=flipped,
        ascii_mode=ascii_mode,
        compact=compact,
        panel_width=board_panel_w,
        panel_height=body_height,
        zoom=board_zoom,
    )

    layout = Layout()
    layout.split_column(
        Layout(header, name="header", size=4),
        Layout(name="body", ratio=1),
        Layout(footer, name="footer", size=4),
    )
    layout["body"].split_row(
        Layout(board_panel, name="board", minimum_size=44, ratio=board_ratio),
        Layout(right_panel, name="right", ratio=right_ratio),
    )
    return layout


def run_live_board(
    paths: LucasPaths,
    worker_id: int = 1,
    ascii_mode: bool = False,
    flipped: bool = False,
    once: bool = False,
    console: Console | None = None,
) -> int:
    """Focused live chessboard view for a running daemon worker."""
    con = console or Console()
    client = IPCClient(paths)
    if not client.is_running():
        con.print("[red]Tidak ada daemon lucas-cli yang sedang berjalan.[/red]")
        con.print("Jalankan dulu misalnya: [cyan]./lucas-cli.sh start tournament <nama> --workers 4 --daemon[/cyan]")
        return 1

    def _fetch_worker(wid: int) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        resp = client.request({"cmd": "snapshot", "include_standings": False})
        if not resp.get("ok"):
            return None, []
        workers = resp["data"].get("workers") or []
        chosen = next((w for w in workers if w.get("worker_id") == wid), None)
        if chosen is None and workers:
            chosen = workers[0]
        return chosen, workers

    chosen, workers = _fetch_worker(worker_id)
    if chosen is None:
        con.print("[yellow]Worker tidak ditemukan.[/yellow]")
        return 1

    if once or not sys.stdin.isatty() or not sys.stdout.isatty():
        con.print(
            render_worker_panel(
                chosen,
                flipped=flipped,
                ascii_mode=ascii_mode,
                panel_width=con.width,
                panel_height=max(16, con.height - 2),
            )
        )
        return 0

    cur_wid = int(chosen.get("worker_id", worker_id))
    board_zoom = 0
    toast = ""
    toast_until = 0.0

    def _render_box(w: dict[str, Any]) -> Group:
        hint = Text.from_markup(
            "[dim]←/→:Ganti Worker  p:Pause/Resume W#  P:Pause/Resume All  z/+/-:Zoom  f:Flip  a:ASCII  q:Keluar[/dim]"
        )
        panel = render_worker_panel(
            w,
            flipped=flipped,
            ascii_mode=ascii_mode,
            panel_width=con.width,
            panel_height=max(16, con.height - 2),
            zoom=board_zoom,
        )
        items: list[Any] = [panel, hint]
        if toast and time.monotonic() < toast_until:
            items.append(Text(toast, style="bold yellow"))
        return Group(*items)

    last_poll = 0.0
    with KeyReader() as keys, Live(_render_box(chosen), console=con, auto_refresh=False, screen=True) as live:
        while True:
            key = keys.read_key(timeout=0.06)
            now = time.monotonic()
            force_refresh = False

            if key in ("q", "Q", "ESC", "CTRL_C"):
                break
            elif key in ("RIGHT", "]", "l") and workers:
                wids = [int(w["worker_id"]) for w in workers]
                idx = wids.index(cur_wid) if cur_wid in wids else 0
                cur_wid = wids[(idx + 1) % len(wids)]
                force_refresh = True
            elif key in ("LEFT", "[", "h") and workers:
                wids = [int(w["worker_id"]) for w in workers]
                idx = wids.index(cur_wid) if cur_wid in wids else 0
                cur_wid = wids[(idx - 1) % len(wids)]
                force_refresh = True
            elif key == "p":
                resp = client.request({"cmd": "toggle_pause", "worker_id": cur_wid})
                toast = str(resp.get("message") or resp.get("error") or "")
                toast_until = now + 3.0
                force_refresh = True
            elif key == "P":
                resp = client.request({"cmd": "toggle_pause", "worker_id": None})
                toast = str(resp.get("message") or resp.get("error") or "")
                toast_until = now + 3.0
                force_refresh = True
            elif key in ("f", "F"):
                flipped = not flipped
                force_refresh = True
            elif key in ("a", "A"):
                ascii_mode = not ascii_mode
                force_refresh = True
            elif key in ("z", "Z"):
                board_zoom = (board_zoom + 1) % (len(BOARD_SCALES) + 1)
                toast = f"Zoom papan: {'Auto' if board_zoom == 0 else f'Level {board_zoom}'}"
                toast_until = now + 2.0
                force_refresh = True
            elif key in ("+", "="):
                board_zoom = min(len(BOARD_SCALES), (board_zoom + 1) if board_zoom > 0 else len(BOARD_SCALES))
                toast = f"Zoom papan: Level {board_zoom}"
                toast_until = now + 2.0
                force_refresh = True
            elif key in ("-", "_"):
                board_zoom = max(0, (board_zoom - 1) if board_zoom > 0 else len(BOARD_SCALES) - 1)
                toast = f"Zoom papan: {'Auto' if board_zoom == 0 else f'Level {board_zoom}'}"
                toast_until = now + 2.0
                force_refresh = True

            if force_refresh or (now - last_poll) >= 0.25:
                last_poll = now
                try:
                    w, workers = _fetch_worker(cur_wid)
                    if w is None:
                        break
                    chosen = w
                    cur_wid = int(w.get("worker_id", cur_wid))
                    live.update(_render_box(chosen), refresh=True)
                except Exception:
                    break
    return 0


def run_live_dashboard(
    paths: LucasPaths,
    orchestrator: TournamentOrchestrator | None = None,
    worker_id: int = 1,
    ascii_mode: bool = False,
    flipped: bool = False,
    console: Console | None = None,
) -> int:
    """Full Live TUI Dashboard (either attached to running daemon or running embedded orchestrator)."""
    con = console or Console()
    embedded = orchestrator is not None
    client = IPCClient(paths)

    bg_loop: asyncio.AbstractEventLoop | None = None
    bg_thread: threading.Thread | None = None
    bg_error: list[str] = []

    if embedded:
        assert orchestrator is not None
        ready_ev = threading.Event()

        def _runner_thread() -> None:
            nonlocal bg_loop
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            bg_loop = loop
            server = IPCServer(paths, orchestrator)

            async def _main() -> None:
                await server.start()
                ready_ev.set()
                try:
                    await orchestrator.run()
                finally:
                    await server.close()

            try:
                loop.run_until_complete(_main())
            except Exception as exc:
                bg_error.append(str(exc))
                ready_ev.set()
            finally:
                loop.close()

        bg_thread = threading.Thread(target=_runner_thread, name="lucas-orch", daemon=True)
        bg_thread.start()
        ready_ev.wait(timeout=5.0)
        if bg_error:
            con.print(f"[red]Gagal memulai orchestrator: {bg_error[0]}[/red]")
            return 1
    else:
        if not client.is_running():
            con.print("[red]Tidak ada daemon lucas-cli yang aktif.[/red]")
            return 1

    def _send_action(cmd: str, **kwargs: Any) -> str:
        if embedded and orchestrator is not None and bg_loop is not None:
            result_box: list[str] = []
            done_ev = threading.Event()

            def _do() -> None:
                try:
                    if cmd == "pause":
                        result_box.append(orchestrator.pause(kwargs.get("worker_id"), bool(kwargs.get("graceful", False))))
                    elif cmd == "resume":
                        result_box.append(orchestrator.resume(kwargs.get("worker_id")))
                    elif cmd == "toggle_pause":
                        result_box.append(orchestrator.toggle_pause(kwargs.get("worker_id")))
                    elif cmd == "stop":
                        result_box.append(orchestrator.stop(bool(kwargs.get("graceful", False))))
                finally:
                    done_ev.set()

            bg_loop.call_soon_threadsafe(_do)
            done_ev.wait(timeout=2.0)
            return result_box[0] if result_box else "OK"
        resp = client.request({"cmd": cmd, **kwargs})
        return str(resp.get("message") or resp.get("error") or "OK")

    def _get_snapshot(include_standings: bool) -> dict[str, Any] | None:
        if embedded and orchestrator is not None:
            return orchestrator.get_snapshot(include_standings=include_standings)
        try:
            resp = client.request({"cmd": "snapshot", "include_standings": include_standings})
            if resp.get("ok"):
                return resp["data"]
        except Exception:
            return None
        return None

    # Non-TTY fallback: stream concise periodic updates until done
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        if embedded and orchestrator is not None and bg_thread is not None:
            con.print(f"Menjalankan {orchestrator.kind} '{orchestrator.name}' ({orchestrator.num_workers} worker)...")
            while bg_thread.is_alive():
                bg_thread.join(timeout=2.0)
            snap = orchestrator.get_snapshot(include_standings=False)
            c = snap["counts"]
            con.print(f"Selesai: {c['finished']}/{c['total']} partai (sesi ini: {snap['completed_this_run']}).")
            return 0
        snap = _get_snapshot(include_standings=True)
        if snap:
            con.print(_build_header(snap, 0.0, 0.0, False))
            con.print(build_workers_table(snap.get("workers") or []))
        return 0

    selected_wid = worker_id
    tab = 1
    selected_game_pos = 0
    board_zoom = 0
    toast = ""
    toast_until = 0.0
    confirm_stop_until = 0.0
    cpu_pct = 0.0
    ram_pct = 0.0
    last_sys_poll = 0.0
    last_standings_poll = 0.0
    cached_standings: dict[str, Any] = {}

    snap = _get_snapshot(include_standings=True)
    if snap is None:
        con.print("[red]Gagal membaca snapshot daemon.[/red]")
        return 1
    cached_standings = {
        k: snap[k]
        for k in ("standings", "standings_divisions", "division_names", "migrations", "elo_weighted", "recent_games")
        if k in snap
    }

    if psutil is not None:
        psutil.cpu_percent(interval=None)

    replay_request: tuple[str, str, int] | None = None

    while True:
        replay_request = None
        last_poll = 0.0
        with KeyReader() as keys, Live(
            _render_dashboard_layout(
                snap, selected_wid, tab, selected_game_pos, flipped, ascii_mode,
                cpu_pct, ram_pct, toast, embedded, False, con.width, con.height, board_zoom,
            ),
            console=con,
            auto_refresh=False,
            screen=True,
        ) as live:
            while True:
                key = keys.read_key(timeout=0.06)
                now = time.monotonic()
                dirty = False

                if confirm_stop_until and now > confirm_stop_until:
                    confirm_stop_until = 0.0
                    dirty = True
                if toast and now > toast_until:
                    toast = ""
                    dirty = True

                workers = snap.get("workers") or []
                wids = [int(w["worker_id"]) for w in workers]
                if wids and selected_wid not in wids:
                    selected_wid = wids[0]

                if key in ("q", "Q", "CTRL_C"):
                    if embedded and orchestrator is not None and not orchestrator.finished_all:
                        _send_action("stop", graceful=False)
                    replay_request = None
                    break
                elif key in ("1", "2", "3", "4"):
                    tab = int(key)
                    if tab in (2, 3):
                        last_standings_poll = 0.0
                    dirty = True
                elif key in ("RIGHT", "]") and wids:
                    idx = wids.index(selected_wid)
                    selected_wid = wids[(idx + 1) % len(wids)]
                    dirty = True
                elif key in ("LEFT", "[") and wids:
                    idx = wids.index(selected_wid)
                    selected_wid = wids[(idx - 1) % len(wids)]
                    dirty = True
                elif key == "DOWN":
                    if tab == 1 and wids:
                        idx = wids.index(selected_wid)
                        selected_wid = wids[(idx + 1) % len(wids)]
                        dirty = True
                    elif tab == 3:
                        games = snap.get("recent_games") or []
                        if games:
                            selected_game_pos = min(len(games) - 1, selected_game_pos + 1)
                            dirty = True
                elif key == "UP":
                    if tab == 1 and wids:
                        idx = wids.index(selected_wid)
                        selected_wid = wids[(idx - 1) % len(wids)]
                        dirty = True
                    elif tab == 3:
                        selected_game_pos = max(0, selected_game_pos - 1)
                        dirty = True
                elif key == "ENTER" and tab == 3:
                    games = snap.get("recent_games") or []
                    if games and 0 <= selected_game_pos < len(games):
                        g_idx = int(games[selected_game_pos]["index"])
                        replay_request = (str(snap["kind"]), str(snap["name"]), g_idx)
                        break
                elif key == "p":
                    toast = _send_action("toggle_pause", worker_id=selected_wid)
                    toast_until = now + 3.5
                    dirty = True
                elif key == "P":
                    toast = _send_action("toggle_pause", worker_id=None)
                    toast_until = now + 3.5
                    dirty = True
                elif key == "g":
                    toast = _send_action("pause", worker_id=None, graceful=True)
                    toast_until = now + 3.5
                    dirty = True
                elif key == "G":
                    toast = _send_action("stop", graceful=True)
                    toast_until = now + 3.5
                    dirty = True
                elif key == "x":
                    if confirm_stop_until and now <= confirm_stop_until:
                        toast = _send_action("stop", graceful=False)
                        toast_until = now + 3.5
                        confirm_stop_until = 0.0
                    else:
                        confirm_stop_until = now + 3.0
                    dirty = True
                elif key in ("f", "F"):
                    flipped = not flipped
                    dirty = True
                elif key in ("a", "A"):
                    ascii_mode = not ascii_mode
                    dirty = True
                elif key in ("z", "Z"):
                    board_zoom = (board_zoom + 1) % (len(BOARD_SCALES) + 1)
                    toast = f"Zoom papan: {'Auto' if board_zoom == 0 else f'Level {board_zoom}'}"
                    toast_until = now + 2.5
                    dirty = True
                elif key in ("+", "="):
                    board_zoom = min(len(BOARD_SCALES), (board_zoom + 1) if board_zoom > 0 else len(BOARD_SCALES))
                    toast = f"Zoom papan: Level {board_zoom}"
                    toast_until = now + 2.5
                    dirty = True
                elif key in ("-", "_"):
                    board_zoom = max(0, (board_zoom - 1) if board_zoom > 0 else len(BOARD_SCALES) - 1)
                    toast = f"Zoom papan: {'Auto' if board_zoom == 0 else f'Level {board_zoom}'}"
                    toast_until = now + 2.5
                    dirty = True

                if psutil is not None and (now - last_sys_poll) >= 1.5:
                    last_sys_poll = now
                    try:
                        cpu_pct = psutil.cpu_percent(interval=None)
                        ram_pct = psutil.virtual_memory().percent
                    except Exception:
                        pass

                if dirty or (now - last_poll) >= 0.25:
                    last_poll = now
                    need_st = (tab in (2, 3)) and ((now - last_standings_poll) >= 2.0)
                    new_snap = _get_snapshot(include_standings=need_st)
                    if new_snap is None:
                        toast = "Daemon selesai atau terputus."
                        break
                    if need_st:
                        last_standings_poll = now
                        cached_standings = {
                            k: new_snap[k]
                            for k in (
                                "standings", "standings_divisions", "division_names",
                                "migrations", "elo_weighted", "recent_games",
                            )
                            if k in new_snap
                        }
                    else:
                        for k, v in cached_standings.items():
                            new_snap.setdefault(k, v)
                    snap = new_snap
                    live.update(
                        _render_dashboard_layout(
                            snap,
                            selected_wid,
                            tab,
                            selected_game_pos,
                            flipped,
                            ascii_mode,
                            cpu_pct,
                            ram_pct,
                            toast,
                            embedded,
                            bool(confirm_stop_until),
                            con.width,
                            con.height,
                            board_zoom,
                        ),
                        refresh=True,
                    )
                    if embedded and snap.get("finished_all"):
                        # Stay briefly so user sees final status, unless they press q
                        toast = "Semua partai selesai! Tekan 'q' untuk keluar."
                        toast_until = now + 60.0

        if replay_request is not None:
            r_kind, r_name, r_idx = replay_request
            try:
                model = _load_event_model(paths, r_kind, r_name)
                gr = model.load_finished_game(r_idx)
                run_replay(gr, console=con, ascii_mode=ascii_mode, flipped=flipped)
            except Exception as exc:
                toast = f"Gagal replay game #{r_idx}: {exc}"
                toast_until = time.monotonic() + 4.0
            continue
        break

    if embedded and bg_thread is not None:
        bg_thread.join(timeout=5.0)
    return 0


def _pick_event(paths: LucasPaths, con: Console) -> tuple[str, str] | None:
    tours = TournamentModel.list_all(paths)
    leagues = LeagueModel.list_all(paths)
    swisses = SwissModel.list_all(paths)
    entries: list[tuple[str, str]] = []
    tbl = Table(title="Pilih Event", box=box.ROUNDED, header_style="bold cyan")
    tbl.add_column("#", justify="right", width=4)
    tbl.add_column("Tipe", width=11)
    tbl.add_column("Nama", style="bold")
    tbl.add_column("Info", style="dim")

    for t in tours:
        entries.append(("tournament", t.name))
        tbl.add_row(str(len(entries)), "tournament", t.name, f"{t.num_engines} bot, {t.num_finished}/{t.num_finished + t.num_queued}")
    for lg in leagues:
        entries.append(("league", lg.name))
        tbl.add_row(str(len(entries)), "league", lg.name, f"{lg.num_opponents} bot, {lg.num_divisions} divisi")
    for sw in swisses:
        entries.append(("swiss", sw.name))
        tbl.add_row(str(len(entries)), "swiss", sw.name, f"{sw.num_opponents} bot, R{sw.current_round}/{sw.max_rounds}")

    if not entries:
        con.print("[yellow]Belum ada Tournament, League, atau Swiss di UserData.[/yellow]")
        return None

    con.print(tbl)
    choice = Prompt.ask("Nomor event (0 untuk batal)", default="1")
    try:
        idx = int(choice)
    except ValueError:
        return None
    if idx < 1 or idx > len(entries):
        return None
    return entries[idx - 1]


def _menu_create_wizard(paths: LucasPaths, con: Console) -> None:
    kind = Prompt.ask("Tipe event", choices=["tournament", "league", "swiss"], default="tournament")
    name = Prompt.ask("Nama event").strip()
    if not name:
        return
    sel = Prompt.ask(
        "Pilih engine ('all', 'top:N', 'elo:2000-2800', atau pisah koma mis. 'stockfish,dragon,lc0')",
        default="top:4",
    )
    cat = EngineCatalog(paths)
    try:
        specs = cat.resolve_selection(sel)
    except Exception as exc:
        con.print(f"[red]Error seleksi engine: {exc}[/red]")
        return

    if Confirm.ask(f"Uji kesehatan {len(specs)} engine terlebih dahulu (--skip-broken)?", default=True):
        with con.status("Menguji engine (UCI + 50ms search)..."):
            res = cat.check_all(specs)
        ok_keys = {r.key for r in res if r.ok}
        broken = [r for r in res if not r.ok]
        if broken:
            con.print(f"[yellow]Melewati {len(broken)} engine bermasalah: {', '.join(r.name for r in broken)}[/yellow]")
        specs = [s for s in specs if s.key in ok_keys]

    tc_str = Prompt.ask("Kontrol waktu (menit+inc_detik, contoh 3+0 atau 10+0)", default="3+0")
    try:
        mins, inc = parse_time_control(tc_str)
    except ValueError:
        con.print("[red]Format waktu tidak valid.[/red]")
        return

    try:
        if kind == "tournament":
            rounds = IntPrompt.ask("Jumlah putaran (1 = double round-robin)", default=1)
            m = TournamentModel.create(paths, name, specs, minutes=mins, seconds_per_move=inc, rounds=rounds)
            ne, nq, _ = m.counts()
            con.print(f"[green]Turnamen '{m.name}' dibuat ({ne} bot, {nq} partai) -> {m.path}[/green]")
        elif kind == "league":
            divs = IntPrompt.ask("Jumlah divisi", default=1)
            mig = IntPrompt.ask("Jumlah promosi/degradasi per divisi", default=2 if divs > 1 else 0)
            m = LeagueModel.create(paths, name, specs, divisions=divs, migration=mig, minutes=mins, seconds_per_move=int(inc))
            con.print(f"[green]Liga '{m.name}' dibuat ({len(specs)} bot, {divs} divisi) -> {m.path}[/green]")
        else:
            rounds = IntPrompt.ask("Jumlah ronde Swiss (0 = otomatis log2)", default=0)
            m = SwissModel.create(paths, name, specs, rounds=rounds, minutes=mins, seconds_per_move=int(inc))
            con.print(f"[green]Swiss '{m.name}' dibuat ({len(specs)} bot, {m.max_rounds()} ronde) -> {m.path}[/green]")
    except Exception as exc:
        con.print(f"[red]Gagal membuat {kind}: {exc}[/red]")


def _menu_inspect_event(paths: LucasPaths, con: Console, ascii_mode: bool) -> None:
    picked = _pick_event(paths, con)
    if picked is None:
        return
    kind, name = picked
    model = _load_event_model(paths, kind, name)

    while True:
        con.print(f"\n[bold cyan]=== {kind.upper()}: {name} ===[/bold cyan]")
        con.print("[1] Klasemen   [2] Crosstable   [3] Daftar Partai   [4] Replay Partai   [5] Export PGN   [6] Hapus   [0] Kembali")
        act = Prompt.ask("Pilih aksi", default="1").strip()
        if act == "0":
            return
        elif act == "1":
            if kind == "tournament":
                con.print(build_tournament_standings_table(model.standings(), f"Klasemen {name}", top=30))
                res_c, term_c = model.termination_stats()
                if sum(res_c.values()) > 0:
                    con.print(build_termination_table(res_c, term_c))
            elif kind == "league":
                cfg = model.get_config()
                divs = model.standings()
                for t in build_league_standings_tables(
                    divs,
                    f"Liga {name}",
                    migration=int(cfg.get("MIGRATION", 0)),
                    division_names=model.division_names(len(divs), cfg),
                    migrations=model.migrations_list(len(divs), cfg),
                    show_weighted=model.elo_weighting_config(cfg) is not None,
                ):
                    con.print(t)
            else:
                con.print(build_swiss_standings_table(model.standings(), f"Swiss {name}", top=30))
        elif act == "2":
            if kind == "league":
                cts = model.crosstables()
                if not cts:
                    con.print("[yellow]Liga belum dimulai.[/yellow]")
                for idx, (names, mat) in enumerate(cts, 1):
                    con.print(build_crosstable(names, mat, f"Crosstable {name} Div {idx}"))
            else:
                names, mat = model.crosstable()
                if names:
                    con.print(build_crosstable(names, mat, f"Crosstable {name}"))
                else:
                    con.print("[yellow]Belum ada partai selesai.[/yellow]")
        elif act == "3":
            games = model.finished_games_summary(limit=25)
            if games:
                con.print(build_games_table(games, kind, f"25 Partai Terakhir — {name}"))
            else:
                con.print("[yellow]Belum ada partai selesai.[/yellow]")
        elif act == "4":
            gnum = IntPrompt.ask("Nomor partai (1-based)", default=1)
            try:
                gr = model.load_finished_game(gnum)
                run_replay(gr, console=con, ascii_mode=ascii_mode)
            except Exception as exc:
                con.print(f"[red]{exc}[/red]")
        elif act == "5":
            out = Prompt.ask("Path file PGN", default=f"{name.replace(' ', '_')}.pgn")
            cnt = model.export_pgn(out)
            con.print(f"[green]Berhasil mengekspor {cnt} partai ke {Path(out).resolve()}[/green]")
        elif act == "6":
            if Confirm.ask(f"Yakin menghapus {kind} '{name}'?", default=False):
                model.delete()
                con.print("[green]Dihapus.[/green]")
                return


def run_interactive_menu(paths: LucasPaths, ascii_mode: bool = False) -> int:
    """Interactive terminal launcher for full terminal-only Lucas Chess management."""
    con = Console()
    client = IPCClient(paths)

    # If a daemon is already running and user launched `tui`, offer immediate attach
    while True:
        running = client.is_running()
        con.print()
        header = Text()
        header.append(" LUCAS CHESS R6 — TERMINAL CLI & TUI ", style="bold black on cyan")
        header.append(f"\n UserData: {paths.userdata}", style="dim")
        if running:
            try:
                snap = client.request({"cmd": "snapshot", "include_standings": False})["data"]
                c = snap["counts"]
                header.append(
                    f"\n Daemon AKTIF: {snap['kind']} '{snap['name']}' — {c['finished']}/{c['total']} partai ({snap['num_workers']} worker)",
                    style="bold green",
                )
            except Exception:
                pass
        con.print(Panel(header, border_style="cyan", box=box.ROUNDED))

        if running:
            con.print("[bold green][1][/] Buka Live Dashboard (Attach)   [bold yellow][p][/] Pause/Resume All   [bold red][s][/] Stop Daemon")
        con.print("[2] Daftar Turnamen / Liga / Swiss & Lihat Hasil / Replay")
        con.print("[3] Mulai Turnamen / Liga / Swiss")
        con.print("[4] Buat Baru (Tournament / League / Swiss)")
        con.print("[5] Daftar Engine & Uji Kesehatan (engines check)")
        con.print("[0] Keluar")

        default_opt = "1" if running else "2"
        choice = Prompt.ask("Pilih menu", default=default_opt).strip().lower()

        if choice == "0" or choice == "q":
            return 0
        elif choice == "1" and running:
            run_live_dashboard(paths, orchestrator=None, ascii_mode=ascii_mode, console=con)
        elif choice == "p" and running:
            resp = client.request({"cmd": "toggle_pause", "worker_id": None})
            con.print(f"[yellow]{resp.get('message')}[/yellow]")
        elif choice == "s" and running:
            grace = Confirm.ask("Gunakan graceful stop (tunggu partai aktif selesai)?", default=False)
            resp = client.request({"cmd": "stop", "graceful": grace})
            con.print(f"[yellow]{resp.get('message')}[/yellow]")
        elif choice == "2":
            con.print(
                build_events_table(
                    TournamentModel.list_all(paths),
                    LeagueModel.list_all(paths),
                    SwissModel.list_all(paths),
                )
            )
            if Confirm.ask("Buka detail salah satu event?", default=True):
                _menu_inspect_event(paths, con, ascii_mode)
        elif choice == "3":
            if client.is_running():
                con.print("[yellow]Sudah ada daemon berjalan. Hentikan dulu sebelum memulai yang baru.[/yellow]")
                continue
            picked = _pick_event(paths, con)
            if picked is None:
                continue
            kind, name = picked
            workers = IntPrompt.ask("Jumlah worker paralel", default=2)
            bg = Confirm.ask("Jalankan di background daemon (aman jika SSH putus)?", default=False)
            if bg:
                try:
                    pid = spawn_detached_daemon(paths, kind, name, workers)
                    con.print(f"[green]Daemon dimulai (PID {pid})![/green]")
                    if Confirm.ask("Langsung buka Live Dashboard?", default=True):
                        run_live_dashboard(paths, orchestrator=None, ascii_mode=ascii_mode, console=con)
                except Exception as exc:
                    con.print(f"[red]{exc}[/red]")
            else:
                try:
                    orch = TournamentOrchestrator(paths, kind, name, num_workers=workers)
                    run_live_dashboard(paths, orchestrator=orch, ascii_mode=ascii_mode, console=con)
                except Exception as exc:
                    con.print(f"[red]{exc}[/red]")
        elif choice == "4":
            _menu_create_wizard(paths, con)
        elif choice == "5":
            cat = EngineCatalog(paths)
            sub = Prompt.ask("Pilih", choices=["list", "check"], default="list")
            if sub == "list":
                con.print(build_engines_table(cat.list_sorted(by="elo")))
            else:
                with con.status("Menguji semua engine internal Lucas Chess..."):
                    res = cat.check_all()
                con.print(build_health_table(res))
