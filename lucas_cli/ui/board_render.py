"""Terminal chessboard, clock, eval bar, and move-list renderer (Unicode + ASCII)."""

from __future__ import annotations

import math
from typing import Any

import chess
from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ..compat.game_codec import GameRecord, termination_label

UNICODE_PIECES: dict[str, str] = {
    "K": "♔",
    "Q": "♕",
    "R": "♖",
    "B": "♗",
    "N": "♘",
    "P": "♙",
    "k": "♚",
    "q": "♛",
    "r": "♜",
    "b": "♝",
    "n": "♞",
    "p": "♟",
}

ASCII_PIECES: dict[str, str] = {
    "K": "K",
    "Q": "Q",
    "R": "R",
    "B": "B",
    "N": "N",
    "P": "P",
    "k": "k",
    "q": "q",
    "r": "r",
    "b": "b",
    "n": "n",
    "p": "p",
}

# Rich colors chosen for high contrast in modern SSH terminals
BG_LIGHT = "#e8d0aa"
BG_DARK = "#b58863"
BG_HL_LIGHT = "#f5f682"
BG_HL_DARK = "#b9ca43"
FG_WHITE = "bold #ffffff"
FG_BLACK = "bold #141414"

STATUS_STYLES: dict[str, str] = {
    "PLAYING": "bold green",
    "PAUSED": "bold yellow",
    "GRACEFUL_PAUSING": "bold magenta",
    "IDLE": "dim cyan",
    "STOPPING": "bold red",
    "STOPPED": "dim red",
}


