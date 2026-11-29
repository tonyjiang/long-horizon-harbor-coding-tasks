"""The shipped reports, with figures worked out by hand."""

import pytest

from plentiful import accounts, clock, jobs, reports, scheduler
from plentiful.costs import aws_prices
from plentiful.reports import transforms

from billing_helpers import at, run_job
from reports_support import D, submit_at, values

NOW = "2026-03-02 09:00:00"


# -- fleet_utilisation ------------------------------------------------------


@pytest.fixture
def two_days(conn, account, aws, fleet):
    """a10g: 2 GPUs from 22:00 to 02:00 over midnight, then 1 GPU for 6 hours."""
    run_job(conn, aws, account, "2026-02-10 22:00:00", 4 * 3600, gpu_count=2)
    run_job(conn, aws, account, "2026-02-11 10:00:00", 6 * 3600)
    clock.freeze(at(NOW))


def test_fleet_utilisation_splits_a_job_at_midnight(conn, two_days):
    result = reports.run(
        conn, "fleet_utilisation",
        {"start": "2026-02-10", "end": "2026-02-12", "gpu_type": "a10g"},
    )
    assert values(
        result, "day", "gpu_type", "jobs", "gpu_hours", "quota", "quota_hours", "idle_hours",
        "utilisation_percent",
    ) == [
        ("2026-02-10", "a10g", 1, D("4.00"), 8, D("192.00"), D("188.00"), D("2.08")),
        ("2026-02-11", "a10g", 2, D("10.00"), 8, D("192.00"), D("182.00"), D("5.21")),
        ("TOTAL", None, None, D("14.00"), None, D("384.00"), D("370.00"), D("3.65")),
    ]


def test_fleet_utilisation_shows_idle_gpu_types(conn, two_days):
    result = reports.run(conn, "fleet_utilisation", {"start": "2026-02-10", "end": "2026-02-11"})
    assert values(result, "gpu_type", "jobs", "gpu_hours", "quota_hours", "utilisation_percent") == [
        ("a10g", 1, D("4.00"), D("192.00"), D("2.08")),
        ("h100", 0, D("0.00"), D("48.00"), D("0.00")),
        ("l4", 0, D("0.00"), D("96.00"), D("0.00")),
        (None, None, D("4.00"), D("336.00"), D("1.19")),
    ]


def test_fleet_utilisation_counts_running_jobs_up_to_now(conn, account, aws, fleet):
    job = submit_at(conn, account, "2026-03-02 06:00:00", gpu_type="l4", gpu_count=2)
    jobs.start(conn, job.id, aws)
    clock.freeze(at(NOW))
    result = reports.run(
        conn, "fleet_utilisation", {"start": "today", "end": "today+1d", "gpu_type": "l4"}
    )
    assert values(result, "day", "jobs", "gpu_hours", "utilisation_percent")[0] == (
        "2026-03-02", 1, D("6.00"), D("6.25"),
    )


def test_fleet_utilisation_default_window_is_the_last_fortnight(conn, fleet):
    result = reports.run(conn, "fleet_utilisation", {"gpu_type": "h100"})
    days = [row["day"] for row in result.rows]
    assert (days[0], days[-1], len(days)) == ("2026-02-16", "2026-03-01", 14)


# -- capacity_headroom ------------------------------------------------------


def test_capacity_headroom_forecast(conn, account, aws, fleet):
    """h100 doubles week on week from a quarter of its quota: full in two more weeks."""
    run_job(conn, aws, account, "2026-02-16 00:00:00", 42 * 3600, gpu_type="h100")
    run_job(conn, aws, account, "2026-02-23 00:00:00", 84 * 3600, gpu_type="h100")
    run_job(conn, aws, account, "2026-02-16 00:00:00", 10 * 3600, gpu_type="l4")
    run_job(conn, aws, account, "2026-02-23 00:00:00", 5 * 3600, gpu_type="l4")
    clock.freeze(at(NOW))
    result = reports.run(conn, "capacity_headroom", {"as_of": "2026-03-01", "window_days": "7"})
    assert values(
        result, "gpu_type", "quota", "available", "prior_gpu_hours", "recent_gpu_hours",
        "quota_hours", "utilisation_percent", "growth_percent", "days_to_full", "runs_out_on",
    ) == [
        ("a10g", 8, 8, D("0.00"), D("0.00"), D("1344.00"), D("0.00"), None, None, None),
        ("h100", 2, 2, D("42.00"), D("84.00"), D("336.00"), D("25.00"), D("100.00"), 14,
         "2026-03-15"),
        ("l4", 4, 4, D("10.00"), D("5.00"), D("672.00"), D("0.74"), D("-50.00"), None, None),
    ]
    assert result.totals is None


