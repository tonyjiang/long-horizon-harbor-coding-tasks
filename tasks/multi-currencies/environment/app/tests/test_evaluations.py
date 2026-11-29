import pytest

from plentiful import accounts, clock, evaluations, events, jobs, quota, scheduler, suites


@pytest.fixture
def suite(conn, fleet):
    return suites.create(
        conn,
        "swe-long-horizon",
        "Long-horizon SWE",
        gpu_type="a10g",
        gpus_per_shard=2,
        trials_per_shard=10,
        shard_runtime_s=3600,
    )


def submit(conn, account, trials=25, **kw):
    return evaluations.submit(conn, account.id, "swe-long-horizon", "acme-coder-v3", trials, **kw)


def running_jobs(conn, evaluation):
    return [j for j in evaluations.jobs_for(conn, evaluation.id) if j.status == "running"]


def test_suite_validation(conn, fleet):
    with pytest.raises(suites.SuiteError):
        suites.create(conn, "Bad Slug", "x", "a10g", 1, 10, 600)
    with pytest.raises(ValueError):
        suites.create(conn, "ok", "x", "tpu", 1, 10, 600)
    with pytest.raises(suites.SuiteError):
        suites.create(conn, "ok", "x", "a10g", 0, 10, 600)


def test_duplicate_suite_rejected(conn, suite):
    with pytest.raises(suites.SuiteError):
        suites.create(conn, "swe-long-horizon", "again", "a10g", 1, 10, 600)


def test_shard_sizes(suite):
    assert suite.shards_for(25) == [10, 10, 5]
    assert suite.shards_for(10) == [10]
    assert suite.shards_for(3) == [3]


def test_submit_cuts_evaluation_into_shard_jobs(conn, account, suite):
    evaluation = submit(conn, account, priority=2)
    assert evaluation.status == evaluations.QUEUED
    assert [s.trials for s in evaluations.shards(conn, evaluation.id)] == [10, 10, 5]
    queued = evaluations.jobs_for(conn, evaluation.id)
    assert [j.name for j in queued] == [f"eval-{evaluation.id}-shard-{i}" for i in range(3)]
    assert {(j.gpu_type, j.gpu_count, j.priority, j.max_runtime_s) for j in queued} == {
        ("a10g", 2, 2, 3600)
    }
    assert quota.get(conn, "a10g").in_use == 0


@pytest.mark.parametrize("trials", [0, -1, 5001])
def test_trial_count_limits(conn, account, suite, trials):
    with pytest.raises(evaluations.EvaluationError):
        submit(conn, account, trials=trials)


def test_submit_rejects_bad_input(conn, account, suite):
    with pytest.raises(evaluations.EvaluationError):
        evaluations.submit(conn, account.id, "swe-long-horizon", "  ", 10)
    with pytest.raises(suites.SuiteNotFound):
        evaluations.submit(conn, account.id, "nope", "m", 10)
    suites.set_active(conn, "swe-long-horizon", False)
    with pytest.raises(evaluations.EvaluationError):
        submit(conn, account)


def test_suspended_account_cannot_submit(conn, account, suite):
    accounts.set_status(conn, account.id, "suspended")
    with pytest.raises(evaluations.EvaluationError):
        submit(conn, account)


def test_rejected_submit_leaves_nothing_behind(conn, account, fleet):
    suites.create(conn, "huge", "Huge", "h100", 4, 10, 600)
    with pytest.raises(jobs.JobError):
        evaluations.submit(conn, account.id, "huge", "m", 10)
    assert evaluations.list_evaluations(conn) == []
    assert jobs.list_jobs(conn) == []


