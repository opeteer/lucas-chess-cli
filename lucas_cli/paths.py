"""Path resolution matching Lucas Chess R6 ConfigPaths conventions."""

from __future__ import annotations

import os
from pathlib import Path


class LucasPaths:
    """Resolves project, bin, Resources, Engines, and UserData paths."""

    def __init__(self, root_dir: str | Path | None = None, userdata_dir: str | Path | None = None):
        self.root = self._resolve_root(root_dir)
        self.bin_dir = self.root / "bin"
        self.os_dir = self.bin_dir / "OS" / "linux"
        self.engines_dir = self.os_dir / "Engines"
        self.resources_dir = self.root / "Resources"
        self.userdata = self._resolve_userdata(userdata_dir)

    @staticmethod
    def _resolve_root(explicit: str | Path | None) -> Path:
        if explicit is not None:
            return Path(explicit).expanduser().resolve()

        env_root = os.environ.get("LUCASCHESS_ROOT", "").strip()
        if env_root:
            return Path(env_root).expanduser().resolve()

        pkg_parent = Path(__file__).resolve().parent.parent
        candidates = [
            pkg_parent,
            Path.cwd(),
            Path.cwd() / "LucasChessR",
            Path.home() / "LucasChessR",
            Path("/opt/LucasChessR"),
        ]
        for cand in candidates:
            if (cand / "bin" / "OS" / "linux" / "OSEngines.py").is_file() or (cand / "bin").is_dir():
                return cand.resolve()
        return pkg_parent

    def _resolve_userdata(self, explicit: str | Path | None) -> Path:
        if explicit is not None:
            p = Path(explicit).expanduser().resolve()
            p.mkdir(parents=True, exist_ok=True)
            return p

        # Match Code/Config/ConfigPaths.py priority:
        # 1) ../lc.folder (relative to bin/ -> root/lc.folder)
        lc_folder_file = self.root / "lc.folder"
        if lc_folder_file.is_file():
            raw = lc_folder_file.read_text(encoding="utf-8", errors="ignore").strip()
            if raw:
                candidate = Path(raw).expanduser().resolve()
                if self._is_accessible(candidate):
                    return candidate

        # 2) LUCASCHESS_HOME environment variable
        env_home = os.environ.get("LUCASCHESS_HOME", "").strip()
        if env_home:
            candidate = Path(env_home).expanduser().resolve()
            if self._is_accessible(candidate):
                return candidate

        # 3) Default: root/UserData
        default_dir = self.root / "UserData"
        default_dir.mkdir(parents=True, exist_ok=True)
        return default_dir

    @staticmethod
    def _is_accessible(path: Path) -> bool:
        try:
            path.mkdir(parents=True, exist_ok=True)
            return path.is_dir() and os.access(path, os.R_OK | os.W_OK)
        except OSError:
            return False

    def folder_config(self) -> Path:
        p = self.userdata / "__Config__"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def folder_tournaments(self) -> Path:
        p = self.userdata / "Tournaments"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def folder_leagues(self) -> Path:
        p = self.userdata / "Leagues"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def folder_swisses(self) -> Path:
        p = self.userdata / "Swiss"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def folder_tmp(self) -> Path:
        p = self.userdata / "tmp"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def path_resource(self, *parts: str) -> Path:
        return self.resources_dir.joinpath(*parts)

    def path_uci_cache_internal(self) -> Path:
        return self.os_dir / "uci_options_v2.sqlite"

    def path_os_engines_py(self) -> Path:
        return self.os_dir / "OSEngines.py"

    def resolve_engine_exe(self, path_exe: str) -> Path:
        """Resolve an engine executable path stored relative to bin/ or absolute."""
        p = Path(path_exe)
        if p.is_absolute():
            return p
        candidate = (self.bin_dir / p).resolve()
        if candidate.exists():
            return candidate
        return (self.root / p).resolve()

    def relative_engine_exe(self, abs_exe: Path) -> str:
        """Convert an engine executable path to Lucas Chess's bin-relative format."""
        try:
            return os.path.relpath(abs_exe.resolve(), self.bin_dir.resolve())
        except ValueError:
            return str(abs_exe.resolve())

    def ipc_socket_path(self) -> Path:
        return self.folder_tmp() / "lucas_cli.sock"

    def daemon_pid_path(self) -> Path:
        return self.folder_tmp() / "lucas_cli.pid"

    def daemon_log_path(self) -> Path:
        return self.folder_tmp() / "lucas_cli.log"
