"""Terminal chessboard, clock, eval bar, and move-list renderer (Unicode + ASCII)."""

from __future__ import annotations

import math
from typing import Any

import chess
from rich import box
from rich.align import Align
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

# (cell_width, cell_height) presets preserving near-square visual proportions in monospace fonts
BOARD_SCALES: list[tuple[int, int]] = [
    (3, 1),   # 1: Compact  (29 x 9)
    (5, 2),   # 2: Medium   (45 x 17)
    (7, 3),   # 3: Large    (61 x 25)
    (9, 4),   # 4: XL       (77 x 33)
    (11, 5),  # 5: XXL      (93 x 41)
]

# Smooth vertical sub-block glyphs (bottom-filled 1/8 .. 8/8)
EVAL_BLOCKS_UP = (" ", "▁", "▂", "▃", "▄", "▅", "▆", "▇", "█")

# All 16 2x2 Unicode quadrant glyphs indexed by bitmask:
# bit 0 (1)=top-left, bit 1 (2)=top-right, bit 2 (4)=bottom-left, bit 3 (8)=bottom-right
QUADRANT_GLYPHS: tuple[str, ...] = (
    " ", "▘", "▝", "▀",
    "▖", "▌", "▞", "▛",
    "▗", "▚", "▐", "▜",
    "▄", "▙", "▟", "█",
)

