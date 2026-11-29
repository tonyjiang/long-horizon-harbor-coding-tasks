"""The seed: it repeats exactly, its books balance, and every scenario is in it.

The history is seeded twice, once per test session, into two fresh
directories. That takes about twenty seconds, hence the ``slow`` mark.
"""

import hashlib
import hmac
import json
from decimal import Decimal as D

import pytest

from plentiful import budget, clock, db, events, exports, finance, money, reconcile, reports, seed
from plentiful.costs import commitments, job_costs
from plentiful.providers.aws import AwsClient

pytestmark = pytest.mark.slow

END = "2026-03-01T00:00:00Z"


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    """Two independent seed runs: ``(conn, aws, summary)`` each."""
    handlers = {name: list(found) for name, found in events._handlers.items()}
    seeded = []
    for name in ("first", "second"):
        var_dir = tmp_path_factory.mktemp(name)
        conn = db.connect(var_dir / "plentiful.db")
        aws = AwsClient("us-east-1", "481516234200", var_dir / "aws_state.json")
        seeded.append((conn, aws, seed.run(conn, aws)))
    events._handlers.clear()
    events._handlers.update(handlers)
    clock.unfreeze()
    yield seeded
    for conn, _, _ in seeded:
        conn.close()


@pytest.fixture
def data(runs):
    """The first seeded database, with the clock at the end of the history."""
    clock.freeze(seed.END)
    return runs[0][0]


def rows(conn, sql, *params):
    return [tuple(row) for row in conn.execute(sql, params)]


def one(conn, sql, *params):
    return conn.execute(sql, params).fetchone()[0]


def tables(conn):
    return [r[0] for r in rows(conn, "SELECT name FROM sqlite_master WHERE type = 'table'"
                                      " AND name NOT LIKE 'sqlite_%' ORDER BY name")]


# -- determinism ------------------------------------------------------------


def test_two_runs_fill_every_table_identically(runs):
    (first, _, _), (second, _, _) = runs
    assert tables(first) == tables(second)
    for table in tables(first):
        ours = rows(first, f"SELECT * FROM {table} ORDER BY rowid")
        assert ours == rows(second, f"SELECT * FROM {table} ORDER BY rowid"), table


def test_two_runs_leave_the_same_aws_state_file(runs):
    (_, first, _), (_, second, _) = runs
    assert first.state_path.read_bytes() == second.state_path.read_bytes()
    state = json.loads(first.state_path.read_text())
    assert state["capacity"] == {}
    assert state["seq"] == len(state["instances"]) > 2000


def test_two_runs_write_the_same_aws_bills(runs):
    (_, first, _), (_, second, _) = runs
    ours = sorted((first.state_path.parent / "aws-bills").iterdir())
    theirs = sorted((second.state_path.parent / "aws-bills").iterdir())
    assert [path.name for path in ours] == [path.name for path in theirs] == [
        "aws-bill-2025-11.csv", "aws-bill-2025-12.csv", "aws-bill-2026-01.csv",
        "aws-bill-2026-02.csv",
    ]
    for mine, yours in zip(ours, theirs):
        assert mine.read_bytes() == yours.read_bytes(), mine.name


def test_two_runs_write_the_same_webhook_files(runs):
    (_, first, _), (_, second, _) = runs
    ours = sorted((first.state_path.parent / "webhooks").rglob("*.json"))
    theirs = sorted((second.state_path.parent / "webhooks").rglob("*.json"))
    assert [p.relative_to(first.state_path.parent) for p in ours] == [
        p.relative_to(second.state_path.parent) for p in theirs
    ]
    assert len(ours) > 500
    for mine, yours in zip(ours, theirs):
        assert mine.read_bytes() == yours.read_bytes(), mine.name


def test_two_runs_report_the_same_summary(runs):
    assert runs[0][2] == runs[1][2]


def test_api_keys_repeat_and_are_distinct(runs):
    keys = [r[0] for r in rows(runs[0][0], "SELECT api_key FROM accounts ORDER BY id")]
    assert keys == [r[0] for r in rows(runs[1][0], "SELECT api_key FROM accounts ORDER BY id")]
    assert len(set(keys)) == 9
    assert all(key.startswith("pk_live_") and len(key) == 40 for key in keys)


def test_seed_refuses_a_database_that_is_not_empty(runs):
    conn, aws, _ = runs[0]
    with pytest.raises(seed.SeedError, match="already has accounts"):
        seed.run(conn, aws)
    assert one(conn, "SELECT COUNT(*) FROM accounts") == 9


def test_main_prints_the_summary(runs, tmp_path, monkeypatch, capsys):
    seen = {}

    def fake_run(conn, aws):
        seen["state_path"] = aws.state_path
        return runs[0][2]

    monkeypatch.setattr(seed, "run", fake_run)
    seed.main(["--var-dir", str(tmp_path / "elsewhere")])
    assert seen["state_path"] == tmp_path / "elsewhere" / "aws_state.json"
    output = capsys.readouterr().out
    assert "evaluations" in output and "history       2025-11-01 to 2026-03-01" in output
    assert f"revenue_usd   {runs[0][2]['revenue_usd']:>12,.2f}" in output

    def refuse(conn, aws):
        raise seed.SeedError("the database already has accounts; seed an empty one")

    monkeypatch.setattr(seed, "run", refuse)
    with pytest.raises(SystemExit, match="error: the database already has accounts"):
        seed.main([])


