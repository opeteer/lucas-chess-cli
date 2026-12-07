"""Data models for Lucas Chess Tournaments (.mvm), Leagues (.league), and Swiss (.swiss)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

ENGINE_TYPE = 0
HUMAN_TYPE = 1


@dataclass
class MatchTask:
    """Unified executable match descriptor consumed by the headless runner."""

    kind: str  # "tournament", "league", "swiss"
    event_name: str
    match_id: str
    white_id: str
    black_id: str
    white_name: str
    black_name: str
    white_elo: int
    black_elo: int
    white_engine: dict[str, Any]
    black_engine: dict[str, Any]
    minutes: float
    seconds_per_move: float
    initial_fen: str = ""
    norman: bool = False
    book_path: str | None = None
    book_rr: str = "au"
    book_depth: int = 0
    resign: int = 350
    draw_min_ply: int = 80
    draw_range: int = 10
    adjudicator_active: bool = False
    move_evaluator: str = "stockfish"
    adjudicator_time: float = 5.0
    round_label: str = ""
    division_label: str = ""