# High-definition Staunton chess piece sprites rendered with 2x2 Unicode quadrant blocks.
# Each terminal cell encodes 2 horizontal x 2 vertical sub-pixels -> (2*cell_w) x (2*cell_h).
# '#' = main piece fill, 'o' = carved interior detail / base trim, '.' = board square background.
PIECE_SPRITES: dict[tuple[int, int], dict[str, tuple[str, ...]]] = {
    (5, 2): {  # 10 x 4 sub-pixels (aligned on 2-col boundaries for crisp base)
        "P": (
            "....##....",
            "...####...",
            "..######..",
            "..oooooo..",
        ),
        "R": (
            ".##.##.##.",
            "..######..",
            "..######..",
            "..oooooo..",
        ),
        "N": (
            "...####...",
            ".###o####.",
            "..#######.",
            "..oooooo..",
        ),
        "B": (
            "....##....",
            "...##o#...",
            "..######..",
            "..oooooo..",
        ),
        "Q": (
            ".#.#..#.#.",
            ".########.",
            "..######..",
            "..oooooo..",
        ),
        "K": (
            "....##....",
            "..######..",
            "..######..",
            "..oooooo..",
        ),
    },
    (7, 3): {  # 14 x 6 sub-pixels (2-col aligned bases & crisp interior details)
        "P": (
            "..............",
            ".....####.....",
            "....######....",
            ".....####.....",
            "....######....",
            "....oooooo....",
        ),
        "R": (
            "..##..##..##..",
            "..##########..",
            "...########...",
            "....######....",
            "..##########..",
            "..oooooooooo..",
        ),
        "N": (
            ".....##.##....",
            "...########...",
            ".####oo#####..",
            "..###..#####..",
            "..##########..",
            "..oooooooooo..",
        ),
        "B": (
            "......##......",
            "....######....",
            "...####oo##...",
            ".....####.....",
            "..##########..",
            "..oooooooooo..",
        ),
        "Q": (
            ".#..#.##.#..#.",
            "..##########..",
            "....#oo##o#...",
            "....######....",
            "..##########..",
            "..oooooooooo..",
        ),
        "K": (
            "......##......",
            "....######....",
            "..##########..",
            "...##oooo##...",
            "..##########..",
            "..oooooooooo..",
        ),
    },
    (9, 4): {  # 18 x 8 sub-pixels (HD Staunton — 2-col aligned bases, crisp eye/slash/cross)
        "P": (
            "..................",
            ".......####.......",
            "......######......",
            ".......####.......",
            "......######......",
            ".....########.....",
            "....##########....",
            "....oooooooooo....",
        ),
        "R": (
            "....##..##..##....",
            "....##########....",
            ".....o######o.....",
            ".....########.....",
            ".....########.....",
            "....##########....",
            "..##############..",
            "..oooooooooooooo..",
        ),
        "N": (
            "......##.##.......",
            "....##########....",
            "..####oo#######...",
            ".#######.#######..",
            "..###....#######..",
            "......#########...",
            "..##############..",
            "..oooooooooooooo..",
        ),
        "B": (
            "........##........",
            "......######......",
            ".....#####oo#.....",
            ".....####oo##.....",
            "......######......",
            ".....########.....",
            "..##############..",
            "..oooooooooooooo..",
        ),
        "Q": (
            "..#...#.##.#...#..",
            "..##.###..###.##..",
            "...############...",
            "....##oo##oo##....",
            "......######......",
            "....##########....",
            "..##############..",
            "..oooooooooooooo..",
        ),
        "K": (
            "........##........",
            "......######......",
            "........##........",
            "...############...",
            "....##oo##oo##....",
            ".....########.....",
            "..##############..",
            "..oooooooooooooo..",
        ),
    },
    (11, 5): {  # 22 x 10 sub-pixels (Ultra-HD Staunton — 2-col aligned bases)
        "P": (
            "......................",
            "......................",
            "........######........",
            ".......########.......",
            "........######........",
            ".......########.......",
            "......##########......",
            ".....############.....",
            "....##############....",
            "....oooooooooooooo....",
        ),
        "R": (
            "....###...##...###....",
            "....##############....",
            ".....oo########oo.....",
            "......##########......",
            "......##########......",
            "......##########......",
            ".....############.....",
            "....##############....",
            "..##################..",
            "..oooooooooooooooooo..",
        ),
        "N": (
            ".......###..##........",
            ".....###########......",
            "...#####oo########....",
            "..#######oo########...",
            ".#########..#######...",
            "..####.....########...",
            ".......###########....",
            ".....#############....",
            "..##################..",
            "..oooooooooooooooooo..",
        ),
        "B": (
            "..........##..........",
            "........######........",
            "......#######oo#......",
            "......######oo##......",
            "......#####oo###......",
            ".......########.......",
            "......##########......",
            ".....############.....",
            "..##################..",
            "..oooooooooooooooooo..",
        ),
        "Q": (
            "..#...#...##...#...#..",
            "..##..###.##.###..##..",
            "...################...",
            "....##############....",
            ".....##oo####oo##.....",
            ".......########.......",
            ".....############.....",
            "....##############....",
            "..##################..",
            "..oooooooooooooooooo..",
        ),
        "K": (
            "..........##..........",
            ".......########.......",
            "..........##..........",
            "....##############....",
            "...################...",
            "....###oo####oo###....",
            "......##########......",
            ".....############.....",
            "..##################..",
            "..oooooooooooooooooo..",
        ),
    },
}

# Rich colors tuned for crisp contrast against both White and Black HD pieces
BG_LIGHT = "#dfbf93"
BG_DARK = "#9e6d47"
BG_HL_LIGHT = "#d9d45b"
BG_HL_DARK = "#a9b836"
FG_WHITE = "bold #ffffff"
FG_BLACK = "bold #141414"

# Pixel-art piece colors (fill + carved interior detail / base shadow)
SPRITE_WHITE_FILL = "#ffffff"
SPRITE_WHITE_ACCENT = "#525b66"
SPRITE_BLACK_FILL = "#121417"
SPRITE_BLACK_ACCENT = "#6c7684"

STATUS_STYLES: dict[str, str] = {
    "PLAYING": "bold green",
    "PAUSED": "bold yellow",
    "GRACEFUL_PAUSING": "bold magenta",
    "IDLE": "dim cyan",
    "STOPPING": "bold red",
    "STOPPED": "dim red",
}

_PIECE_VALUES: dict[int, int] = {
    chess.QUEEN: 9,
    chess.ROOK: 5,
    chess.BISHOP: 3,
    chess.KNIGHT: 3,
    chess.PAWN: 1,
}

