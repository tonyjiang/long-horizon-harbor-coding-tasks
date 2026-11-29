"""Usage records: one per job that actually ran, written when the job ends.

Usage is measured in GPU-seconds: the number of GPUs multiplied by the wall
time between start and end. Billing reads these records; nothing else writes
them.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from . import clock, gpu


@dataclass(frozen=True)
class UsageRecord:
    id: int
    job_id: int
    account_id: int
    gpu_type: str
    gpu_count: int
    instance_type: str
    started_at: str
    ended_at: str
    gpu_seconds: int

    @property
    def gpu_hours(self) -> float:
        return self.gpu_seconds / 3600


def _from_row(row: sqlite3.Row) -> UsageRecord:
    return UsageRecord(**{key: row[key] for key in row.keys()})


def record(conn, job, ended_at: str) -> UsageRecord:
    """Write the usage record for a job that ran. The caller owns the transaction."""
    gpu_seconds = job.gpu_count * clock.seconds_between(job.started_at, ended_at)
    cursor = conn.execute(
        "INSERT INTO usage_records (job_id, account_id, gpu_type, gpu_count,"
        " instance_type, started_at, ended_at, gpu_seconds)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            job.id,
            job.account_id,
            job.gpu_type,
            job.gpu_count,
            gpu.instance_type_for(job.gpu_type),
            job.started_at,
            ended_at,
            gpu_seconds,
        ),
    )
    return get(conn, cursor.lastrowid)


def get(conn, record_id: int) -> UsageRecord:
    row = conn.execute("SELECT * FROM usage_records WHERE id = ?", (record_id,)).fetchone()
    if row is None:
        raise LookupError(f"no usage record with id {record_id}")
    return _from_row(row)


def for_job(conn, job_id: int) -> UsageRecord | None:
    row = conn.execute("SELECT * FROM usage_records WHERE job_id = ?", (job_id,)).fetchone()
    return _from_row(row) if row else None


def for_account(
    conn, account_id: int, start: str | None = None, end: str | None = None
) -> list[UsageRecord]:
    """Usage that ended in ``[start, end)``, oldest first."""
    sql = "SELECT * FROM usage_records WHERE account_id = ?"
    params: list = [account_id]
    if start is not None:
        sql += " AND ended_at >= ?"
        params.append(start)
    if end is not None:
        sql += " AND ended_at < ?"
        params.append(end)
    rows = conn.execute(sql + " ORDER BY ended_at, id", params).fetchall()
    return [_from_row(r) for r in rows]


def total_gpu_seconds(conn, account_id: int | None = None) -> dict[str, int]:
    sql = "SELECT gpu_type, SUM(gpu_seconds) AS total FROM usage_records"
    params: list = []
    if account_id is not None:
        sql += " WHERE account_id = ?"
        params.append(account_id)
    rows = conn.execute(sql + " GROUP BY gpu_type", params).fetchall()
    return {r["gpu_type"]: r["total"] for r in rows}