# -- shape ------------------------------------------------------------------


def test_history_covers_four_months_and_ends_on_time(data):
    assert one(data, "SELECT MIN(submitted_at) FROM evaluations") < "2025-11-02"
    assert one(data, "SELECT MAX(submitted_at) FROM evaluations") > "2026-02-28T23:00:00Z"
    assert one(data, "SELECT MAX(created_at) FROM events") == END
    months = rows(data, "SELECT substr(submitted_at, 1, 7), COUNT(*) FROM evaluations GROUP BY 1")
    assert [m for m, _ in months] == ["2025-11", "2025-12", "2026-01", "2026-02"]
    assert all(count > 50 for _, count in months)


def test_volume(data):
    assert 250 <= one(data, "SELECT COUNT(*) FROM evaluations") <= 450
    assert one(data, "SELECT COUNT(*) FROM jobs WHERE shard_id IS NOT NULL") > 1500


def test_customers_differ_in_size(data):
    by_trials = rows(
        data,
        "SELECT a.name, COUNT(*), SUM(e.trials_requested) FROM evaluations e"
        " JOIN accounts a ON a.id = e.account_id GROUP BY a.id ORDER BY 3 DESC",
    )
    assert len(by_trials) == 8
    assert by_trials[0][0] == "Meridian Labs" and by_trials[-1][0] == "Pocket Inference"
    assert by_trials[0][2] > 50 * by_trials[-1][2]
    assert by_trials[-1][1] < 15 < 80 < by_trials[0][1]


def test_pass_rates_differ_by_model(data):
    rates = dict(rows(
        data,
        "SELECT model_name, 1.0 * SUM(trials_passed) / SUM(trials_completed)"
        " FROM evaluations WHERE trials_completed > 0 GROUP BY model_name",
    ))
    assert len(rates) >= 12
    assert rates["nw-perception-v5-beta"] > 0.8 > rates["meridian-7"] > 0.7
    assert 0.33 < rates["brightloop-alpha"] < 0.45
    assert rates["halcyon-coder-2"] > rates["halcyon-coder-2-fast"] + 0.08


def test_catalogue(data):
    suites = rows(data, "SELECT slug, gpu_type, gpus_per_shard, trials_per_shard, active"
                        " FROM eval_suites ORDER BY slug")
    assert len(suites) == 6
    assert {s[1] for s in suites} == {"a10g", "l4", "h100"}
    assert len({s[3] for s in suites}) >= 5
    prices = [D(r[0]) for r in rows(data, "SELECT usd_per_trial FROM suite_prices")]
    assert D("4.00") == min(prices) and max(prices) == D("18.00")


# -- invariants -------------------------------------------------------------


def test_quota_in_use_matches_running_jobs_and_live_instances(data, runs):
    in_use = dict(rows(data, "SELECT gpu_type, in_use FROM gpu_quota"))
    running = dict(rows(data, "SELECT gpu_type, SUM(gpu_count) FROM jobs"
                              " WHERE status = 'running' GROUP BY gpu_type"))
    assert in_use == running
    assert all(used <= quota for used, quota in rows(data, "SELECT in_use, quota FROM gpu_quota"))
    live = {r[0] for r in rows(data, "SELECT aws_instance_id FROM job_instances"
                                     " WHERE terminated_at IS NULL")}
    assert len(live) == sum(in_use.values())
    described = runs[0][1].describe_instances()
    assert {i["instance_id"] for i in described if i["state"] == "running"} == live


def test_every_job_that_ran_has_one_usage_record_and_one_cost(data):
    assert rows(
        data,
        """
        SELECT j.id FROM jobs j
          LEFT JOIN usage_records u ON u.job_id = j.id
          LEFT JOIN job_costs c ON c.usage_record_id = u.id
         GROUP BY j.id
        HAVING COUNT(u.id) != (j.started_at IS NOT NULL AND j.ended_at IS NOT NULL)
            OR COUNT(c.id) != COUNT(u.id)
        """,
    ) == []
    assert one(data, "SELECT COUNT(*) FROM usage_records") > 2000
    assert one(data, "SELECT COUNT(*) FROM job_costs WHERE CAST(aws_cost_usd AS REAL) <= 0") == 0
    assert one(data, "SELECT COUNT(*) FROM usage_records u JOIN jobs j ON j.id = u.job_id"
                     " WHERE u.gpu_seconds != j.gpu_count *"
                     " (unixepoch(j.ended_at) - unixepoch(j.started_at))") == 0


def test_every_delivered_shard_is_charged_exactly_once(data):
    assert rows(
        data,
        """
        SELECT s.id FROM evaluation_shards s
          LEFT JOIN trial_charges tc ON tc.shard_id = s.id
         GROUP BY s.id
        HAVING COUNT(tc.id) != (s.status = 'succeeded')
        """,
    ) == []
    charged, shards = data.execute(
        "SELECT COUNT(*), COUNT(DISTINCT shard_id) FROM trial_charges"
    ).fetchone()
    assert charged == shards > 1500
    assert one(data, "SELECT COUNT(*) FROM trial_charges tc"
                     " JOIN evaluation_shards s ON s.id = tc.shard_id"
                     " WHERE tc.trials != s.trials_completed OR CAST(tc.charge_usd AS REAL)"
                     " != tc.trials * CAST(tc.usd_per_trial AS REAL)") == 0


