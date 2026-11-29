import pytest

from plentiful import (
    accounts,
    clock,
    db,
    evaluations,
    events,
    jobs,
    migrate,
    notifications,
    quota,
    scheduler,
)

from api_support import ADMIN, auth, client, order, report, shard_jobs, suite, tick  # noqa: F401
from billing_helpers import at


@pytest.fixture(autouse=True)
def registered():
    notifications.register()


def emails(conn, event_name=None):
    return [
        email
        for email in notifications.outbox(conn)
        if event_name is None or email["event_name"] == event_name
    ]


def running(conn, aws, account, gpu_type="a10g", gpu_count=1):
    job = jobs.submit(conn, account.id, "train-llm", gpu_type, gpu_count)
    return jobs.start(conn, job.id, aws)


def started(conn, aws, account, trials=20):
    """An evaluation whose shards are running, and their jobs."""
    evaluation = evaluations.submit(conn, account.id, "swe-long-horizon", "acme-coder-v3", trials)
    scheduler.tick(conn, aws)
    return evaluation, evaluations.jobs_for(conn, evaluation.id)


# -- registration -----------------------------------------------------------


def test_register_twice_subscribes_once():
    notifications.register()
    assert events._handlers["job.failed"] == [notifications.launch_failed]
    assert events._handlers["evaluation.failed"] == [notifications.evaluation_finished]
    assert events._handlers["quota.low"] == [notifications.quota_low]


def test_every_subscription_is_a_known_event(monkeypatch):
    for name, _ in notifications.SUBSCRIPTIONS:
        if name.endswith(".*"):
            assert any(known.startswith(name[:-1]) for known in events.EVENT_NAMES), name
        else:
            assert name in events.EVENT_NAMES
    monkeypatch.setattr(
        notifications, "SUBSCRIPTIONS", [("job.exploded", notifications.launch_failed)]
    )
    with pytest.raises(ValueError, match="unknown event: job.exploded"):
        notifications.register()


# -- to the account owner ---------------------------------------------------


def test_completed_evaluation_emails_the_owner(conn, account, aws, suite):
    evaluation, (first, second) = started(conn, aws, account)
    evaluations.report_shard(conn, first.id, 7, aws)
    assert emails(conn) == []
    evaluations.report_shard(conn, second.id, 9, aws)
    (email,) = emails(conn)
    assert email["recipient"] == "ops@acme.test"
    assert email["subject"] == f"Evaluation {evaluation.id} (Long-horizon SWE) completed"
    assert email["body"] == (
        "Hello Acme Robotics,\n\n"
        "Your evaluation of 'acme-coder-v3' has finished: completed.\n"
        "All of its trials ran.\n"
        "20 of 20 trials completed, 16 passed.\n\n"
        "Plentiful.ai"
    )
    assert (email["event_name"], email["account_id"]) == ("evaluation.completed", account.id)
    assert (email["evaluation_id"], email["job_id"]) == (evaluation.id, None)
    assert (email["created_at"], email["sent_at"]) == ("2026-03-02T09:00:00Z", None)


def test_partial_evaluation_emails_the_owner(conn, account, aws, suite):
    evaluation, (good, bad) = started(conn, aws, account)
    evaluations.report_shard(conn, good.id, 6, aws)
    jobs.fail(conn, bad.id, "oom_killed", aws)
    assert emails(conn) == []
    scheduler.tick(conn, aws)
    (email,) = emails(conn)
    assert email["subject"] == f"Evaluation {evaluation.id} (Long-horizon SWE) partial"
    assert "Some of its trials could not be run. You pay only for completed trials." in (
        email["body"]
    )
    assert "10 of 20 trials completed, 6 passed." in email["body"]
    assert email["event_name"] == "evaluation.partial"


