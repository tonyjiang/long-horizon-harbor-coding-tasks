import json

import pytest
from click.testing import CliRunner

from plentiful import accounts, cli, clock, db, jobs, quota


@pytest.fixture
def run():
    runner = CliRunner()

    def invoke(*args, ok=True):
        result = runner.invoke(cli.main, [str(a) for a in args])
        if ok:
            assert result.exit_code == 0, result.output
        return result

    return invoke


@pytest.fixture
def run_json(run):
    def invoke(*args):
        return json.loads(run(*args, "--format", "json").output)

    return invoke


@pytest.fixture
def ready(run):
    """A migrated database with one account and some quota."""
    run("db", "upgrade")
    run("account", "create", "Acme Robotics", "ops@acme.test")
    run("quota", "set", "a10g", 8)
    run("quota", "set", "h100", 2)


@pytest.fixture
def suite(run, ready):
    """Two a10g GPUs and ten trials per shard."""
    run("suite", "create", "swe-long-horizon", "Long-horizon SWE", "--gpu-type", "a10g",
        "--gpus-per-shard", 2, "--trials-per-shard", 10, "--shard-runtime", 3600,
        "--description", "Multi-hour software engineering tasks.")


def order(run_json, **overrides):
    options = {"--account": 1, "--suite": "swe-long-horizon", "--model": "acme-coder-v3",
               "--trials": 25}
    options.update(overrides)
    args = [item for pair in options.items() for item in pair]
    return run_json("evaluation", "submit", *args)


def running_jobs(run_json, evaluation_id):
    shown = run_json("evaluation", "show", evaluation_id)
    return [job["id"] for job in shown["jobs"] if job["status"] == "running"]


def submit(run_json, **overrides):
    options = {"--account": 1, "--name": "train-llm", "--gpu-type": "a10g", "--gpu-count": 2}
    options.update(overrides)
    args = [item for pair in options.items() for item in pair]
    return run_json("job", "submit", *args)


# -- db ---------------------------------------------------------------------


def test_db_upgrade_status_downgrade(run, run_json):
    before = run_json("db", "status")
    assert {m["state"] for m in before} == {"pending"}
    assert "0003_api" in [m["name"] for m in before]

    assert run("db", "upgrade").output.startswith("applied: 0001")
    assert run("db", "upgrade").output.strip() == "nothing to apply"
    assert {m["state"] for m in run_json("db", "status")} == {"applied"}

    newest = run_json("db", "status")[-1]["version"]
    assert run("db", "downgrade").output.strip() == f"reverted: {newest}"
    assert run_json("db", "status")[-1]["state"] == "pending"


def test_db_upgrade_to_target(run, run_json):
    assert run("db", "upgrade", "--target", "0001").output.strip() == "applied: 0001"
    states = {m["version"]: m["state"] for m in run_json("db", "status")}
    assert states["0001"] == "applied"
    assert states["0003"] == "pending"


def test_db_status_table(run):
    run("db", "upgrade")
    lines = run("db", "status").output.splitlines()
    assert lines[0].split() == ["VERSION", "NAME", "STATE"]
    assert lines[1].split() == ["0001", "0001_initial", "applied"]


# -- account and quota ------------------------------------------------------


def test_account_create_and_list(run, run_json):
    run("db", "upgrade")
    created = run_json("account", "create", "Acme Robotics", "Ops@Acme.test")
    assert created["owner_email"] == "ops@acme.test"
    assert created["api_key"].startswith("pk_live_")
    run("account", "create", "Globex", "it@globex.test")
    assert [a["name"] for a in run_json("account", "list")] == ["Acme Robotics", "Globex"]
    table = run("account", "list").output.splitlines()
    assert table[0].split() == ["ID", "NAME", "OWNER_EMAIL", "STATUS", "API_KEY", "CREATED_AT"]
    assert len(table) == 3