def test_evaluation_runs_to_completion(conn, account, suite, aws):
    evaluation = submit(conn, account)
    scheduler.tick(conn, aws)
    evaluation = evaluations.get(conn, evaluation.id)
    assert evaluation.status == evaluations.RUNNING
    assert evaluation.started_at == "2026-03-02T09:00:00Z"

    clock.advance(1800)
    for job, passed in zip(running_jobs(conn, evaluation), (7, 4, 5)):
        evaluation = evaluations.report_shard(conn, job.id, passed, aws)

    assert evaluation.status == evaluations.COMPLETED
    assert (evaluation.trials_completed, evaluation.trials_passed) == (25, 16)
    assert evaluation.score == 0.64
    assert evaluation.finished_at == "2026-03-02T09:30:00Z"
    assert evaluations.gpu_seconds(conn, evaluation.id) == 3 * 2 * 1800
    assert quota.get(conn, "a10g").in_use == 0
    assert [e["name"] for e in events.history(conn) if e["name"].startswith("evaluation.")] == [
        "evaluation.submitted", "evaluation.started", "evaluation.completed",
    ]


def test_progress_is_visible_while_running(conn, account, suite, aws):
    evaluation = submit(conn, account)
    scheduler.tick(conn, aws)
    first = running_jobs(conn, evaluation)[0]
    evaluation = evaluations.report_shard(conn, first.id, 9, aws)
    assert evaluation.status == evaluations.RUNNING
    assert (evaluation.trials_completed, evaluation.trials_passed) == (10, 9)
    assert evaluation.progress == 0.4
    assert evaluation.score == 0.9


def test_report_shard_validation(conn, account, suite, aws):
    evaluation = submit(conn, account)
    scheduler.tick(conn, aws)
    job = running_jobs(conn, evaluation)[0]
    with pytest.raises(evaluations.EvaluationError):
        evaluations.report_shard(conn, job.id, 11, aws)
    evaluations.report_shard(conn, job.id, 10, aws)
    with pytest.raises(evaluations.EvaluationError):
        evaluations.report_shard(conn, job.id, 10, aws)
    loose = jobs.submit(conn, account.id, "ad-hoc", "l4", 1)
    with pytest.raises(evaluations.EvaluationError):
        evaluations.report_shard(conn, loose.id, 0, aws)


def test_lost_shard_is_retried_and_costs_twice(conn, account, suite, aws):
    evaluation = submit(conn, account, trials=10)
    scheduler.tick(conn, aws)
    (lost,) = running_jobs(conn, evaluation)
    clock.advance(600)
    aws.interrupt(jobs.instances(conn, lost.id)[0]["aws_instance_id"])
    scheduler.tick(conn, aws)

    (shard,) = evaluations.shards(conn, evaluation.id)
    assert shard.attempts == 2
    (retry,) = running_jobs(conn, evaluation)
    assert retry.id != lost.id
    assert events.history(conn, "evaluation.shard_retried")[0]["payload"]["reason"] == "instance_lost"

    clock.advance(900)
    evaluation = evaluations.report_shard(conn, retry.id, 8, aws)
    assert evaluation.status == evaluations.COMPLETED
    assert evaluation.trials_completed == 10
    assert evaluations.gpu_seconds(conn, evaluation.id) == 2 * 600 + 2 * 900


def test_shard_gives_up_after_three_jobs(conn, account, suite, aws):
    evaluation = submit(conn, account, trials=10)
    for _ in range(3):
        scheduler.tick(conn, aws)
        (job,) = running_jobs(conn, evaluation)
        aws.interrupt(jobs.instances(conn, job.id)[0]["aws_instance_id"])
        clock.advance(60)
    scheduler.tick(conn, aws)
    evaluation = evaluations.get(conn, evaluation.id)
    assert evaluation.status == evaluations.FAILED
    assert evaluation.trials_completed == 0
    assert len(evaluations.jobs_for(conn, evaluation.id)) == 3
    (shard,) = evaluations.shards(conn, evaluation.id)
    assert (shard.status, shard.failure_reason) == ("failed", "instance_lost")