def test_evaluation_totals_match_their_shards(data):
    assert rows(
        data,
        """
        SELECT e.id FROM evaluations e
          JOIN evaluation_shards s ON s.evaluation_id = e.id
         GROUP BY e.id
        HAVING e.trials_completed != SUM(s.trials_completed)
            OR e.trials_passed != SUM(s.trials_passed)
            OR e.trials_requested != SUM(s.trials)
            OR e.trials_passed > e.trials_completed
            OR (e.status NOT IN ('queued', 'running')
                AND SUM(s.status IN ('pending', 'running')) > 0)
        """,
    ) == []
    assert one(data, "SELECT COUNT(*) FROM evaluation_shards WHERE attempts > 3") == 0


def test_invoice_totals_equal_their_lines(data):
    invoices = rows(
        data,
        "SELECT id, subtotal_usd, discount_usd, credit_applied_usd, total_usd, trials"
        " FROM invoices",
    )
    assert len(invoices) >= 25
    for invoice_id, subtotal, discount, credit, total, trials in invoices:
        lines = rows(data, "SELECT kind, line_usd, trials FROM invoice_lines"
                           " WHERE invoice_id = ?", invoice_id)
        by_kind = {kind: sum(D(l[1]) for l in lines if l[0] == kind)
                   for kind in ("trials", "discount", "credit")}
        assert by_kind["trials"] == D(subtotal)
        assert -by_kind["discount"] == D(discount)
        assert -by_kind["credit"] == D(credit)
        assert sum(D(l[1]) for l in lines) == D(total) == D(subtotal) - D(discount) - D(credit)
        assert D(total) >= 0
        assert sum(l[2] or 0 for l in lines) == trials


def test_invoiced_charges_add_up_to_the_invoice_subtotal(data):
    for invoice_id, status, subtotal in rows(data, "SELECT id, status, subtotal_usd FROM invoices"):
        charged = sum(D(r[0]) for r in rows(
            data, "SELECT charge_usd FROM trial_charges WHERE invoice_id = ?", invoice_id))
        assert charged == (D(0) if status == "void" else D(subtotal))
    assert one(data, "SELECT COUNT(*) FROM trial_charges WHERE invoice_id IS NULL") == 0
    assert rows(data, "SELECT account_id, period_start FROM invoices WHERE status != 'void'"
                      " GROUP BY 1, 2 HAVING COUNT(*) > 1") == []


def test_credit_ledger_balances(data):
    grants = rows(data, "SELECT id, credit_usd FROM credit_grants")
    assert len(grants) == 5
    for grant_id, granted in grants:
        entries = [D(r[0]) for r in rows(
            data, "SELECT credit_usd FROM credit_ledger WHERE grant_id = ?", grant_id)]
        assert entries[0] == D(granted)
        assert D(0) <= sum(entries) <= D(granted)
    for invoice_id, status, applied in rows(
        data, "SELECT id, status, credit_applied_usd FROM invoices"
    ):
        spent = -sum(D(r[0]) for r in rows(
            data, "SELECT credit_usd FROM credit_ledger WHERE invoice_id = ?", invoice_id))
        assert spent == (D(0) if status == "void" else D(applied))


def test_summary_is_revenue_less_cost(data, runs):
    summary = runs[0][2]
    months = finance.by_month(data)
    assert summary["revenue_usd"] == sum(m["revenue_usd"] for m in months)
    assert summary["margin_usd"] == sum(m["margin_usd"] for m in months)
    assert summary["margin_usd"] == summary["revenue_usd"] - summary["aws_cost_usd"]
    unused = sum(commitments.unused_by_month(data).values())
    assert summary["aws_cost_usd"] == unused + sum(
        D(r[0]) for r in rows(data, "SELECT aws_cost_usd FROM job_costs"))
    assert D(100) < unused < D(1_000)
    assert D(150_000) < summary["revenue_usd"] < D(400_000)
    assert D(5_000) < summary["aws_cost_usd"] < summary["revenue_usd"] / 5
    assert summary["rows"]["evaluations"] == one(data, "SELECT COUNT(*) FROM evaluations")


# -- scenarios --------------------------------------------------------------


def test_every_evaluation_outcome_occurs(data):
    statuses = dict(rows(data, "SELECT status, COUNT(*) FROM evaluations GROUP BY status"))
    assert set(statuses) == {"completed", "partial", "failed", "cancelled", "running", "queued"}
    assert statuses["completed"] > 5 * statuses["partial"] > 5 * statuses["failed"] > 0
    assert statuses["running"] >= 3 and statuses["queued"] >= 3


