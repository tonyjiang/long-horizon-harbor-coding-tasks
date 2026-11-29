import pytest

from plentiful import accounts, clock, events, jobs, quota, usage


def submit(conn, account, **overrides):
    params = dict(name="train-llm", gpu_type="a10g", gpu_count=2)
    params.update(overrides)
    return jobs.submit(conn, account.id, **params)


def test_submit_creates_pending_job(conn, account, fleet):
    job = submit(conn, account)
    assert job.status == jobs.PENDING
    assert job.submitted_at == "2026-03-02T09:00:00Z"
    assert quota.get(conn, "a10g").in_use == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": "  "},
        {"gpu_type": "tpu"},
        {"gpu_count": 0},
        {"gpu_count": 17},
        {"gpu_count": 3, "gpu_type": "h100"},
        {"max_runtime_s": 10},
        {"priority": 11},
    ],
)
def test_submit_validation(conn, account, fleet, overrides):
    with pytest.raises(ValueError):
        submit(conn, account, **overrides)


def test_suspended_account_cannot_submit(conn, account, fleet):
    accounts.set_status(conn, account.id, "suspended")
    with pytest.raises(jobs.JobError):
        submit(conn, account)


def test_start_reserves_quota_and_launches(conn, account, fleet, aws):
    job = jobs.start(conn, submit(conn, account, gpu_count=3).id, aws)
    assert job.status == jobs.RUNNING
    assert job.aws_region == "us-east-1"
    assert job.aws_az == "us-east-1a"
    assert quota.get(conn, "a10g").in_use == 3
    rows = jobs.instances(conn, job.id)
    assert len(rows) == 3
    assert {r["instance_type"] for r in rows} == {"g5.xlarge"}
    described = aws.describe_instances([r["aws_instance_id"] for r in rows])
    assert all(i["tags"]["plentiful:job"] == str(job.id) for i in described)


def test_start_without_quota_leaves_job_pending(conn, account, fleet, aws):
    first = jobs.start(conn, submit(conn, account, gpu_type="h100", gpu_count=2).id, aws)
    second = jobs.start(conn, submit(conn, account, gpu_type="h100", gpu_count=1).id, aws)
    assert first.status == jobs.RUNNING
    assert second.status == jobs.PENDING
    assert second.start_attempts == 0
    assert len(aws.describe_instances()) == 2


def test_launch_refusal_releases_quota_and_retries(conn, account, fleet, aws):
    aws.set_capacity("g5.xlarge", 1)
    job = submit(conn, account)
    after = jobs.start(conn, job.id, aws)
    assert after.status == jobs.PENDING
    assert after.start_attempts == 1
    assert "InsufficientInstanceCapacity" in after.last_error
    assert quota.get(conn, "a10g").in_use == 0
    assert events.history(conn, "job.start_deferred")[0]["payload"]["attempt"] == 1


def test_job_fails_after_three_launch_refusals(conn, account, fleet, aws):
    aws.set_capacity("g5.xlarge", 0)
    job = submit(conn, account)
    for _ in range(3):
        after = jobs.start(conn, job.id, aws)
    assert after.status == jobs.FAILED
    assert after.failure_reason == "launch_failed"
    assert quota.get(conn, "a10g").in_use == 0
    assert usage.for_job(conn, job.id) is None


def test_complete_releases_everything_and_records_usage(conn, account, fleet, aws):
    job = jobs.start(conn, submit(conn, account, gpu_count=2).id, aws)
    clock.advance(hours=1.5)
    done = jobs.complete(conn, job.id, aws)
    assert done.status == jobs.SUCCEEDED
    assert done.ended_at == "2026-03-02T10:30:00Z"
    assert quota.get(conn, "a10g").in_use == 0
    assert jobs.instances(conn, job.id, active_only=True) == []
    assert {i["state"] for i in aws.describe_instances()} == {"terminated"}
    record = usage.for_job(conn, job.id)
    assert record.gpu_seconds == 2 * 5400
    assert record.gpu_hours == 3.0
    assert record.instance_type == "g5.xlarge"


def test_fail_records_reason_and_usage(conn, account, fleet, aws):
    job = jobs.start(conn, submit(conn, account).id, aws)
    clock.advance(600)
    failed = jobs.fail(conn, job.id, "oom", aws)
    assert (failed.status, failed.failure_reason) == (jobs.FAILED, "oom")
    assert quota.get(conn, "a10g").in_use == 0
    assert usage.for_job(conn, job.id).gpu_seconds == 1200
    assert events.history(conn, "job.failed")[0]["payload"]["reason"] == "oom"


def test_cancel_pending_job_touches_no_quota(conn, account, fleet, aws):
    job = submit(conn, account)
    cancelled = jobs.cancel(conn, job.id, aws)
    assert cancelled.status == jobs.CANCELLED
    assert usage.for_job(conn, job.id) is None
    assert quota.get(conn, "a10g").in_use == 0


def test_cancel_running_job_bills_time_used(conn, account, fleet, aws):
    job = jobs.start(conn, submit(conn, account, gpu_count=4).id, aws)
    clock.advance(900)
    jobs.cancel(conn, job.id, aws)
    assert usage.for_job(conn, job.id).gpu_seconds == 3600
    assert quota.get(conn, "a10g").in_use == 0


def test_terminal_jobs_cannot_change(conn, account, fleet, aws):
    job = jobs.start(conn, submit(conn, account).id, aws)
    jobs.complete(conn, job.id, aws)
    for action in (
        lambda: jobs.complete(conn, job.id, aws),
        lambda: jobs.cancel(conn, job.id, aws),
        lambda: jobs.fail(conn, job.id, "late", aws),
        lambda: jobs.start(conn, job.id, aws),
    ):
        with pytest.raises(jobs.InvalidTransition):
            action()
    assert quota.get(conn, "a10g").in_use == 0


def test_complete_requires_running(conn, account, fleet, aws):
    job = submit(conn, account)
    with pytest.raises(jobs.InvalidTransition):
        jobs.complete(conn, job.id, aws)


def test_finish_survives_instance_missing_on_aws(conn, account, fleet, aws, tmp_path):
    job = jobs.start(conn, submit(conn, account).id, aws)
    (tmp_path / "aws_state.json").unlink()
    done = jobs.complete(conn, job.id, aws)
    assert done.status == jobs.SUCCEEDED
    assert quota.get(conn, "a10g").in_use == 0


def test_list_jobs_filters(conn, account, fleet, aws):
    other = accounts.create(conn, "Globex", "it@globex.test")
    a = submit(conn, account)
    b = submit(conn, other, gpu_type="l4", gpu_count=1)
    jobs.start(conn, b.id, aws)
    assert [j.id for j in jobs.list_jobs(conn)] == [b.id, a.id]
    assert [j.id for j in jobs.list_jobs(conn, account_id=account.id)] == [a.id]
    assert [j.id for j in jobs.list_jobs(conn, status="running")] == [b.id]
    with pytest.raises(jobs.JobError):
        jobs.list_jobs(conn, status="zombie")


def test_placement_spreads_jobs_across_zones(conn, account, fleet, aws):
    zones = [
        jobs.start(conn, submit(conn, account, gpu_count=1).id, aws).aws_az
        for _ in range(4)
    ]
    assert zones == ["us-east-1a", "us-east-1b", "us-east-1c", "us-east-1a"]