def test_capacity_headroom_ignores_usage_outside_both_windows(conn, account, aws, fleet):
    run_job(conn, aws, account, "2026-02-01 00:00:00", 3600, gpu_type="l4")
    run_job(conn, aws, account, "2026-03-01 08:00:00", 3600, gpu_type="l4")
    result = reports.run(conn, "capacity_headroom", {"as_of": "2026-03-01", "window_days": "7"})
    l4 = result.rows[2]
    assert (l4["prior_gpu_hours"], l4["recent_gpu_hours"]) == (D("0.00"), D("0.00"))


def test_capacity_headroom_shows_gpus_in_use(conn, account, aws, fleet):
    job = submit_at(conn, account, "2026-03-02 08:00:00", gpu_count=3)
    jobs.start(conn, job.id, aws)
    a10g = reports.run(conn, "capacity_headroom").rows[0]
    assert (a10g["quota"], a10g["in_use"], a10g["available"]) == (8, 3, 5)


@pytest.mark.parametrize(
    "prior, recent, expected",
    [
        # 16.128 times recent use at 1.5x a week: 6.86 weeks, so 49 days.
        (100_000, 150_000, (D("50"), 49, "2026-04-19")),
        (604_800, 2_419_200, (D("300"), 0, "2026-03-01")),
        (0, 50_000, (None, None, None)),
        (50_000, 50_000, (D("0"), None, None)),
        (700_000, 2_500_000, (D(1_800_000) * 100 / 700_000, 0, "2026-03-01")),
    ],
)
def test_forecast_runout(prior, recent, expected):
    """Quota 4 over a 7-day window is 2,419,200 GPU-seconds."""
    row = {"quota": 4, "recent_gpu_seconds": recent, "prior_gpu_seconds": prior}
    transforms.forecast_runout(None, [row], {"as_of": "2026-03-01", "window_days": 7})
    assert (row["growth_percent"], row["days_to_full"], row["runs_out_on"]) == expected


# -- job_outcomes -----------------------------------------------------------


@pytest.fixture
def outcomes(conn, account, aws, fleet):
    globex = accounts.create(conn, "Globex", "it@globex.test")
    run_job(conn, aws, account, "2026-02-20 10:00:00", 3600)
    run_job(conn, aws, account, "2026-02-20 12:00:00", 3600)
    run_job(conn, aws, account, "2026-02-21 10:00:00", 3600, gpu_count=2, outcome="oom")
    run_job(conn, aws, account, "2026-02-21 12:00:00", 1800, outcome="instance_lost")
    run_job(conn, aws, account, "2026-02-22 10:00:00", 600, outcome="cancelled")
    run_job(conn, aws, globex, "2026-02-22 12:00:00", 7200, outcome="max_runtime_exceeded")
    run_job(conn, aws, globex, "2026-02-23 12:00:00", 3600, gpu_type="l4")
    aws.set_capacity("p5.4xlarge", 0)
    refused = submit_at(conn, account, "2026-02-24 10:00:00", gpu_type="h100")
    for _ in range(3):
        jobs.start(conn, refused.id, aws)
    submit_at(conn, account, "2026-02-25 10:00:00")
    clock.freeze(at(NOW))


def test_job_outcomes_by_account(conn, outcomes):
    result = reports.run(conn, "job_outcomes", {"start": "2026-02-01", "end": "2026-03-01"})
    assert values(
        result, "account", "jobs", "open", "succeeded", "cancelled", "failed", "launch_failed",
        "instance_lost", "timed_out", "other_failed", "success_percent", "failed_gpu_hours",
    ) == [
        ("Acme Robotics", 7, 1, 2, 1, 3, 1, 1, 0, 1, D("33.33"), D("2.50")),
        ("Globex", 2, 0, 1, 0, 1, 0, 0, 1, 0, D("50.00"), D("2.00")),
        ("TOTAL", 9, 1, 3, 1, 4, 1, 1, 1, 1, D("37.50"), D("4.50")),
    ]


def test_job_outcomes_filters_on_submission_date(conn, outcomes):
    result = reports.run(conn, "job_outcomes", {"start": "2026-02-22", "end": "2026-02-24"})
    assert values(result, "account", "jobs", "succeeded", "timed_out") == [
        ("Globex", 2, 1, 1),
        ("Acme Robotics", 1, 0, 0),
        ("TOTAL", 3, 1, 1),
    ]


# -- queue_wait -------------------------------------------------------------


@pytest.fixture
def queue(conn, account, aws, fleet):
    """One job fills the a10g quota for half an hour while two others wait."""
    first = submit_at(conn, account, "2026-03-02 10:00:00", gpu_count=8)
    scheduler.tick(conn, aws)
    submit_at(conn, account, "2026-03-02 10:05:00", gpu_count=2)
    scheduler.tick(conn, aws)
    submit_at(conn, account, "2026-03-02 10:10:00", gpu_count=2, priority=5)
    clock.freeze(at("2026-03-02 10:30:00"))
    jobs.complete(conn, first.id, aws)
    assert len(scheduler.tick(conn, aws).started) == 2
    submit_at(conn, account, "2026-03-02 10:40:00", gpu_count=8)
    cancelled = submit_at(conn, account, "2026-03-02 10:45:00", gpu_count=8)
    jobs.cancel(conn, cancelled.id, aws)
    scheduler.tick(conn, aws)
    clock.freeze(at("2026-03-02 11:00:00"))