def test_live_work_is_in_flight_at_the_end(data):
    running = rows(data, "SELECT DISTINCT account_id FROM evaluations WHERE status = 'running'")
    assert len(running) >= 3
    assert one(data, "SELECT COUNT(*) FROM jobs WHERE status = 'running'") >= 10
    assert one(data, "SELECT COUNT(*) FROM jobs WHERE status = 'pending'") >= 10
    assert one(data, "SELECT COUNT(*) FROM evaluations WHERE status = 'queued'"
                     " AND started_at IS NULL") >= 3
    assert one(data, "SELECT COUNT(*) FROM email_outbox WHERE sent_at IS NULL") > 0
    assert one(data, "SELECT COUNT(*) FROM email_outbox WHERE sent_at IS NOT NULL") > 300


def test_cancelled_by_the_customer_and_by_plentiful(data):
    cancelled = one(data, "SELECT COUNT(*) FROM evaluations WHERE status = 'cancelled'")
    by_us = one(data, "SELECT COUNT(*) FROM email_outbox WHERE event_name = 'evaluation.cancelled'")
    assert by_us >= 2 and cancelled - by_us >= 2
    assert one(data, "SELECT COUNT(*) FROM evaluations WHERE status = 'cancelled'"
                     " AND trials_completed > 0") >= 1
    suspended = rows(data, "SELECT name FROM accounts WHERE status = 'suspended'")
    assert suspended == [("Kestrel Dynamics",)]
    assert one(data, "SELECT COUNT(*) FROM evaluations e JOIN accounts a ON a.id = e.account_id"
                     " WHERE a.status = 'suspended' AND e.status IN ('queued', 'running')") == 0


def test_lost_instances_and_retries(data):
    attempts = {
        (tries, status): count
        for tries, status, count in rows(
            data, "SELECT attempts, status, COUNT(*) FROM evaluation_shards GROUP BY 1, 2")
    }
    assert attempts[2, "succeeded"] >= 10
    assert attempts[3, "succeeded"] >= 1
    exhausted = rows(data, "SELECT failure_reason FROM evaluation_shards"
                           " WHERE attempts = 3 AND status = 'failed'")
    assert ("instance_lost",) in exhausted
    lost_jobs = one(data, "SELECT COUNT(*) FROM jobs WHERE failure_reason = 'instance_lost'")
    assert lost_jobs == one(data, "SELECT COUNT(*) FROM events WHERE name = 'aws.instance.lost'")
    assert lost_jobs >= 20
    retried = one(data, "SELECT COUNT(*) FROM events WHERE name = 'evaluation.shard_retried'")
    assert retried == one(data, "SELECT SUM(attempts - 1) FROM evaluation_shards")
    # A retried shard took several jobs and was still charged once.
    assert one(data, "SELECT COUNT(*) FROM trial_charges tc JOIN evaluation_shards s"
                     " ON s.id = tc.shard_id WHERE s.attempts > 1") >= 10


def test_launch_refusals_time_limits_and_worker_failures(data):
    reasons = dict(rows(data, "SELECT failure_reason, COUNT(*) FROM jobs"
                              " WHERE status = 'failed' GROUP BY 1"))
    assert reasons["launch_failed"] >= 3
    assert reasons["max_runtime_exceeded"] >= 3
    assert reasons["worker_error"] >= 5
    assert one(data, "SELECT COUNT(*) FROM events WHERE name = 'job.start_deferred'") >= 6
    assert one(data, "SELECT COUNT(*) FROM jobs WHERE failure_reason = 'launch_failed'"
                     " AND (started_at IS NOT NULL OR start_attempts != 3)") == 0
    assert one(data, "SELECT COUNT(*) FROM jobs WHERE failure_reason = 'max_runtime_exceeded'"
                     " AND unixepoch(ended_at) - unixepoch(started_at) != max_runtime_s") == 0
    shard_reasons = {r[0] for r in rows(
        data, "SELECT DISTINCT failure_reason FROM evaluation_shards WHERE status = 'failed'")}
    assert {"worker_error", "max_runtime_exceeded", "instance_lost"} <= shard_reasons


def test_shards_queue_when_quota_is_short(data):
    waits = dict(rows(
        data,
        "SELECT gpu_type, MAX(unixepoch(started_at) - unixepoch(submitted_at)) FROM jobs"
        " WHERE started_at IS NOT NULL GROUP BY 1",
    ))
    assert waits["a10g"] > 3600 and waits["h100"] > 3600
    changes = [json.loads(r[0]) for r in rows(
        data, "SELECT payload FROM events WHERE name = 'quota.changed' ORDER BY id")]
    assert changes[-1] == {"gpu_type": "h100", "old": 4, "new": 6}
    assert len(changes) == 4
    assert one(data, "SELECT COUNT(*) FROM email_outbox WHERE event_name = 'quota.low'") > 10


def test_evaluations_span_month_boundaries(data):
    assert one(data, "SELECT COUNT(*) FROM evaluations WHERE finished_at IS NOT NULL"
                     " AND substr(started_at, 1, 7) != substr(finished_at, 1, 7)") >= 2
    split = rows(
        data,
        "SELECT s.evaluation_id FROM trial_charges tc"
        " JOIN evaluation_shards s ON s.id = tc.shard_id"
        " GROUP BY s.evaluation_id HAVING COUNT(DISTINCT tc.invoice_id) > 1",
    )
    assert len(split) >= 2


