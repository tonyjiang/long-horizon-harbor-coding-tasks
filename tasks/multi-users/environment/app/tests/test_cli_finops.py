"""The commitment, budget, reconcile, export and zone command groups."""

import json
import os
import subprocess
import sys

import pytest
from click.testing import CliRunner

from plentiful import cli, cli_finops, clock, ec2_billing, reconcile
from plentiful.costs import commitments

from billing_helpers import at, close_march, create_suites, run_evaluation, run_job, set_aws_prices

SWE = "swe-long-horizon"


@pytest.fixture
def run(conn):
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
def march(conn, account, aws, fleet):
    set_aws_prices(conn)
    create_suites(conn)
    commitments.purchase(conn, "g5.xlarge", 10, "0.60", "2026-03", "2026-03")
    run_evaluation(conn, aws, account, SWE, 25, "2026-03-05 10:00:00")
    run_job(conn, aws, account, "2026-03-25 10:00:00", 3600, gpu_type="h100")
    close_march()


@pytest.fixture
def bill_file(conn, march, tmp_path):
    path = tmp_path / "aws-bill-2026-03.csv"
    path.write_text(reconcile.render_csv(reconcile.expected_lines(conn, 2026, 3)))
    return path


def test_groups_are_attached_from_the_table(run):
    listed = run("--help").output
    for name, target in cli.EXTRA_GROUPS.items():
        assert name in listed
        module, _, attribute = target.partition(":")
        assert cli.main.commands[name] is getattr(sys.modules[module], attribute)
    assert cli.main.commands["budget"] is cli_finops.budget_group


def test_python_dash_m_runs_the_same_cli(conn, tmp_path):
    env = dict(os.environ, PLENTIFUL_VAR_DIR=str(tmp_path))
    result = subprocess.run(
        [sys.executable, "-m", "plentiful.cli", "commitment", "list"],
        capture_output=True, text=True, env=env,
    )
    assert (result.returncode, result.stdout.strip()) == (0, "(none)")


# -- commitment ---------------------------------------------------------------


def test_commitment_commands(run, run_json, conn):
    bought = run_json(
        "commitment", "purchase", "p5.4xlarge", 400, "4.472", "--from", "2026-03", "--to",
        "2026-08", "--note", "one year",
    )
    assert bought == {
        "id": 1,
        "instance_type": "p5.4xlarge",
        "hours_per_month": 400,
        "usd_per_hour": "4.4720",
        "start_month": "2026-03",
        "end_month": "2026-08",
        "note": "one year",
    }
    assert run_json("commitment", "list") == [bought]
    assert run_json("commitment", "list", "--month", "2026-09") == []
    assert run_json("commitment", "list", "--type", "g5.xlarge") == []
    header = run("commitment", "list").output.splitlines()[0].split()
    assert header == [column.upper() for column in cli.COLUMNS["commitment"]]
    assert run_json("commitment", "end", 1, "2026-05")["end_month"] == "2026-05"
    clash = run("commitment", "purchase", "p5.4xlarge", 1, "4", "--from", "2026-05", "--to",
                "2026-06", ok=False)
    assert (clash.exit_code, "already covers p5.4xlarge" in clash.output) == (1, True)
    assert run("commitment", "end", 7, "2026-05", ok=False).output == (
        "Error: no commitment with id 7\n"
    )
    assert run("commitment", "purchase", "p5.4xlarge", 1, "4", "--from", "May", "--to",
               "2026-06", ok=False).exit_code == 2


def test_commitment_utilisation(run_json, march):
    (row,) = run_json("commitment", "utilisation", "2026-03")
    assert list(row) == cli.COLUMNS["commitment_month"]
    assert (row["used_seconds"], row["unused_seconds"], row["used_percent"]) == (
        10800, 25200, "30.00",
    )
    assert (row["commitment_usd"], row["unused_commitment_usd"]) == ("6.00", "4.20")
    assert run_json("commitment", "utilisation", "2026-04") == []
    assert run_json("commitment", "utilisation") == [row]
    (by_month,) = run_json("cost", "by-month")
    assert (by_month["aws_reserved_seconds"], by_month["unused_commitment_usd"]) == (10800, "4.20")
    (margin,) = run_json("margin", "by-month")
    assert (margin["unused_commitment_usd"], margin["margin_usd"]) == ("4.20", "287.12")