def test_failed_evaluation_emails_the_owner_without_saying_why(conn, account, aws, suite):
    evaluation, _ = started(conn, aws, account, trials=5)
    clock.advance(3600)
    scheduler.tick(conn, aws)
    (email,) = emails(conn)
    assert email["subject"] == f"Evaluation {evaluation.id} (Long-horizon SWE) failed"
    assert "None of its trials could be run, so there is nothing to pay for it." in email["body"]
    assert "0 of 5 trials completed, 0 passed." in email["body"]
    assert "max_runtime" not in email["body"]


def test_owner_emails_never_mention_how_an_evaluation_is_run(conn, account, aws, suite):
    first, (lost,) = started(conn, aws, account, trials=10)
    for _ in range(3):
        (job,) = [j for j in evaluations.jobs_for(conn, first.id) if j.status == "running"]
        aws.interrupt(jobs.instances(conn, job.id)[0]["aws_instance_id"])
        clock.advance(60)
        scheduler.tick(conn, aws)
    second, _ = started(conn, aws, account, trials=10)
    evaluations.cancel(conn, second.id, aws)
    accounts.set_status(conn, account.id, "suspended")
    to_owner = [e for e in emails(conn) if e["recipient"] == "ops@acme.test"]
    assert [e["event_name"] for e in to_owner] == [
        "evaluation.failed",
        "evaluation.cancelled",
        "account.suspended",
    ]
    for email in to_owner:
        text = (email["subject"] + email["body"]).lower()
        for word in ("gpu", "a10g", "job", "instance", "ec2", "aws", "us-east", "shard"):
            assert word not in text, (word, email["subject"])
        assert email["job_id"] is None
    assert len(emails(conn, "aws.instance.lost")) == 3


def test_shard_job_failures_do_not_email_the_owner(conn, account, aws, suite):
    _, (first, second) = started(conn, aws, account)
    jobs.fail(conn, first.id, "oom_killed", aws)
    jobs.cancel(conn, second.id, aws)
    assert emails(conn) == []


def test_adhoc_job_failures_email_nobody(conn, account, aws, fleet):
    jobs.fail(conn, running(conn, aws, account).id, "oom_killed", aws)
    jobs.cancel(conn, running(conn, aws, account).id, aws)
    jobs.complete(conn, running(conn, aws, account).id, aws)
    assert emails(conn) == []


def test_operator_cancellation_emails_the_owner(conn, account, aws, suite):
    evaluation, (first, _) = started(conn, aws, account)
    evaluations.report_shard(conn, first.id, 4, aws)
    evaluations.cancel(conn, evaluation.id, aws)
    (email,) = emails(conn)
    assert email["recipient"] == "ops@acme.test"
    assert email["subject"] == f"Evaluation {evaluation.id} (Long-horizon SWE) was cancelled"
    assert "Your evaluation of 'acme-coder-v3' was cancelled by Plentiful." in email["body"]
    assert "10 of 20 trials completed, 4 passed." in email["body"]
    assert (email["event_name"], email["evaluation_id"]) == (
        "evaluation.cancelled",
        evaluation.id,
    )


def test_customer_cancellation_over_the_api_sends_nothing(client, conn, account, suite):
    evaluation = order(client, account)
    tick(client)
    response = client.post(f"/v1/evaluations/{evaluation['id']}/cancel", headers=auth(account))
    assert response.get_json()["data"]["status"] == "cancelled"
    assert emails(conn) == []
    assert notifications._customer_cancelling is False


def test_admin_cancellation_over_the_api_emails_the_owner(client, conn, account, suite):
    evaluation = order(client, account)
    client.post(f"/v1/admin/evaluations/{evaluation['id']}/cancel", headers=ADMIN)
    assert [e["subject"] for e in emails(conn)] == [
        f"Evaluation {evaluation['id']} (Long-horizon SWE) was cancelled"
    ]


def test_results_reported_over_the_api_email_the_owner(client, conn, account, suite):
    evaluation = order(client, account, trials=10)
    tick(client)
    report(client, shard_jobs(client, evaluation["id"])[0], 10)
    assert [e["event_name"] for e in emails(conn)] == ["evaluation.completed"]


