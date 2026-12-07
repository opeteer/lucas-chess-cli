"""Async UCI engine driver matching Lucas Chess EngineRun.pyc behavior."""

from __future__ import annotations

import asyncio
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..compat.game_codec import EngineEvalInfo
from ..paths import LucasPaths


def _detect_cpu_flags_fast() -> set[str]:
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.lower().startswith("flags"):
                    return set(line.split(":", 1)[1].strip().split())
    except OSError:
        pass
    return set()


@dataclass
class SearchResult:
    bestmove: str = ""
    eval_info: EngineEvalInfo | None = None
    paused: bool = False
    cancelled: bool = False
    flagged: bool = False
    crashed: bool = False
    error: str = ""


def _parse_uci_info_line(
    line: str, engine_name: str, is_white: bool, cur: EngineEvalInfo
) -> EngineEvalInfo:
    tokens = line.strip().split()
    if not tokens or tokens[0] != "info":
        return cur
    # Ignore non-primary MultiPV lines (multipv > 1)
    if "multipv" in tokens:
        idx = tokens.index("multipv")
        if idx + 1 < len(tokens) and tokens[idx + 1] != "1":
            return cur
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "depth" and i + 1 < len(tokens):
            try:
                cur.depth = int(tokens[i + 1])
            except ValueError:
                pass
            i += 2
        elif tok == "seldepth" and i + 1 < len(tokens):
            try:
                cur.seldepth = int(tokens[i + 1])
            except ValueError:
                pass
            i += 2
        elif tok == "nodes" and i + 1 < len(tokens):
            try:
                cur.nodes = int(tokens[i + 1])
            except ValueError:
                pass
            i += 2
        elif tok == "nps" and i + 1 < len(tokens):
            try:
                cur.nps = int(tokens[i + 1])
            except ValueError:
                pass
            i += 2
        elif tok == "time" and i + 1 < len(tokens):
            try:
                cur.time_ms = int(tokens[i + 1])
            except ValueError:
                pass
            i += 2
        elif tok == "score" and i + 2 < len(tokens):
            kind = tokens[i + 1]
            try:
                val = int(tokens[i + 2])
                if kind == "cp":
                    cur.score_cp = val
                    cur.mate = 0
                elif kind == "mate":
                    cur.mate = val
                    cur.score_cp = 0
            except ValueError:
                pass
            i += 3
        elif tok == "pv":
            cur.pv = " ".join(tokens[i + 1 :])
            break
        else:
            i += 1
    cur.engine_name = engine_name
    cur.is_white = is_white
    return cur


