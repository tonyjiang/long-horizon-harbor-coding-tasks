"""GPU quota: how many GPUs of each type Plentiful may run at once.

The quota is our service limit with AWS. ``in_use`` counts GPUs held by
running jobs. A job reserves its GPUs before launch and releases them when it
ends, whatever the outcome.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from . import clock, events, gpu
from .db import transaction


class QuotaError(Exception):
    pass


@dataclass(frozen=True)
class Quota:
    gpu_type: str
    quota: int
    in_use: int
    updated_at: str

    @property
    def available(self) -> int:
        return self.quota - self.in_use


def _from_row(row: sqlite3.Row) -> Quota:
    return Quota(row["gpu_type"], row["quota"], row["in_use"], row["updated_at"])


def get(conn, gpu_type: str) -> Quota:
    gpu.get(gpu_type)
    row = conn.execute("SELECT * FROM gpu_quota WHERE gpu_type = ?", (gpu_type,)).fetchone()
    if row is None:
        return Quota(gpu_type, 0, 0, clock.now_iso())
    return _from_row(row)


def snapshot(conn) -> list[Quota]:
    return [get(conn, name) for name in gpu.names()]


def available(conn, gpu_type: str) -> int:
    return get(conn, gpu_type).available


def set_quota(conn, gpu_type: str, quota: int) -> Quota:
    gpu.get(gpu_type)
    if quota < 0:
        raise QuotaError("quota cannot be negative")
    with transaction(conn):
        current = get(conn, gpu_type)
        if quota < current.in_use:
            raise QuotaError(
                f"cannot set {gpu_type} quota to {quota}: {current.in_use} in use"
            )
        conn.execute(
            "INSERT INTO gpu_quota (gpu_type, quota, in_use, updated_at)"
            " VALUES (?, ?, 0, ?)"
            " ON CONFLICT (gpu_type) DO UPDATE SET quota = excluded.quota,"
            " updated_at = excluded.updated_at",
            (gpu_type, quota, clock.now_iso()),
        )
        events.emit(
            conn,
            "quota.changed",
            {"gpu_type": gpu_type, "old": current.quota, "new": quota},
        )
    return get(conn, gpu_type)


def reserve(conn, gpu_type: str, count: int) -> bool:
    """Take ``count`` GPUs if they are free. Returns False if they are not."""
    if count < 1:
        raise QuotaError("count must be at least 1")
    with transaction(conn):
        cursor = conn.execute(
            "UPDATE gpu_quota SET in_use = in_use + ?, updated_at = ?"
            " WHERE gpu_type = ? AND in_use + ? <= quota",
            (count, clock.now_iso(), gpu_type, count),
        )
    return cursor.rowcount == 1


def release(conn, gpu_type: str, count: int) -> None:
    """Give back ``count`` GPUs. Releasing more than is held is a bug."""
    if count < 1:
        raise QuotaError("count must be at least 1")
    with transaction(conn):
        cursor = conn.execute(
            "UPDATE gpu_quota SET in_use = in_use - ?, updated_at = ?"
            " WHERE gpu_type = ? AND in_use >= ?",
            (count, clock.now_iso(), gpu_type, count),
        )
        if cursor.rowcount != 1:
            raise QuotaError(f"cannot release {count} {gpu_type}: not that many in use")