def format_clock_ms(ms: float) -> str:
    """Format remaining milliseconds as MM:SS or 00:SS.t."""
    rem = max(0.0, float(ms))
    total_sec = rem / 1000.0
    if total_sec < 60.0:
        return f"00:{total_sec:04.1f}"
    mins = int(total_sec // 60)
    secs = int(total_sec % 60)
    if mins >= 60:
        hrs = mins // 60
        mins = mins % 60
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def format_eval(eval_cp: int, eval_mate: int) -> str:
    """Format evaluation normalized to White's perspective."""
    if eval_mate != 0:
        sign = "+" if eval_mate > 0 else "-"
        return f"{sign}M{abs(eval_mate)}"
    val = eval_cp / 100.0
    return f"{val:+.2f}"


def format_nps(nps: int) -> str:
    if nps <= 0:
        return "-"
    if nps >= 1_000_000:
        return f"{nps / 1_000_000:.2f}M"
    if nps >= 1_000:
        return f"{nps / 1_000:.1f}k"
    return str(nps)


def _white_eval_fraction(eval_cp: int, eval_mate: int) -> float:
    """Return White's visual proportion of the eval bar in [0.0, 1.0]."""
    if eval_mate > 0:
        return 1.0
    if eval_mate < 0:
        return 0.0
    # Smooth sigmoid centered at 0 cp (~400 cp -> ~0.88)
    clamped = max(-1500, min(1500, eval_cp))
    return 1.0 / (1.0 + math.exp(-clamped / 220.0))


def format_move_list(
    moves_san: list[str],
    total_ply: int | None = None,
    max_plies: int = 24,
    highlight_index: int | None = None,
) -> Text:
    """Render move list like `1. e4 e5 2. Nf3 Nc6` with optional current-move highlight."""
    t = Text()
    if not moves_san:
        t.append("(belum ada langkah)", style="dim")
        return t

    if total_ply is None:
        total_ply = len(moves_san)

    start_offset = max(0, total_ply - len(moves_san))
    display_start = max(0, len(moves_san) - max_plies)
    if highlight_index is not None:
        # Center window around highlighted ply
        half = max_plies // 2
        display_start = max(0, min(highlight_index - half, len(moves_san) - max_plies))
    window = moves_san[display_start : display_start + max_plies]

    if display_start > 0:
        t.append("… ", style="dim")

    for i, san in enumerate(window):
        list_idx = display_start + i
        abs_ply = start_offset + list_idx  # 0-based ply index
        move_no = (abs_ply // 2) + 1
        is_white = (abs_ply % 2) == 0

        if is_white:
            t.append(f"{move_no}.", style="dim")
        elif i == 0:
            t.append(f"{move_no}...", style="dim")

        is_hl = highlight_index is not None and list_idx == highlight_index
        is_last = highlight_index is None and list_idx == len(moves_san) - 1
        style = "bold black on yellow" if is_hl else ("bold bright_yellow" if is_last else "")
        t.append(san, style=style)
        if i < len(window) - 1:
            t.append(" ")

    if display_start + len(window) < len(moves_san):
        t.append(" …", style="dim")
    return t


def render_board_text(
    fen: str,
    last_move_uci: str = "",
    flipped: bool = False,
    ascii_mode: bool = False,
    eval_cp: int = 0,
    eval_mate: int = 0,
    show_eval_bar: bool = True,
) -> Text:
    """Render an 8x8 chessboard with coordinates and optional vertical eval bar."""
    try:
        board = chess.Board(fen) if fen else chess.Board()
    except ValueError:
        board = chess.Board()

    hl_squares: set[int] = set()
    if last_move_uci and len(last_move_uci) >= 4:
        try:
            mv = chess.Move.from_uci(last_move_uci)
            hl_squares.add(mv.from_square)
            hl_squares.add(mv.to_square)
        except ValueError:
            pass

    piece_map = ASCII_PIECES if ascii_mode else UNICODE_PIECES
    ranks = range(0, 8) if flipped else range(7, -1, -1)
    files = range(7, -1, -1) if flipped else range(0, 8)

    # Vertical eval bar has 8 rows; bottom = White (unless flipped)
    w_frac = _white_eval_fraction(eval_cp, eval_mate)
    white_rows = int(round(w_frac * 8))

    out = Text()
    for row_idx, r in enumerate(ranks):
        # Eval bar segment
        if show_eval_bar:
            if flipped:
                is_white_bar = row_idx < white_rows
            else:
                is_white_bar = (7 - row_idx) < white_rows
            bar_char = "##" if ascii_mode else "██"
            bar_style = "bright_white" if is_white_bar else "color(238)"
            out.append(bar_char, style=bar_style)
            out.append(" ")

        # Rank coordinate
        out.append(f"{r + 1} ", style="bold dim")

        # Squares
        for f in files:
            sq = chess.square(f, r)
            is_light = (r + f) % 2 == 1
            is_hl = sq in hl_squares
            piece = board.piece_at(sq)

            if ascii_mode:
                bg = (BG_HL_LIGHT if is_light else BG_HL_DARK) if is_hl else (BG_LIGHT if is_light else BG_DARK)
                if piece is None:
                    sym = " . "
                    fg = "dim #555555" if is_light else "dim #3a2a1d"
                else:
                    sym = f" {piece_map[piece.symbol()]} "
                    fg = FG_WHITE if piece.color == chess.WHITE else FG_BLACK
                out.append(sym, style=f"{fg} on {bg}")
            else:
                bg = (BG_HL_LIGHT if is_light else BG_HL_DARK) if is_hl else (BG_LIGHT if is_light else BG_DARK)
                if piece is None:
                    sym = "   "
                    fg = ""
                    out.append(sym, style=f"on {bg}")
                else:
                    sym = f" {piece_map[piece.symbol()]} "
                    fg = FG_WHITE if piece.color == chess.WHITE else FG_BLACK
                    out.append(sym, style=f"{fg} on {bg}")
        out.append("\n")

    # File labels
    prefix = "     " if show_eval_bar else "  "
    out.append(prefix, style="dim")
    for f in files:
        out.append(f" {chess.FILE_NAMES[f]} ", style="bold dim")

    return out


def _player_bar(
    name: str,
    elo: int,
    clock_ms: float,
    is_white: bool,
    is_turn: bool,
    paused: bool = False,
) -> Text:
    t = Text()
    side_tag = "W" if is_white else "B"
    side_style = "bold black on bright_white" if is_white else "bold bright_white on color(236)"
    t.append(f" {side_tag} ", style=side_style)
    t.append(" ")
    if is_turn:
        t.append("● " if not paused else "⏸ ", style="bold yellow" if paused else "bold bright_green")
    else:
        t.append("  ")
    t.append(name or "-", style="bold" if is_turn else "")
    if elo > 0:
        t.append(f" ({elo})", style="dim")
    t.append("  ")
    clk_style = "bold yellow on color(58)" if paused else (
        "bold bright_white on color(22)" if is_turn else "dim"
    )
    t.append(f" {format_clock_ms(clock_ms)} ", style=clk_style)
    return t


def render_worker_panel(
    worker: dict[str, Any],
    flipped: bool = False,
    ascii_mode: bool = False,
    compact: bool = False,
) -> Panel:
    """Render a full live chessboard panel for one worker telemetry snapshot."""
    wid = worker.get("worker_id", 1)
    status = str(worker.get("status", "IDLE"))
    status_style = STATUS_STYLES.get(status, "white")
    is_paused = status == "PAUSED"

    w_name = str(worker.get("white_name") or "-")
    b_name = str(worker.get("black_name") or "-")
    w_elo = int(worker.get("white_elo") or 0)
    b_elo = int(worker.get("black_elo") or 0)
    w_ms = float(worker.get("white_ms") or 0.0)
    b_ms = float(worker.get("black_ms") or 0.0)
    turn_w = bool(worker.get("turn_is_white", True))
    ply = int(worker.get("ply") or 0)
    eval_cp = int(worker.get("eval_cp") or 0)
    eval_mate = int(worker.get("eval_mate") or 0)
    depth = int(worker.get("depth") or 0)
    nps = int(worker.get("nps") or 0)
    pv = str(worker.get("pv") or "")
    eco = str(worker.get("opening_eco") or "")
    op_name = str(worker.get("opening_name") or "")
    note = str(worker.get("note") or "")
    round_lbl = str(worker.get("round_label") or "")
    div_lbl = str(worker.get("division_label") or "")

    title = Text()
    title.append(f"Worker #{wid} ", style="bold cyan")
    title.append(f"[{status}]", style=status_style)
    extra = " ".join(x for x in (div_lbl, round_lbl) if x)
    if extra:
        title.append(f" • {extra}", style="dim")

    if not worker.get("match_id") and status in ("IDLE", "STOPPED"):
        body = Text()
        body.append("\n  Tidak ada partai aktif di worker ini.\n", style="dim")
        if note:
            body.append(f"  {note}\n", style="italic dim")
        return Panel(body, title=title, border_style="dim", box=box.ROUNDED)

    top_bar = (
        _player_bar(w_name, w_elo, w_ms, True, turn_w, is_paused)
        if flipped
        else _player_bar(b_name, b_elo, b_ms, False, not turn_w, is_paused)
    )
    bot_bar = (
        _player_bar(b_name, b_elo, b_ms, False, not turn_w, is_paused)
        if flipped
        else _player_bar(w_name, w_elo, w_ms, True, turn_w, is_paused)
    )

    board_txt = render_board_text(
        fen=str(worker.get("fen") or ""),
        last_move_uci=str(worker.get("last_move_uci") or ""),
        flipped=flipped,
        ascii_mode=ascii_mode,
        eval_cp=eval_cp,
        eval_mate=eval_mate,
        show_eval_bar=True,
    )

    # Telemetry block
    info = Text()
    eval_str = format_eval(eval_cp, eval_mate)
    eval_color = "bold bright_white" if (eval_mate > 0 or eval_cp > 40) else (
        "bold bright_red" if (eval_mate < 0 or eval_cp < -40) else "bold cyan"
    )
    info.append("Eval: ", style="dim")
    info.append(eval_str, style=eval_color)
    info.append(f"  Depth: ", style="dim")
    info.append(str(depth) if depth else "-", style="bold")
    info.append(f"  NPS: ", style="dim")
    info.append(format_nps(nps))
    info.append(f"  Ply: ", style="dim")
    info.append(str(ply), style="bold")

    if eco or op_name:
        info.append("\nOpening: ", style="dim")
        op_full = f"{eco} {op_name}".strip()
        info.append(op_full[:44], style="italic cyan")

    if pv and not compact:
        pv_short = " ".join(pv.split()[:6])
        info.append("\nPV: ", style="dim")
        info.append(pv_short, style="dim")

    if note:
        info.append(f"\nNote: {note}", style="yellow")

    moves_txt = format_move_list(
        list(worker.get("moves_san") or []),
        total_ply=ply,
        max_plies=16 if compact else 24,
    )

    content = Group(
        top_bar,
        board_txt,
        bot_bar,
        Text(""),
        info,
        Text("Moves: ", style="dim") + moves_txt,
    )
    border = "yellow" if is_paused else ("green" if status == "PLAYING" else "cyan")
    return Panel(content, title=title, border_style=border, box=box.ROUNDED, padding=(0, 1))


def render_replay_panel(
    game: GameRecord,
    ply: int,
    flipped: bool = False,
    ascii_mode: bool = False,
    autoplay: bool = False,
) -> Panel:
    """Render a saved GameRecord at a specific ply (0..len(moves))."""
    tags = game.tag_dict()
    white = tags.get("White", "White")
    black = tags.get("Black", "Black")
    w_elo = int(tags["WhiteElo"]) if tags.get("WhiteElo", "").isdigit() else 0
    b_elo = int(tags["BlackElo"]) if tags.get("BlackElo", "").isdigit() else 0
    opening = " ".join(x for x in (tags.get("ECO", ""), tags.get("Opening", "")) if x)

    total = len(game.moves)
    ply = max(0, min(ply, total))

    board = chess.Board(game.first_position)
    san_board = chess.Board(game.first_position)
    sans: list[str] = []
    last_uci = ""
    w_ms = 0.0
    b_ms = 0.0
    eval_cp = 0
    eval_mate = 0
    depth = 0
    move_time_ms = 0.0

    for i, mv_rec in enumerate(game.moves):
        mv = chess.Move.from_uci(mv_rec.uci)
        if mv in san_board.legal_moves:
            sans.append(san_board.san(mv))
            san_board.push(mv)
        else:
            sans.append(mv_rec.uci)
        if i < ply:
            was_white = board.turn == chess.WHITE
            if mv in board.legal_moves:
                board.push(mv)
            last_uci = mv_rec.uci
            if was_white:
                w_ms = mv_rec.clock_ms
            else:
                b_ms = mv_rec.clock_ms
            move_time_ms = mv_rec.time_ms
            if mv_rec.eval_info is not None:
                sign = 1 if was_white else -1
                eval_cp = mv_rec.eval_info.score_cp * sign
                eval_mate = mv_rec.eval_info.mate * sign
                depth = mv_rec.eval_info.depth

    turn_w = board.turn == chess.WHITE
    top_bar = (
        _player_bar(white, w_elo, w_ms, True, turn_w)
        if flipped
        else _player_bar(black, b_elo, b_ms, False, not turn_w)
    )
    bot_bar = (
        _player_bar(black, b_elo, b_ms, False, not turn_w)
        if flipped
        else _player_bar(white, w_elo, w_ms, True, turn_w)
    )

    board_txt = render_board_text(
        fen=board.fen(),
        last_move_uci=last_uci,
        flipped=flipped,
        ascii_mode=ascii_mode,
        eval_cp=eval_cp,
        eval_mate=eval_mate,
        show_eval_bar=True,
    )

    meta = Text()
    meta.append(f"Ply {ply}/{total}", style="bold cyan")
    meta.append(f"  Hasil: ", style="dim")
    meta.append(f"{game.result} ({termination_label(game.termination)})", style="bold")
    meta.append(f"\nEval: ", style="dim")
    meta.append(format_eval(eval_cp, eval_mate), style="bold")
    if depth:
        meta.append(f"  Depth: {depth}", style="dim")
    if ply > 0 and move_time_ms > 0:
        meta.append(f"  Waktu langkah: {move_time_ms / 1000.0:.2f}s", style="dim")
    if opening:
        meta.append(f"\nOpening: ", style="dim")
        meta.append(opening, style="italic cyan")
    if autoplay:
        meta.append("  [AUTOPLAY]", style="bold green")

    hl_idx = ply - 1 if ply > 0 else None
    moves_txt = format_move_list(sans, total_ply=total, max_plies=30, highlight_index=hl_idx)

    footer = Text(
        "←/→ (h/l): langkah  |  Home/End (0/$): awal/akhir  |  Space: autoplay  |  f: flip  |  a: ASCII  |  q: keluar",
        style="dim",
    )

    title = f"Replay: {white} vs {black}"
    if tags.get("Event"):
        title = f"{tags['Event']} — {title}"

    grid = Table.grid(expand=False)
    grid.add_row(top_bar)
    grid.add_row(board_txt)
    grid.add_row(bot_bar)
    grid.add_row(Text(""))
    grid.add_row(meta)
    grid.add_row(Text("Moves: ", style="dim") + moves_txt)
    grid.add_row(Text(""))
    grid.add_row(footer)

    return Panel(grid, title=f"[bold cyan]{title}[/bold cyan]", border_style="cyan", box=box.ROUNDED)
