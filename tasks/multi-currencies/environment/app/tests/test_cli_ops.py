"""The report, import and outbox command groups."""

import csv
import io
import json

import pytest
from click.testing import CliRunner

from plentiful import cli, clock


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
    run("db", "upgrade")
    run("account", "create", "Acme Robotics", "ops@acme.test")
    run("quota", "set", "a10g", 8)
    run("quota", "set", "h100", 2)


@pytest.fixture
def failed_job(run, run_json, ready):
    """A 2-GPU a10g job that ran for an hour and failed."""
    job = run_json("job", "submit", "--account", 1, "--name", "train", "--gpu-type", "a10g",
                   "--gpu-count", 2)
    run("scheduler", "tick")
    clock.advance(hours=1)
    run("job", "fail", job["id"], "--reason", "oom")
    return job


# -- report -----------------------------------------------------------------


def test_report_list(run, run_json):
    listed = run_json("report", "list")
    assert [r["name"] for r in listed] == [
        "aws_spend", "budget_burn", "capacity_headroom", "commitment_utilisation",
        "fleet_utilisation", "job_cost_audit", "job_outcomes", "queue_wait", "zone_health",
    ]
    assert listed[4]["title"] == "Fleet utilisation by GPU type and day"
    assert listed[4]["params"] == "start=today-14d, end=today, gpu_type"
    assert run("report", "list").output.splitlines()[0].split() == ["NAME", "TITLE", "PARAMS"]


def test_report_run_table(run, failed_job):
    lines = run("report", "run", "job_outcomes").output.splitlines()
    assert lines[0] == "Job outcomes and failure reasons by account"
    assert lines[1].split()[:4] == ["ACCOUNT", "JOBS", "OPEN", "SUCCEEDED"]
    assert lines[3].split() == [
        "Acme", "Robotics", "1", "0", "0", "0", "1", "0", "0", "0", "1", "0.00", "2.00",
    ]
    assert lines[5].split()[0] == "TOTAL"


def test_report_run_csv_with_params(run, failed_job):
    output = run(
        "report", "run", "fleet_utilisation", "-p", "start=2026-03-02", "-p", "end=2026-03-03",
        "--param", "gpu_type=a10g", "--format", "csv",
    ).output
    rows = list(csv.DictReader(io.StringIO(output)))
    assert rows[0] == {
        "day": "2026-03-02", "gpu_type": "a10g", "jobs": "1", "gpu_hours": "2.00", "quota": "8",
        "quota_hours": "192.00", "idle_hours": "190.00", "utilisation_percent": "1.04",
    }
    assert rows[1]["day"] == "TOTAL"


def test_report_run_json(run, failed_job):
    output = run("report", "run", "queue_wait", "--format", "json").output
    data = json.loads(output)
    assert data["params"]["slow_after_s"] == 300
    assert data["rows"][0]["gpu_type"] == "a10g"
    assert data["totals"] is None


def test_report_run_sql(run):
    output = run("report", "run", "aws_spend", "--sql").output
    assert output.startswith("SELECT u.instance_type AS instance_type,")
    assert "LEFT JOIN job_costs c ON" in output


def test_report_errors(run, ready):
    unknown = run("report", "run", "revenue", ok=False)
    assert (unknown.exit_code, "no report named 'revenue'" in unknown.output) == (1, True)
    bad_value = run("report", "run", "queue_wait", "-p", "start=yesterday", ok=False)
    assert (bad_value.exit_code, "start must be a date" in bad_value.output) == (1, True)
    bad_name = run("report", "run", "queue_wait", "-p", "since=2026-01-01", ok=False)
    assert "unknown parameter 'since'" in bad_name.output
    malformed = run("report", "run", "queue_wait", "-p", "start", ok=False)
    assert (malformed.exit_code, "is not name=value" in malformed.output) == (2, True)
    assert run("report", "run", "queue_wait", "--format", "xml", ok=False).exit_code == 2


# -- import -----------------------------------------------------------------


