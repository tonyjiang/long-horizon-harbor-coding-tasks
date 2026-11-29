"""Evaluations: what customers order.

A customer asks for N trials of a suite against their model. The evaluation
is cut into shards, and each shard runs as one GPU job. Workers report how
many of a shard's trials passed when its job finishes.

    queued ──> running ──> completed   every shard delivered its trials
                      ├──> partial     some shards delivered, some failed for good
                      ├──> failed      no shard delivered anything
                      └──> cancelled   stopped by the customer or an operator

A shard whose job dies for an infrastructure reason (see ``RETRYABLE``) is
re-queued as a fresh job, up to ``MAX_SHARD_ATTEMPTS`` jobs in total. Any
other failure is final for that shard; the remaining shards carry on.

Customers pay for completed trials only (``trials_completed``), whatever the
final status. The GPU time of every job, including lost and retried ones, is
our own cost.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from . import accounts, clock, events, jobs, suites
from .db import transaction
from .providers.aws import AwsClient

QUEUED = "queued"
RUNNING = "running"
COMPLETED = "completed"
PARTIAL = "partial"
FAILED = "failed"
CANCELLED = "cancelled"

TERMINAL = (COMPLETED, PARTIAL, FAILED, CANCELLED)
STATUSES = (QUEUED, RUNNING) + TERMINAL

SHARD_PENDING = "pending"
SHARD_RUNNING = "running"
SHARD_SUCCEEDED = "succeeded"
SHARD_FAILED = "failed"
SHARD_CANCELLED = "cancelled"
SHARD_OPEN = (SHARD_PENDING, SHARD_RUNNING)

MAX_TRIALS = 5000
MAX_SHARD_ATTEMPTS = 3
RETRYABLE = ("instance_lost", "launch_failed")


class EvaluationError(ValueError):
    pass


class EvaluationNotFound(LookupError):
    pass


@dataclass(frozen=True)
class Evaluation:
    id: int
    account_id: int
    suite_slug: str
    model_name: str
    trials_requested: int
    priority: int
    status: str
    trials_completed: int
    trials_passed: int
    submitted_at: str
    started_at: str | None
    finished_at: str | None

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL

    @property
    def score(self) -> float | None:
        """Pass rate over completed trials, or None before any trial completes."""
        if self.trials_completed == 0:
            return None
        return self.trials_passed / self.trials_completed

    @property
    def progress(self) -> float:
        return self.trials_completed / self.trials_requested


@dataclass(frozen=True)
class Shard:
    id: int
    evaluation_id: int
    shard_index: int
    trials: int
    status: str
    attempts: int
    trials_completed: int
    trials_passed: int
    failure_reason: str | None
    finished_at: str | None


def _evaluation(row: sqlite3.Row) -> Evaluation:
    return Evaluation(**{key: row[key] for key in row.keys()})


def _shard(row: sqlite3.Row) -> Shard:
    return Shard(**{key: row[key] for key in row.keys()})


# -- reads ------------------------------------------------------------------


def get(conn, evaluation_id: int) -> Evaluation:
    row = conn.execute("SELECT * FROM evaluations WHERE id = ?", (evaluation_id,)).fetchone()
    if row is None:
        raise EvaluationNotFound(f"no evaluation with id {evaluation_id}")
    return _evaluation(row)


def list_evaluations(
    conn, account_id: int | None = None, status: str | None = None, limit: int = 200
) -> list[Evaluation]:
    clauses, params = [], []
    if account_id is not None:
        clauses.append("account_id = ?")
        params.append(account_id)
    if status is not None:
        if status not in STATUSES:
            raise EvaluationError(f"unknown status: {status!r}")
        clauses.append("status = ?")
        params.append(status)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM evaluations{where} ORDER BY id DESC LIMIT ?", (*params, limit)
    ).fetchall()
    return [_evaluation(r) for r in rows]


def shards(conn, evaluation_id: int) -> list[Shard]:
    rows = conn.execute(
        "SELECT * FROM evaluation_shards WHERE evaluation_id = ? ORDER BY shard_index",
        (evaluation_id,),
    ).fetchall()
    return [_shard(r) for r in rows]


def get_shard(conn, shard_id: int) -> Shard:
    row = conn.execute("SELECT * FROM evaluation_shards WHERE id = ?", (shard_id,)).fetchone()
    if row is None:
        raise EvaluationNotFound(f"no shard with id {shard_id}")
    return _shard(row)


def jobs_for(conn, evaluation_id: int) -> list[jobs.Job]:
    """Every job that ever ran for this evaluation, retries included."""
    rows = conn.execute(
        "SELECT id FROM jobs WHERE evaluation_id = ? ORDER BY id", (evaluation_id,)
    ).fetchall()
    return [jobs.get(conn, r["id"]) for r in rows]


def current_job(conn, shard_id: int) -> jobs.Job | None:
    row = conn.execute(
        "SELECT id FROM jobs WHERE shard_id = ? ORDER BY id DESC LIMIT 1", (shard_id,)
    ).fetchone()
    return jobs.get(conn, row["id"]) if row else None


def gpu_seconds(conn, evaluation_id: int) -> int:
    """GPU-seconds spent on this evaluation across all of its jobs."""
    row = conn.execute(
        "SELECT COALESCE(SUM(u.gpu_seconds), 0) AS total FROM usage_records u"
        " JOIN jobs j ON j.id = u.job_id WHERE j.evaluation_id = ?",
        (evaluation_id,),
    ).fetchone()
    return row["total"]


# -- submit -----------------------------------------------------------------


def submit(
    conn,
    account_id: int,
    suite_slug: str,
    model_name: str,
    trials: int,
    priority: int = 0,
) -> Evaluation:
    account = accounts.get(conn, account_id)
    if not account.is_active:
        raise EvaluationError(f"account {account.name!r} is suspended")
    suite = suites.get(conn, suite_slug)
    if not suite.active:
        raise EvaluationError(f"suite {suite_slug!r} is retired")
    model_name = (model_name or "").strip()
    if not model_name:
        raise EvaluationError("model_name is required")
    if not 1 <= trials <= MAX_TRIALS:
        raise EvaluationError(f"trials must be between 1 and {MAX_TRIALS}")

    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO evaluations (account_id, suite_slug, model_name,"
            " trials_requested, priority, status, submitted_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (account_id, suite_slug, model_name, trials, priority, QUEUED, clock.now_iso()),
        )
        evaluation = get(conn, cursor.lastrowid)
        for index, size in enumerate(suite.shards_for(trials)):
            shard_id = conn.execute(
                "INSERT INTO evaluation_shards (evaluation_id, shard_index, trials)"
                " VALUES (?, ?, ?)",
                (evaluation.id, index, size),
            ).lastrowid
            _queue_job(conn, evaluation, suite, get_shard(conn, shard_id))
        events.emit(
            conn,
            "evaluation.submitted",
            {
                "evaluation_id": evaluation.id,
                "account_id": account_id,
                "suite": suite_slug,
                "trials": trials,
            },
        )
    return evaluation


def _queue_job(conn, evaluation: Evaluation, suite: suites.Suite, shard: Shard) -> jobs.Job:
    job = jobs.submit(
        conn,
        evaluation.account_id,
        f"eval-{evaluation.id}-shard-{shard.shard_index}",
        suite.gpu_type,
        suite.gpus_per_shard,
        priority=evaluation.priority,
        max_runtime_s=suite.shard_runtime_s,
    )
    conn.execute(
        "UPDATE jobs SET evaluation_id = ?, shard_id = ? WHERE id = ?",
        (evaluation.id, shard.id, job.id),
    )
    return jobs.get(conn, job.id)


# -- results ----------------------------------------------------------------


def report_shard(conn, job_id: int, trials_passed: int, aws: AwsClient) -> Evaluation:
    """A worker reports that a shard's job finished all of its trials."""
    with transaction(conn):
        job = jobs.get(conn, job_id)
        if job.shard_id is None:
            raise EvaluationError(f"job {job_id} does not belong to an evaluation")
        shard = get_shard(conn, job.shard_id)
        if shard.status not in SHARD_OPEN:
            raise EvaluationError(f"shard {shard.id} is already {shard.status}")
        if not 0 <= trials_passed <= shard.trials:
            raise EvaluationError(
                f"trials_passed must be between 0 and {shard.trials} for this shard"
            )
        jobs.complete(conn, job_id, aws)
        conn.execute(
            "UPDATE evaluation_shards SET status = ?, trials_completed = trials,"
            " trials_passed = ?, finished_at = ? WHERE id = ?",
            (SHARD_SUCCEEDED, trials_passed, clock.now_iso(), shard.id),
        )
        return _settle(conn, shard.evaluation_id)


