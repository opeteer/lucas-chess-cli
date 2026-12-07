"""Pure-Python pickle compatibility shim for Lucas Chess R6 blobs.

Lucas Chess stores Engine/EngineTournament/GameTournament objects as pickled
dicts (protocol 4). The only custom class referenced inside stored engine dicts
is ``Code.Engines.Engines.OpcionUCI``. This module provides a transparent,
version-independent shim so any Python 3.10+ interpreter can read and write
byte-compatible pickles without importing PySide6 or compiled 3.12 .pyc files.
"""

from __future__ import annotations

import io
import pickle
import sys
import types
from typing import Any


class OpcionUCI:
    """Pure-Python equivalent of Code.Engines.Engines.OpcionUCI."""

    name: str = ""
    tipo: str = ""
    default: Any = ""
    valor: Any = ""
    minimo: int = 0
    maximo: int = 0
    li_vars: list[str]

    def __init__(
        self,
        name: str = "",
        tipo: str = "",
        default: Any = "",
        valor: Any = "",
        minimo: int = 0,
        maximo: int = 0,
        li_vars: list[str] | None = None,
    ):
        self.name = name
        self.tipo = tipo
        self.default = default
        self.valor = valor
        self.minimo = minimo
        self.maximo = maximo
        self.li_vars = list(li_vars) if li_vars is not None else []

    def __repr__(self) -> str:
        return (
            f"OpcionUCI(name={self.name!r}, tipo={self.tipo!r}, "
            f"default={self.default!r}, valor={self.valor!r})"
        )

    @classmethod
    def parse_uci_line(cls, line: str) -> "OpcionUCI | None":
        """Parse a UCI 'option name ...' line into an OpcionUCI instance."""
        txt = " ".join(line.strip().split())
        if not txt.startswith("option name "):
            return None
        rest = txt[len("option name ") :]
        type_idx = rest.find(" type ")
        if type_idx < 0:
            return None
        name = rest[:type_idx].strip()
        if "chess960" in name.lower():
            return None
        tail = rest[type_idx + len(" type ") :].strip()
        tokens = tail.split()
        if not tokens:
            return None
        tipo = tokens[0].lower()
        op = cls(name=name, tipo=tipo)
        if tipo == "spin":
            for i, tok in enumerate(tokens):
                if tok == "default" and i + 1 < len(tokens):
                    try:
                        op.default = int(tokens[i + 1])
                    except ValueError:
                        op.default = 0
                elif tok == "min" and i + 1 < len(tokens):
                    try:
                        op.minimo = int(tokens[i + 1])
                    except ValueError:
                        op.minimo = 0
                elif tok == "max" and i + 1 < len(tokens):
                    try:
                        op.maximo = int(tokens[i + 1])
                    except ValueError:
                        op.maximo = 0
            op.valor = op.default
        elif tipo == "check":
            default_val = False
            for i, tok in enumerate(tokens):
                if tok == "default" and i + 1 < len(tokens):
                    default_val = tokens[i + 1].lower() == "true"
            op.default = default_val
            op.valor = default_val
        elif tipo == "string":
            default_val = ""
            if "default" in tokens:
                idx = tokens.index("default")
                val = " ".join(tokens[idx + 1 :]).strip()
                default_val = "" if val == "<empty>" else val
            op.default = default_val
            op.valor = default_val
        elif tipo == "combo":
            li_vars: list[str] = []
            default_val = ""
            # tokens like: combo default Normal var Solid var Normal var Risky
            i = 1
            while i < len(tokens):
                if tokens[i] == "default":
                    buf: list[str] = []
                    i += 1
                    while i < len(tokens) and tokens[i] != "var":
                        buf.append(tokens[i])
                        i += 1
                    default_val = " ".join(buf)
                elif tokens[i] == "var":
                    buf = []
                    i += 1
                    while i < len(tokens) and tokens[i] not in ("var", "default"):
                        buf.append(tokens[i])
                        i += 1
                    li_vars.append(" ".join(buf))
                else:
                    i += 1
            op.default = default_val
            op.valor = default_val
            op.li_vars = li_vars
        elif tipo == "button":
            op.default = ""
            op.valor = ""
        else:
            return None
        return op


def _ensure_pickle_module_shim() -> None:
    """Register Code.Engines.Engines.OpcionUCI if real Code is not imported."""
    if "Code.Engines.Engines" in sys.modules:
        mod = sys.modules["Code.Engines.Engines"]
        if hasattr(mod, "OpcionUCI"):
            return

    if "Code" not in sys.modules:
        code_pkg = types.ModuleType("Code")
        code_pkg.__path__ = []  # type: ignore[attr-defined]
        sys.modules["Code"] = code_pkg
    if "Code.Engines" not in sys.modules:
        eng_pkg = types.ModuleType("Code.Engines")
        eng_pkg.__path__ = []  # type: ignore[attr-defined]
        sys.modules["Code.Engines"] = eng_pkg
        setattr(sys.modules["Code"], "Engines", eng_pkg)
    if "Code.Engines.Engines" not in sys.modules:
        eng_mod = types.ModuleType("Code.Engines.Engines")
        sys.modules["Code.Engines.Engines"] = eng_mod
        setattr(sys.modules["Code.Engines"], "Engines", eng_mod)

    OpcionUCI.__module__ = "Code.Engines.Engines"
    OpcionUCI.__qualname__ = "OpcionUCI"
    setattr(sys.modules["Code.Engines.Engines"], "OpcionUCI", OpcionUCI)


class _LucasUnpickler(pickle.Unpickler):
    def find_class(self, module: str, name: str) -> Any:
        if module == "Code.Engines.Engines" and name == "OpcionUCI":
            _ensure_pickle_module_shim()
            return getattr(sys.modules["Code.Engines.Engines"], "OpcionUCI")
        return super().find_class(module, name)


def loads_lucas(data: bytes | memoryview) -> Any:
    """Unpickle a Lucas Chess blob safely without requiring PySide6/Code .pyc."""
    raw = bytes(data) if isinstance(data, memoryview) else data
    return _LucasUnpickler(io.BytesIO(raw)).load()


def dumps_lucas(obj: Any) -> bytes:
    """Pickle an object with protocol 4 compatible with Lucas Chess R6."""
    _ensure_pickle_module_shim()
    return pickle.dumps(obj, protocol=4)
