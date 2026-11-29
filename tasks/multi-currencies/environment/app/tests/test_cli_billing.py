"""The price, aws-price, discount, credit, invoice, cost and margin command groups."""

import json

import pytest
from click.testing import CliRunner

from plentiful import cli, clock
from plentiful.api import breakdowns

from billing_helpers import (
    at,
    close_march,
    create_suites,
    deliver,
    lose_instance,
    run_evaluation,
    run_job,
    running_jobs,
    set_aws_prices,
    start_evaluation,
)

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
def other(run):
    run("account", "create", "Globex", "it@globex.test")


@pytest.fixture
def priced(conn, fleet):
    set_aws_prices(conn)
    create_suites(conn)


@pytest.fixture
def march(conn, account, aws, priced):
    """25 SWE trials (300.00, AWS 3.03), 30 vision (135.00, 0.40), 10 SWE with a
    lost first job (120.00, AWS 0.34 wasted + 0.50), and an hour of overhead (0.80)."""
    run_evaluation(conn, aws, account, SWE, 25, "2026-03-05 10:00:00")
    run_evaluation(conn, aws, account, "vision-quick", 30, "2026-03-12 10:00:00", seconds=900)
    retried = start_evaluation(conn, aws, account, SWE, 10, "2026-03-20 10:00:00")
    lose_instance(conn, aws, running_jobs(conn, retried)[0], 600)
    deliver(conn, aws, retried, 900)
    run_job(conn, aws, account, "2026-03-25 10:00:00", 3600, gpu_type="l4")
    close_march()


def table(output):
    """A printed table as a list of {COLUMN: cell}. Cells here have no spaces."""
    header, *rows = [line.split() for line in output.splitlines() if line.strip()]
    return [dict(zip(header, row)) for row in rows]


# -- price ------------------------------------------------------------------


def test_price_set_list_history(run, run_json, priced):
    changed = run_json("price", "set", SWE, "15.5", "--from", "2026-04-01")
    assert (changed["usd_per_trial"], changed["effective_from"]) == (
        "15.50",
        "2026-04-01T00:00:00Z",
    )
    listed = {p["suite_slug"]: p for p in run_json("price", "list")}
    assert listed[SWE]["usd_per_trial"] == "12.00"
    assert listed[SWE]["effective_until"] == "2026-04-01T00:00:00Z"
    assert listed["vision-quick"]["usd_per_trial"] == "4.50"
    history = run_json("price", "history", SWE)
    assert [(p["usd_per_trial"], p["effective_until"]) for p in history] == [
        ("12.00", "2026-04-01T00:00:00Z"),
        ("15.50", None),
    ]
    assert len(run_json("price", "history")) == 5
    rows = table(run("price", "history", SWE).output)
    assert [r["USD_PER_TRIAL"] for r in rows] == ["12.00", "15.50"]


def test_price_errors(run, priced):
    unknown = run("price", "set", "nope", "1.00", ok=False)
    assert (unknown.exit_code, "no evaluation suite" in unknown.output) == (1, True)
    junk = run("price", "set", SWE, "twelve", ok=False)
    assert (junk.exit_code, "not a dollar amount" in junk.output) == (1, True)
    zero = run("price", "set", SWE, "0", ok=False)
    assert (zero.exit_code, "must be positive" in zero.output) == (1, True)
    assert run("price", "set", SWE, "1.00", "--from", "tomorrow", ok=False).exit_code == 2
    assert run("price", "history", "nope", ok=False).exit_code == 1


# -- aws-price --------------------------------------------------------------


def test_aws_price_set_list_history(run, run_json, priced):
    assert [(p["instance_type"], p["usd_per_hour"]) for p in run_json("aws-price", "list")] == [
        ("g5.xlarge", "1.0060"),
        ("g6.xlarge", "0.8048"),
        ("p5.4xlarge", "6.8800"),
    ]
    changed = run_json("aws-price", "set", "g5.xlarge", "1.2125", "--from", "2026-04-01")
    assert changed["usd_per_hour"] == "1.2125"
    history = run_json("aws-price", "history", "g5.xlarge")
    assert [(p["usd_per_hour"], p["effective_until"]) for p in history] == [
        ("1.0060", "2026-04-01T00:00:00Z"),
        ("1.2125", None),
    ]
    rows = table(run("aws-price", "list").output)
    assert rows[1] == {
        "INSTANCE_TYPE": "g6.xlarge",
        "USD_PER_HOUR": "0.8048",
        "EFFECTIVE_FROM": "2026-01-01T00:00:00Z",
    }
    unknown = run("aws-price", "set", "m5.large", "0.10", ok=False)
    assert (unknown.exit_code, "unknown EC2 instance type" in unknown.output) == (1, True)