# -- upkeep -----------------------------------------------------------------


def advance(conn, aws: AwsClient) -> dict[str, list[int]]:
    """Bring every open evaluation in line with the state of its jobs.

    Called by the scheduler. Re-queues shards whose job died for a retryable
    reason, closes shards whose job ended any other way, and settles
    evaluations that have started or finished.
    """
    outcome: dict[str, list[int]] = {"retried": [], "failed": [], "settled": []}
    with transaction(conn):
        open_shards = conn.execute(
            "SELECT s.* FROM evaluation_shards s"
            " JOIN evaluations e ON e.id = s.evaluation_id"
            " WHERE s.status IN (?, ?) ORDER BY s.id",
            SHARD_OPEN,
        ).fetchall()
        for row in open_shards:
            shard = _shard(row)
            job = current_job(conn, shard.id)
            if job is None or job.status == jobs.PENDING:
                continue
            if job.status == jobs.RUNNING:
                if shard.status == SHARD_PENDING:
                    conn.execute(
                        "UPDATE evaluation_shards SET status = ? WHERE id = ?",
                        (SHARD_RUNNING, shard.id),
                    )
                continue
            if _retry(conn, shard, job):
                outcome["retried"].append(shard.id)
            else:
                reason = job.failure_reason or (
                    "no_result" if job.status == jobs.SUCCEEDED else "job_cancelled"
                )
                _close_shard(conn, shard, SHARD_FAILED, reason)
                outcome["failed"].append(shard.id)

        unsettled = conn.execute(
            "SELECT id FROM evaluations WHERE status IN (?, ?) ORDER BY id",
            (QUEUED, RUNNING),
        ).fetchall()
        for row in unsettled:
            before = get(conn, row["id"])
            after = _settle(conn, before.id)
            if after.status != before.status:
                outcome["settled"].append(after.id)
    return outcome


