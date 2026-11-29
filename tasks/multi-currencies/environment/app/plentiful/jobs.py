"""Job lifecycle.

    pending ──start──> running ──> succeeded | failed | cancelled
       └────────────cancel / launch gave up──> cancelled | failed

A job holds GPU quota from the moment it starts until the moment it ends.
Every way out of ``running`` goes through ``_finish``, which terminates the
instances, releases the quota and writes the usage record.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from . import accounts, clock, config, events, gpu, placement, quota, usage
from .db import transaction
from .providers.aws import AwsClient, AwsError

PENDING = "pending"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
CANCELLED = "cancelled"

TERMINAL = (SUCCEEDED, FAILED, CANCELLED)
STATUSES = (PENDING, RUNNING) + TERMINAL

MAX_GPUS_PER_JOB = 16
DEFAULT_MAX_RUNTIME_S = 6 * 3600
MAX_RUNTIME_LIMIT_S = 72 * 3600


class JobError(ValueError):
    pass


class JobNotFound(LookupError):
    pass


class InvalidTransition(JobError):
    pass


@dataclass(frozen=True)
class Job:
    id: int
    account_id: int
    name: str
    gpu_type: str
    gpu_count: int
    status: str
    priority: int
    max_runtime_s: int
    submitted_at: str
    started_at: str | None
    ended_at: str | None
    failure_reason: str | None
    start_attempts: int
    last_error: str | None
    aws_region: str | None
    aws_az: str | None
    evaluation_id: int | None = None
    shard_id: int | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL


def _from_row(row: sqlite3.Row) -> Job:
    return Job(**{key: row[key] for key in row.keys()})


# -- reads ------------------------------------------------------------------


def get(conn, job_id: int) -> Job:
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise JobNotFound(f"no job with id {job_id}")
    return _from_row(row)


def list_jobs(
    conn, account_id: int | None = None, status: str | None = None, limit: int = 200
) -> list[Job]:
    clauses, params = [], []
    if account_id is not None:
        clauses.append("account_id = ?")
        params.append(account_id)
    if status is not None:
        if status not in STATUSES:
            raise JobError(f"unknown status: {status!r}")
        clauses.append("status = ?")
        params.append(status)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM jobs{where} ORDER BY id DESC LIMIT ?", (*params, limit)
    ).fetchall()
    return [_from_row(r) for r in rows]


def pending_queue(conn) -> list[Job]:
    """Pending jobs in the order the scheduler should consider them."""
    rows = conn.execute(
        "SELECT * FROM jobs WHERE status = ? ORDER BY priority DESC, submitted_at, id",
        (PENDING,),
    ).fetchall()
    return [_from_row(r) for r in rows]


def instances(conn, job_id: int, active_only: bool = False) -> list[sqlite3.Row]:
    sql = "SELECT * FROM job_instances WHERE job_id = ?"
    if active_only:
        sql += " AND terminated_at IS NULL"
    return conn.execute(sql + " ORDER BY id", (job_id,)).fetchall()


# -- submit -----------------------------------------------------------------


def submit(
    conn,
    account_id: int,
    name: str,
    gpu_type: str,
    gpu_count: int,
    priority: int = 0,
    max_runtime_s: int = DEFAULT_MAX_RUNTIME_S,
) -> Job:
    account = accounts.get(conn, account_id)
    if not account.is_active:
        raise JobError(f"account {account.name!r} is suspended")
    name = (name or "").strip()
    if not name:
        raise JobError("job name is required")
    gpu.get(gpu_type)
    if not 1 <= gpu_count <= MAX_GPUS_PER_JOB:
        raise JobError(f"gpu_count must be between 1 and {MAX_GPUS_PER_JOB}")
    if not 60 <= max_runtime_s <= MAX_RUNTIME_LIMIT_S:
        raise JobError("max_runtime_s must be between 60 and 259200")
    if not -10 <= priority <= 10:
        raise JobError("priority must be between -10 and 10")
    fleet = quota.get(conn, gpu_type)
    if gpu_count > fleet.quota:
        raise JobError(
            f"job needs {gpu_count} {gpu_type} but the fleet quota is {fleet.quota}"
        )

    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO jobs (account_id, name, gpu_type, gpu_count, status,"
            " priority, max_runtime_s, submitted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                account_id,
                name,
                gpu_type,
                gpu_count,
                PENDING,
                priority,
                max_runtime_s,
                clock.now_iso(),
            ),
        )
        job = get(conn, cursor.lastrowid)
        events.emit(
            conn,
            "job.submitted",
            {
                "job_id": job.id,
                "account_id": account_id,
                "gpu_type": gpu_type,
                "gpu_count": gpu_count,
            },
        )
    return job


# -- start ------------------------------------------------------------------


def start(conn, job_id: int, aws: AwsClient) -> Job:
    """Try to start a pending job.

    Returns the job as it stands afterwards: ``running`` on success, still
    ``pending`` if quota or EC2 capacity was short, or ``failed`` once EC2 has
    refused it ``max_start_attempts`` times.
    """
    settings = config.load()
    with transaction(conn):
        job = get(conn, job_id)
        if job.status != PENDING:
            raise InvalidTransition(f"job {job_id} is {job.status}, not pending")
        if not quota.reserve(conn, job.gpu_type, job.gpu_count):
            return job

        az = placement.choose_az(conn, job.gpu_type, aws)
        instance_type = gpu.instance_type_for(job.gpu_type)
        try:
            launched = aws.run_instances(
                instance_type,
                job.gpu_count,
                az=az,
                tags={
                    "plentiful:job": str(job.id),
                    "plentiful:account": str(job.account_id),
                },
            )
        except AwsError as exc:
            quota.release(conn, job.gpu_type, job.gpu_count)
            return _launch_refused(conn, job, exc, settings.max_start_attempts)

        now = clock.now_iso()
        for instance in launched:
            conn.execute(
                "INSERT INTO job_instances (job_id, aws_instance_id, instance_type,"
                " az, launched_at) VALUES (?, ?, ?, ?, ?)",
                (job.id, instance["instance_id"], instance_type, az, now),
            )
            events.emit(
                conn,
                "aws.instance.launched",
                {"job_id": job.id, "instance_id": instance["instance_id"], "az": az},
            )
        conn.execute(
            "UPDATE jobs SET status = ?, started_at = ?, aws_region = ?, aws_az = ?,"
            " last_error = NULL WHERE id = ?",
            (RUNNING, now, aws.region, az, job.id),
        )
        events.emit(
            conn,
            "job.started",
            {"job_id": job.id, "account_id": job.account_id, "az": az},
        )
        return get(conn, job.id)


def _launch_refused(conn, job: Job, exc: AwsError, max_attempts: int) -> Job:
    attempts = job.start_attempts + 1
    if attempts >= max_attempts:
        conn.execute(
            "UPDATE jobs SET status = ?, ended_at = ?, failure_reason = ?,"
            " start_attempts = ?, last_error = ? WHERE id = ?",
            (FAILED, clock.now_iso(), "launch_failed", attempts, str(exc), job.id),
        )
        events.emit(
            conn,
            "job.failed",
            {
                "job_id": job.id,
                "account_id": job.account_id,
                "reason": "launch_failed",
            },
        )
    else:
        conn.execute(
            "UPDATE jobs SET start_attempts = ?, last_error = ? WHERE id = ?",
            (attempts, str(exc), job.id),
        )
        events.emit(
            conn,
            "job.start_deferred",
            {"job_id": job.id, "attempt": attempts, "error": exc.code},
        )
    return get(conn, job.id)


# -- finish -----------------------------------------------------------------


def complete(conn, job_id: int, aws: AwsClient) -> Job:
    return _finish(conn, job_id, SUCCEEDED, None, aws, require_running=True)


def fail(conn, job_id: int, reason: str, aws: AwsClient) -> Job:
    return _finish(conn, job_id, FAILED, reason, aws, require_running=True)


def cancel(conn, job_id: int, aws: AwsClient) -> Job:
    return _finish(conn, job_id, CANCELLED, None, aws, require_running=False)


def _finish(
    conn,
    job_id: int,
    status: str,
    reason: str | None,
    aws: AwsClient,
    require_running: bool,
) -> Job:
    with transaction(conn):
        job = get(conn, job_id)
        if job.is_terminal:
            raise InvalidTransition(f"job {job_id} already {job.status}")
        if require_running and job.status != RUNNING:
            raise InvalidTransition(f"job {job_id} is {job.status}, not running")

        now = clock.now_iso()
        if job.status == RUNNING:
            _teardown(conn, job, aws, now)
            quota.release(conn, job.gpu_type, job.gpu_count)
            usage.record(conn, job, now)

        conn.execute(
            "UPDATE jobs SET status = ?, ended_at = ?, failure_reason = ? WHERE id = ?",
            (status, now, reason, job.id),
        )
        payload = {"job_id": job.id, "account_id": job.account_id}
        if reason:
            payload["reason"] = reason
        events.emit(conn, f"job.{status}", payload)
        return get(conn, job.id)


def _teardown(conn, job: Job, aws: AwsClient, now: str) -> None:
    active = instances(conn, job.id, active_only=True)
    ids = [row["aws_instance_id"] for row in active]
    if not ids:
        return
    try:
        aws.terminate_instances(ids)
    except AwsError as exc:
        # The instance is gone on the AWS side. Our books must still close.
        if exc.code != "InvalidInstanceID.NotFound":
            raise
    conn.execute(
        "UPDATE job_instances SET terminated_at = ?"
        " WHERE job_id = ? AND terminated_at IS NULL",
        (now, job.id),
    )
    for instance_id in ids:
        events.emit(
            conn,
            "aws.instance.terminated",
            {"job_id": job.id, "instance_id": instance_id},
        )
