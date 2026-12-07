"""Dynamic Linux engine catalog parsed directly from bin/OS/linux/OSEngines.py."""

from __future__ import annotations

import concurrent.futures
import os
import stat
import subprocess
import time
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..compat.pickle_compat import OpcionUCI
from ..compat.sql_store import DictTextSQL
from ..paths import LucasPaths

ENG_INTERNAL = 0
ENG_EXTERNAL = 1


def _detect_cpu_flags() -> set[str]:
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.lower().startswith("flags"):
                    return set(line.split(":", 1)[1].strip().split())
    except OSError:
        pass
    return set()


@dataclass
class EngineSpec:
    """Pure-Python representation of a Lucas Chess Engine / EngineTournament."""

    key: str
    autor: str = ""
    version: str = ""
    url: str = ""
    path_exe: str = ""
    args: list[str] = field(default_factory=list)
    _name: str | None = None
    elo: int = 0
    id_info: str = ""
    id_name: str = ""
    id_author: str = ""
    multiPV: int = 0
    maxMultiPV: int = 0
    max_depth: int = 0
    max_time: int = 0
    nodes: int = 0
    min_fixed_depth: int = 0
    nodes_compatible: bool | None = None
    emulate_movetime: bool = False
    book: str | None = None
    book_max_plies: int = 0
    book_rr: str = "mp"
    menu: str = ""
    type: int = ENG_INTERNAL
    _li_changed_options: list[tuple[str, Any]] = field(default_factory=list)
    _li_uci_options: list[OpcionUCI] = field(default_factory=list)
    siDebug: bool = False
    nomDebug: str | None = None
    parent_external: str | None = None

    @property
    def name(self) -> str:
        if self._name:
            return self._name
        if self.version:
            return f"{self.key.capitalize()} {self.version}".strip()
        return self.key.capitalize()

    @name.setter
    def name(self, value: str) -> None:
        self._name = value

    def set_type(self, value: int) -> None:
        self.type = value

    def set_nodes_compatible(self, value: bool) -> None:
        self.nodes_compatible = value

    def set_nodes_maia(self, level: int, exponential: bool = False) -> None:
        if not exponential:
            self.nodes = 1
            return
        mapping = {
            1100: 1, 1200: 2, 1300: 5, 1400: 12, 1500: 30,
            1600: 60, 1700: 130, 1800: 300, 1900: 450, 2200: 800,
        }
        self.nodes = mapping.get(level, 1)

    def set_multipv(self, num: int, maximo: int) -> None:
        self.multiPV = int(num)
        self.maxMultiPV = int(maximo)

    def set_uci_option(self, option_name: str, value: Any) -> None:
        # Match Engines.Engine.set_uci_option: only store overrides that differ from UCI defaults
        # or if options are known, convert spin/check types cleanly.
        converted: Any = value
        matched_op = None
        for op in self._li_uci_options:
            if op.name == option_name:
                matched_op = op
                break
        if matched_op is not None:
            if matched_op.tipo == "spin":
                try:
                    converted = int(value)
                except (ValueError, TypeError):
                    pass
            elif matched_op.tipo == "check":
                if isinstance(value, bool):
                    converted = value
                else:
                    converted = str(value).lower() == "true"
            if converted == matched_op.default:
                # Remove override if reset to default
                self._li_changed_options = [
                    (k, v) for (k, v) in self._li_changed_options if k != option_name
                ]
                matched_op.valor = converted
                return
            matched_op.valor = converted
        else:
            # Unknown UCI option for this engine: ignore non-WeightsFile defaults like Log/Ponder/Hash
            # unless engine has no cached options at all
            if self._li_uci_options and option_name not in ("WeightsFile",):
                return

        for idx, (k, _) in enumerate(self._li_changed_options):
            if k == option_name:
                self._li_changed_options[idx] = (option_name, converted)
                return
        self._li_changed_options.append((option_name, converted))

    def load_uci_cache(self, uci_cache: dict[str, str]) -> None:
        raw = uci_cache.get(self.key)
        if not raw:
            return
        ops: list[OpcionUCI] = []
        for line in raw.splitlines():
            s = line.strip()
            if s.startswith("id name "):
                self.id_name = s[8:].strip()
            elif s.startswith("id author "):
                self.id_author = s[10:].strip()
            elif s.startswith("option name "):
                op = OpcionUCI.parse_uci_line(s)
                if op is not None:
                    ops.append(op)
                    if op.name == "MultiPV":
                        self.set_multipv(op.default, op.maximo)
        self._li_uci_options = ops

    def xhash(self) -> str:
        return f"{self.type}|{self.key}|{self.name}"

    def to_engine_dict(self) -> dict[str, Any]:
        """Serialize to the exact dict layout expected by Code.Engines.Engines.Engine.restore()."""
        return {
            "_li_changed_options": list(self._li_changed_options),
            "_li_uci_options": list(self._li_uci_options),
            "_name": self._name,
            "args": list(self.args),
            "autor": self.autor,
            "book": self.book,
            "book_max_plies": int(self.book_max_plies),
            "book_rr": self.book_rr,
            "elo": int(self.elo),
            "emulate_movetime": bool(self.emulate_movetime),
            "id_author": self.id_author or self.autor,
            "id_info": self.id_info,
            "id_name": self.id_name or self.name,
            "key": self.key,
            "maxMultiPV": int(self.maxMultiPV),
            "max_depth": int(self.max_depth),
            "max_time": int(self.max_time),
            "menu": self.menu or self.key,
            "min_fixed_depth": int(self.min_fixed_depth),
            "multiPV": int(self.multiPV),
            "nodes": int(self.nodes),
            "nodes_compatible": self.nodes_compatible,
            "nomDebug": self.nomDebug,
            "parent_external": self.parent_external,
            "path_exe": self.path_exe,
            "siDebug": bool(self.siDebug),
            "type": int(self.type),
            "url": self.url,
            "version": self.version,
        }

    def to_tournament_engine_dict(self, engine_huella: str) -> dict[str, Any]:
        """Serialize to the exact dict layout expected by EngineTournament in .mvm."""
        d = self.to_engine_dict()
        d.update(
            {
                "key": self.name,  # WTournament.eng_import sets me.key = me.name for internal engines
                "huella": engine_huella,
                "depth": int(self.max_depth),
                "time": int(self.max_time),
                "elo_current": None,
                "book": None,
                "bookRR": "ap",
                "win_white": [],
                "win_black": [],
                "lost_white": [],
                "lost_black": [],
                "draw_white": [],
                "draw_black": [],
            }
        )
        return d