def test_price_changes_and_the_retired_suite(data):
    charged = rows(data, "SELECT DISTINCT e.suite_slug, tc.usd_per_trial FROM trial_charges tc"
                         " JOIN evaluation_shards s ON s.id = tc.shard_id"
                         " JOIN evaluations e ON e.id = s.evaluation_id"
                         " WHERE e.suite_slug = 'swe-long-horizon' ORDER BY 2")
    assert charged == [("swe-long-horizon", "12.00"), ("swe-long-horizon", "13.50")]
    assert one(data, "SELECT MAX(e.submitted_at) FROM trial_charges tc"
                     " JOIN evaluation_shards s ON s.id = tc.shard_id"
                     " JOIN evaluations e ON e.id = s.evaluation_id"
                     " WHERE tc.usd_per_trial = '12.00'") < "2026-01-15"
    costed = rows(data, "SELECT aws_usd_per_hour, MIN(u.started_at), MAX(u.started_at)"
                        " FROM job_costs c JOIN usage_records u ON u.id = c.usage_record_id"
                        " WHERE u.instance_type = 'p5.4xlarge' GROUP BY 1 ORDER BY 2")
    assert [c[0] for c in costed] == ["6.8800", "6.1920"]
    assert costed[0][2] < "2026-01-01" <= costed[1][1]
    assert rows(data, "SELECT slug FROM eval_suites WHERE active = 0") == [("doc-understanding",)]
    assert "2025-11" < one(data, "SELECT MAX(submitted_at) FROM evaluations"
                                 " WHERE suite_slug = 'doc-understanding'") < "2026-01-20T18"
    assert one(data, "SELECT MIN(submitted_at) FROM evaluations"
                     " WHERE suite_slug = 'agentic-browse'") > "2025-12-01"


def test_credit_scenarios(data):
    grants = rows(
        data,
        "SELECT a.name, g.kind, g.credit_usd, g.expires_at,"
        " (SELECT SUM(CAST(l.credit_usd AS REAL)) FROM credit_ledger l WHERE l.grant_id = g.id)"
        " FROM credit_grants g JOIN accounts a ON a.id = g.account_id ORDER BY g.id",
    )
    assert {g[1] for g in grants} == {"prepaid", "promotional"}
    unused = [g for g in grants if g[3] is not None and g[3] < END]
    assert [(g[0], g[2], round(g[4], 2)) for g in unused] == [("Brightloop", "300.00", 300.0)]
    assert one(data, "SELECT COUNT(*) FROM credit_ledger WHERE entry = 'consume'") >= 5
    assert one(data, "SELECT COUNT(*) FROM credit_ledger WHERE entry = 'return'") == 0


def test_invoice_scenarios(data):
    closed = rows(data, "SELECT status, COUNT(*) FROM invoices"
                        " WHERE period_start < '2026-02' GROUP BY status")
    counts = dict(closed)
    assert counts["paid"] > counts["issued"] >= 3 and counts["void"] == 1
    assert "draft" not in counts
    overdue = rows(data, "SELECT a.name FROM invoices i JOIN accounts a ON a.id = i.account_id"
                         " WHERE i.status = 'issued' AND i.due_at < ? GROUP BY a.id", END)
    assert overdue == [("Kestrel Dynamics",)]
    assert one(data, "SELECT COUNT(*) FROM invoices WHERE status = 'issued' AND due_at >= ?",
               END) >= 3
    # Voided and re-run: the same account and month, once void and once live.
    assert rows(data, "SELECT a.name, substr(i.period_start, 1, 7), GROUP_CONCAT(i.status)"
                      " FROM invoices i JOIN accounts a ON a.id = i.account_id"
                      " GROUP BY 1, 2 HAVING COUNT(*) > 1") == [("Tessellate", "2025-12", "void,paid")]
    covered = rows(data, "SELECT payment_reference FROM invoices WHERE status = 'paid'"
                         " AND total_usd = '0.00' AND credit_applied_usd != '0.00'")
    assert len(covered) >= 2 and set(covered) == {("covered by credit",)}
    discounted = rows(data, "SELECT DISTINCT a.name, i.discount_percent FROM invoices i"
                            " JOIN accounts a ON a.id = i.account_id"
                            " WHERE i.discount_usd != '0.00'")
    assert ("Meridian Labs", "5.00") in discounted
    february = dict(rows(data, "SELECT status, COUNT(*) FROM invoices"
                               " WHERE period_start = '2026-02-01T00:00:00Z' GROUP BY 1"))
    assert february["draft"] >= 3 and february["issued"] >= 2


def test_internal_jobs_are_overhead(data):
    internal = rows(data, "SELECT j.status, COUNT(*) FROM jobs j JOIN accounts a"
                          " ON a.id = j.account_id WHERE a.name = 'Plentiful Internal' GROUP BY 1")
    assert dict(internal) == {"succeeded": 5, "failed": 1, "cancelled": 1}
    assert one(data, "SELECT COUNT(*) FROM jobs WHERE evaluation_id IS NULL") == 7
    assert one(data, "SELECT COUNT(*) FROM attributed_job_costs WHERE outcome = 'overhead'") == 7
    assert one(data, "SELECT COUNT(*) FROM evaluations e JOIN accounts a ON a.id = e.account_id"
                     " WHERE a.name = 'Plentiful Internal'") == 0
    overhead = sum(m["overhead_aws_cost_usd"] for m in finance.by_month(data))
    assert D(50) < overhead < D(500)