def test_account_create_rejects_duplicates_and_bad_email(run, ready):
    duplicate = run("account", "create", "Acme Robotics", "x@y.test", ok=False)
    assert duplicate.exit_code == 1
    assert "already taken" in duplicate.output
    bad = run("account", "create", "Initech", "not-an-email", ok=False)
    assert bad.exit_code == 1
    assert "invalid owner email" in bad.output


def test_account_suspend_and_activate(run, run_json, ready):
    assert run_json("account", "suspend", 1)["status"] == "suspended"
    refused = run(
        "job", "submit", "--account", 1, "--name", "x", "--gpu-type", "a10g", ok=False
    )
    assert refused.exit_code == 1
    assert "suspended" in refused.output
    assert run_json("account", "activate", 1)["status"] == "active"
    missing = run("account", "suspend", 99, ok=False)
    assert "no account with id 99" in missing.output


def test_empty_list_prints_a_placeholder(run):
    run("db", "upgrade")
    assert run("account", "list").output.strip() == "(none)"
    assert json.loads(run("account", "list", "--format", "json").output) == []


def test_quota_set_and_show(run, run_json, ready):
    rows = {q["gpu_type"]: q for q in run_json("quota", "show")}
    assert rows["a10g"]["quota"] == 8
    assert rows["a10g"]["instance_type"] == "g5.xlarge"
    assert rows["l4"]["quota"] == 0
    assert run_json("quota", "set", "l4", 4)["available"] == 4
    header = run("quota", "show").output.splitlines()[0].split()
    assert header == ["GPU_TYPE", "INSTANCE_TYPE", "QUOTA", "IN_USE", "AVAILABLE", "UPDATED_AT"]


def test_quota_set_errors(run, run_json, ready):
    unknown = run("quota", "set", "tpu", 4, ok=False)
    assert unknown.exit_code == 1
    assert "unknown gpu type" in unknown.output
    assert run("quota", "set", "a10g", "-1", ok=False).exit_code == 2
    submit(run_json, **{"--gpu-count": 4})
    run("scheduler", "tick")
    below = run("quota", "set", "a10g", 2, ok=False)
    assert below.exit_code == 1
    assert "4 in use" in below.output


# -- suites -----------------------------------------------------------------


def test_suite_create_list_retire_restore(run, run_json, suite):
    (listed,) = run_json("suite", "list")
    assert listed == {
        "slug": "swe-long-horizon",
        "name": "Long-horizon SWE",
        "gpu_type": "a10g",
        "gpus_per_shard": 2,
        "trials_per_shard": 10,
        "shard_runtime_s": 3600,
        "active": True,
        "created_at": "2026-03-02T09:00:00Z",
    }
    retired = run_json("suite", "retire", "swe-long-horizon")
    assert retired["active"] is False
    assert retired["description"] == "Multi-hour software engineering tasks."
    assert run_json("suite", "list", "--active") == []
    assert [s["active"] for s in run_json("suite", "list")] == [False]
    refused = run("evaluation", "submit", "--account", 1, "--suite", "swe-long-horizon",
                  "--model", "m", "--trials", 5, ok=False)
    assert (refused.exit_code, "is retired" in refused.output) == (1, True)
    assert run_json("suite", "restore", "swe-long-horizon")["active"] is True
    header = run("suite", "list").output.splitlines()[0].split()
    assert header == ["SLUG", "NAME", "GPU_TYPE", "GPUS_PER_SHARD", "TRIALS_PER_SHARD",
                      "SHARD_RUNTIME_S", "ACTIVE", "CREATED_AT"]


def test_suite_errors(run, suite):
    duplicate = run("suite", "create", "swe-long-horizon", "Again", "--gpu-type", "a10g",
                    "--trials-per-shard", 10, "--shard-runtime", 600, ok=False)
    assert (duplicate.exit_code, "suite already exists" in duplicate.output) == (1, True)
    bad_gpu = run("suite", "create", "x", "X", "--gpu-type", "tpu", "--trials-per-shard", 10,
                  "--shard-runtime", 600, ok=False)
    assert (bad_gpu.exit_code, "unknown gpu type" in bad_gpu.output) == (1, True)
    bad_slug = run("suite", "create", "Bad Slug", "X", "--gpu-type", "a10g",
                   "--trials-per-shard", 10, "--shard-runtime", 600, ok=False)
    assert (bad_slug.exit_code, "invalid suite slug" in bad_slug.output) == (1, True)
    missing = run("suite", "retire", "nope", ok=False)
    assert (missing.exit_code, "no evaluation suite called 'nope'" in missing.output) == (1, True)
    assert run("suite", "create", "x", "X", "--gpu-type", "a10g", ok=False).exit_code == 2


