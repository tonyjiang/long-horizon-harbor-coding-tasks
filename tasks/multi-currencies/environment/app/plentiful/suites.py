"""Evaluation suites: the catalog of what Plentiful sells.

A suite is a fixed set of tasks that a customer's model is run against. Each
run of one task is a trial. Trials are executed in shards: one shard is one
GPU job that works through ``trials_per_shard`` trials.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from . import clock, gpu
from .db import transaction

_SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


class SuiteError(ValueError):
    pass


class SuiteNotFound(LookupError):
    pass


@dataclass(frozen=True)
class Suite:
    slug: str
    name: str
    description: str
    gpu_type: str
    gpus_per_shard: int
    trials_per_shard: int
    shard_runtime_s: int
    active: bool
    created_at: str

    def shards_for(self, trials: int) -> list[int]:
        """Split ``trials`` into shard sizes; the last shard takes the remainder."""
        full, rest = divmod(trials, self.trials_per_shard)
        return [self.trials_per_shard] * full + ([rest] if rest else [])


def _from_row(row: sqlite3.Row) -> Suite:
    data = {key: row[key] for key in row.keys()}
    data["active"] = bool(data["active"])
    return Suite(**data)


def create(
    conn,
    slug: str,
    name: str,
    gpu_type: str,
    gpus_per_shard: int,
    trials_per_shard: int,
    shard_runtime_s: int,
    description: str = "",
) -> Suite:
    if not _SLUG_RE.match(slug or ""):
        raise SuiteError(f"invalid suite slug: {slug!r}")
    if not (name or "").strip():
        raise SuiteError("suite name is required")
    gpu.get(gpu_type)
    if not 1 <= gpus_per_shard <= 16:
        raise SuiteError("gpus_per_shard must be between 1 and 16")
    if not 1 <= trials_per_shard <= 500:
        raise SuiteError("trials_per_shard must be between 1 and 500")
    if not 60 <= shard_runtime_s <= 72 * 3600:
        raise SuiteError("shard_runtime_s must be between 60 and 259200")
    with transaction(conn):
        if conn.execute("SELECT 1 FROM eval_suites WHERE slug = ?", (slug,)).fetchone():
            raise SuiteError(f"suite already exists: {slug!r}")
        conn.execute(
            "INSERT INTO eval_suites (slug, name, description, gpu_type, gpus_per_shard,"
            " trials_per_shard, shard_runtime_s, active, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)",
            (
                slug,
                name.strip(),
                description.strip(),
                gpu_type,
                gpus_per_shard,
                trials_per_shard,
                shard_runtime_s,
                clock.now_iso(),
            ),
        )
    return get(conn, slug)


def get(conn, slug: str) -> Suite:
    row = conn.execute("SELECT * FROM eval_suites WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        raise SuiteNotFound(f"no evaluation suite called {slug!r}")
    return _from_row(row)


def list_all(conn, active_only: bool = False) -> list[Suite]:
    sql = "SELECT * FROM eval_suites"
    if active_only:
        sql += " WHERE active = 1"
    return [_from_row(r) for r in conn.execute(sql + " ORDER BY slug").fetchall()]


def set_active(conn, slug: str, active: bool) -> Suite:
    """Retire or restore a suite. Evaluations already submitted are unaffected."""
    with transaction(conn):
        get(conn, slug)
        conn.execute("UPDATE eval_suites SET active = ? WHERE slug = ?", (int(active), slug))
    return get(conn, slug)