def test_suspension_emails_the_owner(conn, account):
    accounts.set_status(conn, account.id, "suspended")
    accounts.set_status(conn, account.id, "active")
    (email,) = emails(conn)
    assert (email["recipient"], email["account_id"], email["job_id"]) == (
        "ops@acme.test", account.id, None,
    )
    assert email["subject"] == "Your Plentiful account has been suspended"
    assert "new evaluations are refused" in email["body"]


def test_email_is_not_queued_if_the_change_rolls_back(conn, account):
    with pytest.raises(RuntimeError):
        with db.transaction(conn):
            accounts.set_status(conn, account.id, "suspended")
            raise RuntimeError("boom")
    assert emails(conn) == []


# -- to operations ----------------------------------------------------------


def test_lost_instance_emails_ops_only(conn, account, aws, fleet):
    job = running(conn, aws, account)
    instance_id = jobs.instances(conn, job.id)[0]["aws_instance_id"]
    aws.interrupt(instance_id)
    scheduler.tick(conn, aws)
    (ops,) = emails(conn)
    assert ops["recipient"] == "ops@plentiful.ai"
    assert ops["subject"] == f"[ops] EC2 instance {instance_id} lost"
    assert f"Instance {instance_id} in us-east-1a is no longer running." in ops["body"]
    assert (ops["event_name"], ops["account_id"], ops["job_id"]) == (
        "aws.instance.lost", account.id, job.id,
    )


def test_launch_failure_emails_ops_only(conn, account, aws, fleet):
    aws.set_capacity("g5.xlarge", 0)
    job = jobs.submit(conn, account.id, "train-llm", "a10g", 1)
    for _ in range(3):
        jobs.start(conn, job.id, aws)
    (ops,) = emails(conn)
    assert ops["recipient"] == "ops@plentiful.ai"
    assert ops["subject"] == f"[ops] Job {job.id} failed to launch on EC2"
    assert "gave up after 3 launch attempts." in ops["body"]
    assert "Last error: InsufficientInstanceCapacity" in ops["body"]


def test_ops_address_comes_from_settings(conn, account, aws, fleet, monkeypatch):
    monkeypatch.setenv("PLENTIFUL_OPS_EMAIL", "oncall@plentiful.test")
    job = running(conn, aws, account)
    aws.interrupt(jobs.instances(conn, job.id)[0]["aws_instance_id"])
    scheduler.tick(conn, aws)
    assert emails(conn, "aws.instance.lost")[0]["recipient"] == "oncall@plentiful.test"


def test_low_quota_alert_when_a_start_crosses_the_threshold(conn, account, aws, fleet):
    running(conn, aws, account, gpu_count=6)
    assert emails(conn) == []
    running(conn, aws, account)
    (email,) = emails(conn)
    assert email["recipient"] == "ops@plentiful.ai"
    assert email["subject"] == "[ops] a10g quota is running low"
    assert email["body"].startswith("1 of 8 a10g GPUs are free, below the threshold of 2.")
    assert events.history(conn, "quota.low")[0]["payload"] == {
        "gpu_type": "a10g", "quota": 8, "available": 1, "threshold": 2,
    }
    running(conn, aws, account)
    assert len(events.history(conn, "quota.low")) == 1


def test_low_quota_threshold_comes_from_settings(conn, account, aws, fleet, monkeypatch):
    monkeypatch.setenv("PLENTIFUL_LOW_QUOTA_THRESHOLD", "5")
    running(conn, aws, account, gpu_count=4)
    assert "4 of 8 a10g GPUs are free, below the threshold of 5." in emails(conn)[0]["body"]