# -- evaluations ------------------------------------------------------------


def test_evaluation_flow_submit_tick_report_complete(run, run_json, suite):
    evaluation = order(run_json)
    assert evaluation["status"] == "queued"
    assert (evaluation["suite_slug"], evaluation["trials_requested"]) == ("swe-long-horizon", 25)
    assert len(run_json("scheduler", "tick")["started"]) == 3

    shown = run_json("evaluation", "show", evaluation["id"])
    assert shown["status"] == "running"
    assert [(s["shard_index"], s["trials"], s["status"]) for s in shown["shards"]] == [
        (0, 10, "running"), (1, 10, "running"), (2, 5, "running"),
    ]
    assert [j["name"] for j in shown["jobs"]] == [f"eval-1-shard-{n}" for n in range(3)]
    assert {j["aws_az"] for j in shown["jobs"]} <= {"us-east-1a", "us-east-1b", "us-east-1c"}

    clock.advance(1800)
    first, second, third = running_jobs(run_json, evaluation["id"])
    midway = run_json("job", "result", first, "--passed", 7)
    assert (midway["status"], midway["trials_completed"], midway["score"]) == ("running", 10, 0.7)
    run("job", "result", second, "--passed", 4)
    done = run_json("job", "result", third, "--passed", 5)
    assert (done["status"], done["trials_completed"], done["trials_passed"]) == (
        "completed", 25, 16,
    )
    assert done["finished_at"] == "2026-03-02T09:30:00Z"
    assert run_json("evaluation", "show", evaluation["id"])["gpu_seconds"] == 3 * 2 * 1800
    assert {q["gpu_type"]: q["in_use"] for q in run_json("quota", "show")}["a10g"] == 0
    names = [e["name"] for e in run_json("events", "tail", "-n", 100)]
    assert [n for n in names if n.startswith("evaluation.")] == [
        "evaluation.submitted", "evaluation.started", "evaluation.completed",
    ]
    assert [e["subject"] for e in run_json("outbox", "list")] == [
        "Evaluation 1 (Long-horizon SWE) completed"
    ]


def test_lost_shard_is_retried(run, run_json, suite):
    evaluation = order(run_json, **{"--trials": 10})
    run("scheduler", "tick")
    (lost,) = running_jobs(run_json, evaluation["id"])
    clock.advance(600)
    instance_id = run_json("job", "show", lost)["instances"][0]["aws_instance_id"]
    run("fleet", "interrupt", instance_id)
    assert run_json("scheduler", "tick")["lost"] == [lost]

    shown = run_json("evaluation", "show", evaluation["id"])
    assert shown["status"] == "running"
    assert [(s["status"], s["attempts"]) for s in shown["shards"]] == [("running", 2)]
    assert [(j["status"], j["failure_reason"]) for j in shown["jobs"]] == [
        ("failed", "instance_lost"), ("running", None),
    ]
    retried = run_json("events", "tail", "--name", "evaluation.shard_retried")
    assert retried[0]["payload"]["lost_job_id"] == lost

    clock.advance(900)
    (retry,) = running_jobs(run_json, evaluation["id"])
    done = run_json("job", "result", retry, "--passed", 8)
    assert (done["status"], done["score"]) == ("completed", 0.8)
    assert run_json("evaluation", "show", evaluation["id"])["gpu_seconds"] == 2 * 600 + 2 * 900


