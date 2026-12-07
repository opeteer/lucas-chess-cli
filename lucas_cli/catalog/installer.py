"""Download and extract headless engine binaries from GitHub Releases."""

from __future__ import annotations

import hashlib
import os
import stat
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

DEFAULT_ENGINE_RELEASE_URL = (
    "https://github.com/opeteer/lucas-chess-cli/releases/download/"
    "engines-linux-v1/lucas-engines-linux-x86_64.tar.gz"
)
DEFAULT_ENGINE_SHA256_URL = f"{DEFAULT_ENGINE_RELEASE_URL}.sha256"


def engines_installed(engines_dir: Path) -> bool:
    """Return True if core Linux engine binaries appear to be extracted."""
    if not engines_dir.is_dir():
        return False
    markers = [
        engines_dir / "stockfish" / "stockfish-linux-x86-64-universal",
        engines_dir / "maia" / "Lc0-0.27.0",
        engines_dir / "alouette" / "alouette64",
    ]
    return all(m.is_file() for m in markers)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _fetch_expected_sha256(sha_url: str) -> str | None:
    try:
        req = urllib.request.Request(sha_url, headers={"User-Agent": "lucas-chess-cli/0.1"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", errors="ignore").strip()
        if not raw:
            return None
        return raw.split()[0].lower()
    except Exception:
        return None


def _safe_extract_tar(tar_path: Path, dest_root: Path) -> int:
    root_resolved = dest_root.resolve()
    count = 0
    with tarfile.open(tar_path, "r:gz") as tf:
        members = tf.getmembers()
        for m in members:
            target = (root_resolved / m.name).resolve()
            if target != root_resolved and not str(target).startswith(str(root_resolved) + os.sep):
                raise RuntimeError(f"Unsafe tar entry rejected: {m.name}")
        if hasattr(tarfile, "data_filter"):
            tf.extractall(path=root_resolved, filter="data")
        else:
            tf.extractall(path=root_resolved)
        for m in members:
            if m.isfile():
                count += 1
                if m.mode & 0o111:
                    p = root_resolved / m.name
                    if p.exists():
                        try:
                            os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                        except OSError:
                            pass
    return count


def install_engines_bundle(
    root_dir: Path,
    url: str = DEFAULT_ENGINE_RELEASE_URL,
    sha256_url: str | None = DEFAULT_ENGINE_SHA256_URL,
    force: bool = False,
    progress_cb: Callable[[int, int], None] | None = None,
) -> tuple[bool, str]:
    """Download and extract Linux UCI engine pack + Polyglot books into `root_dir`."""
    engines_dir = root_dir / "bin" / "OS" / "linux" / "Engines"
    if engines_installed(engines_dir) and not force:
        return False, f"Engine biner sudah terpasang di {engines_dir}"

    root_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="lucas_engines_dl_") as tmpdir:
        tar_path = Path(tmpdir) / "lucas-engines-linux-x86_64.tar.gz"
        req = urllib.request.Request(url, headers={"User-Agent": "lucas-chess-cli/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp, tar_path.open("wb") as out:
                total = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb is not None:
                        progress_cb(downloaded, total)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Gagal mengunduh paket engine (HTTP {exc.code}): {url}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Gagal terhubung ke {url}: {exc.reason}") from exc

        if sha256_url:
            expected = _fetch_expected_sha256(sha256_url)
            if expected:
                actual = _sha256_file(tar_path)
                if actual.lower() != expected:
                    raise RuntimeError(
                        f"Checksum SHA-256 tidak cocok (diharapkan {expected}, didapat {actual})"
                    )

        extracted = _safe_extract_tar(tar_path, root_dir)
    return True, f"Berhasil mengekstrak {extracted} file ke {engines_dir}"