def _retry(conn, shard: Shard, job: jobs.Job) -> bool:
    if job.status != jobs.FAILED or job.failure_reason not in RETRYABLE:
        return False
    if shard.attempts >= MAX_SHARD_ATTEMPTS:
        return False
    evaluation = get(conn, shard.evaluation_id)
    suite = suites.get(conn, evaluation.suite_slug)
    try:
        replacement = _queue_job(conn, evaluation, suite, shard)
    except jobs.JobError:
        return False
    conn.execute(
        "UPDATE evaluation_shards SET status = ?, attempts = attempts + 1 WHERE id = ?",
        (SHARD_PENDING, shard.id),
    )
    events.emit(
        conn,
        "evaluation.shard_retried",
        {
            "evaluation_id": evaluation.id,
            "shard_id": shard.id,
            "lost_job_id": job.id,
            "job_id": replacement.id,
            "reason": job.failure_reason,
        },
    )
    return True


def _close_shard(conn, shard: Shard, status: str, reason: str | None) -> None:
    conn.execute(
        "UPDATE evaluation_shards SET status = ?, failure_reason = ?, finished_at = ?"
        " WHERE id = ?",
        (status, reason, clock.now_iso(), shard.id),
    )


def _settle(conn, evaluation_id: int) -> Evaluation:
    """Recompute an evaluation's totals and status from its shards."""
    evaluation = get(conn, evaluation_id)
    if evaluation.is_terminal:
        return evaluation
    totals = conn.execute(
        "SELECT COALESCE(SUM(trials_completed), 0) AS completed,"
        " COALESCE(SUM(trials_passed), 0) AS passed,"
        " SUM(status IN ('pending', 'running')) AS open,"
        " SUM(status = 'succeeded') AS succeeded"
        " FROM evaluation_shards WHERE evaluation_id = ?",
        (evaluation_id,),
    ).fetchone()
    first_start = conn.execute(
        "SELECT MIN(started_at) AS at FROM jobs WHERE evaluation_id = ?", (evaluation_id,)
    ).fetchone()["at"]
    conn.execute(
        "UPDATE evaluations SET trials_completed = ?, trials_passed = ?, started_at = ?"
        " WHERE id = ?",
        (totals["completed"], totals["passed"], first_start, evaluation_id),
    )
    payload = {"evaluation_id": evaluation_id, "account_id": evaluation.account_id}

    if evaluation.status == QUEUED and first_start is not None:
        conn.execute(
            "UPDATE evaluations SET status = ? WHERE id = ?", (RUNNING, evaluation_id)
        )
        events.emit(conn, "evaluation.started", payload)

    if totals["open"] == 0:
        shard_count = conn.execute(
            "SELECT COUNT(*) AS n FROM evaluation_shards WHERE evaluation_id = ?",
            (evaluation_id,),
        ).fetchone()["n"]
        if totals["succeeded"] == shard_count:
            status = COMPLETED
        elif totals["succeeded"]:
            status = PARTIAL
        else:
            status = FAILED
        conn.execute(
            "UPDATE evaluations SET status = ?, finished_at = ? WHERE id = ?",
            (status, clock.now_iso(), evaluation_id),
        )
        events.emit(
            conn,
            f"evaluation.{status}",
            dict(
                payload,
                trials_completed=totals["completed"],
                trials_passed=totals["passed"],
            ),
        )
    return get(conn, evaluation_id)


