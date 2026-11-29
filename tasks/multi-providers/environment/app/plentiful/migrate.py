"""Schema migrations.

Each file in ``plentiful/migrations`` is named ``NNNN_description.py`` and
defines ``up(conn)`` and ``down(conn)``. Applied versions are recorded in the
``schema_migrations`` table. Every migration runs in its own transaction.
"""

from __future__ import annotations

import importlib
import pkgutil
import sqlite3
from dataclasses import dataclass
from types import ModuleType

from . import clock

PACKAGE = "plentiful.migrations"


@dataclass(frozen=True)
class Migration:
    version: str
    name: str
    module: ModuleType


def discover() -> list[Migration]:
    package = importlib.import_module(PACKAGE)
    found = []
    for info in pkgutil.iter_modules(package.__path__):
        if not info.name[:4].isdigit():
            continue
        module = importlib.import_module(f"{PACKAGE}.{info.name}")
        found.append(Migration(info.name[:4], info.name, module))
    return sorted(found, key=lambda m: m.version)


def _ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version TEXT PRIMARY KEY,"
        " name TEXT NOT NULL,"
        " applied_at TEXT NOT NULL)"
    )
    conn.commit()


def applied(conn: sqlite3.Connection) -> list[str]:
    _ensure_table(conn)
    rows = conn.execute("SELECT version FROM schema_migrations ORDER BY version")
    return [r[0] for r in rows]


def current(conn: sqlite3.Connection) -> str | None:
    versions = applied(conn)
    return versions[-1] if versions else None


def pending(conn: sqlite3.Connection) -> list[Migration]:
    done = set(applied(conn))
    return [m for m in discover() if m.version not in done]


def upgrade(conn: sqlite3.Connection, target: str | None = None) -> list[str]:
    """Apply pending migrations, up to and including ``target`` if given."""
    ran = []
    for migration in pending(conn):
        if target is not None and migration.version > target:
            break
        conn.execute("BEGIN")
        try:
            migration.module.up(conn)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at)"
                " VALUES (?, ?, ?)",
                (migration.version, migration.name, clock.now_iso()),
            )
        except BaseException:
            conn.rollback()
            raise
        conn.commit()
        ran.append(migration.version)
    return ran


def downgrade(conn: sqlite3.Connection, steps: int = 1) -> list[str]:
    """Revert the most recent ``steps`` migrations, newest first."""
    by_version = {m.version: m for m in discover()}
    reverted = []
    for version in reversed(applied(conn)[-steps:] if steps > 0 else []):
        migration = by_version[version]
        conn.execute("BEGIN")
        try:
            migration.module.down(conn)
            conn.execute("DELETE FROM schema_migrations WHERE version = ?", (version,))
        except BaseException:
            conn.rollback()
            raise
        conn.commit()
        reverted.append(version)
    return reverted
