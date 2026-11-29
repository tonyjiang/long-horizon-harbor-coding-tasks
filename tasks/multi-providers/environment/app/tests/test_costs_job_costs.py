from decimal import Decimal as D

import pytest

from plentiful import clock, evaluations, jobs, scheduler
from plentiful.costs import AwsPriceNotFound, aws_prices, job_costs

from billing_helpers import (
    SINCE,
    create_suites,
    deliver,
    lose_instance,
    run_evaluation,
    run_job,
    running_jobs,
    set_aws_prices,
    start_evaluation,
)

SWE = "swe-long-horizon"  # 2 x g5.xlarge per shard, 1.006 an hour each


@pytest.fixture
def priced(conn, fleet):
    set_aws_prices(conn)
    create_suites(conn)


def cost(conn, job):
    job_costs.record_costs(conn)
    return job_costs.cost_for_job(conn, job.id)


def costs_of(conn, evaluation):
    job_costs.record_costs(conn)
    return [
        (c["outcome"], c["job_ending"], c["aws_instance_seconds"], c["aws_cost_usd"])
        for c in job_costs.list_costs(conn, evaluation_id=evaluation.id)
    ]


def test_one_instance_hour_at_the_on_demand_price(conn, account, aws, priced):
    job = run_job(conn, aws, account, "2026-03-05 10:00:00", 3600)
    row = cost(conn, job)
    assert row["aws_instance_seconds"] == 3600
    assert row["aws_usd_per_hour"] == D("1.0060")
    assert row["aws_cost_usd"] == D("1.01")
    stored = conn.execute("SELECT aws_cost_usd, typeof(aws_cost_usd) FROM job_costs").fetchone()
    assert tuple(stored) == ("1.01", "text")


@pytest.mark.parametrize(
    "outcome, seconds, gpus, expected",
    [
        ("succeeded", 3600, 1, "1.01"),
        ("oom", 600, 1, "0.17"),  # 0.1677
        ("cancelled", 900, 1, "0.25"),  # 0.2515
        ("instance_lost", 3600, 2, "2.01"),  # 2.012
        ("max_runtime_exceeded", 1200, 1, "0.34"),  # 0.3353
    ],
)
def test_every_job_that_ran_has_a_cost(conn, account, aws, priced, outcome, seconds, gpus, expected):
    job = run_job(conn, aws, account, "2026-03-05 10:00:00", seconds, gpu_count=gpus, outcome=outcome)
    row = cost(conn, job)
    assert row["aws_cost_usd"] == D(expected)
    assert row["aws_instance_seconds"] == seconds * gpus


def test_job_that_never_launched_has_no_cost(conn, account, aws, priced):
    aws.set_capacity("g5.xlarge", 0)
    job = jobs.submit(conn, account.id, "train", "a10g", 1)
    for _ in range(3):
        failed = jobs.start(conn, job.id, aws)
    assert failed.failure_reason == "launch_failed"
    assert job_costs.record_costs(conn) == 0
    assert job_costs.cost_for_job(conn, job.id) is None


@pytest.mark.parametrize(
    "seconds, expected",
    [
        (60, "0.02"),  # 0.0150 rounds up
        (100, "0.03"),  # 0.0250 rounds up
        (179, "0.04"),  # 0.0448
        (180, "0.05"),  # 0.0450 rounds up, not to even
        (181, "0.05"),  # 0.0453
        (220, "0.06"),  # 0.0550 rounds up
    ],
)
def test_cost_rounds_half_up_to_the_cent(conn, account, aws, fleet, seconds, expected):
    aws_prices.set_on_demand_price(conn, "g5.xlarge", "0.90", SINCE)
    job = run_job(conn, aws, account, "2026-03-05 10:00:00", seconds)
    assert cost(conn, job)["aws_cost_usd"] == D(expected)