@dataclass
class EngineHealthResult:
    key: str
    name: str
    elo: int
    path_exe: str
    ok: bool
    status: str
    bestmove: str = ""
    elapsed_ms: float = 0.0


class EngineCatalog:
    """Loads all internal Linux engines from OSEngines.py and uci_options_v2.sqlite."""

    def __init__(self, paths: LucasPaths):
        self.paths = paths
        self._engines: dict[str, EngineSpec] | None = None
        self._uci_cache: dict[str, str] | None = None

    def uci_cache(self) -> dict[str, str]:
        if self._uci_cache is None:
            cache_path = self.paths.path_uci_cache_internal()
            if cache_path.is_file():
                with DictTextSQL(cache_path, readonly=True) as db:
                    self._uci_cache = db.as_dictionary()
            else:
                self._uci_cache = {}
        return self._uci_cache

    def load_all(self) -> dict[str, EngineSpec]:
        if self._engines is not None:
            return self._engines

        os_engines_file = self.paths.path_os_engines_py()
        if not os_engines_file.is_file():
            raise FileNotFoundError(
                f"OSEngines.py not found at {os_engines_file}. "
                "Specify Lucas Chess R6 root via --root /path/to/LucasChessR or LUCASCHESS_ROOT."
            )

        cpu_flags = _detect_cpu_flags()
        cache = self.uci_cache()
        paths = self.paths

        # Provide controlled shim modules so OSEngines.py runs cleanly in pure Python 3.10-3.14
        # including when Engines binaries haven't been downloaded yet.
        class _SafeOS:
            def __getattr__(self, name: str) -> Any:
                return getattr(os, name)

            @staticmethod
            def access(path: Any, mode: int) -> bool:
                if not os.path.exists(path):
                    return True
                return os.access(path, mode)

            @staticmethod
            def chmod(path: Any, mode: int) -> None:
                if os.path.exists(path):
                    os.chmod(path, mode)

            @staticmethod
            def stat(path: Any) -> Any:
                if not os.path.exists(path):
                    return types.SimpleNamespace(st_mode=0)
                return os.stat(path)

        class _ShimFasterCode:
            @staticmethod
            def is_bmi2() -> bool:
                return "bmi2" in cpu_flags

            @staticmethod
            def get_cpu_flags() -> set[str]:
                return cpu_flags

        class _ShimUtil:
            @staticmethod
            def opj(*parts: str) -> str:
                return os.path.join(*parts)

            @staticmethod
            def relative_path(p: str) -> str:
                return paths.relative_engine_exe(Path(p))

        class _ShimEnginesMod:
            @staticmethod
            def Engine(alias: str, autor: str, version: str, url: str, path_exe: str, args=None) -> EngineSpec:
                rel_exe = paths.relative_engine_exe(Path(path_exe))
                spec = EngineSpec(
                    key=alias,
                    autor=autor,
                    version=version,
                    url=url,
                    path_exe=rel_exe,
                    args=list(args) if args else [],
                    menu=alias,
                )
                spec.load_uci_cache(cache)
                return spec

        # Execute OSEngines.py source with controlled globals (no external side effects beyond chmod +x)
        source = os_engines_file.read_text(encoding="utf-8", errors="ignore")
        # Strip its Code/FasterCode imports and inject our shims directly
        filtered_lines = []
        for line in source.splitlines():
            stripped = line.strip()
            if stripped.startswith(("import FasterCode", "import os", "from Code.")):
                continue
            filtered_lines.append(line)
        exec_ns: dict[str, Any] = {
            "__builtins__": __builtins__,
            "os": _SafeOS(),
            "FasterCode": _ShimFasterCode,
            "ENG_INTERNAL": ENG_INTERNAL,
            "Engines": _ShimEnginesMod,
            "Util": _ShimUtil,
        }
        exec("\n".join(filtered_lines), exec_ns)
        dic: dict[str, EngineSpec] = exec_ns["read_engines"](str(self.paths.engines_dir))

        # Ensure executable permissions & clean paths
        for spec in dic.values():
            abs_exe = self.paths.resolve_engine_exe(spec.path_exe)
            if abs_exe.is_file() and not os.access(abs_exe, os.X_OK):
                try:
                    os.chmod(abs_exe, os.stat(abs_exe).st_mode | stat.S_IXUSR)
                except OSError:
                    pass
        self._engines = dic
        return dic

    def list_sorted(self, by: str = "elo") -> list[EngineSpec]:
        engines = list(self.load_all().values())
        if by == "name":
            engines.sort(key=lambda e: e.name.lower())
        else:
            engines.sort(key=lambda e: (-e.elo, e.name.lower()))
        return engines

    def resolve_selection(self, selector: str) -> list[EngineSpec]:
        """Resolve engine selector: 'all', 'top:N', 'elo:MIN-MAX', or comma-separated keys/names."""
        all_dic = self.load_all()
        sel = selector.strip()
        if sel.lower() == "all":
            return sorted(all_dic.values(), key=lambda e: e.name.lower())
        if sel.lower().startswith("top:"):
            n = int(sel.split(":", 1)[1])
            return self.list_sorted(by="elo")[:n]
        if sel.lower().startswith("elo:"):
            rng = sel.split(":", 1)[1]
            lo_s, hi_s = rng.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
            return sorted(
                [e for e in all_dic.values() if lo <= e.elo <= hi],
                key=lambda e: (-e.elo, e.name.lower()),
            )
        # Comma-separated list of keys or names (case-insensitive)
        by_lower_key = {k.lower(): v for k, v in all_dic.items()}
        by_lower_name = {v.name.lower(): v for v in all_dic.values()}
        selected: list[EngineSpec] = []
        seen: set[str] = set()
        for raw_token in sel.split(","):
            tok = raw_token.strip().lower()
            if not tok:
                continue
            eng = by_lower_key.get(tok) or by_lower_name.get(tok)
            if eng is None:
                # Partial prefix match fallback
                matches = [
                    v for k, v in all_dic.items()
                    if k.lower().startswith(tok) or v.name.lower().startswith(tok)
                ]
                if len(matches) == 1:
                    eng = matches[0]
                elif len(matches) > 1:
                    names = ", ".join(m.key for m in matches[:5])
                    raise ValueError(f"Ambiguous engine '{raw_token.strip()}': matches {names}")
                else:
                    raise ValueError(f"Unknown engine '{raw_token.strip()}'")
            if eng.key not in seen:
                seen.add(eng.key)
                selected.append(eng)
        return selected

    def build_engine_env(self, abs_exe: Path) -> dict[str, str]:
        """Construct process environment with LD_LIBRARY_PATH matching EngineRun.pyc."""
        env = os.environ.copy()
        eng_dir = str(abs_exe.parent)
        extra_paths = [eng_dir]
        lib_sub = abs_exe.parent / "lib"
        if lib_sub.is_dir():
            extra_paths.append(str(lib_sub))
        existing = env.get("LD_LIBRARY_PATH", "")
        if existing:
            extra_paths.append(existing)
        env["LD_LIBRARY_PATH"] = ":".join(extra_paths)
        return env

    def check_engine_health(self, spec: EngineSpec, timeout: float = 2.5) -> EngineHealthResult:
        """Run a real UCI handshake + 50ms search test to catch SIGILL / missing libs."""
        abs_exe = self.paths.resolve_engine_exe(spec.path_exe)
        if not abs_exe.is_file():
            return EngineHealthResult(spec.key, spec.name, spec.elo, spec.path_exe, False, "MISSING_BINARY")

        env = self.build_engine_env(abs_exe)
        t0 = time.monotonic()
        proc: subprocess.Popen[bytes] | None = None
        try:
            proc = subprocess.Popen(
                [str(abs_exe), *spec.args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=str(abs_exe.parent),
                env=env,
                bufsize=0,
            )
            assert proc.stdin is not None and proc.stdout is not None

            import select

            out_fd = proc.stdout.fileno()
            read_buf = bytearray()
            pending_lines: list[str] = []
            eof = False
            deadline = time.monotonic() + timeout
            bestmove = ""
            saw_uciok = False
            saw_readyok = False

            def _send(text: str) -> None:
                assert proc is not None and proc.stdin is not None
                proc.stdin.write(text.encode("utf-8"))
                proc.stdin.flush()

            def _drain_into_lines(chunk: bytes) -> None:
                read_buf.extend(chunk)
                while True:
                    nl = read_buf.find(b"\n")
                    if nl < 0:
                        break
                    raw_line = bytes(read_buf[:nl])
                    del read_buf[: nl + 1]
                    pending_lines.append(raw_line.decode("utf-8", errors="ignore").strip())

            def _read_until(predicate) -> tuple[bool, str | None]:
                nonlocal eof
                while True:
                    while pending_lines:
                        s_ln = pending_lines.pop(0)
                        if predicate(s_ln):
                            return True, s_ln
                    if eof:
                        if read_buf:
                            tail = read_buf.decode("utf-8", errors="ignore").strip()
                            read_buf.clear()
                            if predicate(tail):
                                return True, tail
                        return False, "EXITED"
                    rem_time = deadline - time.monotonic()
                    if rem_time <= 0:
                        return False, "TIMEOUT"
                    rlist, _, _ = select.select([out_fd], [], [], min(0.05, rem_time))
                    if rlist:
                        chunk = os.read(out_fd, 4096)
                        if not chunk:
                            eof = True
                        else:
                            _drain_into_lines(chunk)
                    elif proc.poll() is not None:
                        # Process exited; drain remaining kernel pipe bytes once more
                        r2, _, _ = select.select([out_fd], [], [], 0.0)
                        if r2:
                            chunk = os.read(out_fd, 65536)
                            if chunk:
                                _drain_into_lines(chunk)
                                continue
                        eof = True

            def _crash_result() -> EngineHealthResult:
                try:
                    proc.wait(timeout=0.3)
                except Exception:
                    pass
                rc = proc.returncode if proc.returncode is not None else -1
                sig_label = f"SIGNAL_{-rc}" if rc < 0 else f"EXIT_{rc}"
                if rc == -4:
                    sig_label = "SIGILL (Illegal instruction)"
                elif rc == -11:
                    sig_label = "SIGSEGV"
                return EngineHealthResult(
                    spec.key, spec.name, spec.elo, spec.path_exe, False,
                    f"CRASH_{sig_label}", elapsed_ms=(time.monotonic() - t0) * 1000,
                )

            # 1. UCI handshake
            try:
                _send("uci\n")
            except BrokenPipeError:
                return _crash_result()
            ok_u, why_u = _read_until(lambda s: s == "uciok")
            if not ok_u:
                if why_u == "EXITED":
                    return _crash_result()
                proc.kill()
                proc.wait(timeout=0.5)
                return EngineHealthResult(
                    spec.key, spec.name, spec.elo, spec.path_exe, False,
                    "NO_UCIOK", "", (time.monotonic() - t0) * 1000,
                )
            saw_uciok = True

            # 2. Apply options & wait for readyok
            opt_cmds = []
            for opt_k, opt_v in spec._li_changed_options:
                v_str = ("true" if opt_v else "false") if isinstance(opt_v, bool) else str(opt_v)
                opt_cmds.append(f"setoption name {opt_k} value {v_str}\n")
            opt_cmds.append("isready\n")
            try:
                _send("".join(opt_cmds))
            except BrokenPipeError:
                return _crash_result()
            ok_r, why_r = _read_until(lambda s: s == "readyok")
            if not ok_r:
                if why_r == "EXITED":
                    return _crash_result()
                proc.kill()
                proc.wait(timeout=0.5)
                return EngineHealthResult(
                    spec.key, spec.name, spec.elo, spec.path_exe, False,
                    "NO_READYOK", "", (time.monotonic() - t0) * 1000,
                )
            saw_readyok = True

            # 3. Real search probe (catches AVX/BMI2 SIGILL and broken go handlers)
            if spec.nodes and spec.nodes > 0:
                go_cmd = f"go nodes {spec.nodes}\n"
            else:
                go_cmd = "go wtime 10000 btime 10000\n"
            try:
                _send("ucinewgame\nisready\n")
            except BrokenPipeError:
                return _crash_result()
            ok_r2, why_r2 = _read_until(lambda s: s == "readyok")
            if not ok_r2:
                if why_r2 == "EXITED":
                    return _crash_result()
                proc.kill()
                proc.wait(timeout=0.5)
                return EngineHealthResult(
                    spec.key, spec.name, spec.elo, spec.path_exe, False,
                    "NO_READYOK_NEWGAME", "", (time.monotonic() - t0) * 1000,
                )
            try:
                _send("position startpos\n" + go_cmd)
            except BrokenPipeError:
                return _crash_result()
            ok_b, matched_line = _read_until(lambda s: s.startswith("bestmove "))
            if ok_b and matched_line:
                parts = matched_line.split()
                bestmove = parts[1] if len(parts) > 1 else ""
            elif matched_line == "EXITED":
                return _crash_result()

            try:
                _send("quit\n")
                proc.wait(timeout=0.5)
            except Exception:
                proc.kill()
                proc.wait(timeout=0.5)

            elapsed = (time.monotonic() - t0) * 1000
            if bestmove and bestmove != "(none)":
                import chess

                try:
                    mv = chess.Move.from_uci(bestmove)
                    legal = mv in chess.Board().legal_moves
                except ValueError:
                    legal = False
                if legal:
                    return EngineHealthResult(spec.key, spec.name, spec.elo, spec.path_exe, True, "OK", bestmove, elapsed)
                return EngineHealthResult(
                    spec.key, spec.name, spec.elo, spec.path_exe, False,
                    f"ILLEGAL_MOVE ({bestmove})", bestmove, elapsed,
                )
            if not saw_uciok:
                return EngineHealthResult(spec.key, spec.name, spec.elo, spec.path_exe, False, "NO_UCIOK", "", elapsed)
            if not saw_readyok:
                return EngineHealthResult(spec.key, spec.name, spec.elo, spec.path_exe, False, "NO_READYOK", "", elapsed)
            return EngineHealthResult(spec.key, spec.name, spec.elo, spec.path_exe, False, "TIMEOUT_NO_BESTMOVE", "", elapsed)
        except Exception as exc:
            if proc is not None and proc.poll() is None:
                proc.kill()
            return EngineHealthResult(
                spec.key, spec.name, spec.elo, spec.path_exe, False,
                f"ERROR: {exc}", elapsed_ms=(time.monotonic() - t0) * 1000,
            )

    def check_all(self, specs: list[EngineSpec] | None = None, timeout: float = 2.5, max_workers: int = 6) -> list[EngineHealthResult]:
        if specs is None:
            specs = self.list_sorted(by="name")
        results: list[EngineHealthResult] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = [pool.submit(self.check_engine_health, s, timeout) for s in specs]
            for fut in concurrent.futures.as_completed(futs):
                results.append(fut.result())
        results.sort(key=lambda r: (r.ok, -r.elo, r.name.lower()))
        return results