# -- budget -------------------------------------------------------------------


def test_budget_commands(run, run_json, conn, account, aws, march):
    assert run_json("budget", "set", "2026-03", "10", "--note", "plan") == {
        "month": "2026-03", "budget_usd": "10.00", "note": "plan",
        "updated_at": "2026-04-01T06:00:00Z",
    }
    assert [b["month"] for b in run_json("budget", "list")] == ["2026-03"]
    status = run_json("budget", "status", "2026-03")
    assert list(status) == cli.COLUMNS["budget_status"]
    assert (status["spent_usd"], status["forecast_usd"], status["state"]) == (
        "8.68", "12.88", "exceeded",
    )
    history = run_json("budget", "history")
    assert [(m["month"], m["state"]) for m in history] == [
        ("2026-03", "exceeded"), ("2026-04", "ok"),
    ]
    assert run("budget", "check").output == "no new alerts\n"
    run_job(conn, aws, account, "2026-04-02 10:00:00", 36000, gpu_type="h100")
    clock.freeze(at("2026-04-11 00:00:00"))
    raised = run_json("budget", "check")
    assert [(a["month"], a["threshold_percent"]) for a in raised] == [
        ("2026-04", 80), ("2026-04", 100),
    ]
    assert run_json("budget", "check") == []
    assert run_json("budget", "alerts", "--month", "2026-04") == raised
    assert "MONTH" in run("budget", "alerts").output
    assert run("budget", "set", "2026-05", "0", ok=False).output == (
        "Error: a budget must be positive, got 0.00\n"
    )


# -- reconcile ----------------------------------------------------------------


def test_reconcile_import_run_show(run, run_json, bill_file):
    bill = run_json("reconcile", "import", bill_file)
    assert list(bill) == cli.COLUMNS["aws_bill"]
    assert (bill["month"], bill["usage_lines"], bill["fee_lines"], bill["total_usd"]) == (
        "2026-03", 7, 1, "12.88",
    )
    assert bill["source"] == str(bill_file)
    assert [b["month"] for b in run_json("reconcile", "bills")] == ["2026-03"]
    result = run_json("reconcile", "run", "2026-03")
    assert (result["status"], result["matched"], result["difference_usd"]) == (
        "reconciled", 8, "0.00",
    )
    shown = run_json("reconcile", "show", "2026-03")
    assert shown["items"] == [] and shown["id"] == result["id"]
    everything = run_json("reconcile", "show", "2026-03", "--all")["items"]
    assert len(everything) == 8 and list(everything[0]) == cli.COLUMNS["reconciliation_item"]
    assert len(run_json("reconcile", "show", "2026-03", "--status", "matched")["items"]) == 8
    table = run("reconcile", "show", "2026-03").output
    assert "status             reconciled" in table and table.rstrip().endswith("(none)")
    assert run("reconcile", "show", "2026-03", "--all", "--findings", ok=False).exit_code == 2
    again = run("reconcile", "import", bill_file, ok=False)
    assert "already imported" in again.output
    assert run_json("reconcile", "import", bill_file, "--replace", "--month", "2026-03")
    assert run("reconcile", "show", "2026-03", ok=False).output == (
        "Error: the bill for 2026-03 has not been reconciled\n"
    )


def test_reconcile_shows_findings(run, run_json, bill_file):
    ghost = "i-0123456789abcdef0"
    with open(bill_file, "a") as handle:
        handle.write(
            f"Usage,{ghost},g5.xlarge,us-east-1a,2026-03-05T10:00:00Z,"
            "2026-03-05T12:00:00Z,7200,1.006000,2.012000\n"
        )
    run("reconcile", "import", bill_file)
    result = run_json("reconcile", "run", "2026-03")
    assert (result["status"], result["missing_on_ours"], result["difference_usd"]) == (
        "discrepancies", 1, "2.01",
    )
    (finding,) = run_json("reconcile", "show", "2026-03", "--findings")["items"]
    assert (finding["status"], finding["aws_instance_id"], finding["billed_usd"]) == (
        "missing_on_ours", ghost, "2.01",
    )


