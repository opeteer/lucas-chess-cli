"""Opening database (openings.lkop), Norman EPD, and Polyglot book reader."""

from __future__ import annotations

import random
from pathlib import Path
from typing import Iterable

import chess
import chess.polyglot

from ..paths import LucasPaths

BOOK_BEST_MOVE = "mp"
BOOK_RANDOM_UNIFORM = "au"
BOOK_RANDOM_PROPORTIONAL = "ap"


def fen_to_fenm2(fen: str) -> str:
    """Extract the first 4 fields of a FEN string (Lucas Chess fenm2 key)."""
    parts = fen.split()
    return " ".join(parts[:4])


class OpeningCatalog:
    """Loads ECO + opening names from Resources/Openings/openings.lkop."""

    def __init__(self, paths: LucasPaths):
        self.paths = paths
        self._by_fenm2: dict[str, tuple[str, str]] | None = None
        self._norman_fens: list[str] | None = None

    def _ensure_loaded(self) -> None:
        if self._by_fenm2 is not None:
            return
        self._by_fenm2 = {}
        lkop = self.paths.path_resource("Openings", "openings.lkop")
        if not lkop.is_file():
            return
        with lkop.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                parts = line.strip().split("|")
                if len(parts) < 6:
                    continue
                name = parts[0].strip()
                eco = parts[3].strip()
                fenm2 = parts[5].strip()
                if fenm2 and name:
                    self._by_fenm2[fenm2] = (eco, name)

    def detect_opening(self, first_fen: str, uci_moves: Iterable[str]) -> tuple[str, str]:
        """Return (eco, opening_name) for the deepest known position in the game."""
        self._ensure_loaded()
        assert self._by_fenm2 is not None
        board = chess.Board(first_fen or chess.STARTING_FEN)
        found = self._by_fenm2.get(fen_to_fenm2(board.fen()), ("", ""))
        for idx, uci in enumerate(uci_moves):
            if idx >= 40:
                break
            try:
                mv = chess.Move.from_uci(uci)
                if mv not in board.legal_moves:
                    break
                board.push(mv)
            except ValueError:
                break
            hit = self._by_fenm2.get(fen_to_fenm2(board.fen()))
            if hit:
                found = hit
        return found

    def random_norman_fen(self) -> str:
        """Return a random opening FEN from Resources/IntFiles/40H-Openings.epd."""
        if self._norman_fens is None:
            epd = self.paths.path_resource("IntFiles", "40H-Openings.epd")
            if epd.is_file():
                lines = [ln.strip() for ln in epd.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
                self._norman_fens = [f"{ln} 0 1" if len(ln.split()) == 4 else ln for ln in lines]
            else:
                self._norman_fens = []
        if not self._norman_fens:
            return chess.STARTING_FEN
        return random.choice(self._norman_fens)


class PolyglotBookPlayer:
    """Selects opening moves from a Polyglot .bin book matching Lucas Chess modes."""

    def __init__(self, book_path: str | Path, mode: str = BOOK_RANDOM_PROPORTIONAL, max_plies: int = 0):
        self.book_path = Path(book_path)
        self.mode = mode or BOOK_RANDOM_PROPORTIONAL
        self.max_plies = int(max_plies or 0)
        self._reader: chess.polyglot.MemoryMappedReader | None = None

    def open(self) -> None:
        if self.book_path.is_file() and self._reader is None:
            self._reader = chess.polyglot.open_reader(str(self.book_path))

    def close(self) -> None:
        if self._reader is not None:
            self._reader.close()
            self._reader = None

    def choose_move(self, board: chess.Board, ply_count: int) -> chess.Move | None:
        if self.max_plies > 0 and ply_count >= self.max_plies:
            return None
        if self._reader is None:
            self.open()
        if self._reader is None:
            return None
        entries = list(self._reader.find_all(board))
        if not entries:
            return None
        if self.mode == BOOK_BEST_MOVE:
            best = max(entries, key=lambda e: e.weight)
            return best.move
        if self.mode == BOOK_RANDOM_UNIFORM:
            return random.choice(entries).move
        # Default: BOOK_RANDOM_PROPORTIONAL
        weights = [max(1, e.weight) for e in entries]
        return random.choices([e.move for e in entries], weights=weights, k=1)[0]

    def __enter__(self) -> "PolyglotBookPlayer":
        self.open()
        return self

    def __exit__(self, *args) -> None:
        self.close()
