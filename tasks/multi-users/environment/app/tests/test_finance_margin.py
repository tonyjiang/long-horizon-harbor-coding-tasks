from decimal import Decimal as D

import pytest

from plentiful import accounts, clock, evaluations, finance, scheduler
from plentiful.billing import SuitePriceNotFound, credits, invoices, prices
from plentiful.costs import AwsPriceNotFound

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
def priced(conn, fleet):
    set_aws_prices(conn)
    create_suites(conn)


@pytest.fixture
def march(conn, account, aws, priced):
    """Revenue 300.00 + 135.00; AWS cost 3.03 + 0.40."""
    run_evaluation(conn, aws, account, SWE, 25, "2026-03-05 10:00:00")
    run_evaluation(conn, aws, account, "vision-quick", 30, "2026-03-12 10:00:00", seconds=900)
    close_march()


def test_margin_for_an_account(conn, account, march):
    (row,) = finance.by_account(conn, 2026, 3)
    assert (row["month"], row["account_id"], row["account_name"]) == (
        "2026-03", account.id, "Acme Robotics",
    )
    assert (row["evaluations_charged"], row["trials_charged"], row["jobs"]) == (2, 55, 5)
    assert row["charge_usd"] == D("435.00")
    assert row["revenue_usd"] == D("435.00")
    assert row["aws_cost_usd"] == D("3.43")
    assert row["margin_usd"] == D("431.57")
    assert row["margin_percent"] == D("99.21")


def test_margin_brings_both_sides_up_to_date(conn, account, march):
    assert conn.execute("SELECT COUNT(*) FROM trial_charges").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM job_costs").fetchone()[0] == 0
    finance.by_account(conn, 2026, 3)
    assert conn.execute("SELECT COUNT(*) FROM trial_charges").fetchone()[0] == 5
    assert conn.execute("SELECT COUNT(*) FROM job_costs").fetchone()[0] == 5


def test_margin_refuses_usage_it_cannot_cost(conn, account, aws, fleet):
    create_suites(conn)
    run_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    with pytest.raises(AwsPriceNotFound):
        finance.by_account(conn, 2026, 3)


def test_margin_refuses_deliveries_it_cannot_price(conn, account, aws, fleet):
    set_aws_prices(conn)
    create_suites(conn, priced=False)
    run_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    with pytest.raises(SuitePriceNotFound):
        finance.by_account(conn, 2026, 3)


def test_failed_evaluation_costs_us_without_revenue(conn, account, aws, priced):
    evaluation = start_evaluation(conn, aws, account, SWE, 5, "2026-03-05 10:00:00")
    clock.advance(3600)
    scheduler.tick(conn, aws)
    (row,) = finance.by_account(conn, 2026, 3)
    assert row["revenue_usd"] == D("0.00")
    assert row["aws_cost_usd"] == D("2.01")
    assert row["wasted_aws_cost_usd"] == D("2.01")
    assert row["margin_usd"] == D("-2.01")
    assert row["margin_percent"] is None
    one = finance.for_evaluation(conn, evaluation.id)
    assert (one["status"], one["trials_charged"], one["margin_usd"]) == ("failed", 0, D("-2.01"))


def test_retried_shard_earns_once_and_costs_twice(conn, account, aws, priced):
    evaluation = start_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    lose_instance(conn, aws, running_jobs(conn, evaluation)[0], 600)
    deliver(conn, aws, evaluation, 900)
    row = finance.for_evaluation(conn, evaluation.id)
    assert (row["trials_charged"], row["jobs"]) == (10, 2)
    assert row["revenue_usd"] == D("120.00")
    assert row["aws_cost_usd"] == D("0.84")
    assert row["wasted_aws_cost_usd"] == D("0.34")
    assert row["margin_usd"] == D("119.16")
    assert row["margin_percent"] == D("99.30")


def test_cancelled_evaluation_earns_what_it_delivered(conn, account, aws, priced):
    evaluation = start_evaluation(conn, aws, account, SWE, 50, "2026-03-05 10:00:00")
    deliver(conn, aws, evaluation, 1200, shards=1)
    clock.advance(300)
    evaluations.cancel(conn, evaluation.id, aws)
    row = finance.for_evaluation(conn, evaluation.id)
    assert (row["status"], row["trials_requested"], row["trials_charged"]) == ("cancelled", 50, 10)
    assert row["revenue_usd"] == D("120.00")
    assert row["aws_cost_usd"] == D("3.36")
    assert row["wasted_aws_cost_usd"] == D("2.69")
    assert row["margin_usd"] == D("116.64")
    assert row["margin_percent"] == D("97.20")


def test_evaluation_spanning_a_month_boundary(conn, account, aws, priced):
    evaluation = start_evaluation(conn, aws, account, SWE, 60, "2026-03-31 23:00:00")
    evaluation = deliver(conn, aws, evaluation, 1800)
    evaluation = deliver(conn, aws, evaluation, 3000)
    (march,) = finance.by_account(conn, 2026, 3)
    (april,) = finance.by_account(conn, 2026, 4)
    assert (march["revenue_usd"], march["aws_cost_usd"], march["margin_usd"]) == (
        D("480.00"), D("4.04"), D("475.96"),
    )
    assert (april["revenue_usd"], april["aws_cost_usd"], april["margin_usd"]) == (
        D("240.00"), D("3.36"), D("236.64"),
    )
    whole = finance.for_evaluation(conn, evaluation.id)
    assert (whole["revenue_usd"], whole["aws_cost_usd"], whole["margin_usd"]) == (
        D("720.00"), D("7.40"), D("712.60"),
    )