_STARTING_COUNTS: dict[int, int] = {
    chess.QUEEN: 1,
    chess.ROOK: 2,
    chess.BISHOP: 2,
    chess.KNIGHT: 2,
    chess.PAWN: 8,
}


def board_dimensions(cell_w: int, cell_h: int, show_eval_bar: bool = True) -> tuple[int, int]:
    """Return total (width_chars, height_lines) for a rendered board with coordinates & eval bar."""
    prefix_w = 5 if show_eval_bar else 2
    return prefix_w + 8 * cell_w, 8 * cell_h + 1


def choose_board_layout(
    panel_width: int | None,
    panel_height: int | None,
    show_eval_bar: bool = True,
    extra_stacked_lines: int = 7,
    min_side_width: int = 30,
    zoom: int = 0,
) -> tuple[int, int, bool]:
    """Choose optimal (cell_w, cell_h, side_by_side) to maximize board size in available space.

    zoom == 0 selects automatically; zoom 1..len(BOARD_SCALES) selects an explicit tier
    (clamped downward only if it would overflow the available panel).
    """
    if panel_width is None or panel_height is None:
        idx = max(0, min(len(BOARD_SCALES) - 1, (zoom - 1) if zoom > 0 else 0))
        cw, ch = BOARD_SCALES[idx]
        return cw, ch, False

    inner_w = max(30, int(panel_width) - 4)
    inner_h = max(12, int(panel_height) - 2)

    if 1 <= zoom <= len(BOARD_SCALES):
        candidates = list(reversed(BOARD_SCALES[:zoom]))
    else:
        candidates = list(reversed(BOARD_SCALES))

    # Pick the largest square tier that fits either side-by-side or stacked.
    # For a given tier, prefer side-by-side when there is generous horizontal room.
    for cw, ch in candidates:
        bw, bh = board_dimensions(cw, ch, show_eval_bar=show_eval_bar)
        fits_side = (bw + 2 + min_side_width <= inner_w) and (bh + 2 <= inner_h)
        fits_stacked = (bw <= inner_w) and (bh + 2 + extra_stacked_lines <= inner_h)
        if fits_side:
            return cw, ch, True
        if fits_stacked:
            return cw, ch, False

    return BOARD_SCALES[0][0], BOARD_SCALES[0][1], False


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


def _captured_summary(board: chess.Board, ascii_mode: bool = False) -> tuple[str, str]:
    """Return (white_captures_str, black_captures_str) with net material advantage."""
    w_mat = sum(len(board.pieces(pt, chess.WHITE)) * val for pt, val in _PIECE_VALUES.items())
    b_mat = sum(len(board.pieces(pt, chess.BLACK)) * val for pt, val in _PIECE_VALUES.items())
    diff = w_mat - b_mat

    pmap = ASCII_PIECES if ascii_mode else UNICODE_PIECES
    w_caps: list[str] = []
    b_caps: list[str] = []
    for pt, sym_u, sym_l in (
        (chess.QUEEN, "Q", "q"),
        (chess.ROOK, "R", "r"),
        (chess.BISHOP, "B", "b"),
        (chess.KNIGHT, "N", "n"),
        (chess.PAWN, "P", "p"),
    ):
        missing_black = max(0, _STARTING_COUNTS[pt] - len(board.pieces(pt, chess.BLACK)))
        missing_white = max(0, _STARTING_COUNTS[pt] - len(board.pieces(pt, chess.WHITE)))
        if missing_black:
            w_caps.append(pmap[sym_l] * missing_black)
        if missing_white:
            b_caps.append(pmap[sym_u] * missing_white)

    w_str = "".join(w_caps)
    b_str = "".join(b_caps)
    if diff > 0:
        w_str = f"{w_str} +{diff}".strip()
    elif diff < 0:
        b_str = f"{b_str} +{-diff}".strip()
    return w_str, b_str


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
        half = max_plies // 2
        display_start = max(0, min(highlight_index - half, len(moves_san) - max_plies))
    window = moves_san[display_start : display_start + max_plies]

    if display_start > 0:
        t.append("… ", style="dim")

    for i, san in enumerate(window):
        list_idx = display_start + i
        abs_ply = start_offset + list_idx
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