# -- finance operations -----------------------------------------------------


def test_commitments_are_drawn_down_and_sometimes_left_unused(data):
    bought = rows(data, "SELECT instance_type, hours_per_month, usd_per_hour, start_month,"
                        " end_month FROM aws_commitments ORDER BY id")
    assert bought == [
        ("g5.xlarge", 1200, "0.6540", "2025-11", "2026-10"),
        ("p5.4xlarge", 400, "4.4720", "2025-12", "2026-11"),
    ]
    months = commitments.utilisation(data)
    assert [(m["month"], m["instance_type"]) for m in months] == [
        ("2025-11", "g5.xlarge"),
        ("2025-12", "g5.xlarge"), ("2025-12", "p5.4xlarge"),
        ("2026-01", "g5.xlarge"), ("2026-01", "p5.4xlarge"),
        ("2026-02", "g5.xlarge"), ("2026-02", "p5.4xlarge"),
    ]
    used_up = [m for m in months if m["unused_seconds"] == 0]
    part_used = [m for m in months if m["unused_seconds"] > 0]
    assert len(used_up) >= 2 and len(part_used) >= 2
    assert all(D(80) < m["used_percent"] < D(100) for m in part_used)
    # Reserved, on-demand and mixed jobs all occur, and nothing reserved is uncovered.
    kinds = dict(rows(data, """
        SELECT CASE WHEN aws_reserved_seconds = 0 THEN 'on_demand'
                    WHEN aws_reserved_seconds = aws_instance_seconds THEN 'reserved'
                    ELSE 'mixed' END, COUNT(*)
          FROM job_costs GROUP BY 1"""))
    assert kinds["reserved"] > 500 and kinds["on_demand"] > 300 and kinds["mixed"] >= 3
    assert one(data, "SELECT COUNT(*) FROM job_costs c JOIN usage_records u"
                     " ON u.id = c.usage_record_id WHERE c.aws_reserved_seconds > 0"
                     " AND u.instance_type = 'g6.xlarge'") == 0
    assert one(data, "SELECT COUNT(*) FROM job_costs WHERE CAST(aws_effective_usd_per_hour"
                     " AS REAL) > CAST(aws_usd_per_hour AS REAL)") == 0


def test_margin_by_month_carries_unused_commitment(data):
    months = finance.by_month(data)
    assert [m["month"] for m in months] == ["2025-11", "2025-12", "2026-01", "2026-02"]
    assert months[0]["unused_commitment_usd"] == 0
    assert all(m["unused_commitment_usd"] > 0 for m in months[1:])
    for month in months:
        assert month["margin_usd"] == (
            month["revenue_usd"] - month["aws_cost_usd"] - month["overhead_aws_cost_usd"]
            - month["unused_commitment_usd"]
        )


def test_the_costing_rule_agrees_in_all_three_places(data):
    """job_costs (Python), expected_job_costs (SQL) and reconcile, job by job."""
    money.register(data)
    stored = {
        r[0]: (r[1], r[2], D(r[3]))
        for r in rows(data, "SELECT u.job_id, c.aws_instance_seconds, c.aws_reserved_seconds,"
                            " c.aws_cost_usd FROM job_costs c"
                            " JOIN usage_records u ON u.id = c.usage_record_id")
    }
    view = {
        r[0]: (r[1], r[2], D(r[3]))
        for r in rows(data, """
            SELECT job_id, aws_instance_seconds, aws_reserved_seconds,
                   usd_blend(aws_reserved_seconds, aws_reserved_usd_per_hour,
                             aws_instance_seconds - aws_reserved_seconds, aws_usd_per_hour)
              FROM expected_job_costs""")
    }
    assert len(stored) > 2000
    assert view == stored
    recomputed, seconds = {}, {}
    for year, month in ((2025, 11), (2025, 12), (2026, 1), (2026, 2), (2026, 3)):
        for line in reconcile.expected_lines(data, year, month):
            if line["line_type"] == reconcile.USAGE:
                job_id = line["job_id"]
                recomputed[job_id] = recomputed.get(job_id, 0) + line["amount"]
                seconds[job_id] = seconds.get(job_id, 0) + line["billed_seconds"]
    assert {job_id: money.usd(amount) for job_id, amount in recomputed.items()} == {
        job_id: cost for job_id, (_, _, cost) in stored.items()
    }
    assert seconds == {job_id: total for job_id, (total, _, _) in stored.items()}
    audit = reports.run(data, "job_cost_audit", {"start": "2025-11-01"})
    assert audit.totals["mismatched_jobs"] == 0 and audit.totals["jobs"] == len(stored)
    assert audit.totals["difference_usd"] == 0


