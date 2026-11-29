from decimal import Decimal as D

import pytest

from plentiful import clock, db, events, migrate, money, suites
from plentiful.billing import BillingError, SuitePriceNotFound, prices

from billing_helpers import SINCE, at, create_suites

SWE = "swe-long-horizon"


@pytest.fixture
def catalog(conn, fleet):
    create_suites(conn, priced=False)


def test_migration_adds_revenue_and_cost_tables(conn):
    for table in ("suite_prices", "trial_charges", "invoices", "credit_ledger"):
        assert db.table_exists(conn, table)
    for table in ("aws_instance_prices", "job_costs"):
        assert db.table_exists(conn, table)
    for gone in ("gpu_rates", "rated_usage", "aws_instance_costs"):
        assert not db.table_exists(conn, gone)
    tiers = conn.execute(
        "SELECT min_subtotal_usd, percent FROM discount_tiers ORDER BY id"
    ).fetchall()
    assert [tuple(t) for t in tiers] == [
        ("0.00", "0.00"),
        ("10000.00", "5.00"),
        ("50000.00", "10.00"),
    ]


def test_revenue_and_cost_tables_share_no_columns(conn):
    """A cost table never carries a charge, and a revenue table never a cost."""
    for table in ("suite_prices", "trial_charges", "invoices", "invoice_lines", "credit_ledger"):
        assert not [c for c in db.columns(conn, table) if "cost" in c or c.startswith("aws")]
    for table in ("aws_instance_prices", "job_costs"):
        named = db.columns(conn, table)
        assert not [c for c in named if "charge" in c or "revenue" in c or "invoice" in c]


def test_migration_down_removes_money_tables_and_view(conn):
    applied = migrate.applied(conn)
    migrate.downgrade(conn, steps=len(applied) - applied.index("0002"))
    for table in ("suite_prices", "trial_charges", "invoices", "job_costs", "credit_grants"):
        assert not db.table_exists(conn, table)
    views = conn.execute("SELECT name FROM sqlite_master WHERE type = 'view'").fetchall()
    assert views == []
    assert db.table_exists(conn, "evaluations")
    assert "0002" in migrate.upgrade(conn)
    assert db.table_exists(conn, "trial_charges")


def test_billing_event_names_are_registered():
    for name in ("invoice.issued", "invoice.paid", "invoice.voided", "credit.granted"):
        assert name in events.EVENT_NAMES


@pytest.mark.parametrize(
    "value, expected",
    [
        ("0.005", "0.01"),
        ("0.015", "0.02"),
        ("2.675", "2.68"),
        ("0.0049", "0.00"),
        ("-0.005", "-0.01"),
        ("-0.001", "0.00"),
        (7, "7.00"),
    ],
)
def test_usd_rounds_half_up_to_the_cent(value, expected):
    assert money.text(value) == expected


def test_money_rejects_floats_and_garbage():
    for bad in (0.1, "ten dollars", "NaN"):
        with pytest.raises(money.MoneyError):
            money.usd(bad)


def test_sql_money_functions_are_exact(conn):
    money.register(conn)
    row = conn.execute(
        "SELECT usd_times(25, '12.00'), usd_hourly(180, '0.9000'), usd_pct('10009.10', '5.00'),"
        " usd_sub('0.30', '0.10'), usd_neg('0.00'), usd_cmp('9999.99', '10000.00'),"
        " usd_cmp('10000.00', '10000.00'), usd_share('1', '3'), usd_share('1', '0')"
    ).fetchone()
    assert tuple(row) == ("300.00", "0.05", "500.46", "0.20", "0.00", -1, 0, "33.33", None)
    total = conn.execute(
        "SELECT usd_sum(v) FROM (SELECT '0.10' AS v UNION ALL SELECT '0.20' UNION ALL SELECT '0.70')"
    ).fetchone()[0]
    assert total == "1.00"


def test_set_price_stores_two_place_text(conn, catalog):
    price = prices.set_price(conn, SWE, "12", SINCE)
    assert price["usd_per_trial"] == D("12.00")
    stored = conn.execute("SELECT usd_per_trial, typeof(usd_per_trial) FROM suite_prices").fetchone()
    assert tuple(stored) == ("12.00", "text")


def test_set_price_defaults_to_now_and_can_be_corrected(conn, catalog):
    first = prices.set_price(conn, SWE, "12.00")
    assert first["effective_from"] == "2026-03-02T09:00:00Z"
    again = prices.set_price(conn, SWE, D("12.50"))
    assert again["id"] == first["id"]
    assert prices.price_at(conn, SWE)["usd_per_trial"] == D("12.50")


@pytest.mark.parametrize(
    "slug, price, effective_from",
    [
        (SWE, "0", None),
        (SWE, "-4", None),
        (SWE, 12.5, None),
        (SWE, "12.00", "March 1st"),
    ],
)
def test_set_price_validation(conn, catalog, slug, price, effective_from):
    with pytest.raises(ValueError):
        prices.set_price(conn, slug, price, effective_from)
    with pytest.raises(suites.SuiteNotFound):
        prices.set_price(conn, "no-such-suite", "5.00")
    assert conn.execute("SELECT COUNT(*) FROM suite_prices").fetchone()[0] == 0


def test_price_at_follows_history(conn, catalog):
    prices.set_price(conn, SWE, "12.00", SINCE)
    prices.set_price(conn, SWE, "15.00", "2026-03-10T00:00:00Z")
    assert prices.price_at(conn, SWE, "2026-03-09T23:59:59Z")["usd_per_trial"] == D("12.00")
    assert prices.price_at(conn, SWE, "2026-03-10T00:00:00Z")["usd_per_trial"] == D("15.00")
    assert prices.price_at(conn, SWE, at("2026-06-01 00:00:00"))["usd_per_trial"] == D("15.00")
    with pytest.raises(SuitePriceNotFound):
        prices.price_at(conn, SWE, "2025-12-31T23:59:59Z")
    with pytest.raises(SuitePriceNotFound):
        prices.price_at(conn, "vision-quick")


def test_quote(conn, catalog):
    prices.set_price(conn, SWE, "12.00", SINCE)
    prices.set_price(conn, SWE, "15.00", "2026-03-10T00:00:00Z")
    assert prices.quote(conn, SWE, 25) == D("300.00")
    assert prices.quote(conn, SWE, 25, "2026-03-10T00:00:00Z") == D("375.00")
    with pytest.raises(BillingError):
        prices.quote(conn, SWE, 0)


def test_price_list_and_history(conn, fleet):
    create_suites(conn)
    prices.set_price(conn, SWE, "15.00", "2026-03-10T00:00:00Z")
    now = {p["suite_slug"]: p for p in prices.price_list(conn)}
    assert now[SWE]["usd_per_trial"] == D("12.00")
    assert now[SWE]["effective_until"] == "2026-03-10T00:00:00Z"
    assert now["reasoning-xl"]["effective_until"] is None
    assert now["reasoning-xl"]["suite_name"] == "Reasoning XL"
    clock.freeze(at("2026-03-10 00:00:00"))
    assert [(p["suite_slug"], p["usd_per_trial"]) for p in prices.price_list(conn)] == [
        ("bulk-regression", D("10.00")),
        ("reasoning-xl", D("18.00")),
        (SWE, D("15.00")),
        ("vision-quick", D("4.50")),
    ]
    assert [(h["usd_per_trial"], h["effective_until"]) for h in prices.history(conn, SWE)] == [
        (D("12.00"), "2026-03-10T00:00:00Z"),
        (D("15.00"), None),
    ]
    assert len(prices.history(conn)) == 5