# -- discount ---------------------------------------------------------------


def test_discount_list_set_remove(run, run_json, priced):
    assert run_json("discount", "list") == [
        {"min_subtotal_usd": "0.00", "below_subtotal_usd": "10000.00", "percent": "0.00"},
        {"min_subtotal_usd": "10000.00", "below_subtotal_usd": "50000.00", "percent": "5.00"},
        {"min_subtotal_usd": "50000.00", "below_subtotal_usd": None, "percent": "10.00"},
    ]
    after = run_json("discount", "set", "400", "7.5")
    assert [(t["min_subtotal_usd"], t["percent"]) for t in after][1] == ("400.00", "7.50")
    after = run_json("discount", "remove", "10000.00")
    assert [t["min_subtotal_usd"] for t in after] == ["0.00", "400.00", "50000.00"]
    missing = run("discount", "remove", "10000.00", ok=False)
    assert (missing.exit_code, "no discount tier at 10000.00" in missing.output) == (1, True)
    too_much = run("discount", "set", "1", "100", ok=False)
    assert (too_much.exit_code, "below 100" in too_much.output) == (1, True)


# -- credit -----------------------------------------------------------------


def test_credit_grant_balances_show_ledger(run, run_json, account, other):
    granted = run_json("credit", "grant", 1, "250", "--kind", "prepaid", "--expires",
                       "2026-12-31", "--note", "wire 22")
    assert granted == {
        "id": 1,
        "account_id": 1,
        "kind": "prepaid",
        "credit_usd": "250.00",
        "remaining_usd": "250.00",
        "expires_at": "2026-12-31T00:00:00Z",
        "expired": 0,
        "note": "wire 22",
        "granted_at": "2026-03-02T09:00:00Z",
    }
    run("credit", "grant", 1, "40.5")
    run("credit", "grant", 2, "10")
    assert run_json("credit", "balances") == [
        {
            "account_id": 1,
            "name": "Acme Robotics",
            "balance_usd": "290.50",
            "prepaid_usd": "250.00",
            "promotional_usd": "40.50",
        },
        {
            "account_id": 2,
            "name": "Globex",
            "balance_usd": "10.00",
            "prepaid_usd": "0.00",
            "promotional_usd": "10.00",
        },
    ]
    assert [g["remaining_usd"] for g in run_json("credit", "show", 1)] == ["250.00", "40.50"]
    ledger = run_json("credit", "ledger", 1)
    assert [(e["entry"], e["credit_usd"], e["note"]) for e in ledger] == [
        ("grant", "250.00", "wire 22"),
        ("grant", "40.50", ""),
    ]
    assert "290.50" in run("credit", "balances").output


def test_credit_errors(run, account):
    nobody = run("credit", "grant", 99, "5.00", ok=False)
    assert (nobody.exit_code, "no account with id 99" in nobody.output) == (1, True)
    zero = run("credit", "grant", 1, "0", ok=False)
    assert (zero.exit_code, "must be positive" in zero.output) == (1, True)
    assert run("credit", "grant", 1, "5.00", "--kind", "gift", ok=False).exit_code == 2
    assert run("credit", "show", 99, ok=False).exit_code == 1
    assert run("credit", "ledger", 99, ok=False).exit_code == 1


# -- invoice ----------------------------------------------------------------


