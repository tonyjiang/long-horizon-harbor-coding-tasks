"""SQLite access.

One connection per process is the norm. Every function that writes takes the
connection as its first argument and wraps its work in ``transaction(conn)``.
Transactions nest: only the outermost block commits or rolls back.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from . import config


class Connection(sqlite3.Connection):
    """sqlite3 connection that tracks how deeply transactions are nested."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tx_depth = 0


def connect(path: str | Path | None = None) -> Connection:
    db_path = Path(path) if path else config.load().db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), factory=Connection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def transaction(conn: Connection) -> Iterator[Connection]:
    conn.tx_depth += 1
    try:
        yield conn
    except BaseException:
        conn.tx_depth -= 1
        if conn.tx_depth == 0:
            conn.rollback()
        raise
    else:
        conn.tx_depth -= 1
        if conn.tx_depth == 0:
            conn.commit()


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def relation_exists(conn: sqlite3.Connection, name: str) -> bool:
    """A table or a view. Reports may read either."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?", (name,)
    ).fetchone()
    return row is not None


def columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]