def test_ec2_sixty_second_minimum_is_per_instance(conn, account, aws, priced):
    short = run_job(conn, aws, account, "2026-03-05 10:00:00", 10)
    wide = run_job(conn, aws, account, "2026-03-05 11:00:00", 10, gpu_count=4)
    longer = run_job(conn, aws, account, "2026-03-05 12:00:00", 61)
    job_costs.record_costs(conn)
    assert job_costs.cost_for_job(conn, short.id)["aws_instance_seconds"] == 60
    assert job_costs.cost_for_job(conn, short.id)["aws_cost_usd"] == D("0.02")  # 0.0168
    assert job_costs.cost_for_job(conn, wide.id)["aws_instance_seconds"] == 240
    assert job_costs.cost_for_job(conn, wide.id)["aws_cost_usd"] == D("0.07")  # 0.0671
    assert job_costs.cost_for_job(conn, longer.id)["aws_instance_seconds"] == 61


def test_cost_uses_the_price_in_effect_when_the_job_started(conn, account, aws, priced):
    aws_prices.set_on_demand_price(conn, "g5.xlarge", "0.90", "2026-03-10T00:00:00Z")
    before = run_job(conn, aws, account, "2026-03-09 12:00:00", 36000)
    spanning = run_job(conn, aws, account, "2026-03-09 23:00:00", 7200)
    after = run_job(conn, aws, account, "2026-03-10 00:00:00", 36000)
    job_costs.record_costs(conn)
    assert job_costs.cost_for_job(conn, before.id)["aws_cost_usd"] == D("10.06")
    assert job_costs.cost_for_job(conn, spanning.id)["aws_cost_usd"] == D("2.01")
    assert job_costs.cost_for_job(conn, after.id)["aws_cost_usd"] == D("9.00")


def test_costing_twice_costs_once(conn, account, aws, priced):
    run_job(conn, aws, account, "2026-03-05 10:00:00", 3600)
    run_job(conn, aws, account, "2026-03-05 12:00:00", 3600, gpu_type="l4")
    assert job_costs.record_costs(conn) == 2
    assert job_costs.record_costs(conn) == 0
    assert conn.execute("SELECT COUNT(*) FROM job_costs").fetchone()[0] == 2


def test_costing_can_be_scoped_to_a_window(conn, account, aws, priced):
    run_job(conn, aws, account, "2026-03-05 10:00:00", 3600)
    run_job(conn, aws, account, "2026-04-02 10:00:00", 3600)
    assert job_costs.record_costs(conn, "2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z") == 1
    assert job_costs.record_costs(conn) == 1


def test_usage_with_no_price_waits_for_the_price_sheet(conn, account, aws, fleet):
    aws_prices.set_on_demand_price(conn, "g5.xlarge", "1.006", SINCE)
    priced_job = run_job(conn, aws, account, "2026-03-05 10:00:00", 3600)
    unpriced = run_job(conn, aws, account, "2026-03-05 12:00:00", 3600, gpu_type="l4")
    assert job_costs.record_costs(conn) == 1
    assert job_costs.cost_for_job(conn, priced_job.id)["aws_cost_usd"] == D("1.01")
    (gap,) = job_costs.uncosted(conn)
    assert (gap["job_id"], gap["instance_type"]) == (unpriced.id, "g6.xlarge")
    aws_prices.set_on_demand_price(conn, "g6.xlarge", "0.8048", SINCE)
    assert job_costs.record_costs(conn) == 1
    assert job_costs.cost_for_job(conn, unpriced.id)["aws_cost_usd"] == D("0.80")
    assert job_costs.uncosted(conn) == []


def test_strict_costing_refuses_a_gap_and_costs_nothing(conn, account, aws, fleet):
    aws_prices.set_on_demand_price(conn, "g5.xlarge", "1.006", SINCE)
    run_job(conn, aws, account, "2026-03-05 10:00:00", 3600)
    run_job(conn, aws, account, "2026-03-05 12:00:00", 3600, gpu_type="l4")
    with pytest.raises(AwsPriceNotFound, match="no on-demand price for g6.xlarge"):
        job_costs.record_costs(conn, strict=True)
    assert conn.execute("SELECT COUNT(*) FROM job_costs").fetchone()[0] == 0