def test_evaluation_show_table(run, run_json, suite):
    order(run_json, **{"--trials": 20})
    run("scheduler", "tick")
    output = run("evaluation", "show", 1).output
    assert "status            running" in output
    assert "gpu_seconds       0" in output
    assert "SHARD_INDEX" in output
    assert "AWS_AZ" in output
    assert output.count("eval-1-shard-") == 2


def test_evaluation_cancel_emails_the_owner(run, run_json, suite):
    evaluation = order(run_json, **{"--trials": 50})
    run("scheduler", "tick")
    run("job", "result", running_jobs(run_json, evaluation["id"])[0], "--passed", 3)
    cancelled = run_json("evaluation", "cancel", evaluation["id"])
    assert (cancelled["status"], cancelled["trials_completed"], cancelled["trials_passed"]) == (
        "cancelled", 10, 3,
    )
    shown = run_json("evaluation", "show", evaluation["id"])
    assert [s["status"] for s in shown["shards"]] == ["succeeded"] + ["cancelled"] * 4
    assert {j["status"] for j in shown["jobs"]} == {"succeeded", "cancelled"}
    assert run_json("fleet", "list", "--state", "running") == []
    assert [e["subject"] for e in run_json("outbox", "list", "--account", 1)] == [
        "Evaluation 1 (Long-horizon SWE) was cancelled"
    ]
    again = run("evaluation", "cancel", evaluation["id"], ok=False)
    assert (again.exit_code, "already cancelled" in again.output) == (1, True)


def test_evaluation_list_filters(run, run_json, suite):
    run("account", "create", "Globex", "it@globex.test")
    first = order(run_json, **{"--trials": 5})
    second = order(run_json, **{"--account": 2, "--trials": 5})
    run("evaluation", "cancel", second["id"])
    assert [e["id"] for e in run_json("evaluation", "list")] == [second["id"], first["id"]]
    assert [e["id"] for e in run_json("evaluation", "list", "--account", 1)] == [first["id"]]
    assert [e["id"] for e in run_json("evaluation", "list", "--status", "cancelled")] == [
        second["id"]
    ]
    assert [e["id"] for e in run_json("evaluation", "list", "--limit", 1)] == [second["id"]]
    assert run("evaluation", "list", "--status", "zombie", ok=False).exit_code == 2
    header = run("evaluation", "list").output.splitlines()[0].split()
    assert header[:5] == ["ID", "ACCOUNT_ID", "SUITE_SLUG", "MODEL_NAME", "STATUS"]


def test_evaluation_errors(run, run_json, suite):
    unknown_suite = run("evaluation", "submit", "--account", 1, "--suite", "nope", "--model",
                        "m", "--trials", 5, ok=False)
    assert (unknown_suite.exit_code, "no evaluation suite" in unknown_suite.output) == (1, True)
    too_many = run("evaluation", "submit", "--account", 1, "--suite", "swe-long-horizon",
                   "--model", "m", "--trials", 5001, ok=False)
    assert (too_many.exit_code, "trials must be between" in too_many.output) == (1, True)
    assert run("evaluation", "submit", "--account", 1, "--suite", "swe-long-horizon", "--model",
               "m", "--trials", 5, "--priority", 11, ok=False).exit_code == 2
    missing = run("evaluation", "show", 9, ok=False)
    assert (missing.exit_code, "no evaluation with id 9" in missing.output) == (1, True)


def test_job_result_errors(run, run_json, suite):
    evaluation = order(run_json, **{"--trials": 10})
    loose = submit(run_json)
    run("scheduler", "tick")
    (job_id,) = running_jobs(run_json, evaluation["id"])
    too_many = run("job", "result", job_id, "--passed", 11, ok=False)
    assert (too_many.exit_code, "trials_passed must be between 0 and 10" in too_many.output) == (
        1, True,
    )
    not_a_shard = run("job", "result", loose["id"], "--passed", 0, ok=False)
    assert "does not belong to an evaluation" in not_a_shard.output
    assert run("job", "result", job_id, ok=False).exit_code == 2
    run("job", "result", job_id, "--passed", 10)
    twice = run("job", "result", job_id, "--passed", 10, ok=False)
    assert (twice.exit_code, "already succeeded" in twice.output) == (1, True)


