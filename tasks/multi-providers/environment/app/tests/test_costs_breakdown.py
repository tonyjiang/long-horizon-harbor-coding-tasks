from decimal import Decimal as D

import pytest

from plentiful import accounts, jobs, scheduler
from plentiful.costs import breakdown

from billing_helpers import (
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
def spend(conn, account, aws, fleet):
    """March: Acme 4.27 over three evaluations, Globex 3.44, overhead 0.80. April: 1.01."""
    set_aws_prices(conn)
    create_suites(conn)
    globex = accounts.create(conn, "Globex", "it@globex.test")
    ids = {}
    # Three shards of 2 x g5.xlarge for 30 minutes: 3 x 1.01.
    ids["swe"] = run_evaluation(conn, aws, account, SWE, 25, "2026-03-05 10:00:00").id
    # Two shards of 1 x g6.xlarge for 15 minutes: 2 x 0.20.
    ids["vision"] = run_evaluation(
        conn, aws, account, "vision-quick", 30, "2026-03-12 10:00:00", seconds=900
    ).id
    # One shard, lost after 10 minutes (0.34) and delivered by a retry in 15 (0.50).
    retried = start_evaluation(conn, aws, account, SWE, 10, "2026-03-14 10:00:00")
    lose_instance(conn, aws, running_jobs(conn, retried)[0], 600)
    ids["retried"] = deliver(conn, aws, retried, 900).id
    # One shard of 1 x p5.4xlarge for 30 minutes: 3.44.
    ids["globex"] = run_evaluation(conn, aws, globex, "reasoning-xl", 5, "2026-03-20 10:00:00").id
    run_job(conn, aws, account, "2026-03-25 10:00:00", 3600, gpu_type="l4")  # overhead 0.80
    run_job(conn, aws, account, "2026-04-02 10:00:00", 3600)  # overhead 1.01, April
    return ids


def test_cost_for_one_evaluation(conn, spend):
    retried = breakdown.for_evaluation(conn, spend["retried"])
    assert (retried["jobs"], retried["wasted_jobs"], retried["aws_instance_seconds"]) == (2, 1, 3000)
    assert retried["aws_cost_usd"] == D("0.84")
    assert retried["wasted_aws_cost_usd"] == D("0.34")
    clean = breakdown.for_evaluation(conn, spend["swe"])
    assert (clean["jobs"], clean["aws_cost_usd"], clean["wasted_aws_cost_usd"]) == (
        3, D("3.03"), D("0.00"),
    )
    nothing = breakdown.for_evaluation(conn, 999)
    assert (nothing["jobs"], nothing["aws_cost_usd"]) == (0, D("0.00"))


def test_cost_by_evaluation(conn, account, spend):
    rows = breakdown.by_evaluation(conn)
    assert [(r["evaluation_id"], r["suite_slug"], r["jobs"], r["aws_cost_usd"]) for r in rows] == [
        (spend["swe"], SWE, 3, D("3.03")),
        (spend["vision"], "vision-quick", 2, D("0.40")),
        (spend["retried"], SWE, 2, D("0.84")),
        (spend["globex"], "reasoning-xl", 1, D("3.44")),
    ]
    assert len(breakdown.by_evaluation(conn, account.id)) == 3


def test_cost_by_account_leaves_overhead_out(conn, account, spend):
    acme, globex = breakdown.by_account(conn, 2026, 3)
    assert (acme["account_name"], acme["evaluations"], acme["jobs"]) == ("Acme Robotics", 3, 7)
    assert acme["aws_cost_usd"] == D("4.27")
    assert acme["delivered_aws_cost_usd"] == D("3.93")
    assert acme["wasted_aws_cost_usd"] == D("0.34")
    assert (globex["account_name"], globex["aws_cost_usd"]) == ("Globex", D("3.44"))
    assert breakdown.by_account(conn, 2026, 4) == []


def test_cost_by_suite(conn, spend):
    rows = breakdown.by_suite(conn, 2026, 3)
    assert [
        (r["suite_slug"], r["evaluations"], r["jobs"], r["aws_cost_usd"], r["wasted_aws_cost_usd"])
        for r in rows
    ] == [
        ("reasoning-xl", 1, 1, D("3.44"), D("0.00")),
        (SWE, 2, 5, D("3.87"), D("0.34")),
        ("vision-quick", 1, 2, D("0.40"), D("0.00")),
    ]


def test_cost_by_instance_type_includes_overhead(conn, spend):
    rows = breakdown.by_instance_type(conn, 2026, 3)
    assert [
        (r["instance_type"], r["jobs"], r["aws_cost_usd"], r["overhead_aws_cost_usd"])
        for r in rows
    ] == [
        ("g5.xlarge", 5, D("3.87"), D("0.00")),
        ("g6.xlarge", 3, D("1.20"), D("0.80")),
        ("p5.4xlarge", 1, D("3.44"), D("0.00")),
    ]
    assert rows[0]["aws_instance_seconds"] == 3 * 3600 + 1200 + 1800


def test_cost_by_month_splits_delivered_wasted_and_overhead(conn, spend):
    march, april = breakdown.by_month(conn)
    assert (march["month"], march["jobs"], march["wasted_jobs"], march["overhead_jobs"]) == (
        "2026-03", 9, 1, 1,
    )
    assert march["aws_cost_usd"] == D("8.51")
    assert march["delivered_aws_cost_usd"] == D("7.37")
    assert march["wasted_aws_cost_usd"] == D("0.34")
    assert march["overhead_aws_cost_usd"] == D("0.80")
    assert (april["month"], april["aws_cost_usd"], april["overhead_aws_cost_usd"]) == (
        "2026-04", D("1.01"), D("1.01"),
    )


def test_wasted_cost_by_how_the_job_ended(conn, account, aws, spend):
    partial = start_evaluation(conn, aws, account, SWE, 20, "2026-03-27 10:00:00")
    partial = deliver(conn, aws, partial, 600, shards=1)
    (bad,) = running_jobs(conn, partial)
    jobs.fail(conn, bad.id, "worker_error", aws)
    scheduler.tick(conn, aws)
    rows = breakdown.wasted(conn, 2026, 3)
    assert [
        (r["job_ending"], r["wasted_jobs"], r["wasted_aws_instance_seconds"], r["wasted_aws_cost_usd"])
        for r in rows
    ] == [
        ("instance_lost", 1, 1200, D("0.34")),
        ("worker_error", 1, 1200, D("0.34")),
    ]
    assert breakdown.wasted(conn, 2026, 4) == []


def test_breakdowns_leave_unpriced_usage_out(conn, account, aws, fleet):
    run_job(conn, aws, account, "2026-03-05 10:00:00", 3600)
    assert breakdown.by_month(conn) == []
    assert breakdown.by_instance_type(conn, 2026, 3) == []
