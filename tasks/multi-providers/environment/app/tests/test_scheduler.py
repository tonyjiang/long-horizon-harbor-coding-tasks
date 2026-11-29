from plentiful import clock, events, jobs, quota, scheduler, usage


def submit(conn, account, gpu_type="a10g", gpu_count=2, **kw):
    return jobs.submit(conn, account.id, "job", gpu_type, gpu_count, **kw)


def test_tick_starts_what_fits(conn, account, fleet, aws):
    a = submit(conn, account, gpu_count=4)
    b = submit(conn, account, gpu_count=4)
    c = submit(conn, account, gpu_count=1)
    result = scheduler.tick(conn, aws)
    assert result.started == [a.id, b.id]
    assert result.deferred == [c.id]
    assert quota.get(conn, "a10g").in_use == 8


def test_priority_beats_age(conn, account, fleet, aws):
    old = submit(conn, account, gpu_count=8)
    clock.advance(60)
    urgent = submit(conn, account, gpu_count=8, priority=5)
    result = scheduler.tick(conn, aws)
    assert result.started == [urgent.id]
    assert result.deferred == [old.id]


def test_blocked_head_holds_back_smaller_jobs_of_same_type(conn, account, fleet, aws):
    running = submit(conn, account, gpu_count=6)
    scheduler.tick(conn, aws)
    big = submit(conn, account, gpu_count=4)
    clock.advance(1)
    small = submit(conn, account, gpu_count=1)
    other_type = submit(conn, account, gpu_type="l4", gpu_count=1)
    result = scheduler.tick(conn, aws)
    assert result.started == [other_type.id]
    assert result.deferred == [big.id, small.id]
    jobs.complete(conn, running.id, aws)
    assert scheduler.tick(conn, aws).started == [big.id, small.id]


def test_time_limit_fails_job_and_frees_quota(conn, account, fleet, aws):
    job = submit(conn, account, max_runtime_s=3600)
    scheduler.tick(conn, aws)
    clock.advance(3599)
    assert scheduler.tick(conn, aws).timed_out == []
    clock.advance(1)
    assert scheduler.tick(conn, aws).timed_out == [job.id]
    after = jobs.get(conn, job.id)
    assert (after.status, after.failure_reason) == ("failed", "max_runtime_exceeded")
    assert usage.for_job(conn, job.id).gpu_seconds == 7200
    assert quota.get(conn, "a10g").in_use == 0


def test_lost_instance_fails_job(conn, account, fleet, aws):
    job = submit(conn, account, gpu_count=2)
    scheduler.tick(conn, aws)
    victim = jobs.instances(conn, job.id)[0]["aws_instance_id"]
    clock.advance(300)
    aws.interrupt(victim)
    result = scheduler.tick(conn, aws)
    assert result.lost == [job.id]
    after = jobs.get(conn, job.id)
    assert (after.status, after.failure_reason) == ("failed", "instance_lost")
    assert quota.get(conn, "a10g").in_use == 0
    assert {i["state"] for i in aws.describe_instances()} == {"terminated"}
    assert events.history(conn, "aws.instance.lost")[0]["payload"]["instance_id"] == victim


def test_freed_quota_is_reused_in_the_same_tick(conn, account, fleet, aws):
    first = submit(conn, account, gpu_type="h100", gpu_count=2, max_runtime_s=60)
    scheduler.tick(conn, aws)
    waiting = submit(conn, account, gpu_type="h100", gpu_count=2)
    clock.advance(60)
    result = scheduler.tick(conn, aws)
    assert result.timed_out == [first.id]
    assert result.started == [waiting.id]


def test_ec2_shortage_defers_then_fails(conn, account, fleet, aws):
    aws.set_capacity("g5.xlarge", 0)
    job = submit(conn, account)
    assert scheduler.tick(conn, aws).deferred == [job.id]
    assert scheduler.tick(conn, aws).deferred == [job.id]
    assert scheduler.tick(conn, aws).failed_to_launch == [job.id]
    assert scheduler.tick(conn, aws).as_dict() == {
        "started": [], "deferred": [], "failed_to_launch": [], "timed_out": [], "lost": [],
    }


def test_ec2_shortage_blocks_rest_of_that_type(conn, account, fleet, aws):
    aws.set_capacity("g5.xlarge", 0)
    first = submit(conn, account)
    clock.advance(1)
    second = submit(conn, account)
    result = scheduler.tick(conn, aws)
    assert result.deferred == [first.id, second.id]
    assert jobs.get(conn, second.id).start_attempts == 0