class AsyncUCIEngine:
    """Manages a single UCI chess engine subprocess asynchronously."""

    def __init__(self, paths: LucasPaths, engine_dict: dict[str, Any]):
        self.paths = paths
        self.engine_dict = engine_dict
        self.name = str(
            engine_dict.get("_name")
            or engine_dict.get("key")
            or engine_dict.get("id_name")
            or "Engine"
        )
        self.path_exe = str(engine_dict.get("path_exe", ""))
        self.args = list(engine_dict.get("args") or [])
        self.max_depth = int(engine_dict.get("depth") or engine_dict.get("max_depth") or 0)
        self.max_time = float(engine_dict.get("time") or engine_dict.get("max_time") or 0)
        self.max_nodes = int(engine_dict.get("nodes") or engine_dict.get("max_nodes") or 0)
        self.changed_options = list(engine_dict.get("_li_changed_options") or [])
        self.proc: asyncio.subprocess.Process | None = None
        self.started: bool = False

    def _build_env(self, abs_exe: Path) -> dict[str, str]:
        env = os.environ.copy()
        eng_dir = str(abs_exe.parent)
        parts = [eng_dir]
        lib_dir = abs_exe.parent / "lib"
        if lib_dir.is_dir():
            parts.append(str(lib_dir))
        existing = env.get("LD_LIBRARY_PATH", "")
        if existing:
            parts.append(existing)
        env["LD_LIBRARY_PATH"] = ":".join(parts)
        return env

    async def _send(self, cmd: str) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise RuntimeError("Engine process not running")
        self.proc.stdin.write((cmd + "\n").encode("utf-8"))
        await self.proc.stdin.drain()

    async def _readline(self, timeout: float) -> str | None:
        if self.proc is None or self.proc.stdout is None:
            return None
        try:
            raw = await asyncio.wait_for(self.proc.stdout.readline(), timeout=timeout)
        except asyncio.TimeoutError:
            return ""  # distinguishes timeout from EOF (None)
        if not raw:
            return None
        return raw.decode("utf-8", errors="ignore").strip()

    async def start(self, handshake_timeout: float = 10.0) -> None:
        abs_exe = self.paths.resolve_engine_exe(self.path_exe)
        if abs_exe.name.endswith(("-avx2", "-bmi2")):
            flags = _detect_cpu_flags_fast()
            need = "avx2" if abs_exe.name.endswith("-avx2") else "bmi2"
            if need not in flags:
                fallback = abs_exe.with_name(abs_exe.name.rsplit("-", 1)[0])
                if fallback.is_file():
                    abs_exe = fallback
        if not abs_exe.is_file():
            raise FileNotFoundError(
                f"Engine binary not found: {abs_exe}. Run './lucas-cli.sh setup-engines' if engines aren't installed yet."
            )
        if not os.access(abs_exe, os.X_OK):
            try:
                os.chmod(abs_exe, os.stat(abs_exe).st_mode | stat.S_IXUSR)
            except OSError:
                pass

        self.proc = await asyncio.create_subprocess_exec(
            str(abs_exe),
            *self.args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=str(abs_exe.parent),
            env=self._build_env(abs_exe),
        )

        await self._send("uci")
        deadline = time.monotonic() + handshake_timeout
        got_uciok = False
        while time.monotonic() < deadline:
            line = await self._readline(timeout=min(0.5, max(0.05, deadline - time.monotonic())))
            if line is None:
                raise RuntimeError(f"Engine {self.name} terminated during uci handshake")
            if line == "uciok":
                got_uciok = True
                break
        if not got_uciok:
            raise TimeoutError(f"Engine {self.name} did not respond uciok")

        # Apply configured UCI options
        for opt_name, opt_val in self.changed_options:
            if isinstance(opt_val, bool):
                val_s = "true" if opt_val else "false"
            else:
                val_s = str(opt_val)
            await self._send(f"setoption name {opt_name} value {val_s}")

        await self._send("isready")
        deadline = time.monotonic() + handshake_timeout
        while time.monotonic() < deadline:
            line = await self._readline(timeout=min(0.5, max(0.05, deadline - time.monotonic())))
            if line is None:
                raise RuntimeError(f"Engine {self.name} terminated during isready")
            if line == "readyok":
                break

        await self._send("ucinewgame")
        await self._send("isready")
        deadline = time.monotonic() + handshake_timeout
        while time.monotonic() < deadline:
            line = await self._readline(timeout=min(0.5, max(0.05, deadline - time.monotonic())))
            if line is None:
                raise RuntimeError(f"Engine {self.name} terminated after ucinewgame")
            if line == "readyok":
                break
        self.started = True

    async def search(
        self,
        initial_fen: str,
        moves_uci: list[str],
        is_white: bool,
        wtime_ms: float,
        btime_ms: float,
        winc_ms: float,
        binc_ms: float,
        on_info: Callable[[EngineEvalInfo], None] | None = None,
        pause_event: asyncio.Event | None = None,
        stop_event: asyncio.Event | None = None,
        fixed_movetime_ms: int | None = None,
    ) -> SearchResult:
        if self.proc is None or self.proc.returncode is not None:
            return SearchResult(crashed=True, error="Engine process not alive")

        # Build position command
        if initial_fen and initial_fen != "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1":
            pos_cmd = f"position fen {initial_fen}"
        else:
            pos_cmd = "position startpos"
        if moves_uci:
            pos_cmd += " moves " + " ".join(moves_uci)

        # Build go command respecting per-engine limits (nodes for Maia, depth, time)
        if fixed_movetime_ms is not None and fixed_movetime_ms > 0:
            go_cmd = f"go movetime {int(fixed_movetime_ms)}"
            hard_limit_sec = fixed_movetime_ms / 1000.0 + 3.0
        elif self.max_depth > 0:
            go_cmd = f"go depth {self.max_depth}"
            hard_limit_sec = max(10.0, (wtime_ms if is_white else btime_ms) / 1000.0 + 1.0)
        elif self.max_nodes > 0:
            go_cmd = f"go nodes {self.max_nodes}"
            hard_limit_sec = max(15.0, (wtime_ms if is_white else btime_ms) / 1000.0 + 1.0)
        elif self.max_time > 0:
            ms = int(self.max_time * 1000)
            go_cmd = f"go movetime {ms}"
            hard_limit_sec = self.max_time + 2.0
        else:
            wt = max(10, int(wtime_ms))
            bt = max(10, int(btime_ms))
            go_cmd = f"go wtime {wt} btime {bt}"
            if winc_ms > 0 or binc_ms > 0:
                go_cmd += f" winc {int(winc_ms)} binc {int(binc_ms)}"
            # Small 350ms grace over own remaining clock for pipe/scheduling jitter
            hard_limit_sec = max(0.35, (wtime_ms if is_white else btime_ms) / 1000.0 + 0.35)

        try:
            await self._send(pos_cmd)
            await self._send(go_cmd)
        except Exception as exc:
            return SearchResult(crashed=True, error=str(exc))

        eval_info = EngineEvalInfo(
            engine_name=self.name,
            is_white=is_white,
            max_depth=self.max_depth,
            max_nodes=self.max_nodes,
            max_time=int(self.max_time * 1000),
        )
        t_start = time.monotonic()
        deadline = t_start + hard_limit_sec

        while True:
            if stop_event is not None and stop_event.is_set():
                await self._abort_search()
                return SearchResult(cancelled=True)

            if pause_event is not None and pause_event.is_set():
                await self._abort_search()
                return SearchResult(paused=True)

            now = time.monotonic()
            if now >= deadline:
                await self._abort_search()
                return SearchResult(flagged=True, eval_info=eval_info)

            line = await self._readline(timeout=min(0.1, max(0.02, deadline - now)))
            if line is None:
                return SearchResult(crashed=True, error=f"Engine {self.name} crashed (EOF)")
            if not line:
                continue

            if line.startswith("info "):
                eval_info = _parse_uci_info_line(line, self.name, is_white, eval_info)
                if on_info is not None:
                    on_info(eval_info)
            elif line.startswith("bestmove "):
                parts = line.split()
                bm = parts[1] if len(parts) > 1 else ""
                if not eval_info.time_ms:
                    eval_info.time_ms = int((time.monotonic() - t_start) * 1000)
                if not bm or bm == "(none)":
                    return SearchResult(crashed=True, error="Engine returned bestmove (none)")
                return SearchResult(bestmove=bm, eval_info=eval_info)

    async def _abort_search(self) -> None:
        """Send 'stop' and drain stdout until 'bestmove' so the engine stays clean for resume."""
        if self.proc is None or self.proc.returncode is not None:
            return
        try:
            await self._send("stop")
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                line = await self._readline(timeout=0.1)
                if line is None or line.startswith("bestmove "):
                    break
            # Sync with isready so next search starts on a clean UCI state
            if self.proc.returncode is None:
                await self._send("isready")
                deadline = time.monotonic() + 1.5
                while time.monotonic() < deadline:
                    line = await self._readline(timeout=0.1)
                    if line is None or line == "readyok":
                        break
        except Exception:
            pass

    async def close(self) -> None:
        if self.proc is None:
            return
        try:
            if self.proc.returncode is None:
                try:
                    await self._send("quit")
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(self.proc.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    self.proc.kill()
                    await asyncio.wait_for(self.proc.wait(), timeout=1.0)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        finally:
            self.proc = None
            self.started = False
