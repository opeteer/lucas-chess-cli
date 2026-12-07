"""Unix domain socket IPC server & client + detached daemon launcher."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from ..paths import LucasPaths
from .orchestrator import TournamentOrchestrator


class IPCServer:
    """Async Unix socket server exposing control & live board snapshots."""

    def __init__(self, paths: LucasPaths, orchestrator: TournamentOrchestrator):
        self.paths = paths
        self.orchestrator = orchestrator
        self.sock_path = paths.ipc_socket_path()
        self.pid_path = paths.daemon_pid_path()
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        if self.sock_path.exists():
            self.sock_path.unlink()
        self.pid_path.write_text(str(os.getpid()), encoding="utf-8")
        self._server = await asyncio.start_unix_server(
            self._handle_client, path=str(self.sock_path)
        )

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        if self.sock_path.exists():
            try:
                self.sock_path.unlink()
            except OSError:
                pass
        if self.pid_path.exists():
            try:
                self.pid_path.unlink()
            except OSError:
                pass

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not raw:
                return
            req = json.loads(raw.decode("utf-8"))
            resp = self._dispatch(req)
            writer.write((json.dumps(resp) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception as exc:
            try:
                writer.write((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode("utf-8"))
                await writer.drain()
            except Exception:
                pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    def _dispatch(self, req: dict[str, Any]) -> dict[str, Any]:
        cmd = str(req.get("cmd", ""))
        if cmd == "ping":
            return {"ok": True, "pid": os.getpid()}
        if cmd == "snapshot":
            inc = bool(req.get("include_standings", False))
            return {"ok": True, "data": self.orchestrator.get_snapshot(include_standings=inc)}
        if cmd == "pause":
            wid = req.get("worker_id")
            graceful = bool(req.get("graceful", False))
            msg = self.orchestrator.pause(worker_id=wid, graceful=graceful)
            return {"ok": True, "message": msg}
        if cmd == "resume":
            wid = req.get("worker_id")
            msg = self.orchestrator.resume(worker_id=wid)
            return {"ok": True, "message": msg}
        if cmd == "toggle_pause":
            wid = req.get("worker_id")
            msg = self.orchestrator.toggle_pause(worker_id=wid)
            return {"ok": True, "message": msg}
        if cmd == "stop":
            graceful = bool(req.get("graceful", False))
            msg = self.orchestrator.stop(graceful=graceful)
            return {"ok": True, "message": msg}
        return {"ok": False, "error": f"Unknown IPC command: {cmd}"}


class IPCClient:
    """Synchronous Unix socket client used by CLI commands and TUI attach mode."""

    def __init__(self, paths: LucasPaths, timeout: float = 3.0):
        self.paths = paths
        self.sock_path = paths.ipc_socket_path()
        self.timeout = timeout

    def is_running(self) -> bool:
        if not self.sock_path.exists():
            return False
        try:
            resp = self.request({"cmd": "ping"})
            return bool(resp.get("ok"))
        except Exception:
            return False

    def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.sock_path.exists():
            raise ConnectionError("No lucas-cli daemon is currently running")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(str(self.sock_path))
            sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            chunks: list[bytes] = []
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
            raw = b"".join(chunks).decode("utf-8").strip()
            if not raw:
                raise ConnectionError("Empty response from daemon")
            return json.loads(raw)
        finally:
            sock.close()


async def run_daemon_main(
    paths: LucasPaths,
    kind: str,
    name: str,
    num_workers: int,
    auto_new_season: bool = False,
) -> None:
    orch = TournamentOrchestrator(
        paths=paths,
        kind=kind,
        name=name,
        num_workers=num_workers,
        auto_new_season=auto_new_season,
    )
    server = IPCServer(paths, orch)
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, lambda: orch.stop(graceful=False))
        except NotImplementedError:
            pass

    await server.start()
    try:
        await orch.run()
    finally:
        await server.close()


def spawn_detached_daemon(
    paths: LucasPaths,
    kind: str,
    name: str,
    workers: int,
    auto_new_season: bool = False,
) -> int:
    """Spawn a background lucas-cli daemon detached from controlling terminal (SSH-safe)."""
    client = IPCClient(paths)
    if client.is_running():
        raise RuntimeError("A lucas-cli daemon is already running. Stop it before starting another.")

    log_path = paths.daemon_log_path()
    env = os.environ.copy()
    env["LUCASCHESS_HOME"] = str(paths.userdata)
    env["LUCASCHESS_ROOT"] = str(paths.root)
    pkg_parent = str(Path(__file__).resolve().parent.parent.parent)
    py_path = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{pkg_parent}:{py_path}" if py_path else pkg_parent
    cmd = [
        sys.executable,
        "-m",
        "lucas_cli",
        "_daemon",
        kind,
        name,
        "--workers",
        str(workers),
    ]
    if auto_new_season:
        cmd.append("--auto-new-season")

    with log_path.open("a", encoding="utf-8") as log_f:
        proc = subprocess.Popen(
            cmd,
            cwd=str(paths.root),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_f,
            stderr=log_f,
            start_new_session=True,
        )

    # Wait briefly for Unix socket readiness
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = log_path.read_text(encoding="utf-8", errors="ignore")[-500:]
            raise RuntimeError(f"Daemon exited immediately (rc={proc.returncode}):\n{tail}")
        if client.is_running():
            return proc.pid
        time.sleep(0.1)
    raise RuntimeError(f"Daemon did not start IPC socket within 5s (see {log_path})")
