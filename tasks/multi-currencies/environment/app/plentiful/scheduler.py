"""The scheduler. One call to ``tick`` does a full pass:

1. Reconcile: fail running jobs whose instances AWS has taken away.
2. Enforce time limits: fail running jobs that have exceeded ``max_runtime_s``.
3. Advance evaluations: re-queue shards whose job was lost, close finished ones.
4. Start pending jobs, highest priority first, oldest first within a priority.
5. Mark evaluations whose first shard just started as running.

Queueing rule: within one GPU type the queue is strict. If the job at the
front cannot start, no later job of that GPU type starts in this pass, even
if it is small enough to fit. This stops big jobs from starving. Jobs of other
GPU types are not held up.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import clock, evaluations, events, jobs, quota
from .providers.aws import AwsClient, AwsError


@dataclass
class TickResult:
    started: list[int] = field(default_factory=list)
    deferred: list[int] = field(default_factory=list)
    failed_to_launch: list[int] = field(default_factory=list)
    timed_out: list[int] = field(default_factory=list)
    lost: list[int] = field(default_factory=list)

    def as_dict(self) -> dict[str, list[int]]:
        return dict(self.__dict__)


def reconcile(conn, aws: AwsClient) -> list[int]:
    """Fail every running job that has lost an instance. Returns their ids."""
    lost = []
    for job in jobs.list_jobs(conn, status=jobs.RUNNING, limit=10_000):
        ids = [r["aws_instance_id"] for r in jobs.instances(conn, job.id, active_only=True)]
        try:
            described = aws.describe_instances(ids)
            dead = [i["instance_id"] for i in described if i["state"] != "running"]
        except AwsError:
            dead = ids
        if not dead:
            continue
        for instance_id in dead:
            events.emit(
                conn, "aws.instance.lost", {"job_id": job.id, "instance_id": instance_id}
            )
        jobs.fail(conn, job.id, "instance_lost", aws)
        lost.append(job.id)
    return sorted(lost)


def enforce_time_limits(conn, aws: AwsClient) -> list[int]:
    timed_out = []
    now = clock.now_iso()
    for job in jobs.list_jobs(conn, status=jobs.RUNNING, limit=10_000):
        if clock.seconds_between(job.started_at, now) >= job.max_runtime_s:
            jobs.fail(conn, job.id, "max_runtime_exceeded", aws)
            timed_out.append(job.id)
    return sorted(timed_out)


def tick(conn, aws: AwsClient) -> TickResult:
    result = TickResult()
    result.lost = reconcile(conn, aws)
    result.timed_out = enforce_time_limits(conn, aws)
    evaluations.advance(conn, aws)

    blocked_types: set[str] = set()
    for job in jobs.pending_queue(conn):
        if job.gpu_type in blocked_types:
            result.deferred.append(job.id)
            continue
        if quota.available(conn, job.gpu_type) < job.gpu_count:
            blocked_types.add(job.gpu_type)
            result.deferred.append(job.id)
            continue
        after = jobs.start(conn, job.id, aws)
        if after.status == jobs.RUNNING:
            result.started.append(job.id)
        elif after.status == jobs.FAILED:
            result.failed_to_launch.append(job.id)
        else:
            blocked_types.add(job.gpu_type)
            result.deferred.append(job.id)
    evaluations.advance(conn, aws)
    return result
