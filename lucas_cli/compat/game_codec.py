"""Lucas Chess Game & Move binary codec (zlib + pickle protocol 4) and PGN export."""

from __future__ import annotations

import datetime
import io
import zlib
from dataclasses import dataclass, field
from typing import Any

import chess
import chess.pgn

from .. import LUCAS_VERSION
from .pickle_compat import dumps_lucas, loads_lucas

FEN_INITIAL = chess.STARTING_FEN

RESULT_UNKNOWN = "*"
RESULT_WIN_WHITE = "1-0"
RESULT_WIN_BLACK = "0-1"
RESULT_DRAW = "1/2-1/2"

TERMINATION_MATE = "MT"
TERMINATION_DRAW_STALEMATE = "DS"
TERMINATION_DRAW_REPETITION = "DR"
TERMINATION_DRAW_MATERIAL = "DM"
TERMINATION_DRAW_50 = "D5"
TERMINATION_DRAW_AGREEMENT = "DA"
TERMINATION_RESIGN = "RS"
TERMINATION_ADJUDICATION = "AD"
TERMINATION_WIN_ON_TIME = "LT"
TERMINATION_UNKNOWN = "UN"
TERMINATION_ENGINE_MALFUNCTION = "EM"

TERMINATION_LABELS: dict[str, str] = {
    TERMINATION_MATE: "Normal",
    TERMINATION_DRAW_STALEMATE: "Stalemate",
    TERMINATION_DRAW_REPETITION: "Threefold repetition",
    TERMINATION_DRAW_MATERIAL: "Insufficient material",
    TERMINATION_DRAW_50: "50-move rule",
    TERMINATION_DRAW_AGREEMENT: "Draw agreement",
    TERMINATION_RESIGN: "Resignation",
    TERMINATION_ADJUDICATION: "Adjudication",
    TERMINATION_WIN_ON_TIME: "Time forfeit",
    TERMINATION_UNKNOWN: "Unknown",
    TERMINATION_ENGINE_MALFUNCTION: "Engine malfunction",
}


def termination_label(code: str) -> str:
    """Return human-readable label for a Lucas Chess termination code."""
    return TERMINATION_LABELS.get(code, code or "Unknown")


@dataclass
class EngineEvalInfo:
    """Captured UCI search info for a played move (compatible with MultiEngineResponse)."""

    engine_name: str = ""
    is_white: bool = True
    score_cp: int = 0
    mate: int = 0  # positive = mate for mover, negative = mated, 0 = no mate
    pv: str = ""
    depth: int = 0
    seldepth: int = 0
    nodes: int = 0
    nps: int = 0
    time_ms: int = 0
    max_time: int = 0
    max_depth: int = 0
    max_nodes: int = 0

    def centipawns_abs(self) -> int:
        """Lucas Chess centipawns_abs() equivalent from side-to-move perspective."""
        if self.mate > 0:
            return 30000 - self.mate * 10
        if self.mate < 0:
            return -30000 - self.mate * 10
        return int(self.score_cp)

    def to_mrm_dict(self, move_uci: str) -> dict[str, Any]:
        from_sq = move_uci[:2] if len(move_uci) >= 4 else ""
        to_sq = move_uci[2:4] if len(move_uci) >= 4 else ""
        promo = move_uci[4:] if len(move_uci) > 4 else ""
        pv_str = self.pv or move_uci
        rm_list = [
            int(self.mate),
            int(self.score_cp),
            pv_str,
            from_sq,
            to_sq,
            promo,
            int(self.depth),
            int(self.nodes),
            int(self.nps),
            int(self.seldepth),
            int(self.time_ms),
        ]
        return {
            "name": self.engine_name,
            "is_white": bool(self.is_white),
            "vtime": int(self.time_ms),
            "depth": int(self.depth),
            "max_time": int(self.max_time),
            "max_depth": int(self.max_depth),
            "nodes": int(self.max_nodes),
            "li_rm": [rm_list],
            "dicDepth": {int(self.depth): {move_uci: self.centipawns_abs()}}
            if self.depth > 0 and move_uci
            else {},
            "cache_bound": {move_uci: pv_str} if move_uci else {},
        }

    @classmethod
    def from_mrm_dict(cls, mrm: dict[str, Any], idx: int = 0) -> "EngineEvalInfo | None":
        if not isinstance(mrm, dict):
            return None
        li_rm = mrm.get("li_rm") or []
        if not li_rm:
            return None
        rm = li_rm[idx] if 0 <= idx < len(li_rm) else li_rm[0]
        if not isinstance(rm, (list, tuple)) or len(rm) < 11:
            return None
        return cls(
            engine_name=str(mrm.get("name", "")),
            is_white=bool(mrm.get("is_white", True)),
            mate=int(rm[0] or 0),
            score_cp=int(rm[1] or 0),
            pv=str(rm[2] or ""),
            depth=int(rm[6] or 0),
            nodes=int(rm[7] or 0),
            nps=int(rm[8] or 0),
            seldepth=int(rm[9] or 0),
            time_ms=int(rm[10] or mrm.get("vtime", 0) or 0),
            max_time=int(mrm.get("max_time", 0) or 0),
            max_depth=int(mrm.get("max_depth", 0) or 0),
            max_nodes=int(mrm.get("nodes", 0) or 0),
        )