# -- cancel -----------------------------------------------------------------


def cancel(conn, evaluation_id: int, aws: AwsClient) -> Evaluation:
    """Stop an evaluation. Shards that already delivered stay delivered."""
    with transaction(conn):
        evaluation = get(conn, evaluation_id)
        if evaluation.is_terminal:
            raise EvaluationError(f"evaluation {evaluation_id} already {evaluation.status}")
        for shard in shards(conn, evaluation_id):
            if shard.status not in SHARD_OPEN:
                continue
            job = current_job(conn, shard.id)
            if job is not None and not job.is_terminal:
                jobs.cancel(conn, job.id, aws)
            _close_shard(conn, shard, SHARD_CANCELLED, None)
        totals = conn.execute(
            "SELECT COALESCE(SUM(trials_completed), 0) AS completed,"
            " COALESCE(SUM(trials_passed), 0) AS passed"
            " FROM evaluation_shards WHERE evaluation_id = ?",
            (evaluation_id,),
        ).fetchone()
        conn.execute(
            "UPDATE evaluations SET status = ?, finished_at = ?, trials_completed = ?,"
            " trials_passed = ? WHERE id = ?",
            (CANCELLED, clock.now_iso(), totals["completed"], totals["passed"], evaluation_id),
        )
        events.emit(
            conn,
            "evaluation.cancelled",
            {
                "evaluation_id": evaluation_id,
                "account_id": evaluation.account_id,
                "trials_completed": totals["completed"],
            },
        )
        return get(conn, evaluation_id)