def test_invoice_flow_run_issue_pay(run, run_json, march):
    run("credit", "grant", 1, "55.00")
    (draft,) = run_json("invoice", "run", "2026-03")
    assert (draft["status"], draft["number"], draft["trials"]) == ("draft", None, 65)
    assert (draft["subtotal_usd"], draft["credit_applied_usd"], draft["total_usd"]) == (
        "555.00",
        "55.00",
        "500.00",
    )
    # Running the month again rebuilds the same draft; nothing is billed twice.
    assert run_json("invoice", "run", "2026-03", "--account", 1) == [draft]
    assert len(run_json("invoice", "list")) == 1

    shown = run_json("invoice", "show", draft["id"])
    assert [(line["kind"], line["suite_slug"], line["trials"], line["line_usd"])
            for line in shown["lines"]] == [
        ("trials", "swe-long-horizon", 35, "420.00"),
        ("trials", "vision-quick", 30, "135.00"),
        ("credit", None, None, "-55.00"),
    ]
    assert [(e["evaluation_id"], e["charge_usd"]) for e in shown["evaluations"]] == [
        (1, "300.00"),
        (2, "135.00"),
        (3, "120.00"),
    ]

    issued = run_json("invoice", "issue", draft["id"])
    assert (issued["status"], issued["number"], issued["due_at"]) == (
        "issued",
        "INV-202603-000001",
        "2026-05-01T06:00:00Z",
    )
    assert run_json("invoice", "run", "2026-03")[0]["status"] == "issued"
    clock.advance(hours=24)
    paid = run_json("invoice", "pay", draft["id"], "--reference", "wire 4471")
    assert (paid["status"], paid["paid_at"], paid["payment_reference"]) == (
        "paid",
        "2026-04-02T06:00:00Z",
        "wire 4471",
    )
    assert [i["status"] for i in run_json("invoice", "list", "--status", "paid")] == ["paid"]
    assert run_json("invoice", "list", "--status", "draft") == []


def test_invoice_show_table_prints_two_decimals(run, march):
    run("invoice", "run", "2026-03")
    output = run("invoice", "show", 1).output
    assert "subtotal_usd        555.00" in output
    assert "total_usd           555.00" in output
    assert "Long-horizon SWE, 35 trials" in output
    assert "420.00" in output and "135.00" in output
    listing = table(run("invoice", "list").output)
    assert (listing[0]["STATUS"], listing[0]["TOTAL_USD"]) == ("draft", "555.00")


def test_invoice_void_frees_the_month(run, run_json, march):
    run("credit", "grant", 1, "55.00")
    (draft,) = run_json("invoice", "run", "2026-03")
    run("invoice", "issue", draft["id"])
    assert run_json("credit", "balances") == []
    voided = run_json("invoice", "void", draft["id"], "--reason", "wrong price")
    assert (voided["status"], voided["void_reason"], voided["evaluations"]) == (
        "void",
        "wrong price",
        [],
    )
    assert run_json("credit", "balances")[0]["balance_usd"] == "55.00"
    (rerun,) = run_json("invoice", "run", "2026-03")
    assert (rerun["id"] != draft["id"], rerun["status"], rerun["total_usd"]) == (
        True,
        "draft",
        "500.00",
    )
    assert [i["status"] for i in run_json("invoice", "list")] == ["draft", "void"]


def test_invoice_errors(run, run_json, march):
    assert run("invoice", "run", "2026-13", ok=False).exit_code == 2
    assert run("invoice", "run", "March", ok=False).exit_code == 2
    assert run_json("invoice", "run", "2026-02") == []
    clock.freeze(at("2026-03-31 23:59:59"))
    early = run("invoice", "run", "2026-03", ok=False)
    assert (early.exit_code, "2026-03 is not over yet" in early.output) == (1, True)
    close_march()
    (draft,) = run_json("invoice", "run", "2026-03")
    early_pay = run("invoice", "pay", draft["id"], ok=False)
    assert (early_pay.exit_code, "is draft, expected issued" in early_pay.output) == (1, True)
    missing = run("invoice", "show", 99, ok=False)
    assert (missing.exit_code, "no invoice with id 99" in missing.output) == (1, True)
    run("invoice", "issue", draft["id"])
    run("invoice", "pay", draft["id"])
    paid_void = run("invoice", "void", draft["id"], ok=False)
    assert (paid_void.exit_code, "is paid" in paid_void.output) == (1, True)