def test_import_quota(run, run_json, ready, tmp_path):
    path = tmp_path / "quota.csv"
    path.write_text("gpu_type,quota\na10g,16\nl4,12\n")
    assert run("import", "quota", path, "--dry-run").output.strip() == (
        "dry run: 2 row(s) are fine; nothing was imported"
    )
    assert {q["gpu_type"]: q["quota"] for q in run_json("quota", "show")}["a10g"] == 8
    assert run("import", "quota", path).output.strip() == "imported 2 row(s)"
    assert {q["gpu_type"]: q["quota"] for q in run_json("quota", "show")} == {
        "a10g": 16, "h100": 2, "l4": 12,
    }
    assert run_json("events", "tail", "-n", 1)[0]["name"] == "import.completed"


def test_import_reports_every_bad_row_and_imports_nothing(run, run_json, ready, tmp_path):
    path = tmp_path / "quota.csv"
    path.write_text("gpu_type,quota\na10g,16\nv100,2\nl4,lots\n")
    result = run("import", "quota", path, ok=False)
    assert result.exit_code == 1
    assert "line 3, gpu_type: unknown gpu type: 'v100'" in result.output
    assert "line 4, quota: not a whole number: 'lots'" in result.output
    assert "2 problem(s) in the file; nothing was imported" in result.output
    assert {q["gpu_type"]: q["quota"] for q in run_json("quota", "show")}["a10g"] == 8


def test_import_aws_prices_feeds_the_spend_report(run, failed_job, tmp_path):
    path = tmp_path / "prices.csv"
    path.write_text("instance_type,usd_per_hour,effective_from\ng5.xlarge,1.006,2026-01-01\n")
    assert run("import", "aws-prices", path).output.strip() == "imported 1 row(s)"
    output = run("report", "run", "aws_spend", "--format", "csv").output
    rows = list(csv.DictReader(io.StringIO(output)))
    assert (rows[0]["instance_type"], rows[0]["az"], rows[0]["aws_cost_usd"]) == (
        "g5.xlarge", "us-east-1a", "2.01",
    )


def test_import_needs_an_existing_file(run, ready):
    assert run("import", "quota", "nowhere.csv", ok=False).exit_code == 2


# -- outbox -----------------------------------------------------------------


def test_outbox_list_show_and_mark_sent(run, run_json, ready):
    run("suite", "create", "quick-check", "Quick check", "--gpu-type", "a10g",
        "--trials-per-shard", 10, "--shard-runtime", 600)
    run("evaluation", "submit", "--account", 1, "--suite", "quick-check", "--model", "m",
        "--trials", 5)
    clock.advance(hours=1)
    run("evaluation", "cancel", 1)
    (email,) = run_json("outbox", "list")
    assert email["recipient"] == "ops@acme.test"
    assert email["subject"] == "Evaluation 1 (Quick check) was cancelled"
    assert (email["event_name"], email["sent_at"]) == ("evaluation.cancelled", None)
    shown = run_json("outbox", "show", email["id"])
    assert (shown["evaluation_id"], shown["job_id"]) == (1, None)
    assert shown["body"].startswith("Hello Acme Robotics,")
    assert run("outbox", "list").output.splitlines()[0].split() == [
        "ID", "CREATED_AT", "SENT_AT", "RECIPIENT", "EVENT_NAME", "SUBJECT",
    ]

    assert run("outbox", "mark-sent", email["id"]).output.strip() == "marked 1 email(s) as sent"
    assert run_json("outbox", "list", "--pending") == []
    assert run_json("outbox", "list")[0]["sent_at"] == "2026-03-02T10:00:00Z"
    assert run("outbox", "mark-sent", "--all").output.strip() == "marked 0 email(s) as sent"


def test_outbox_errors(run, ready):
    assert run("outbox", "list").output.strip() == "(none)"
    missing = run("outbox", "show", 7, ok=False)
    assert (missing.exit_code, "no email with id 7" in missing.output) == (1, True)
    assert run("outbox", "mark-sent", ok=False).exit_code == 2
    assert run("outbox", "mark-sent", 1, "--all", ok=False).exit_code == 2


def test_cli_registers_notifications_and_lists_new_groups(run, run_json, ready):
    run("account", "suspend", 1)
    assert [e["subject"] for e in run_json("outbox", "list", "--account", 1)] == [
        "Your Plentiful account has been suspended"
    ]
    commands = run("--help").output
    for group in ("report", "import", "outbox"):
        assert group in commands