# -- jobs -------------------------------------------------------------------


def test_job_flow_submit_tick_complete(run, run_json, ready):
    job = submit(run_json)
    assert job["status"] == "pending"
    assert run_json("scheduler", "tick")["started"] == [job["id"]]

    shown = run_json("job", "show", job["id"])
    assert shown["status"] == "running"
    assert shown["aws_region"] == "us-east-1"
    assert shown["aws_az"] == "us-east-1a"
    assert len(shown["instances"]) == 2
    assert shown["instances"][0]["aws_instance_id"].startswith("i-")

    clock.advance(hours=1)
    done = run_json("job", "complete", job["id"])
    assert done["status"] == "succeeded"
    assert done["ended_at"] == "2026-03-02T10:00:00Z"
    assert {q["gpu_type"]: q["in_use"] for q in run_json("quota", "show")}["a10g"] == 0
    names = [e["name"] for e in run_json("events", "tail")]
    assert names[-3:] == ["aws.instance.terminated", "aws.instance.terminated", "job.succeeded"]


def test_job_show_table_lists_instances(run, run_json, ready):
    job = submit(run_json)
    run("scheduler", "tick")
    output = run("job", "show", job["id"]).output
    assert "status          running" in output
    assert "aws_az          us-east-1a" in output
    assert "AWS_INSTANCE_ID" in output
    assert output.count("g5.xlarge") == 2


def test_job_fail_records_the_reason(run, run_json, ready):
    job = submit(run_json)
    run("scheduler", "tick")
    assert run_json("job", "fail", job["id"], "--reason", "oom_killed")["failure_reason"] == (
        "oom_killed"
    )
    again = run("job", "fail", job["id"], ok=False)
    assert again.exit_code == 1
    assert "already failed" in again.output


def test_job_cancel(run, run_json, ready):
    job = submit(run_json)
    assert run_json("job", "cancel", job["id"])["status"] == "cancelled"
    assert run("job", "cancel", job["id"], ok=False).exit_code == 1
    missing = run("job", "show", 404, ok=False)
    assert missing.exit_code == 1
    assert "no job with id 404" in missing.output


def test_job_complete_requires_a_running_job(run, run_json, ready):
    job = submit(run_json)
    result = run("job", "complete", job["id"], ok=False)
    assert result.exit_code == 1
    assert "not running" in result.output


def test_job_submit_validation(run, ready):
    result = run(
        "job", "submit", "--account", 1, "--name", "x", "--gpu-type", "h100",
        "--gpu-count", 3, ok=False,
    )
    assert result.exit_code == 1
    assert "fleet quota is 2" in result.output
    missing = run("job", "submit", "--account", 1, "--name", "x", ok=False)
    assert missing.exit_code == 2


def test_job_list_filters(run, run_json, ready):
    run("account", "create", "Globex", "it@globex.test")
    first = submit(run_json)
    second = submit(run_json, **{"--account": 2, "--name": "render"})
    third = submit(run_json, **{"--gpu-type": "h100"})
    run("job", "cancel", third["id"])

    assert [j["id"] for j in run_json("job", "list")] == [third["id"], second["id"], first["id"]]
    assert [j["id"] for j in run_json("job", "list", "--account", 2)] == [second["id"]]
    assert [j["id"] for j in run_json("job", "list", "--status", "cancelled")] == [third["id"]]
    assert [j["id"] for j in run_json("job", "list", "--limit", 1)] == [third["id"]]
    assert run("job", "list", "--status", "exploded", ok=False).exit_code == 2
    header = run("job", "list").output.splitlines()[0].split()
    assert header[:5] == ["ID", "ACCOUNT_ID", "EVALUATION_ID", "NAME", "GPU_TYPE"]
    assert "AWS_AZ" in header


# -- scheduler, fleet, events -----------------------------------------------


def test_scheduler_tick_table(run, run_json, ready):
    job = submit(run_json)
    output = run("scheduler", "tick").output
    assert f"started           [{job['id']}]" in output
    assert "lost              []" in output