def test_volume_discount_comes_off_revenue(conn, account, aws, priced):
    run_evaluation(conn, aws, account, "bulk-regression", 1000, "2026-03-03 00:00:00", seconds=3600)
    close_march()
    before = finance.by_account(conn, 2026, 3)[0]
    assert (before["revenue_usd"], before["margin_usd"]) == (D("10000.00"), D("9998.40"))
    invoices.run_month(conn, account.id, 2026, 3)
    after = finance.by_account(conn, 2026, 3)[0]
    assert after["charge_usd"] == D("10000.00")
    assert after["discount_usd"] == D("500.00")
    assert after["revenue_usd"] == D("9500.00")
    assert after["aws_cost_usd"] == D("1.60")
    assert after["margin_usd"] == D("9498.40")
    assert after["margin_percent"] == D("99.98")


def test_promotional_credit_comes_off_revenue_but_prepaid_does_not(conn, account, march):
    credits.grant(conn, account.id, "20.00", kind="promotional", expires_at="2026-12-31T00:00:00Z")
    credits.grant(conn, account.id, "30.00", kind="prepaid")
    invoice = invoices.run_month(conn, account.id, 2026, 3)
    assert invoice["total_usd"] == D("385.00")
    (row,) = finance.by_account(conn, 2026, 3)
    assert row["promo_credit_usd"] == D("20.00")
    assert row["revenue_usd"] == D("415.00")
    assert row["margin_usd"] == D("411.57")
    assert row["margin_percent"] == D("99.17")


def test_voided_invoice_no_longer_reduces_revenue(conn, account, march):
    credits.grant(conn, account.id, "20.00")
    invoice = invoices.issue(conn, invoices.run_month(conn, account.id, 2026, 3)["id"])
    assert finance.by_account(conn, 2026, 3)[0]["revenue_usd"] == D("415.00")
    invoices.void(conn, invoice["id"])
    row = finance.by_account(conn, 2026, 3)[0]
    assert (row["promo_credit_usd"], row["revenue_usd"]) == (D("0.00"), D("435.00"))


def test_price_change_moves_revenue_but_not_cost(conn, account, aws, priced):
    prices.set_price(conn, SWE, "15.00", "2026-03-15T00:00:00Z")
    old = run_evaluation(conn, aws, account, SWE, 10, "2026-03-10 10:00:00")
    new = run_evaluation(conn, aws, account, SWE, 10, "2026-03-20 10:00:00")
    rows = {r["evaluation_id"]: r for r in finance.by_evaluation(conn, account.id)}
    assert (rows[old.id]["revenue_usd"], rows[old.id]["aws_cost_usd"]) == (D("120.00"), D("1.01"))
    assert (rows[new.id]["revenue_usd"], rows[new.id]["aws_cost_usd"]) == (D("150.00"), D("1.01"))
    assert rows[new.id]["margin_usd"] == D("148.99")


def test_margin_by_suite(conn, march):
    swe, vision = finance.by_suite(conn, 2026, 3)
    assert (swe["suite_slug"], swe["trials_charged"], swe["jobs"]) == (SWE, 25, 3)
    assert (swe["revenue_usd"], swe["aws_cost_usd"]) == (D("300.00"), D("3.03"))
    assert (swe["margin_usd"], swe["margin_percent"]) == (D("296.97"), D("98.99"))
    assert (vision["revenue_usd"], vision["aws_cost_usd"]) == (D("135.00"), D("0.40"))
    assert (vision["margin_usd"], vision["margin_percent"]) == (D("134.60"), D("99.70"))
    assert finance.by_suite(conn, 2026, 4) == []


def test_company_margin_per_month_carries_overhead(conn, account, aws, march):
    globex = accounts.create(conn, "Globex", "it@globex.test")
    run_evaluation(conn, aws, globex, "reasoning-xl", 5, "2026-03-20 10:00:00")  # 90.00 / 3.44
    run_job(conn, aws, account, "2026-03-25 10:00:00", 3600, gpu_type="l4")  # overhead 0.80
    run_job(conn, aws, account, "2026-04-02 10:00:00", 3600)  # overhead 1.01
    clock.freeze(at("2026-05-01 06:00:00"))
    acme, glob = finance.by_account(conn, 2026, 3)
    assert (acme["aws_cost_usd"], acme["margin_usd"]) == (D("3.43"), D("431.57"))
    assert (glob["revenue_usd"], glob["aws_cost_usd"], glob["margin_usd"]) == (
        D("90.00"), D("3.44"), D("86.56"),
    )
    march_row, april = finance.by_month(conn)
    assert (march_row["month"], march_row["accounts"], march_row["trials_charged"]) == (
        "2026-03", 2, 60,
    )
    assert march_row["revenue_usd"] == D("525.00")
    assert march_row["aws_cost_usd"] == D("6.87")
    assert march_row["overhead_aws_cost_usd"] == D("0.80")
    assert march_row["margin_usd"] == D("517.33")
    assert march_row["margin_percent"] == D("98.54")
    assert (april["month"], april["accounts"], april["revenue_usd"]) == ("2026-04", 0, D("0.00"))
    assert (april["overhead_aws_cost_usd"], april["margin_usd"], april["margin_percent"]) == (
        D("1.01"), D("-1.01"), None,
    )


def test_for_evaluation_needs_a_real_evaluation(conn, priced):
    with pytest.raises(LookupError):
        finance.for_evaluation(conn, 999)