def test_queue_wait_by_gpu_type_and_priority(conn, queue):
    result = reports.run(conn, "queue_wait")
    assert values(
        result, "gpu_type", "priority", "quota", "jobs", "still_waiting", "avg_wait_s",
        "median_wait_s", "p95_wait_s", "max_wait_s", "delayed", "delayed_percent",
    ) == [
        ("a10g", 5, 8, 1, 0, 1200, 1200, 1200, 1200, 1, D("100.00")),
        ("a10g", 0, 8, 3, 1, 900, 1200, 1500, 1500, 2, D("66.67")),
    ]


def test_queue_wait_slow_threshold_is_a_parameter(conn, queue):
    result = reports.run(conn, "queue_wait", {"slow_after_s": "1200"})
    assert values(result, "priority", "delayed", "delayed_percent") == [
        (5, 0, D("0.00")),
        (0, 1, D("33.33")),
    ]


def test_nearest_rank_percentiles():
    waits = [0, 10, 20, 30, 40, 50, 60, 70, 80, 90]
    assert transforms._nearest_rank(waits, 50) == 40
    assert transforms._nearest_rank(waits, 95) == 90
    assert transforms._nearest_rank([7], 95) == 7
    assert transforms._nearest_rank([], 50) is None


# -- aws_spend --------------------------------------------------------------


@pytest.fixture
def spend(conn, account, aws, fleet):
    aws_prices.set_on_demand_price(conn, "g5.xlarge", "1.006", "2026-01-01T00:00:00Z")
    aws_prices.set_on_demand_price(conn, "g5.xlarge", "1.10", "2026-02-15T00:00:00Z")
    aws_prices.set_on_demand_price(conn, "p5.4xlarge", "6.88", "2026-01-01T00:00:00Z")
    run_job(conn, aws, account, "2026-02-10 10:00:00", 3 * 3600, gpu_count=2)  # 6.04
    run_job(conn, aws, account, "2026-02-10 15:00:00", 30)  # 60 s minimum: 0.02
    run_job(conn, aws, account, "2026-02-12 10:00:00", 3600, gpu_type="h100")  # 6.88
    run_job(conn, aws, account, "2026-02-20 10:00:00", 3600)  # new price: 1.10
    # Two at once: the second lands in the next zone, and is lost.
    one = submit_at(conn, account, "2026-02-21 10:00:00")
    two = jobs.submit(conn, account.id, "train", "a10g", 1)
    jobs.start(conn, one.id, aws)
    jobs.start(conn, two.id, aws)
    clock.advance(hours=2)
    jobs.complete(conn, one.id, aws)  # 2.20
    jobs.fail(conn, two.id, "instance_lost", aws)  # 2.20
    clock.freeze(at(NOW))


def test_aws_spend_by_instance_type_and_zone(conn, spend):
    result = reports.run(conn, "aws_spend", {"start": "2026-02-01", "end": "2026-03-01"})
    assert values(
        result, "instance_type", "az", "jobs", "instances", "instance_hours", "aws_cost_usd",
        "lost_aws_cost_usd", "aws_cost_share_percent", "unpriced_jobs",
    ) == [
        ("g5.xlarge", "us-east-1a", 4, 5, D("9.02"), D("9.36"), D("0.00"), D("50.76"), 0),
        ("g5.xlarge", "us-east-1b", 1, 1, D("2.00"), D("2.20"), D("2.20"), D("11.93"), 0),
        ("p5.4xlarge", "us-east-1a", 1, 1, D("1.00"), D("6.88"), D("0.00"), D("37.31"), 0),
        ("TOTAL", None, 6, 7, D("12.02"), D("18.44"), D("2.20"), D("100.00"), 0),
    ]


def test_aws_spend_uses_the_price_at_job_start(conn, spend):
    before = reports.run(conn, "aws_spend", {"start": "2026-02-10", "end": "2026-02-11"})
    assert before.totals["aws_cost_usd"] == D("6.06")
    after = reports.run(conn, "aws_spend", {"start": "2026-02-20", "end": "2026-02-21"})
    assert (after.totals["instance_hours"], after.totals["aws_cost_usd"]) == (D("1.00"), D("1.10"))


def test_aws_spend_counts_usage_with_no_price(conn, account, aws, fleet):
    run_job(conn, aws, account, "2026-02-10 10:00:00", 3600, gpu_type="l4")
    clock.freeze(at(NOW))
    result = reports.run(conn, "aws_spend")
    assert values(result, "instance_type", "jobs", "aws_cost_usd", "unpriced_jobs")[0] == (
        "g6.xlarge", 1, D("0.00"), 1,
    )


def test_aws_spend_has_only_cost_columns():
    money = [c.name for c in reports.load("aws_spend").columns if c.type == "usd"]
    assert money == ["aws_cost_usd", "lost_aws_cost_usd"]