def test_reconcile_import_lists_what_is_wrong_with_a_file(run, tmp_path, conn):
    path = tmp_path / "bad.csv"
    path.write_text(
        ",".join(reconcile.HEADER) + "\n"
        "Usage,i-nope,g5.xlarge,us-east-1a,2026-03-05T10:00:00Z,2026-03-05T12:00:00Z,7200,1,2\n"
        "Usage,i-0123456789abcdef0,g5.xlarge,us-east-1a,yesterday,2026-03-05T12:00:00Z,7200,1,2\n"
    )
    result = run("reconcile", "import", path, ok=False)
    assert result.exit_code == 1
    assert "line 2, instance_id: not an EC2 instance id: 'i-nope'" in result.output
    assert "line 3, start: not a UTC timestamp: 'yesterday'" in result.output
    assert result.output.endswith("Error: 2 problem(s) in the file; nothing was imported\n")
    assert reconcile.bills(conn) == []


def test_reconcile_expected_writes_our_side(run, bill_file, tmp_path):
    assert run("reconcile", "expected", "2026-03").output == bill_file.read_text()
    out = tmp_path / "ours.csv"
    assert run("reconcile", "expected", "2026-03", "--out", out).output == f"wrote {out}\n"
    assert out.read_text() == bill_file.read_text()


# -- export -------------------------------------------------------------------


def test_export_journal(run, run_json, march, tmp_path):
    document = json.loads(run("export", "journal", "--month", "2026-03").output)
    assert (document["schema"], document["month"]) == ("journal-v1", "2026-03")
    assert document["totals"] == {"debit_usd": "312.88", "credit_usd": "312.88"}
    out = tmp_path / "journal.csv"
    run("export", "journal", "--month", "2026-03", "--format", "csv", "--out", out)
    lines = out.read_text().splitlines()
    assert lines[0].split(",")[:6] == [
        "month", "line", "account_code", "account_name", "debit_usd", "credit_usd",
    ]
    assert len(lines) == 1 + len(document["lines"])
    listed = run_json("export", "list")
    assert [(e["month"], e["format"], e["lines"]) for e in listed] == [
        ("2026-03", "json", 6), ("2026-03", "csv", 6),
    ]
    assert list(listed[0]) == cli.COLUMNS["journal_export"]
    assert run("export", "journal", ok=False).exit_code == 2


def test_export_contacts(run, run_json, march, tmp_path):
    document = json.loads(run("export", "contacts", "--month", "2026-03").output)
    assert (document["schema"], document["month"]) == ("contacts-v1", "2026-03")
    assert [a["primary_contact"] for a in document["accounts"]] == [
        {"email": "ops@acme.test", "role": "owner"}
    ]
    out = tmp_path / "contacts.csv"
    run("export", "contacts", "--month", "2026-03", "--format", "csv", "--out", out)
    assert out.read_text().splitlines()[0].split(",")[:3] == ["month", "account_id", "account_name"]
    listed = run_json("export", "list", "--kind", "contacts")
    assert [(e["month"], e["format"], e["accounts"]) for e in listed] == [
        ("2026-03", "json", 1), ("2026-03", "csv", 1),
    ]
    assert list(listed[0]) == cli.COLUMNS["contact_export"]
    assert run_json("export", "list") == []


# -- zone ---------------------------------------------------------------------


def test_zone_health(run_json, run, march):
    zones = run_json("zone", "health", "--window-days", 40)
    assert [list(zone) for zone in zones] == [cli.COLUMNS["zone_health"]] * 3
    assert [(z["zone"], z["launched"], z["lost"], z["avoided"]) for z in zones] == [
        ("us-east-1a", 3, 0, False), ("us-east-1b", 2, 0, False), ("us-east-1c", 2, 0, False),
    ]
    assert run("zone", "health").output.splitlines()[0].split() == [
        "ZONE", "WINDOW_DAYS", "LAUNCHED", "LOST", "LOSS_PERCENT", "AVOIDED",
    ]


# -- the old helpers ----------------------------------------------------------


def test_ec2_billing_helpers_still_work():
    assert ec2_billing.billable_seconds("2026-03-05T10:00:00Z", "2026-03-05T10:00:20Z") == 60
    assert ec2_billing.billable_seconds("2026-03-05T10:00:00Z", "2026-03-05T11:00:00Z") == 3600
    assert ec2_billing.micro(ec2_billing.unrounded(60, "1.006")) == ec2_billing.micro("0.016767")
    with pytest.warns(DeprecationWarning, match="plentiful.ec2_billing is deprecated"):
        import importlib

        importlib.reload(ec2_billing)
