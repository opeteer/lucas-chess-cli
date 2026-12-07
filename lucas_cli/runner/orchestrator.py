"""Parallel tournament/league/swiss headless orchestrator."""

from __future__ import annotations

import asyncio
import collections
import datetime
import time
from typing import Any

from ..catalog.openings import OpeningCatalog
from ..models import MatchTask
from ..models.league import LeagueModel
from ..models.swiss import SwissModel
from ..models.tournament import TournamentModel
from ..paths import LucasPaths
from .clock import GameClock
from .match_runner import LiveWorkerState, play_match


class TournamentOrchestrator:
    """Runs N concurrent headless UCI workers against native .mvm / .league / .swiss files."""

    def __init__(
        self,
        paths: LucasPaths,
        kind: str,
        name: str,
        num_workers: int = 2,
        auto_new_season: bool = False,
    ):
        self.paths = paths
        self.kind = kind.lower()
        self.name = name
        self.num_workers = max(1, int(num_workers))
        self.auto_new_season = auto_new_season
        self.opening_catalog = OpeningCatalog(paths)

        if self.kind == "tournament":
            self.model: Any = TournamentModel(paths, name)
        elif self.kind == "league":
            self.model = LeagueModel(paths, name)
        elif self.kind == "swiss":
            self.model = SwissModel(paths, name)
        else:
            raise ValueError(f"Unsupported event kind: {kind}")

        if not self.model.exists():
            raise FileNotFoundError(f"{self.kind} '{self.name}' not found at {self.model.path}")

        self._db_lock = asyncio.Lock()
        self._in_flight: set[str] = set()
        self._global_stop = asyncio.Event()
        self._graceful_stop = False

        self.worker_states: dict[int, LiveWorkerState] = {}
        self._worker_clocks: dict[int, list[GameClock | None]] = {}
        self._worker_pause: dict[int, asyncio.Event] = {}
        self._worker_graceful_pause: dict[int, bool] = {}
        self._worker_stop: dict[int, asyncio.Event] = {}
        self._tasks: list[asyncio.Task[None]] = []

        self.started_at: float = 0.0
        self.completed_this_run: int = 0
        self.finished_all: bool = False
        self.logs: collections.deque[str] = collections.deque(maxlen=100)

        for wid in range(1, self.num_workers + 1):
            self.worker_states[wid] = LiveWorkerState(worker_id=wid)
            self._worker_clocks[wid] = [None]
            self._worker_pause[wid] = asyncio.Event()
            self._worker_graceful_pause[wid] = False
            self._worker_stop[wid] = asyncio.Event()

    def _log(self, msg: str) -> None:
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self.logs.append(f"[{ts}] {msg}")

    async def _claim_next_task(self) -> MatchTask | None:
        async with self._db_lock:
            pending = self.model.pending_tasks()
            for t in pending:
                if t.match_id not in self._in_flight:
                    self._in_flight.add(t.match_id)
                    return t
            # If no pending tasks left AND no in-flight games, try advancing round/tiebreak
            if not self._in_flight:
                if self.kind == "league":
                    continuous = self.auto_new_season or bool(
                        self.model.get_config().get("CONTINUOUS_SEASONS", False)
                    )
                    advanced, info = self.model.advance_if_ready(auto_new_season=continuous)
                elif self.kind == "swiss":
                    advanced, info = self.model.advance_if_ready()
                elif self.kind == "tournament":
                    advanced, info = self.model.advance_if_ready()
                else:
                    advanced, info = False, ""
                if info:
                    self._log(info)
                if advanced:
                    pending = self.model.pending_tasks()
                    for t in pending:
                        if t.match_id not in self._in_flight:
                            self._in_flight.add(t.match_id)
                            return t
            return None

    async def _worker_loop(self, wid: int) -> None:
        state = self.worker_states[wid]
        pause_ev = self._worker_pause[wid]
        stop_ev = self._worker_stop[wid]
        clock_holder = self._worker_clocks[wid]

        while not self._global_stop.is_set() and not stop_ev.is_set():
            if self._graceful_stop:
                break

            if self._worker_graceful_pause[wid]:
                pause_ev.set()
                self._worker_graceful_pause[wid] = False

            if pause_ev.is_set():
                state.status = "PAUSED"
                await asyncio.sleep(0.15)
                continue

            task = await self._claim_next_task()
            if task is None:
                # Could be waiting for other workers in current League/Swiss round to finish
                if self._in_flight and (
                    self.kind in ("league", "swiss")
                    or (self.kind == "tournament" and self.model.match_status() is not None)
                ):
                    state.status = "IDLE"
                    state.note = "Waiting for current round/game to finish"
                    await asyncio.sleep(0.3)
                    continue
                state.status = "IDLE"
                state.note = "No queued matches remaining"
                break

            self._log(
                f"W#{wid} START {task.white_name} (W) vs {task.black_name} (B)"
                + (f" [{task.round_label}]" if task.round_label else "")
            )
            try:
                game_rec = await play_match(
                    paths=self.paths,
                    task=task,
                    state=state,
                    pause_event=pause_ev,
                    stop_event=stop_ev,
                    opening_catalog=self.opening_catalog,
                    clock_holder=clock_holder,
                )
            except Exception as exc:
                self._log(f"W#{wid} ERROR {task.white_name} vs {task.black_name}: {exc}")
                game_rec = None
            finally:
                async with self._db_lock:
                    self._in_flight.discard(task.match_id)
                    if game_rec is not None:
                        self.model.record_game_done(task.match_id, game_rec)
                        self.completed_this_run += 1
                        self._log(
                            f"W#{wid} DONE  {task.white_name} vs {task.black_name} -> "
                            f"{game_rec.result} ({game_rec.termination}, {len(game_rec.moves)} plies)"
                        )
                    else:
                        self._log(f"W#{wid} ABORT {task.white_name} vs {task.black_name} (returned to queue)")

            # If graceful pause was requested mid-game, pause now before claiming next match
            if self._worker_graceful_pause[wid]:
                pause_ev.set()
                self._worker_graceful_pause[wid] = False
                state.status = "PAUSED"

        state.status = "STOPPED"
        state.match_id = ""

    async def run(self) -> None:
        self.started_at = time.time()
        self._log(f"Starting {self.kind} '{self.name}' with {self.num_workers} worker(s)")
        self._tasks = [
            asyncio.create_task(self._worker_loop(wid), name=f"worker-{wid}")
            for wid in range(1, self.num_workers + 1)
        ]
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self.finished_all = True
        self._log(f"Orchestrator stopped. Completed in this session: {self.completed_this_run}")

    def pause(self, worker_id: int | None = None, graceful: bool = False) -> str:
        targets = [worker_id] if worker_id is not None else list(self.worker_states.keys())
        for wid in targets:
            if wid not in self._worker_pause:
                continue
            if graceful:
                self._worker_graceful_pause[wid] = True
                if self.worker_states[wid].status == "PLAYING":
                    self.worker_states[wid].status = "GRACEFUL_PAUSING"
            else:
                self._worker_pause[wid].set()
        mode = "graceful pause" if graceful else "immediate true pause"
        who = f"worker #{worker_id}" if worker_id is not None else "all workers"
        msg = f"Requested {mode} for {who}"
        self._log(msg)
        return msg

    def resume(self, worker_id: int | None = None) -> str:
        targets = [worker_id] if worker_id is not None else list(self.worker_states.keys())
        for wid in targets:
            if wid not in self._worker_pause:
                continue
            self._worker_graceful_pause[wid] = False
            self._worker_pause[wid].clear()
        who = f"worker #{worker_id}" if worker_id is not None else "all workers"
        msg = f"Resumed {who}"
        self._log(msg)
        return msg

    def toggle_pause(self, worker_id: int | None = None) -> str:
        if worker_id is not None:
            if self._worker_pause[worker_id].is_set():
                return self.resume(worker_id)
            return self.pause(worker_id)
        any_running = any(not ev.is_set() for ev in self._worker_pause.values())
        return self.pause(None) if any_running else self.resume(None)

    def stop(self, graceful: bool = False) -> str:
        if graceful:
            self._graceful_stop = True
            for wid in self.worker_states:
                if self.worker_states[wid].status == "PLAYING":
                    self.worker_states[wid].status = "GRACEFUL_PAUSING"
                # Wake paused workers so they exit cleanly
                if self._worker_pause[wid].is_set():
                    self._worker_stop[wid].set()
                    self._worker_pause[wid].clear()
            msg = "Graceful stop requested (will exit after active games finish)"
        else:
            self._global_stop.set()
            for wid in self._worker_stop:
                self._worker_stop[wid].set()
                self._worker_pause[wid].clear()
            msg = "Immediate stop requested (active games returned to queue)"
        self._log(msg)
        return msg

    def get_progress_counts(self) -> dict[str, Any]:
        if self.kind == "tournament":
            ne, nq, nf = self.model.counts()
            return {"engines": ne, "queued": nq, "finished": nf, "total": nq + nf}
        if self.kind == "league":
            done, total = self.model.season_progress()
            return {"queued": max(0, total - done), "finished": done, "total": total}
        cur_r, done, total = self.model.progress()
        return {
            "round": cur_r,
            "max_rounds": self.model.max_rounds(),
            "queued": max(0, total - done),
            "finished": done,
            "total": total,
        }

    def get_snapshot(self, include_standings: bool = False) -> dict[str, Any]:
        elapsed = max(0.001, time.time() - self.started_at) if self.started_at else 0.0
        rate_per_hour = (self.completed_this_run / elapsed) * 3600.0 if elapsed > 5 else 0.0
        counts = self.get_progress_counts()
        snap: dict[str, Any] = {
            "kind": self.kind,
            "name": self.name,
            "path": str(self.model.path),
            "num_workers": self.num_workers,
            "started_at": self.started_at,
            "elapsed_sec": elapsed,
            "completed_this_run": self.completed_this_run,
            "rate_per_hour": rate_per_hour,
            "finished_all": self.finished_all,
            "graceful_stop": self._graceful_stop,
            "counts": counts,
            "workers": [
                self.worker_states[wid].to_dict(self._worker_clocks[wid][0])
                for wid in sorted(self.worker_states.keys())
            ],
            "logs": list(self.logs)[-25:],
        }
        if include_standings:
            if self.kind == "league":
                cfg = self.model.get_config()
                divs = self.model.standings()
                snap["standings_divisions"] = divs
                snap["division_names"] = self.model.division_names(len(divs), cfg)
                snap["migrations"] = self.model.migrations_list(len(divs), cfg)
                snap["elo_weighted"] = self.model.elo_weighting_config(cfg) is not None
            else:
                snap["standings"] = self.model.standings()[:30]
            snap["recent_games"] = self.model.finished_games_summary(limit=15)
        return snap
