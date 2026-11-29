from decimal import Decimal as D

import pytest

from plentiful.billing import BillingError, credits, discounts, invoices, prices

from billing_helpers import SINCE, close_march, create_suites, run_evaluation

BULK = "bulk-regression"  # 10.00 a trial, 500 trials a shard


@pytest.fixture
def catalog(conn, fleet):
    create_suites(conn)


def bill_march(conn, account):
    close_march()
    return invoices.run_month(conn, account.id, 2026, 3)


def test_default_tiers(conn):
    listed = [(t["min_subtotal_usd"], t["below_subtotal_usd"], t["percent"]) for t in discounts.tiers(conn)]
    assert listed == [
        (D("0.00"), D("10000.00"), D("0.00")),
        (D("10000.00"), D("50000.00"), D("5.00")),
        (D("50000.00"), None, D("10.00")),
    ]
    assert discounts.tier_for(conn, "9999.99")["percent"] == D("0.00")
    assert discounts.tier_for(conn, "10000.00")["percent"] == D("5.00")
    assert discounts.tier_for(conn, D("49999.99"))["percent"] == D("5.00")
    assert discounts.tier_for(conn, "50000")["percent"] == D("10.00")


def test_set_and_remove_tiers(conn):
    discounts.set_tier(conn, "2500", "2.5")
    assert discounts.set_tier(conn, "10000.00", 7)["percent"] == D("7.00")
    assert discounts.tier_for(conn, "2500.00") == {
        "min_subtotal_usd": D("2500.00"),
        "percent": D("2.50"),
    }
    assert discounts.tier_for(conn, "12000")["percent"] == D("7.00")
    assert discounts.remove_tier(conn, "2500") is True
    assert discounts.remove_tier(conn, "2500") is False
    for threshold in ("0", "10000", "50000"):
        discounts.remove_tier(conn, threshold)
    assert discounts.tier_for(conn, "1000000")["percent"] == D("0.00")


@pytest.mark.parametrize(
    "threshold, percent", [("-1", "5"), (1500.5, "5"), ("1000", "100"), ("1000", "-1"), ("1000", 0.5)]
)
def test_tier_validation(conn, threshold, percent):
    with pytest.raises(BillingError):
        discounts.set_tier(conn, threshold, percent)


def test_no_discount_just_below_the_first_threshold(conn, account, aws, catalog):
    run_evaluation(conn, aws, account, BULK, 999, "2026-03-03 00:00:00")
    invoice = bill_march(conn, account)
    assert invoice["subtotal_usd"] == D("9990.00")
    assert invoice["discount_percent"] == D("0.00")
    assert invoice["discount_usd"] == D("0.00")
    assert invoice["total_usd"] == D("9990.00")
    assert [l["kind"] for l in invoice["lines"]] == ["trials"]


def test_five_percent_from_exactly_10000_dollars(conn, account, aws, catalog):
    run_evaluation(conn, aws, account, BULK, 1000, "2026-03-03 00:00:00")
    invoice = bill_march(conn, account)
    assert invoice["subtotal_usd"] == D("10000.00")
    assert invoice["discount_percent"] == D("5.00")
    assert invoice["discount_usd"] == D("500.00")
    assert invoice["total_usd"] == D("9500.00")
    discount = invoice["lines"][-1]
    assert (discount["kind"], discount["line_usd"]) == ("discount", D("-500.00"))
    assert discount["description"] == "Volume discount, 5.00% on $10000.00 or more"


def test_ten_percent_from_50000_dollars(conn, account, aws, catalog):
    run_evaluation(conn, aws, account, BULK, 5000, "2026-03-03 00:00:00")
    invoice = bill_march(conn, account)
    assert invoice["trials"] == 5000
    assert invoice["subtotal_usd"] == D("50000.00")
    assert invoice["discount_usd"] == D("5000.00")
    assert invoice["total_usd"] == D("45000.00")


def test_discount_rounds_half_up(conn, account, aws, catalog):
    prices.set_price(conn, BULK, "9.91", SINCE)
    run_evaluation(conn, aws, account, BULK, 1010, "2026-03-03 00:00:00")
    invoice = bill_march(conn, account)
    assert invoice["subtotal_usd"] == D("10009.10")
    assert invoice["discount_usd"] == D("500.46")  # 500.455
    assert invoice["total_usd"] == D("9508.64")


def test_tier_counts_the_subtotal_across_suites(conn, account, aws, catalog):
    run_evaluation(conn, aws, account, BULK, 900, "2026-03-03 00:00:00")
    run_evaluation(conn, aws, account, "swe-long-horizon", 100, "2026-03-10 00:00:00")
    invoice = bill_march(conn, account)
    assert [(l["suite_slug"], l["line_usd"]) for l in invoice["lines"]] == [
        (BULK, D("9000.00")),
        ("swe-long-horizon", D("1200.00")),
        (None, D("-510.00")),
    ]
    assert invoice["total_usd"] == D("9690.00")


def test_tier_is_per_invoice_month(conn, account, aws, catalog):
    # 6,000.00 delivered in March and 6,000.00 in April never add up to a tier.
    run_evaluation(conn, aws, account, BULK, 600, "2026-03-03 00:00:00")
    run_evaluation(conn, aws, account, BULK, 600, "2026-04-03 00:00:00")
    march = bill_march(conn, account)
    assert march["discount_usd"] == D("0.00")
    assert march["total_usd"] == D("6000.00")


def test_custom_tier_applies_on_the_next_run(conn, account, aws, catalog):
    run_evaluation(conn, aws, account, BULK, 150, "2026-03-03 00:00:00")
    draft = bill_march(conn, account)
    assert draft["total_usd"] == D("1500.00")
    discounts.set_tier(conn, "1000", "2.50")
    again = invoices.run_month(conn, account.id, 2026, 3)
    assert again["discount_percent"] == D("2.50")
    assert again["discount_usd"] == D("37.50")
    assert again["total_usd"] == D("1462.50")
    discounts.remove_tier(conn, "1000")
    back = invoices.run_month(conn, account.id, 2026, 3)
    assert (back["discount_percent"], back["total_usd"]) == (D("0.00"), D("1500.00"))


def test_credit_is_applied_after_the_discount(conn, account, aws, catalog):
    run_evaluation(conn, aws, account, BULK, 1000, "2026-03-03 00:00:00")
    credits.grant(conn, account.id, "20000.00", kind="prepaid")
    invoice = bill_march(conn, account)
    assert [(l["kind"], l["line_usd"]) for l in invoice["lines"]] == [
        ("trials", D("10000.00")),
        ("discount", D("-500.00")),
        ("credit", D("-9500.00")),
    ]
    assert invoice["total_usd"] == D("0.00")
    assert credits.balance(conn, account.id) == D("10500.00")