@dataclass
class MoveRecord:
    """Single half-move (ply) record compatible with Code.Base.Move."""

    uci: str
    time_ms: float = 0.0
    clock_ms: float = 0.0
    eval_info: EngineEvalInfo | None = None
    comment: str = ""

    def to_lucas_bytes(self) -> bytes:
        dic: dict[str, Any] = {"move": self.uci}
        if self.comment:
            dic["comment"] = self.comment
        if self.time_ms:
            dic["time_ms"] = float(self.time_ms)
        if self.clock_ms:
            dic["clock_ms"] = float(self.clock_ms)
        if self.eval_info is not None:
            dic["analysis"] = [self.eval_info.to_mrm_dict(self.uci), 0]
        return zlib.compress(dumps_lucas(dic))

    @classmethod
    def from_lucas_bytes(cls, blob: bytes) -> "MoveRecord":
        dic = loads_lucas(zlib.decompress(blob))
        eval_info = None
        analysis = dic.get("analysis")
        if isinstance(analysis, (list, tuple)) and len(analysis) == 2:
            eval_info = EngineEvalInfo.from_mrm_dict(analysis[0], int(analysis[1] or 0))
        return cls(
            uci=str(dic.get("move", "")),
            time_ms=float(dic.get("time_ms", 0.0) or 0.0),
            clock_ms=float(dic.get("clock_ms", 0.0) or 0.0),
            eval_info=eval_info,
            comment=str(dic.get("comment", "") or ""),
        )


@dataclass
class GameRecord:
    """Complete chess game record compatible with Code.Base.Game.save/restore."""

    first_position: str = FEN_INITIAL
    first_comment: str = ""
    moves: list[MoveRecord] = field(default_factory=list)
    result: str = RESULT_UNKNOWN
    termination: str = TERMINATION_UNKNOWN
    tags: list[tuple[str, str]] = field(default_factory=list)

    def tag_dict(self) -> dict[str, str]:
        return {str(k): str(v) for k, v in self.tags}

    def set_tag(self, key: str, value: Any) -> None:
        val_str = str(value)
        for i, (k, _) in enumerate(self.tags):
            if k.upper() == key.upper():
                self.tags[i] = (key, val_str)
                return
        self.tags.append((key, val_str))

    def build_standard_tags(
        self,
        event: str,
        white: str,
        black: str,
        white_elo: int = 0,
        black_elo: int = 0,
        time_control: str = "",
        eco: str = "",
        opening: str = "",
        date_str: str | None = None,
    ) -> None:
        if date_str is None:
            today = datetime.date.today()
            date_str = f"{today.year}.{today.month:02d}.{today.day:02d}"
        tags: list[tuple[str, Any]] = [
            ("Event", event),
            ("Site", f"Lucas Chess {LUCAS_VERSION}"),
            ("Date", date_str),
            ("White", white),
            ("Black", black),
            ("Result", self.result),
        ]
        if white_elo:
            tags.append(("WhiteElo", int(white_elo)))
        if black_elo:
            tags.append(("BlackElo", int(black_elo)))
        if eco:
            tags.append(("ECO", eco))
        if time_control:
            tags.append(("TimeControl", time_control))
        tags.append(("PlyCount", str(len(self.moves))))
        if opening:
            tags.append(("Opening", opening))
        if self.first_position and self.first_position != FEN_INITIAL:
            tags.append(("SetUp", "1"))
            tags.append(("FEN", self.first_position))
        term_label = TERMINATION_LABELS.get(self.termination, "Unknown")
        tags.append(("Termination", term_label))
        self.tags = tags  # type: ignore[assignment]

    def to_lucas_bytes(self) -> bytes:
        dic = {
            "first_position": self.first_position or FEN_INITIAL,
            "first_comment": self.first_comment or "",
            "li_moves": [m.to_lucas_bytes() for m in self.moves],
            "result": self.result or RESULT_UNKNOWN,
            "termination": self.termination or TERMINATION_UNKNOWN,
            "li_tags": list(self.tags),
        }
        return zlib.compress(dumps_lucas(dic))

    @classmethod
    def from_lucas_bytes(cls, blob: bytes) -> "GameRecord":
        dic = loads_lucas(zlib.decompress(blob))
        raw_moves = dic.get("li_moves") or []
        moves = [MoveRecord.from_lucas_bytes(mb) for mb in raw_moves]
        raw_tags = dic.get("li_tags") or []
        tags = [(str(item[0]), str(item[1])) for item in raw_tags if len(item) >= 2]
        return cls(
            first_position=str(dic.get("first_position") or FEN_INITIAL),
            first_comment=str(dic.get("first_comment") or ""),
            moves=moves,
            result=str(dic.get("result") or RESULT_UNKNOWN),
            termination=str(dic.get("termination") or TERMINATION_UNKNOWN),
            tags=tags,
        )

    def to_pgn(self) -> str:
        """Render the game to standard PGN text using python-chess."""
        pgn_game = chess.pgn.Game()
        for k, v in self.tags:
            pgn_game.headers[str(k)] = str(v)
        pgn_game.headers["Result"] = self.result
        board = chess.Board(self.first_position or FEN_INITIAL)
        if self.first_position and self.first_position != FEN_INITIAL:
            pgn_game.setup(board)
        node: chess.pgn.GameNode = pgn_game
        for mv in self.moves:
            try:
                move_obj = chess.Move.from_uci(mv.uci)
                if move_obj not in board.legal_moves:
                    break
                board.push(move_obj)
                node = node.add_variation(move_obj)
                if mv.comment:
                    node.comment = mv.comment
            except ValueError:
                break
        exporter = chess.pgn.StringExporter(headers=True, variations=False, comments=True)
        return pgn_game.accept(exporter)


def format_time_control_label(minutes: float, seconds_per_move: float) -> str:
    """Match GameTournament.label_time() formatting."""
    if not minutes:
        return ""

    def wdec(x: float) -> str:
        return f"{x:f}".rstrip("0").rstrip(".")

    base = wdec(minutes * 60)
    if seconds_per_move:
        return f"{base}+{wdec(seconds_per_move)}"
    return base
