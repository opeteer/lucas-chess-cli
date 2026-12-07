"""Headless match executor with live board telemetry, true pause, book, and adjudication."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import chess

from ..catalog.openings import OpeningCatalog, PolyglotBookPlayer
from ..compat.game_codec import (
    FEN_INITIAL,
    RESULT_DRAW,
    RESULT_WIN_BLACK,
    RESULT_WIN_WHITE,
    TERMINATION_ADJUDICATION,
    TERMINATION_DRAW_50,
    TERMINATION_DRAW_MATERIAL,
    TERMINATION_DRAW_REPETITION,
    TERMINATION_DRAW_STALEMATE,
    TERMINATION_ENGINE_MALFUNCTION,
    TERMINATION_MATE,
    TERMINATION_WIN_ON_TIME,
    EngineEvalInfo,
    GameRecord,
    MoveRecord,
    format_time_control_label,
)
from ..models import MatchTask
from ..paths import LucasPaths
from .clock import GameClock
from .uci_engine import AsyncUCIEngine


@dataclass
class LiveWorkerState:
    """Real-time JSON-serializable telemetry snapshot for one worker."""

    worker_id: int
    status: str = "IDLE"  # IDLE, PLAYING, PAUSED, GRACEFUL_PAUSING, STOPPING
    match_id: str = ""
    kind: str = ""
    event_name: str = ""
    round_label: str = ""
    division_label: str = ""
    white_name: str = ""
    black_name: str = ""
    white_elo: int = 0
    black_elo: int = 0
    initial_fen: str = FEN_INITIAL
    fen: str = FEN_INITIAL
    last_move_uci: str = ""
    moves_san: list[str] = field(default_factory=list)
    moves_uci: list[str] = field(default_factory=list)
    ply: int = 0
    turn_is_white: bool = True
    white_ms: float = 0.0
    black_ms: float = 0.0
    eval_cp: int = 0  # normalized to White's perspective
    eval_mate: int = 0  # normalized to White's perspective (+ = White mates)
    depth: int = 0
    nps: int = 0
    pv: str = ""
    opening_eco: str = ""
    opening_name: str = ""
    started_at: float = 0.0
    note: str = ""

    def to_dict(self, clock: GameClock | None = None) -> dict[str, Any]:
        w_ms, b_ms = clock.snapshot() if clock is not None else (self.white_ms, self.black_ms)
        return {
            "worker_id": self.worker_id,
            "status": self.status,
            "match_id": self.match_id,
            "kind": self.kind,
            "event_name": self.event_name,
            "round_label": self.round_label,
            "division_label": self.division_label,
            "white_name": self.white_name,
            "black_name": self.black_name,
            "white_elo": self.white_elo,
            "black_elo": self.black_elo,
            "initial_fen": self.initial_fen,
            "fen": self.fen,
            "last_move_uci": self.last_move_uci,
            "moves_san": self.moves_san[-60:],  # last 60 plies for compact IPC
            "ply": self.ply,
            "turn_is_white": self.turn_is_white,
            "white_ms": w_ms,
            "black_ms": b_ms,
            "eval_cp": self.eval_cp,
            "eval_mate": self.eval_mate,
            "depth": self.depth,
            "nps": self.nps,
            "pv": self.pv,
            "opening_eco": self.opening_eco,
            "opening_name": self.opening_name,
            "started_at": self.started_at,
            "note": self.note,
        }


def _resolve_book(paths: LucasPaths, task: MatchTask, engine_dict: dict[str, Any]) -> PolyglotBookPlayer | None:
    eng_book = engine_dict.get("book")
    if eng_book and eng_book not in ("-", "*"):
        p = Path(str(eng_book))
        if not p.is_absolute():
            p = paths.root / p
        if p.is_file():
            mode = str(engine_dict.get("bookRR") or engine_dict.get("book_rr") or "ap")
            max_p = int(engine_dict.get("book_max_plies") or task.book_depth or 0)
            return PolyglotBookPlayer(p, mode=mode, max_plies=max_p)
    if task.book_path and task.book_path not in ("-", "*"):
        p = Path(str(task.book_path))
        if not p.is_absolute():
            p = paths.root / p
        if p.is_file():
            return PolyglotBookPlayer(p, mode=task.book_rr, max_plies=task.book_depth)
    return None


async def play_match(
    paths: LucasPaths,
    task: MatchTask,
    state: LiveWorkerState,
    pause_event: asyncio.Event,
    stop_event: asyncio.Event,
    opening_catalog: OpeningCatalog,
    clock_holder: list[GameClock | None],
) -> GameRecord | None:
    """Play a complete engine-vs-engine match; returns None if aborted by stop_event."""
    init_fen = task.initial_fen.strip() if task.initial_fen else ""
    if not init_fen:
        init_fen = opening_catalog.random_norman_fen() if task.norman else FEN_INITIAL

    board = chess.Board(init_fen)
    clock = GameClock(task.minutes, task.seconds_per_move)
    clock_holder[0] = clock

    # Initialize live worker state
    state.status = "PLAYING"
    state.match_id = task.match_id
    state.kind = task.kind
    state.event_name = task.event_name
    state.round_label = task.round_label
    state.division_label = task.division_label
    state.white_name = task.white_name
    state.black_name = task.black_name
    state.white_elo = task.white_elo
    state.black_elo = task.black_elo
    state.initial_fen = init_fen
    state.fen = board.fen()
    state.last_move_uci = ""
    state.moves_san = []
    state.moves_uci = []
    state.ply = 0
    state.turn_is_white = board.turn == chess.WHITE
    state.white_ms, state.black_ms = clock.snapshot()
    state.eval_cp = 0
    state.eval_mate = 0
    state.depth = 0
    state.nps = 0
    state.pv = ""
    state.opening_eco = ""
    state.opening_name = ""
    state.started_at = time.time()
    state.note = ""

    eng_w = AsyncUCIEngine(paths, task.white_engine)
    eng_b = AsyncUCIEngine(paths, task.black_engine)
    book_w = _resolve_book(paths, task, task.white_engine)
    book_b = _resolve_book(paths, task, task.black_engine)

    moves: list[MoveRecord] = []
    result = "*"
    termination = "UN"

    try:
        try:
            await eng_w.start()
        except Exception as exc:
            state.note = f"White init failed: {exc}"
            result = RESULT_WIN_BLACK
            termination = TERMINATION_ENGINE_MALFUNCTION
            return _finalize_record(task, init_fen, moves, result, termination, opening_catalog)

        try:
            await eng_b.start()
        except Exception as exc:
            state.note = f"Black init failed: {exc}"
            result = RESULT_WIN_WHITE
            termination = TERMINATION_ENGINE_MALFUNCTION
            return _finalize_record(task, init_fen, moves, result, termination, opening_catalog)

        while not stop_event.is_set():
            # Natural chess termination checks before moving
            if board.is_checkmate():
                result = RESULT_WIN_BLACK if board.turn == chess.WHITE else RESULT_WIN_WHITE
                termination = TERMINATION_MATE
                break
            if board.is_stalemate():
                result = RESULT_DRAW
                termination = TERMINATION_DRAW_STALEMATE
                break
            if board.is_insufficient_material():
                result = RESULT_DRAW
                termination = TERMINATION_DRAW_MATERIAL
                break
            if board.is_fifty_moves():
                result = RESULT_DRAW
                termination = TERMINATION_DRAW_50
                break
            if board.is_repetition(3):
                result = RESULT_DRAW
                termination = TERMINATION_DRAW_REPETITION
                break

            # Honor pause before starting next move
            if pause_event.is_set():
                state.status = "PAUSED"
                while pause_event.is_set() and not stop_event.is_set():
                    await asyncio.sleep(0.1)
                if stop_event.is_set():
                    return None
                state.status = "PLAYING"

            is_white = board.turn == chess.WHITE
            state.turn_is_white = is_white
            active_eng = eng_w if is_white else eng_b
            active_book = book_w if is_white else book_b

            # Try Polyglot opening book first
            book_move = active_book.choose_move(board, len(moves)) if active_book is not None else None
            if book_move is not None and book_move in board.legal_moves:
                san = board.san(book_move)
                board.push(book_move)
                w_ms, b_ms = clock.snapshot()
                rem_ms = w_ms if is_white else b_ms
                moves.append(MoveRecord(uci=book_move.uci(), time_ms=0.0, clock_ms=rem_ms))
                _update_state_after_move(state, board, book_move.uci(), san, None, clock, opening_catalog)
                continue

            # Start clock for engine thinking
            clock.start_turn(is_white)

            def _on_info(ev: EngineEvalInfo) -> None:
                sign = 1 if is_white else -1
                state.eval_cp = ev.score_cp * sign
                state.eval_mate = ev.mate * sign
                state.depth = ev.depth
                state.nps = ev.nps
                state.pv = ev.pv
                state.white_ms, state.black_ms = clock.snapshot()

            # Inner loop to support true pause & resume mid-search on the same ply
            search_res = None
            while True:
                w_ms, b_ms = clock.snapshot()
                search_res = await active_eng.search(
                    initial_fen=init_fen,
                    moves_uci=state.moves_uci,
                    is_white=is_white,
                    wtime_ms=w_ms,
                    btime_ms=b_ms,
                    winc_ms=clock.inc_ms,
                    binc_ms=clock.inc_ms,
                    on_info=_on_info,
                    pause_event=pause_event,
                    stop_event=stop_event,
                )
                if search_res.cancelled:
                    return None
                if search_res.paused:
                    clock.pause()
                    state.white_ms, state.black_ms = clock.snapshot()
                    state.status = "PAUSED"
                    while pause_event.is_set() and not stop_event.is_set():
                        await asyncio.sleep(0.1)
                    if stop_event.is_set():
                        return None
                    state.status = "PLAYING"
                    clock.resume()
                    continue
                break

            move_ms, rem_ms, flagged_clock = clock.stop_turn(is_white, apply_increment=True)

            if search_res.crashed:
                state.note = search_res.error or "Engine malfunction"
                result = RESULT_WIN_BLACK if is_white else RESULT_WIN_WHITE
                termination = TERMINATION_ENGINE_MALFUNCTION
                break

            if search_res.flagged or flagged_clock:
                result = RESULT_WIN_BLACK if is_white else RESULT_WIN_WHITE
                termination = TERMINATION_WIN_ON_TIME
                break

            try:
                move_obj = chess.Move.from_uci(search_res.bestmove)
            except ValueError:
                move_obj = None

            if move_obj is None or move_obj not in board.legal_moves:
                state.note = f"Illegal move: {search_res.bestmove}"
                result = RESULT_WIN_BLACK if is_white else RESULT_WIN_WHITE
                termination = TERMINATION_ENGINE_MALFUNCTION
                break

            san = board.san(move_obj)
            board.push(move_obj)
            moves.append(
                MoveRecord(
                    uci=move_obj.uci(),
                    time_ms=move_ms,
                    clock_ms=rem_ms,
                    eval_info=search_res.eval_info,
                )
            )
            _update_state_after_move(
                state, board, move_obj.uci(), san, search_res.eval_info, clock, opening_catalog
            )

            # Check natural game end immediately after push
            if board.is_checkmate():
                result = RESULT_WIN_WHITE if is_white else RESULT_WIN_BLACK
                termination = TERMINATION_MATE
                break
            if board.is_stalemate():
                result = RESULT_DRAW
                termination = TERMINATION_DRAW_STALEMATE
                break
            if board.is_insufficient_material():
                result = RESULT_DRAW
                termination = TERMINATION_DRAW_MATERIAL
                break
            if board.is_fifty_moves():
                result = RESULT_DRAW
                termination = TERMINATION_DRAW_50
                break
            if board.is_repetition(3):
                result = RESULT_DRAW
                termination = TERMINATION_DRAW_REPETITION
                break

            # Adjudication matching Worker.check_is_finished()
            adj = _check_adjudication(task, moves, is_white)
            if adj is not None:
                result, termination = adj
                break

        if stop_event.is_set() and result == "*":
            return None

        return _finalize_record(task, init_fen, moves, result, termination, opening_catalog)
    finally:
        clock_holder[0] = None
        if book_w is not None:
            book_w.close()
        if book_b is not None:
            book_b.close()
        await asyncio.gather(eng_w.close(), eng_b.close(), return_exceptions=True)


def _update_state_after_move(
    state: LiveWorkerState,
    board: chess.Board,
    uci: str,
    san: str,
    ev: EngineEvalInfo | None,
    clock: GameClock,
    opening_catalog: OpeningCatalog,
) -> None:
    state.fen = board.fen()
    state.last_move_uci = uci
    state.moves_uci.append(uci)
    state.moves_san.append(san)
    state.ply = len(state.moves_uci)
    state.turn_is_white = board.turn == chess.WHITE
    state.white_ms, state.black_ms = clock.snapshot()
    if ev is not None:
        # ev.is_white is the side that just moved
        sign = 1 if ev.is_white else -1
        state.eval_cp = ev.score_cp * sign
        state.eval_mate = ev.mate * sign
        state.depth = ev.depth
        state.nps = ev.nps
        state.pv = ev.pv
    if state.ply <= 30:
        eco, op_name = opening_catalog.detect_opening(state.initial_fen, state.moves_uci)
        if op_name:
            state.opening_eco = eco
            state.opening_name = op_name


def _check_adjudication(
    task: MatchTask, moves: list[MoveRecord], last_was_white: bool
) -> tuple[str, str] | None:
    """Match Lucas Chess Worker.check_is_finished() resign & draw adjudication."""
    if len(moves) < 4:
        return None
    last_ev = moves[-1].eval_info
    opp_ev = moves[-2].eval_info
    if last_ev is None or opp_ev is None:
        return None

    # In Lucas Chess Worker.check_is_finished:
    # p_ult = rm_ult.centipawns_abs() (from mover's perspective)
    # p_ant = rm_ant.centipawns_abs() (from previous mover's perspective, i.e. opponent -> negated!)
    # Wait: in Lucas Chess, rm_ult.centipawns_abs() is side-to-move score; if White is winning +400,
    # Black's previous eval was -400, so Worker checks p_ult >= rs AND -p_ant >= rs (both agree White is winning).
    p_ult = last_ev.centipawns_abs()
    p_opp = opp_ev.centipawns_abs()

    # Draw adjudication: ply >= draw_min_ply and both sides evaluate within [-draw_range, +draw_range]
    if task.draw_range > 0 and len(moves) >= max(20, task.draw_min_ply):
        if abs(p_ult) <= task.draw_range and abs(p_opp) <= task.draw_range:
            return RESULT_DRAW, TERMINATION_ADJUDICATION

    # Resign adjudication: both mover (+p_ult) and opponent (-p_opp) agree advantage >= resign
    if task.resign > 0:
        if p_ult >= task.resign and (-p_opp) >= task.resign:
            res = RESULT_WIN_WHITE if last_was_white else RESULT_WIN_BLACK
            return res, TERMINATION_ADJUDICATION

    return None


def _finalize_record(
    task: MatchTask,
    init_fen: str,
    moves: list[MoveRecord],
    result: str,
    termination: str,
    opening_catalog: OpeningCatalog,
) -> GameRecord:
    eco, opening_name = opening_catalog.detect_opening(init_fen, [m.uci for m in moves])
    rec = GameRecord(
        first_position=init_fen,
        first_comment="",
        moves=moves,
        result=result,
        termination=termination,
    )
    rec.build_standard_tags(
        event=task.event_name,
        white=task.white_name,
        black=task.black_name,
        white_elo=task.white_elo,
        black_elo=task.black_elo,
        time_control=format_time_control_label(task.minutes, task.seconds_per_move),
        eco=eco,
        opening=opening_name,
    )
    return rec