def format_move_columns(
    moves_san: list[str],
    total_ply: int | None = None,
    max_rows: int = 16,
    highlight_index: int | None = None,
) -> Text:
    """Render numbered vertical move pairs (`14. Nd2   Bb7`) for side-panel display."""
    t = Text()
    if not moves_san:
        t.append("(belum ada langkah)", style="dim")
        return t

    if total_ply is None:
        total_ply = len(moves_san)
    start_offset = max(0, total_ply - len(moves_san))

    # Group plies into (move_no, white_entry, black_entry)
    pairs: list[tuple[int, tuple[int, str] | None, tuple[int, str] | None]] = []
    idx = 0
    while idx < len(moves_san):
        abs_ply = start_offset + idx
        m_no = (abs_ply // 2) + 1
        if abs_ply % 2 == 0:
            w_ent = (idx, moves_san[idx])
            b_ent = (idx + 1, moves_san[idx + 1]) if idx + 1 < len(moves_san) else None
            pairs.append((m_no, w_ent, b_ent))
            idx += 2 if b_ent is not None else 1
        else:
            pairs.append((m_no, None, (idx, moves_san[idx])))
            idx += 1

    if highlight_index is not None:
        hl_row = next(
            (
                ri
                for ri, (_, we, be) in enumerate(pairs)
                if (we and we[0] == highlight_index) or (be and be[0] == highlight_index)
            ),
            len(pairs) - 1,
        )
        start_row = max(0, min(hl_row - max_rows // 2, len(pairs) - max_rows))
    else:
        start_row = max(0, len(pairs) - max_rows)

    shown = pairs[start_row : start_row + max_rows]
    last_list_idx = len(moves_san) - 1

    for row_i, (m_no, w_ent, b_ent) in enumerate(shown):
        t.append(f"{m_no:>3}. ", style="dim")
        if w_ent is None:
            t.append(f"{'...':<8}", style="dim")
        else:
            li, san = w_ent
            st = (
                "bold black on yellow"
                if (highlight_index is not None and li == highlight_index)
                else ("bold bright_yellow" if (highlight_index is None and li == last_list_idx) else "")
            )
            t.append(f"{san:<8}", style=st)
        t.append(" ")
        if b_ent is not None:
            li, san = b_ent
            st = (
                "bold black on yellow"
                if (highlight_index is not None and li == highlight_index)
                else ("bold bright_yellow" if (highlight_index is None and li == last_list_idx) else "")
            )
            t.append(san, style=st)
        if row_i < len(shown) - 1:
            t.append("\n")
    return t


def _eval_bar_segment(
    total_rows: int,
    visual_row: int,
    w_frac: float,
    flipped: bool,
    ascii_mode: bool,
) -> tuple[str, str]:
    """Compute (2-char glyph, style) for one row of a high-resolution vertical eval bar."""
    if ascii_mode:
        white_rows = int(round(w_frac * total_rows))
        is_w = (visual_row < white_rows) if flipped else ((total_rows - 1 - visual_row) < white_rows)
        return ("##", "bright_white") if is_w else ("..", "color(238)")

    # Sub-character resolution using 8 vertical eighth-blocks
    white_units = w_frac * total_rows
    if not flipped:
        # White fills from bottom (row = total_rows - 1) upward to row = 0
        row_from_bottom = total_rows - 1 - visual_row
        fill = white_units - row_from_bottom
        if fill >= 1.0:
            return "██", "bright_white"
        if fill <= 0.0:
            return "██", "color(238)"
        step = max(1, min(7, int(round(fill * 8))))
        return EVAL_BLOCKS_UP[step] * 2, "bright_white on color(238)"
    else:
        # Flipped: White fills from top (row = 0) downward; Black fills from bottom upward
        black_units = (1.0 - w_frac) * total_rows
        row_from_bottom = total_rows - 1 - visual_row
        fill_b = black_units - row_from_bottom
        if fill_b >= 1.0:
            return "██", "color(238)"
        if fill_b <= 0.0:
            return "██", "bright_white"
        step = max(1, min(7, int(round(fill_b * 8))))
        return EVAL_BLOCKS_UP[step] * 2, "color(238) on bright_white"


def _append_sprite_row(
    out: Text,
    sprite: tuple[str, ...],
    sub_r: int,
    bg: str,
    is_white: bool,
    ascii_mode: bool,
) -> None:
    """Render one terminal text row (2x2 quadrant sub-pixels per cell) of a chess piece sprite."""
    top_row = sprite[sub_r * 2]
    bot_row = sprite[sub_r * 2 + 1]
    fill = SPRITE_WHITE_FILL if is_white else SPRITE_BLACK_FILL
    accent = SPRITE_WHITE_ACCENT if is_white else SPRITE_BLACK_ACCENT
    n_cols = len(top_row) // 2

    if ascii_mode:
        fg_fill = FG_WHITE if is_white else FG_BLACK
        ch_fill = "#" if is_white else "@"
        ch_acc = "=" if is_white else "+"
        for c in range(n_cols):
            quad = (top_row[2 * c], top_row[2 * c + 1], bot_row[2 * c], bot_row[2 * c + 1])
            n_hash = quad.count("#")
            n_acc = quad.count("o")
            if n_hash >= 2 or (n_hash >= 1 and n_acc == 0):
                out.append(ch_fill, style=f"{fg_fill} on {bg}")
            elif n_acc >= 1:
                out.append(ch_acc, style=f"{fg_fill} on {bg}")
            else:
                out.append(" ", style=f"on {bg}")
        return

    for c in range(n_cols):
        tl = top_row[2 * c]
        tr = top_row[2 * c + 1]
        bl = bot_row[2 * c]
        br = bot_row[2 * c + 1]
        quad = (tl, tr, bl, br)

        has_bg = "." in quad
        has_fill = "#" in quad
        has_acc = "o" in quad

        if not has_fill and not has_acc:
            out.append(" ", style=f"on {bg}")
            continue

        if not has_bg:
            # Fully inside piece: 2-tone carved detail (fill vs accent)
            if not has_acc:
                out.append("█", style=f"{fill} on {bg}")
            elif not has_fill:
                out.append("█", style=f"{accent} on {bg}")
            else:
                mask = (
                    (1 if tl == "#" else 0)
                    | (2 if tr == "#" else 0)
                    | (4 if bl == "#" else 0)
                    | (8 if br == "#" else 0)
                )
                out.append(QUADRANT_GLYPHS[mask], style=f"{fill} on {accent}")
            continue

        # Boundary cell against square background: razor-sharp 2x2 quadrant silhouette
        fg_col = accent if (has_acc and not has_fill) else fill
        mask = (
            (1 if tl != "." else 0)
            | (2 if tr != "." else 0)
            | (4 if bl != "." else 0)
            | (8 if br != "." else 0)
        )
        out.append(QUADRANT_GLYPHS[mask], style=f"{fg_col} on {bg}")


def render_board_text(
    fen: str,
    last_move_uci: str = "",
    flipped: bool = False,
    ascii_mode: bool = False,
    eval_cp: int = 0,
    eval_mate: int = 0,
    show_eval_bar: bool = True,
    cell_w: int = 3,
    cell_h: int = 1,
) -> Text:
    """Render an 8x8 chessboard with scalable square sizes, big half-block sprites, and smooth eval bar."""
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

    cell_w = max(3, int(cell_w))
    cell_h = max(1, int(cell_h))
    mid_row = (cell_h - 1) // 2
    pad_left = (cell_w - 1) // 2
    pad_right = cell_w - 1 - pad_left
    blank_cell = " " * cell_w
    sprite_set = PIECE_SPRITES.get((cell_w, cell_h))

    piece_map = ASCII_PIECES if ascii_mode else UNICODE_PIECES
    ranks = range(0, 8) if flipped else range(7, -1, -1)
    files = range(7, -1, -1) if flipped else range(0, 8)

    total_rows = 8 * cell_h
    w_frac = _white_eval_fraction(eval_cp, eval_mate)

    out = Text()
    for rank_idx, r in enumerate(ranks):
        for sub_r in range(cell_h):
            visual_row = rank_idx * cell_h + sub_r

            if show_eval_bar:
                bar_glyph, bar_style = _eval_bar_segment(
                    total_rows, visual_row, w_frac, flipped, ascii_mode
                )
                out.append(bar_glyph, style=bar_style)
                out.append(" ")

            # Rank coordinate centered vertically on each rank
            if sub_r == mid_row:
                out.append(f"{r + 1} ", style="bold dim")
            else:
                out.append("  ")

            # 8 squares across the rank
            for f in files:
                sq = chess.square(f, r)
                is_light = (r + f) % 2 == 1
                is_hl = sq in hl_squares
                bg = (
                    (BG_HL_LIGHT if is_light else BG_HL_DARK)
                    if is_hl
                    else (BG_LIGHT if is_light else BG_DARK)
                )

                piece = board.piece_at(sq)
                if piece is not None and sprite_set is not None:
                    sprite = sprite_set.get(piece.symbol().upper())
                    if sprite is not None:
                        _append_sprite_row(out, sprite, sub_r, bg, piece.color == chess.WHITE, ascii_mode)
                        continue

                if sub_r != mid_row:
                    out.append(blank_cell, style=f"on {bg}")
                    continue

                if piece is None:
                    if ascii_mode:
                        sym = f"{' ' * pad_left}.{' ' * pad_right}"
                        fg = "dim #555555" if is_light else "dim #3a2a1d"
                        out.append(sym, style=f"{fg} on {bg}")
                    else:
                        out.append(blank_cell, style=f"on {bg}")
                else:
                    sym = f"{' ' * pad_left}{piece_map[piece.symbol()]}{' ' * pad_right}"
                    fg = FG_WHITE if piece.color == chess.WHITE else FG_BLACK
                    out.append(sym, style=f"{fg} on {bg}")
            out.append("\n")

    # File labels centered under each column
    prefix = "     " if show_eval_bar else "  "
    out.append(prefix, style="dim")
    for f in files:
        out.append(f"{' ' * pad_left}{chess.FILE_NAMES[f]}{' ' * pad_right}", style="bold dim")

    return out


def _player_bar(
    name: str,
    elo: int,
    clock_ms: float,
    is_white: bool,
    is_turn: bool,
    paused: bool = False,
    captured: str = "",
    target_width: int = 0,
) -> Text:
    left = Text()
    side_tag = "W" if is_white else "B"
    side_style = "bold black on bright_white" if is_white else "bold bright_white on color(236)"
    left.append(f" {side_tag} ", style=side_style)
    left.append(" ")
    if is_turn:
        left.append("● " if not paused else "⏸ ", style="bold yellow" if paused else "bold bright_green")
    else:
        left.append("  ")
    left.append(name or "-", style="bold" if is_turn else "")
    if elo > 0:
        left.append(f" ({elo})", style="dim")
    if captured:
        left.append(f"  {captured}", style="dim cyan")

    clk_str = f" {format_clock_ms(clock_ms)} "
    clk_style = "bold yellow on color(58)" if paused else (
        "bold bright_white on color(22)" if is_turn else "dim"
    )

    if target_width > 0:
        gap = max(2, target_width - left.cell_len - len(clk_str))
        left.append(" " * gap)
    else:
        left.append("  ")
    left.append(clk_str, style=clk_style)
    return left


def render_worker_panel(
    worker: dict[str, Any],
    flipped: bool = False,
    ascii_mode: bool = False,
    compact: bool = False,
    panel_width: int | None = None,
    panel_height: int | None = None,
    zoom: int = 0,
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
    fen_str = str(worker.get("fen") or "")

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

    try:
        board_obj = chess.Board(fen_str) if fen_str else chess.Board()
    except ValueError:
        board_obj = chess.Board()
    w_caps, b_caps = _captured_summary(board_obj, ascii_mode=ascii_mode)

    cell_w, cell_h, side_by_side = choose_board_layout(
        panel_width=panel_width,
        panel_height=panel_height,
        show_eval_bar=True,
        extra_stacked_lines=5 if compact else 7,
        min_side_width=32,
        zoom=zoom,
    )
    board_w, board_h = board_dimensions(cell_w, cell_h, show_eval_bar=True)

    top_bar = (
        _player_bar(w_name, w_elo, w_ms, True, turn_w, is_paused, w_caps, target_width=board_w)
        if flipped
        else _player_bar(b_name, b_elo, b_ms, False, not turn_w, is_paused, b_caps, target_width=board_w)
    )
    bot_bar = (
        _player_bar(b_name, b_elo, b_ms, False, not turn_w, is_paused, b_caps, target_width=board_w)
        if flipped
        else _player_bar(w_name, w_elo, w_ms, True, turn_w, is_paused, w_caps, target_width=board_w)
    )

    board_txt = render_board_text(
        fen=fen_str,
        last_move_uci=str(worker.get("last_move_uci") or ""),
        flipped=flipped,
        ascii_mode=ascii_mode,
        eval_cp=eval_cp,
        eval_mate=eval_mate,
        show_eval_bar=True,
        cell_w=cell_w,
        cell_h=cell_h,
    )

    # Telemetry block (compact 2-line layout in side-by-side mode so nothing clips on narrow sidebars)
    info = Text()
    eval_str = format_eval(eval_cp, eval_mate)
    eval_color = "bold bright_white" if (eval_mate > 0 or eval_cp > 40) else (
        "bold bright_red" if (eval_mate < 0 or eval_cp < -40) else "bold cyan"
    )
    side_w = max(24, (panel_width - 4) - board_w - 2) if (side_by_side and panel_width) else 54
    info.append("Eval: ", style="dim")
    info.append(eval_str, style=eval_color)
    info.append("  Depth: ", style="dim")
    info.append(str(depth) if depth else "-", style="bold")
    if side_by_side and side_w < 44:
        info.append("\nNPS: ", style="dim")
    else:
        info.append("  NPS: ", style="dim")
    info.append(format_nps(nps))
    info.append("  Ply: ", style="dim")
    info.append(str(ply), style="bold")

    if eco or op_name:
        info.append("\nOpening: ", style="dim")
        op_full = f"{eco} {op_name}".strip()
        max_op = max(16, side_w - 9) if side_by_side else 52
        info.append(op_full[:max_op], style="italic cyan")

    if pv and not compact:
        pv_limit = 4 if (side_by_side and side_w < 34) else 8
        pv_short = " ".join(pv.split()[:pv_limit])
        info.append("\nPV: ", style="dim")
        info.append(pv_short[: max(14, side_w - 4)] if side_by_side else pv_short, style="dim")

    if note:
        info.append(f"\nNote: {note}", style="yellow")

    moves_san = list(worker.get("moves_san") or [])
    board_stack = Group(top_bar, board_txt, bot_bar)

    if side_by_side:
        side_rows = max(6, board_h - 7)
        side_info = Group(
            info,
            Text(""),
            Text("Riwayat Langkah:", style="bold dim"),
            format_move_columns(moves_san, total_ply=ply, max_rows=side_rows),
        )
        grid = Table.grid(padding=(0, 2))
        grid.add_column()
        grid.add_column(max_width=side_w)
        grid.add_row(board_stack, side_info)
        content: Any = Align.center(grid, vertical="middle") if panel_height else grid
    else:
        max_plies = 18 if compact else (44 if cell_w >= 7 else 28)
        moves_txt = format_move_list(moves_san, total_ply=ply, max_plies=max_plies)
        inner = Group(
            Align.center(board_stack),
            Text(""),
            info,
            Text("Moves: ", style="dim") + moves_txt,
        )
        content = inner

    border = "yellow" if is_paused else ("green" if status == "PLAYING" else "cyan")
    return Panel(content, title=title, border_style=border, box=box.ROUNDED, padding=(0, 1))


def render_replay_panel(
    game: GameRecord,
    ply: int,
    flipped: bool = False,
    ascii_mode: bool = False,
    autoplay: bool = False,
    panel_width: int | None = None,
    panel_height: int | None = None,
    zoom: int = 0,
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

    cell_w, cell_h, side_by_side = choose_board_layout(
        panel_width=panel_width,
        panel_height=panel_height,
        show_eval_bar=True,
        extra_stacked_lines=9,
        min_side_width=34,
        zoom=zoom,
    )
    board_w, board_h = board_dimensions(cell_w, cell_h, show_eval_bar=True)
    w_caps, b_caps = _captured_summary(board, ascii_mode=ascii_mode)

    turn_w = board.turn == chess.WHITE
    top_bar = (
        _player_bar(white, w_elo, w_ms, True, turn_w, captured=w_caps, target_width=board_w)
        if flipped
        else _player_bar(black, b_elo, b_ms, False, not turn_w, captured=b_caps, target_width=board_w)
    )
    bot_bar = (
        _player_bar(black, b_elo, b_ms, False, not turn_w, captured=b_caps, target_width=board_w)
        if flipped
        else _player_bar(white, w_elo, w_ms, True, turn_w, captured=w_caps, target_width=board_w)
    )

    board_txt = render_board_text(
        fen=board.fen(),
        last_move_uci=last_uci,
        flipped=flipped,
        ascii_mode=ascii_mode,
        eval_cp=eval_cp,
        eval_mate=eval_mate,
        show_eval_bar=True,
        cell_w=cell_w,
        cell_h=cell_h,
    )

    meta = Text()
    meta.append(f"Ply {ply}/{total}", style="bold cyan")
    meta.append("  Hasil: ", style="dim")
    meta.append(f"{game.result} ({termination_label(game.termination)})", style="bold")
    meta.append("\nEval: ", style="dim")
    meta.append(format_eval(eval_cp, eval_mate), style="bold")
    if depth:
        meta.append(f"  Depth: {depth}", style="dim")
    if ply > 0 and move_time_ms > 0:
        meta.append(f"  Waktu langkah: {move_time_ms / 1000.0:.2f}s", style="dim")
    if opening:
        meta.append("\nOpening: ", style="dim")
        meta.append(opening, style="italic cyan")
    if autoplay:
        meta.append("  [AUTOPLAY]", style="bold green")

    hl_idx = ply - 1 if ply > 0 else None
    footer = Text(
        "←/→ (h/l): langkah  |  Home/End (0/$): awal/akhir  |  Space: autoplay  |  +/-: zoom  |  f: flip  |  a: ASCII  |  q: keluar",
        style="dim",
    )

    title = f"Replay: {white} vs {black}"
    if tags.get("Event"):
        title = f"{tags['Event']} — {title}"

    board_stack = Group(top_bar, board_txt, bot_bar)
    if side_by_side:
        side_rows = max(8, board_h - 6)
        side_col = Group(
            meta,
            Text(""),
            Text("Daftar Langkah:", style="bold dim"),
            format_move_columns(sans, total_ply=total, max_rows=side_rows, highlight_index=hl_idx),
        )
        grid = Table.grid(padding=(0, 2))
        grid.add_column()
        grid.add_column()
        grid.add_row(board_stack, side_col)
        body: Any = Group(Align.center(grid), Text(""), footer)
    else:
        moves_txt = format_move_list(sans, total_ply=total, max_plies=36, highlight_index=hl_idx)
        body = Group(
            Align.center(board_stack),
            Text(""),
            meta,
            Text("Moves: ", style="dim") + moves_txt,
            Text(""),
            footer,
        )

    return Panel(body, title=f"[bold cyan]{title}[/bold cyan]", border_style="cyan", box=box.ROUNDED)