def test_invoice_receivables(run, run_json, march):
    (draft,) = run_json("invoice", "run", "2026-03")
    assert run_json("invoice", "receivables") == []
    run("invoice", "issue", draft["id"])
    clock.freeze(at("2026-05-02 00:00:00"))
    assert run_json("invoice", "receivables") == [
        {
            "account_id": 1,
            "name": "Acme Robotics",
            "owner_email": "ops@acme.test",
            "open_invoices": 1,
            "overdue_invoices": 1,
            "outstanding_usd": "555.00",
            "overdue_usd": "555.00",
            "oldest_due_at": "2026-05-01T06:00:00Z",
        }
    ]


# -- cost -------------------------------------------------------------------


def test_cost_breakdowns(run, run_json, march):
    (acme,) = run_json("cost", "by-account", "2026-03")
    assert (acme["account_name"], acme["evaluations"], acme["jobs"], acme["wasted_jobs"]) == (
        "Acme Robotics",
        3,
        7,
        1,
    )
    assert (acme["aws_cost_usd"], acme["delivered_aws_cost_usd"], acme["wasted_aws_cost_usd"]) == (
        "4.27",
        "3.93",
        "0.34",
    )
    by_suite = run_json("cost", "by-suite", "2026-03")
    assert [(r["suite_slug"], r["aws_cost_usd"]) for r in by_suite] == [
        ("swe-long-horizon", "3.87"),
        ("vision-quick", "0.40"),
    ]
    by_type = run_json("cost", "by-instance-type", "2026-03")
    assert [
        (r["instance_type"], r["aws_cost_usd"], r["overhead_aws_cost_usd"]) for r in by_type
    ] == [
        ("g5.xlarge", "3.87", "0.00"),
        ("g6.xlarge", "1.20", "0.80"),
    ]
    (month,) = run_json("cost", "by-month")
    assert (month["month"], month["aws_cost_usd"], month["overhead_aws_cost_usd"]) == (
        "2026-03",
        "5.07",
        "0.80",
    )
    assert run_json("cost", "wasted", "2026-03") == [
        {
            "job_ending": "instance_lost",
            "wasted_jobs": 1,
            "wasted_aws_instance_seconds": 1200,
            "wasted_aws_cost_usd": "0.34",
        }
    ]
    by_evaluation = run_json("cost", "by-evaluation", "--account", 1)
    assert [(r["evaluation_id"], r["aws_cost_usd"]) for r in by_evaluation] == [
        (1, "3.03"),
        (2, "0.40"),
        (3, "0.84"),
    ]
    rows = table(run("cost", "by-instance-type", "2026-03").output)
    assert [(r["INSTANCE_TYPE"], r["AWS_COST_USD"]) for r in rows] == [
        ("g5.xlarge", "3.87"),
        ("g6.xlarge", "1.20"),
    ]
    assert run("cost", "by-account", "2026-04").output.strip() == "(none)"


def test_cost_of_one_evaluation(run, run_json, march):
    one = run_json("cost", "evaluation", 3)
    assert (one["jobs"], one["wasted_jobs"], one["aws_cost_usd"]) == (2, 1, "0.84")
    assert [
        (j["outcome"], j["job_ending"], j["aws_usd_per_hour"], j["aws_cost_usd"])
        for j in one["jobs_costed"]
    ] == [
        ("wasted", "instance_lost", "1.0060", "0.34"),
        ("delivered", "succeeded", "1.0060", "0.50"),
    ]
    output = run("cost", "evaluation", 3).output
    assert "aws_cost_usd          0.84" in output
    assert "AWS_USD_PER_HOUR" in output and "1.0060" in output
    missing = run("cost", "evaluation", 99, ok=False)
    assert (missing.exit_code, "no evaluation with id 99" in missing.output) == (1, True)