def test_closed_months_are_billed_and_reconciled_to_the_cent(data, runs):
    found = rows(data, "SELECT month, status, missing_on_ours, missing_on_theirs, drifted,"
                       " difference_usd FROM reconciliation_runs ORDER BY id")
    assert found == [
        ("2025-11", "reconciled", 0, 0, 0, "0.00"),
        ("2025-12", "reconciled", 0, 0, 0, "0.00"),
        ("2026-01", "reconciled", 0, 0, 0, "0.00"),
    ]
    assert one(data, "SELECT COUNT(*) FROM reconciliation_items WHERE status != 'matched'") == 0
    assert one(data, "SELECT COUNT(*) FROM aws_bill_lines WHERE line_type = 'Usage'") == one(
        data, "SELECT COUNT(*) FROM job_instances i JOIN usage_records u ON u.job_id = i.job_id"
              " WHERE u.ended_at < '2026-02-01'")
    assert rows(data, "SELECT month, fee_lines, source FROM aws_bills ORDER BY month") == [
        ("2025-11", 1, "aws-bills/aws-bill-2025-11.csv"),
        ("2025-12", 2, "aws-bills/aws-bill-2025-12.csv"),
        ("2026-01", 2, "aws-bills/aws-bill-2026-01.csv"),
    ]
    # AWS states six places a line and we book each job to the cent, so the
    # bill's own total and the booked total part by rounding, a few cents a month.
    for month, total, booked in rows(data, "SELECT b.month, b.total_usd, r.booked_usd"
                                           " FROM reconciliation_runs r"
                                           " JOIN aws_bills b ON b.id = r.bill_id"):
        assert D(0) < abs(D(total) - D(booked)) < D("0.50"), month
    assert one(data, "SELECT COUNT(*) FROM email_outbox WHERE event_name LIKE 'reconcile.%'") == 0
    # The file on disk is the bill that was imported.
    path = runs[0][1].state_path.parent / "aws-bills" / "aws-bill-2026-01.csv"
    month, lines = reconcile.parse_bill(path.read_text())
    assert month == "2026-01"
    assert len(lines) == one(data, "SELECT usage_lines + fee_lines FROM aws_bills"
                                   " WHERE month = '2026-01'")


def test_februarys_bill_is_waiting_and_reconciles_when_imported(runs):
    """The last bill is on disk, not imported. Importing it changes the second run only."""
    conn, aws, _ = runs[1]
    clock.freeze(seed.END)
    assert [b["month"] for b in reconcile.bills(conn)] == ["2025-11", "2025-12", "2026-01"]
    path = aws.state_path.parent / "aws-bills" / "aws-bill-2026-02.csv"
    try:
        reconcile.import_file(conn, path)
        result = reconcile.run(conn, 2026, 2)
        assert (result["status"], result["difference_usd"]) == ("reconciled", 0)
        assert result["matched"] > 700
        months = {m["month"]: m for m in finance.by_month(conn)}
        february = months["2026-02"]
        assert result["booked_usd"] == (
            february["aws_cost_usd"] + february["overhead_aws_cost_usd"]
            + february["unused_commitment_usd"]
        )
    finally:
        conn.rollback()
        bill = conn.execute("SELECT id FROM aws_bills WHERE month = '2026-02'").fetchone()
        if bill:
            reconcile._forget_bill(conn, bill["id"])
            conn.execute("DELETE FROM events WHERE name IN ('aws.bill.imported',"
                         " 'reconcile.completed') AND created_at = ?", (END,))
            conn.commit()


def test_budget_alerts_went_out_once_per_threshold(data):
    assert rows(data, "SELECT month, budget_usd FROM aws_budgets ORDER BY month") == [
        ("2025-11", "4000.00"), ("2026-01", "4200.00"),
    ]
    raised = rows(data, "SELECT month, threshold_percent FROM aws_budget_alerts ORDER BY id")
    assert len(raised) == len(set(raised)) >= 3
    assert {threshold for _, threshold in raised} == {80, 100}
    assert ("2026-02", 80) not in raised
    emails = rows(data, "SELECT event_name, recipient FROM email_outbox"
                        " WHERE event_name LIKE 'budget.%' ORDER BY id")
    assert len(emails) == len(raised)
    assert {recipient for _, recipient in emails} == {"ops@plentiful.ai"}
    history = {m["month"]: m for m in budget.history(data)}
    assert list(history) == ["2025-11", "2025-12", "2026-01", "2026-02", "2026-03"]
    assert history["2025-12"]["budget_month"] == "2025-11"
    assert history["2026-01"]["state"] == "exceeded"
    assert history["2026-02"]["state"] == "ok"
    january = [m for m in finance.by_month(data) if m["month"] == "2026-01"][0]
    assert history["2026-01"]["forecast_usd"] == (
        january["aws_cost_usd"] + january["overhead_aws_cost_usd"]
        + january["unused_commitment_usd"]
    )


def test_journals_were_handed_over_and_still_balance(data):
    handed = rows(data, "SELECT month, format, debit_usd = credit_usd FROM journal_exports"
                        " ORDER BY id")
    assert handed == [
        (month, fmt, 1) for month in ("2025-11", "2025-12", "2026-01") for fmt in ("json", "csv")
    ]
    for year, month in ((2025, 11), (2025, 12), (2026, 1), (2026, 2)):
        document = exports.journal(data, year, month)
        assert document["closed"] is True
        assert document["totals"]["debit_usd"] == document["totals"]["credit_usd"]
        codes = {line["account_code"] for line in document["lines"]}
        assert {"1200", "2000", "4000", "4900", "5000", "5010"} <= codes
        payable = [l for l in document["lines"] if l["account_code"] == "2000"]
        company = [m for m in finance.by_month(data) if m["month"] == document["month"]][0]
        assert D(payable[0]["credit_usd"]) == (
            company["aws_cost_usd"] + company["overhead_aws_cost_usd"]
            + company["unused_commitment_usd"]
        )
        revenue = sum(D(l["credit_usd"]) for l in document["lines"] if l["account_code"] == "4000")
        assert revenue == company["charge_usd"]