def test_worker_failure_is_not_retried_and_gives_partial(conn, account, suite, aws):
    evaluation = submit(conn, account, trials=20)
    scheduler.tick(conn, aws)
    good, bad = running_jobs(conn, evaluation)
    evaluations.report_shard(conn, good.id, 6, aws)
    jobs.fail(conn, bad.id, "worker_error", aws)
    scheduler.tick(conn, aws)
    evaluation = evaluations.get(conn, evaluation.id)
    assert evaluation.status == evaluations.PARTIAL
    assert (evaluation.trials_completed, evaluation.trials_passed) == (10, 6)
    assert len(evaluations.jobs_for(conn, evaluation.id)) == 2


def test_timeout_fails_the_shard(conn, account, suite, aws):
    evaluation = submit(conn, account, trials=5)
    scheduler.tick(conn, aws)
    clock.advance(3600)
    scheduler.tick(conn, aws)
    evaluation = evaluations.get(conn, evaluation.id)
    assert evaluation.status == evaluations.FAILED
    assert evaluations.shards(conn, evaluation.id)[0].failure_reason == "max_runtime_exceeded"


def test_job_completed_without_a_result_fails_the_shard(conn, account, suite, aws):
    evaluation = submit(conn, account, trials=5)
    scheduler.tick(conn, aws)
    jobs.complete(conn, running_jobs(conn, evaluation)[0].id, aws)
    scheduler.tick(conn, aws)
    assert evaluations.shards(conn, evaluation.id)[0].failure_reason == "no_result"
    assert evaluations.get(conn, evaluation.id).status == evaluations.FAILED


def test_cancel_keeps_delivered_trials(conn, account, suite, aws):
    evaluation = submit(conn, account, trials=50)
    scheduler.tick(conn, aws)
    running = running_jobs(conn, evaluation)
    assert len(running) == 4
    evaluations.report_shard(conn, running[0].id, 3, aws)
    clock.advance(300)
    evaluation = evaluations.cancel(conn, evaluation.id, aws)
    assert evaluation.status == evaluations.CANCELLED
    assert (evaluation.trials_completed, evaluation.trials_passed) == (10, 3)
    assert {j.status for j in evaluations.jobs_for(conn, evaluation.id)} == {
        "succeeded", "cancelled",
    }
    assert quota.get(conn, "a10g").in_use == 0
    with pytest.raises(evaluations.EvaluationError):
        evaluations.cancel(conn, evaluation.id, aws)


def test_cancelled_evaluation_is_left_alone_by_the_scheduler(conn, account, suite, aws):
    evaluation = submit(conn, account, trials=10)
    evaluations.cancel(conn, evaluation.id, aws)
    assert scheduler.tick(conn, aws).started == []
    assert evaluations.get(conn, evaluation.id).status == evaluations.CANCELLED


def test_shards_queue_when_gpus_are_short(conn, account, suite, aws):
    evaluation = submit(conn, account, trials=60)
    scheduler.tick(conn, aws)
    assert len(running_jobs(conn, evaluation)) == 4
    assert quota.get(conn, "a10g").in_use == 8
    for job in running_jobs(conn, evaluation):
        evaluations.report_shard(conn, job.id, 10, aws)
    scheduler.tick(conn, aws)
    assert len(running_jobs(conn, evaluation)) == 2
    assert evaluations.get(conn, evaluation.id).trials_completed == 40


def test_list_filters(conn, account, suite, aws):
    other = accounts.create(conn, "Globex", "it@globex.test")
    a = submit(conn, account, trials=5)
    b = submit(conn, other, trials=5)
    evaluations.cancel(conn, b.id, aws)
    assert [e.id for e in evaluations.list_evaluations(conn)] == [b.id, a.id]
    assert [e.id for e in evaluations.list_evaluations(conn, account_id=account.id)] == [a.id]
    assert [e.id for e in evaluations.list_evaluations(conn, status="cancelled")] == [b.id]
    with pytest.raises(evaluations.EvaluationError):
        evaluations.list_evaluations(conn, status="zombie")