def test_a_corrected_price_recosts_the_jobs_it_covers(conn, account, aws, priced):
    early = run_job(conn, aws, account, "2026-03-05 10:00:00", 3600)
    late = run_job(conn, aws, account, "2026-03-20 10:00:00", 3600)
    other = run_job(conn, aws, account, "2026-03-20 12:00:00", 3600, gpu_type="l4")
    assert job_costs.record_costs(conn) == 3
    aws_prices.set_on_demand_price(conn, "g5.xlarge", "0.95", "2026-03-15T00:00:00Z")
    assert job_costs.cost_for_job(conn, late.id) is None
    assert job_costs.record_costs(conn) == 1
    assert job_costs.cost_for_job(conn, early.id)["aws_cost_usd"] == D("1.01")
    assert job_costs.cost_for_job(conn, late.id)["aws_cost_usd"] == D("0.95")
    assert job_costs.cost_for_job(conn, other.id)["aws_cost_usd"] == D("0.80")


def test_costs_are_attributed_to_the_evaluation(conn, account, aws, priced):
    evaluation = run_evaluation(conn, aws, account, SWE, 25, "2026-03-05 10:00:00")
    loose = run_job(conn, aws, account, "2026-03-06 10:00:00", 3600, gpu_type="l4")
    assert costs_of(conn, evaluation) == [("delivered", "succeeded", 3600, D("1.01"))] * 3
    (first, *_) = job_costs.list_costs(conn, account_id=account.id)
    assert (first["evaluation_id"], first["suite_slug"], first["month"]) == (
        evaluation.id, SWE, "2026-03",
    )
    overhead = job_costs.cost_for_job(conn, loose.id)
    assert (overhead["outcome"], overhead["evaluation_id"], overhead["account_id"]) == (
        "overhead", None, None,
    )
    assert [c["job_id"] for c in job_costs.list_costs(conn, outcome="overhead")] == [loose.id]
    assert len(job_costs.list_costs(conn, account_id=account.id)) == 3


def test_retried_shard_costs_every_job_it_took(conn, account, aws, priced):
    evaluation = start_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    lose_instance(conn, aws, running_jobs(conn, evaluation)[0], 600)
    evaluation = deliver(conn, aws, evaluation, 900)
    assert evaluation.status == "completed"
    assert costs_of(conn, evaluation) == [
        ("wasted", "instance_lost", 1200, D("0.34")),  # 0.3353
        ("delivered", "succeeded", 1800, D("0.50")),  # 0.5030
    ]


def test_cancelled_evaluation_costs_every_job_that_ran(conn, account, aws, priced):
    evaluation = start_evaluation(conn, aws, account, SWE, 50, "2026-03-05 10:00:00")
    evaluation = deliver(conn, aws, evaluation, 1200, shards=1)
    clock.advance(300)
    evaluations.cancel(conn, evaluation.id, aws)
    assert sorted(costs_of(conn, evaluation)) == [
        ("delivered", "succeeded", 2400, D("0.67")),  # the shard that delivered
        ("wasted", "cancelled", 600, D("0.17")),  # started when a slot came free
        ("wasted", "cancelled", 3000, D("0.84")),
        ("wasted", "cancelled", 3000, D("0.84")),
        ("wasted", "cancelled", 3000, D("0.84")),
    ]


def test_failed_and_timed_out_shards_are_wasted_cost(conn, account, aws, priced):
    evaluation = start_evaluation(conn, aws, account, SWE, 20, "2026-03-05 10:00:00")
    evaluation = deliver(conn, aws, evaluation, 600, shards=1)
    (bad,) = running_jobs(conn, evaluation)
    jobs.fail(conn, bad.id, "worker_error", aws)
    scheduler.tick(conn, aws)
    timed_out = start_evaluation(conn, aws, account, SWE, 5, "2026-03-06 10:00:00")
    clock.advance(3600)
    scheduler.tick(conn, aws)
    assert costs_of(conn, evaluation) == [
        ("delivered", "succeeded", 1200, D("0.34")),
        ("wasted", "worker_error", 1200, D("0.34")),
    ]
    assert costs_of(conn, timed_out) == [("wasted", "max_runtime_exceeded", 7200, D("2.01"))]
