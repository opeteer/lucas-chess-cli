"""ID generation (huella) and filename sanitization matching Code.Z.Util."""

from __future__ import annotations

import base64
import time
import uuid

_INVALID_CHARS = set('\\:/|?*^%><(),;"')
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


def huella() -> str:
    """Generate a unique 22-character URL-safe base64 ID matching Util.huella()."""
    timestamp = int(time.monotonic() * 1000).to_bytes(6, byteorder="big")
    random_part = uuid.uuid4().bytes[:10]
    combined = timestamp + random_part
    return base64.urlsafe_b64encode(combined).decode("ascii").rstrip("=")


def valid_filename(name: str) -> str:
    """Sanitize a tournament/league/swiss name identically to Util.valid_filename()."""
    name = name.strip()
    chars = ["_" if (ch in _INVALID_CHARS or ord(ch) < 32) else ch for ch in name]
    cleaned = "".join(chars)
    if cleaned.upper() in _RESERVED_NAMES:
        cleaned = f"__{cleaned}__"
    elif "." in cleaned and cleaned[: cleaned.find(".")].upper() in _RESERVED_NAMES:
        cleaned = f"__{cleaned}__"
    return cleaned
