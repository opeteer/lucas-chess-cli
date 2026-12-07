"""SQLite storage helpers compatible with Code.SQL.UtilSQL."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from .pickle_compat import dumps_lucas, loads_lucas


def _connect(path_db: str | Path, readonly: bool = False, timeout: float = 15.0) -> sqlite3.Connection:
    p = Path(path_db)
    if readonly:
        return sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=timeout)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=timeout)
    conn.execute("PRAGMA page_size = 4096")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def list_tables(path_db: str | Path) -> list[str]:
    p = Path(path_db)
    if not p.is_file():
        return []
    conn = _connect(p, readonly=True)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        return [r[0] for r in rows]
    finally:
        conn.close()


def remove_table(path_db: str | Path, table: str) -> None:
    conn = _connect(path_db, readonly=False)
    try:
        conn.execute(f'DROP TABLE IF EXISTS "{table}"')
        conn.commit()
    finally:
        conn.close()


def integrity_check(path_db: str | Path) -> str:
    conn = _connect(path_db, readonly=True)
    try:
        return str(conn.execute("PRAGMA integrity_check").fetchone()[0])
    finally:
        conn.close()


class DictSQL:
    """Compatible with UtilSQL.DictSQL / DictObjSQL / DictRawSQL (KEY, VALUE BLOB)."""

    def __init__(self, path_db: str | Path, tabla: str = "Data", readonly: bool = False):
        self.path_db = Path(path_db)
        self.tabla = tabla
        self.readonly = readonly
        self.conn = _connect(self.path_db, readonly=readonly)
        if not readonly:
            self.conn.execute(
                f'CREATE TABLE IF NOT EXISTS "{self.tabla}" ( KEY TEXT PRIMARY KEY, VALUE BLOB );'
            )
            self.conn.commit()

    def _table_exists(self) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
            (self.tabla,),
        ).fetchone()
        return row is not None

    def keys(self) -> list[str]:
        if self.readonly and not self._table_exists():
            return []
        return [r[0] for r in self.conn.execute(f'SELECT KEY FROM "{self.tabla}"').fetchall()]

    def __len__(self) -> int:
        if self.readonly and not self._table_exists():
            return 0
        return int(self.conn.execute(f'SELECT COUNT(*) FROM "{self.tabla}"').fetchone()[0])

    def __contains__(self, key: str) -> bool:
        if self.readonly and not self._table_exists():
            return False
        row = self.conn.execute(
            f'SELECT 1 FROM "{self.tabla}" WHERE KEY = ? LIMIT 1', (str(key),)
        ).fetchone()
        return row is not None

    def get(self, key: str, default: Any = None) -> Any:
        if self.readonly and not self._table_exists():
            return default
        row = self.conn.execute(
            f'SELECT VALUE FROM "{self.tabla}" WHERE KEY = ?', (str(key),)
        ).fetchone()
        if row is None:
            return default
        return loads_lucas(row[0])

    def __getitem__(self, key: str) -> Any:
        val = self.get(key, None)
        if val is None and key not in self:
            raise KeyError(key)
        return val

    def __setitem__(self, key: str, value: Any) -> None:
        self.set(key, value, commit=True)

    def set(self, key: str, value: Any, commit: bool = True) -> None:
        if self.readonly:
            raise RuntimeError("DictSQL opened in readonly mode")
        blob = sqlite3.Binary(dumps_lucas(value))
        self.conn.execute(
            f'INSERT OR REPLACE INTO "{self.tabla}" (KEY, VALUE) VALUES (?, ?)',
            (str(key), blob),
        )
        if commit:
            self.conn.commit()

    def __delitem__(self, key: str) -> None:
        if self.readonly:
            raise RuntimeError("DictSQL opened in readonly mode")
        self.conn.execute(f'DELETE FROM "{self.tabla}" WHERE KEY = ?', (str(key),))
        self.conn.commit()

    def as_dictionary(self) -> dict[str, Any]:
        if self.readonly and not self._table_exists():
            return {}
        rows = self.conn.execute(f'SELECT KEY, VALUE FROM "{self.tabla}"').fetchall()
        return {k: loads_lucas(v) for k, v in rows}

    def commit(self) -> None:
        if not self.readonly:
            self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "DictSQL":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


class ListSQL:
    """Compatible with UtilSQL.ListSQL / ListObjSQL (DATO BLOB ordered by ROWID)."""

    def __init__(self, path_db: str | Path, tabla: str = "datos", readonly: bool = False):
        self.path_db = Path(path_db)
        self.tabla = tabla
        self.readonly = readonly
        self.conn = _connect(self.path_db, readonly=readonly)
        if not readonly:
            self.conn.execute(
                f'CREATE TABLE IF NOT EXISTS "{self.tabla}" ( DATO BLOB );'
            )
            self.conn.commit()

    def _table_exists(self) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
            (self.tabla,),
        ).fetchone()
        return row is not None

    def rowids(self) -> list[int]:
        if self.readonly and not self._table_exists():
            return []
        return [
            r[0]
            for r in self.conn.execute(
                f'SELECT ROWID FROM "{self.tabla}" ORDER BY ROWID ASC'
            ).fetchall()
        ]

    def __len__(self) -> int:
        if self.readonly and not self._table_exists():
            return 0
        return int(self.conn.execute(f'SELECT COUNT(*) FROM "{self.tabla}"').fetchone()[0])

    def get_by_rowid(self, rowid: int) -> Any:
        row = self.conn.execute(
            f'SELECT DATO FROM "{self.tabla}" WHERE ROWID = ?', (rowid,)
        ).fetchone()
        if row is None:
            return None
        return loads_lucas(row[0])

    def get_all(self) -> list[tuple[int, Any]]:
        if self.readonly and not self._table_exists():
            return []
        rows = self.conn.execute(
            f'SELECT ROWID, DATO FROM "{self.tabla}" ORDER BY ROWID ASC'
        ).fetchall()
        return [(rowid, loads_lucas(blob)) for rowid, blob in rows]

    def append(self, value: Any, commit: bool = True) -> int:
        if self.readonly:
            raise RuntimeError("ListSQL opened in readonly mode")
        blob = sqlite3.Binary(dumps_lucas(value))
        cur = self.conn.execute(
            f'INSERT INTO "{self.tabla}" ( DATO ) VALUES ( ? )', (blob,)
        )
        if commit:
            self.conn.commit()
        return int(cur.lastrowid)

    def update_by_rowid(self, rowid: int, value: Any, commit: bool = True) -> None:
        if self.readonly:
            raise RuntimeError("ListSQL opened in readonly mode")
        blob = sqlite3.Binary(dumps_lucas(value))
        self.conn.execute(
            f'UPDATE "{self.tabla}" SET DATO = ? WHERE ROWID = ?', (blob, rowid)
        )
        if commit:
            self.conn.commit()

    def delete_by_rowid(self, rowid: int, commit: bool = True) -> None:
        if self.readonly:
            raise RuntimeError("ListSQL opened in readonly mode")
        self.conn.execute(f'DELETE FROM "{self.tabla}" WHERE ROWID = ?', (rowid,))
        if commit:
            self.conn.commit()

    def delete_all(self, commit: bool = True) -> None:
        if self.readonly:
            raise RuntimeError("ListSQL opened in readonly mode")
        self.conn.execute(f'DELETE FROM "{self.tabla}"')
        if commit:
            self.conn.commit()

    def commit(self) -> None:
        if not self.readonly:
            self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "ListSQL":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


class DictTextSQL:
    """Compatible with UtilSQL.DictTextSQL (KEY TEXT PRIMARY KEY, VALUE TEXT)."""

    def __init__(self, path_db: str | Path, tabla: str = "DataText", readonly: bool = True):
        self.path_db = Path(path_db)
        self.tabla = tabla
        self.readonly = readonly
        self.conn = _connect(self.path_db, readonly=readonly)

    def as_dictionary(self) -> dict[str, str]:
        row = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
            (self.tabla,),
        ).fetchone()
        if row is None:
            return {}
        return dict(self.conn.execute(f'SELECT KEY, VALUE FROM "{self.tabla}"').fetchall())

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "DictTextSQL":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()