def test_uncosted_usage_blocks_margin_until_priced(run, run_json, conn, account, aws, fleet):
    create_suites(conn)
    run_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    close_march()
    (gap,) = run_json("cost", "uncosted")
    assert (gap["instance_type"], gap["aws_instance_seconds"]) == ("g5.xlarge", 3600)
    assert run_json("cost", "uncosted", "--from", "2026-04-01") == []
    blocked = run("margin", "by-month", ok=False)
    assert (blocked.exit_code, "no on-demand price for g5.xlarge" in blocked.output) == (1, True)
    run("aws-price", "set", "g5.xlarge", "1.006", "--from", "2026-01-01")
    assert run_json("cost", "uncosted") == []
    (month,) = run_json("margin", "by-month")
    assert (month["revenue_usd"], month["aws_cost_usd"], month["margin_usd"]) == (
        "120.00",
        "1.01",
        "118.99",
    )


# -- margin -----------------------------------------------------------------


def test_margin_breakdowns(run, run_json, march):
    (acme,) = run_json("margin", "by-account", "2026-03")
    assert (acme["charge_usd"], acme["revenue_usd"], acme["aws_cost_usd"]) == (
        "555.00",
        "555.00",
        "4.27",
    )
    assert (acme["margin_usd"], acme["margin_percent"]) == ("550.73", "99.23")
    (month,) = run_json("margin", "by-month")
    assert (month["revenue_usd"], month["aws_cost_usd"], month["overhead_aws_cost_usd"]) == (
        "555.00",
        "4.27",
        "0.80",
    )
    assert (month["margin_usd"], month["margin_percent"]) == ("549.93", "99.09")
    by_suite = run_json("margin", "by-suite", "2026-03")
    assert [(r["suite_slug"], r["revenue_usd"], r["margin_usd"]) for r in by_suite] == [
        ("swe-long-horizon", "420.00", "416.13"),
        ("vision-quick", "135.00", "134.60"),
    ]
    by_evaluation = run_json("margin", "by-evaluation")
    assert [(r["evaluation_id"], r["margin_usd"], r["margin_percent"]) for r in by_evaluation] == [
        (1, "296.97", "98.99"),
        (2, "134.60", "99.70"),
        (3, "119.16", "99.30"),
    ]
    rows = table(run("margin", "by-suite", "2026-03").output)
    assert [(r["SUITE_SLUG"], r["REVENUE_USD"], r["MARGIN_PERCENT"]) for r in rows] == [
        ("swe-long-horizon", "420.00", "99.08"),
        ("vision-quick", "135.00", "99.70"),
    ]


def test_margin_after_discount_and_promotional_credit(run, run_json, march):
    run("discount", "set", "500", "10")
    run("credit", "grant", 1, "50.00")
    run("credit", "grant", 1, "100.00", "--kind", "prepaid")
    (invoice,) = run_json("invoice", "run", "2026-03")
    assert (invoice["discount_usd"], invoice["credit_applied_usd"], invoice["total_usd"]) == (
        "55.50",
        "150.00",
        "349.50",
    )
    (acme,) = run_json("margin", "by-account", "2026-03")
    assert (acme["discount_usd"], acme["promo_credit_usd"], acme["revenue_usd"]) == (
        "55.50",
        "50.00",
        "449.50",
    )
    assert acme["margin_usd"] == "445.23"


# -- the breakdown table ----------------------------------------------------


@pytest.mark.parametrize("name", sorted(breakdowns.BREAKDOWNS))
def test_every_breakdown_is_a_command_with_columns(run, run_json, conn, march, name):
    group, call = name.split(".")
    command = cli.BREAKDOWN_GROUPS[group].commands[call.replace("_", "-")]
    assert command.help
    monthly = breakdowns.BREAKDOWNS[name]["args"] == "month"
    args = ["2026-03"] if monthly else []
    rows = run_json({"costs": "cost", "margin": "margin"}[group], command.name, *args)
    assert rows
    assert list(rows[0]) == cli.COLUMNS[name]
    full = breakdowns.run(conn, name, month=(2026, 3) if monthly else None)
    assert set(cli.COLUMNS[name]) <= set(full[0]), "a column the query does not return"
    for row in rows:
        for column, value in row.items():
            assert not isinstance(value, float), (column, value)
            if column.endswith("_usd") and value is not None:
                assert len(value.split(".")[1]) == 2, (column, value)


def test_money_groups_are_listed(run):
    commands = run("--help").output
    for group in ("price", "aws-price", "discount", "credit", "invoice", "cost", "margin"):
        assert group in commands