def test_placement_avoided_zones_that_were_losing_instances(data):
    """Some week, some zone lost more than 5% of its instances and got no new jobs."""
    losses = rows(data, "SELECT lost_at, az FROM zone_instance_losses ORDER BY event_id")
    assert len(losses) >= 20
    assert len({az for _, az in losses}) == 3
    quiet_after_loss = 0
    for lost_at, az in losses:
        launched_next_day = one(
            data, "SELECT COUNT(*) FROM job_instances WHERE az = ? AND launched_at > ?"
                  " AND launched_at <= datetime(?, '+1 day')", az, lost_at, lost_at)
        elsewhere = one(
            data, "SELECT COUNT(*) FROM job_instances WHERE az != ? AND launched_at > ?"
                  " AND launched_at <= datetime(?, '+1 day')", az, lost_at, lost_at)
        quiet_after_loss += launched_next_day == 0 and elsewhere > 0
    assert quiet_after_loss >= 3
    zones = dict(rows(data, "SELECT az, COUNT(*) FROM job_instances GROUP BY az"))
    assert min(zones.values()) > 600


def test_webhooks_were_delivered_signed_and_one_receiver_was_unreachable(data, runs):
    hooked = dict(rows(data, "SELECT name, webhook_url FROM accounts WHERE webhook_url IS NOT NULL"))
    assert sorted(hooked) == ["Halcyon AI", "Meridian Labs", "Northwind Robotics", "Tessellate"]
    states = rows(data, "SELECT a.name, d.status, COUNT(*), MAX(d.attempts) FROM webhook_deliveries d"
                        " JOIN accounts a ON a.id = d.account_id GROUP BY 1, 2 ORDER BY 1, 2")
    failed = [r for r in states if r[1] != "delivered"]
    assert failed == [("Northwind Robotics", "failed", 3, 6)]
    assert all(r[3] == 1 for r in states if r[1] == "delivered")
    assert one(data, "SELECT COUNT(*) FROM webhook_deliveries WHERE event_name NOT IN"
                     " ('evaluation.submitted', 'evaluation.started', 'evaluation.completed',"
                     " 'evaluation.partial', 'evaluation.failed', 'evaluation.cancelled')") == 0
    folder = runs[0][1].state_path.parent / "webhooks"
    keys = dict(rows(data, "SELECT id, api_key FROM accounts"))
    files = sorted(folder.rglob("*.json"))
    assert len(files) == one(data, "SELECT COUNT(*) FROM webhook_deliveries"
                                   " WHERE status = 'delivered'")
    for path in files[:: max(1, len(files) // 40)]:
        request = json.loads(path.read_text())
        key = keys[int(path.parent.name)]
        digest = hmac.new(key.encode(), request["body"].encode(), hashlib.sha256).hexdigest()
        assert request["headers"]["X-Plentiful-Signature"] == f"sha256={digest}"


def test_digests_went_out_every_morning_and_once_per_account_and_day(data):
    assert one(data, "SELECT COUNT(*) FROM daily_digests") > 250
    assert one(data, "SELECT COUNT(*) FROM daily_digests d JOIN email_outbox o"
                     " ON o.id = d.outbox_id AND o.recipient = d.recipient"
                     " AND o.event_name = 'digest.daily'") == one(
        data, "SELECT COUNT(*) FROM daily_digests")
    finished = rows(data, "SELECT account_id, substr(finished_at, 1, 10), COUNT(*)"
                          " FROM evaluations WHERE finished_at < '2026-02-28'"
                          " GROUP BY 1, 2 ORDER BY 1, 2")
    digested = rows(data, "SELECT account_id, day, evaluations FROM daily_digests"
                          " WHERE day < '2026-02-28' ORDER BY 1, 2")
    assert digested == finished


def test_feed_readers_left_their_cursors_on_the_last_morning(data):
    cursors = dict(rows(data, "SELECT name, events_cursor FROM accounts"))
    readers = {name for name, at in cursors.items() if at}
    assert readers == {"Meridian Labs", "Halcyon AI", "Quillfeather"}
    for name in readers:
        created = one(data, "SELECT created_at FROM events WHERE id = ?", cursors[name])
        assert created < "2026-02-28T07:00:01Z"


def test_contacts_went_to_the_crm_for_every_closed_month(data):
    handed = rows(data, "SELECT month, format, accounts FROM contact_exports ORDER BY id")
    assert handed == [
        ("2025-11", "json", 7), ("2025-11", "csv", 7),
        ("2025-12", "json", 8), ("2025-12", "csv", 8),
        ("2026-01", "json", 9), ("2026-01", "csv", 9),
    ]
    january = exports.contacts(data, 2026, 1)
    charged = {a["account_name"]: D(a["charge_usd"]) for a in january["accounts"]}
    by_account = {r["account_name"]: r["charge_usd"] for r in finance.by_account(data, 2026, 1)}
    assert {name: usd for name, usd in charged.items() if usd} == by_account