def test_scheduler_run_stops_after_ticks(run, run_json, ready):
    job = submit(run_json)
    lines = run("scheduler", "run", "--interval", 0, "--ticks", 2).output.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("2026-03-02T09:00:00Z tick started=1 deferred=0")
    assert "started=0" in lines[1]
    assert run_json("job", "show", job["id"])["status"] == "running"


def test_scheduler_run_enforces_time_limits(run, run_json, ready):
    job = submit(run_json, **{"--max-runtime": 600})
    run("scheduler", "tick")
    clock.advance(seconds=601)
    line = run("scheduler", "run", "--interval", 0, "--ticks", 1).output
    assert "timed_out=1" in line
    assert run_json("job", "show", job["id"])["failure_reason"] == "max_runtime_exceeded"


def test_fleet_list(run, run_json, ready):
    assert run("fleet", "list").output.strip() == "(none)"
    job = submit(run_json)
    run("scheduler", "tick")
    fleet = run_json("fleet", "list")
    assert len(fleet) == 2
    assert fleet[0]["state"] == "running"
    assert fleet[0]["az"] == "us-east-1a"
    assert fleet[0]["job_id"] == job["id"]
    assert fleet[0]["account_id"] == 1
    arn = f"arn:aws:ec2:us-east-1:481516234200:instance/{fleet[0]['instance_id']}"
    assert fleet[0]["arn"] == arn
    run("job", "complete", job["id"])
    assert run_json("fleet", "list", "--state", "running") == []
    assert len(run_json("fleet", "list", "--state", "terminated")) == 2


def test_fleet_interrupt_fails_the_job_on_the_next_tick(run, run_json, ready):
    job = submit(run_json)
    run("scheduler", "tick")
    instance_id = run_json("fleet", "list")[0]["instance_id"]
    assert f"interrupted {instance_id}" in run("fleet", "interrupt", instance_id).output
    assert run_json("fleet", "list", "--state", "terminated")[0]["state_reason"] == (
        "Server.InternalError"
    )
    assert run_json("scheduler", "tick")["lost"] == [job["id"]]
    shown = run_json("job", "show", job["id"])
    assert (shown["status"], shown["failure_reason"]) == ("failed", "instance_lost")
    lost = run_json("events", "tail", "--name", "aws.instance.lost")
    assert [e["payload"]["instance_id"] for e in lost] == [instance_id]


def test_fleet_interrupt_unknown_instance(run, ready):
    result = run("fleet", "interrupt", "i-00000000000000000", ok=False)
    assert result.exit_code == 1
    assert "InvalidInstanceID.NotFound" in result.output


def test_events_tail(run, run_json, ready):
    submit(run_json)
    events = run_json("events", "tail", "-n", 2)
    assert [e["name"] for e in events] == ["quota.changed", "job.submitted"]
    assert events[1]["payload"]["gpu_type"] == "a10g"
    only = run_json("events", "tail", "--name", "account.created")
    assert [e["payload"]["name"] for e in only] == ["Acme Robotics"]
    table = run("events", "tail", "-n", 1).output.splitlines()
    assert table[0].split() == ["ID", "CREATED_AT", "NAME", "PAYLOAD"]
    assert '"job_id": 1' in table[1]
    assert run("events", "tail", "--name", "job.exploded", ok=False).exit_code == 2


def test_cli_and_core_share_one_database(run, run_json, ready):
    conn = db.connect()
    try:
        assert accounts.list_all(conn)[0].name == "Acme Robotics"
        assert quota.get(conn, "a10g").quota == 8
        job = submit(run_json)
        assert jobs.get(conn, job["id"]).status == jobs.PENDING
    finally:
        conn.close()


def test_version_and_help(run):
    assert run("--version").output.strip() == "plentiful, version 0.9.4"
    commands = run("--help").output
    for group in (
        "account", "db", "evaluation", "events", "fleet", "job", "quota", "scheduler", "suite",
    ):
        assert group in commands