def test_low_quota_email_repeats_at_most_daily(conn, account, aws, fleet):
    first = running(conn, aws, account, gpu_type="h100")
    jobs.complete(conn, first.id, aws)
    clock.advance(hours=23)
    second = running(conn, aws, account, gpu_type="h100")
    jobs.complete(conn, second.id, aws)
    assert len(events.history(conn, "quota.low")) == 2
    assert len(emails(conn, "quota.low")) == 1
    clock.advance(hours=2)
    running(conn, aws, account, gpu_type="h100")
    running(conn, aws, account, gpu_type="l4", gpu_count=3)
    assert [e["subject"] for e in emails(conn, "quota.low")] == [
        "[ops] h100 quota is running low",
        "[ops] h100 quota is running low",
        "[ops] l4 quota is running low",
    ]


def test_low_quota_alert_when_the_quota_is_cut(conn, account, aws, fleet):
    running(conn, aws, account, gpu_count=3)
    quota.set_quota(conn, "a10g", 6)
    assert emails(conn) == []
    quota.set_quota(conn, "a10g", 4)
    (email,) = emails(conn)
    assert email["body"].startswith("1 of 4 a10g GPUs are free")
    quota.set_quota(conn, "a10g", 3)
    assert len(events.history(conn, "quota.low")) == 1


# -- outbox -----------------------------------------------------------------


def test_outbox_lists_pending_and_marks_sent(conn, account):
    other = accounts.create(conn, "Globex", "it@globex.test")
    for owner in (account, other, account):
        accounts.set_status(conn, owner.id, "suspended")
    ids = [email["id"] for email in notifications.pending(conn)]
    assert len(ids) == 3
    assert [e["id"] for e in notifications.outbox(conn, account_id=other.id)] == [ids[1]]
    assert [e["id"] for e in notifications.outbox(conn, limit=2)] == ids[:2]

    clock.freeze(at("2026-03-02 09:05:00"))
    assert notifications.mark_sent(conn, [ids[0], 999]) == 1
    assert notifications.mark_sent(conn, [ids[0]]) == 0
    assert [e["id"] for e in notifications.pending(conn)] == ids[1:]
    assert notifications.outbox(conn)[0]["sent_at"] == "2026-03-02T09:05:00Z"
    assert notifications.mark_sent(conn) == 2
    assert notifications.pending(conn) == []


def test_handlers_without_the_outbox_table_do_not_break_the_core(account, aws):
    """A database not yet migrated to 0004 still works; the email is just lost."""
    conn = db.connect()
    migrate.downgrade(conn, steps=len(migrate.applied(conn)) - 3)
    assert migrate.current(conn) == "0003"
    assert not db.table_exists(conn, "email_outbox")
    quota.set_quota(conn, "a10g", 2)
    job = running(conn, aws, account)
    assert accounts.set_status(conn, account.id, "suspended").status == "suspended"
    aws.interrupt(jobs.instances(conn, job.id)[0]["aws_instance_id"])
    assert scheduler.tick(conn, aws).lost == [job.id]


def test_migration_0004_goes_down_and_up_again(conn):
    tables = ("email_outbox", "calendar_days")
    assert all(db.table_exists(conn, t) for t in tables)
    assert {"account_id", "job_id", "evaluation_id"} <= set(db.columns(conn, "email_outbox"))
    later = len(migrate.applied(conn)) - 4
    assert migrate.downgrade(conn, steps=later + 1)[-1] == "0004"
    assert not any(db.table_exists(conn, t) for t in tables)
    assert db.table_exists(conn, "invoices")
    assert migrate.upgrade(conn, target="0004") == ["0004"]
    days = conn.execute("SELECT COUNT(*), MIN(day), MAX(day) FROM calendar_days").fetchone()
    assert tuple(days) == (2191, "2025-01-01", "2030-12-31")
    leap = conn.execute("SELECT * FROM calendar_days WHERE day = '2028-02-29'").fetchone()
    assert (leap["next_day"], leap["month"]) == ("2028-03-01", "2028-02")
