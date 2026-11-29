from decimal import Decimal as D

import pytest

from plentiful import accounts, clock, events
from plentiful.billing import BillingError, credits, invoices

from billing_helpers import at, close_march, create_suites, run_evaluation


@pytest.fixture
def march(conn, account, aws, fleet):
    """A March bill of 435.00."""
    create_suites(conn)
    run_evaluation(conn, aws, account, "swe-long-horizon", 25, "2026-03-05 10:00:00")
    run_evaluation(conn, aws, account, "vision-quick", 30, "2026-03-12 10:00:00", seconds=900)
    close_march()


def entries(conn, account):
    return [(e["entry"], e["credit_usd"]) for e in credits.ledger(conn, account.id)]


def test_grant_adds_to_the_balance_and_emits_an_event(conn, account):
    grant = credits.grant(conn, account.id, "500", note="welcome credit")
    assert grant["kind"] == "promotional"
    assert grant["credit_usd"] == D("500.00")
    assert grant["remaining_usd"] == D("500.00")
    assert credits.balance(conn, account.id) == D("500.00")
    assert entries(conn, account) == [("grant", D("500.00"))]
    (event,) = events.history(conn, "credit.granted")
    assert event["payload"] == {
        "account_id": account.id,
        "grant_id": grant["id"],
        "kind": "promotional",
        "credit_usd": "500.00",
        "expires_at": None,
    }


def test_grant_validation(conn, account):
    for bad in ("0", "-5", 12.5, "lots"):
        with pytest.raises(BillingError):
            credits.grant(conn, account.id, bad)
    with pytest.raises(BillingError):
        credits.grant(conn, account.id, "5", kind="loyalty")
    with pytest.raises(BillingError):
        credits.grant(conn, account.id, "5", expires_at="2026-03-01T00:00:00Z")
    with pytest.raises(accounts.AccountNotFound):
        credits.grant(conn, 999, "5")
    assert credits.balance(conn, account.id) == D("0.00")
    assert events.history(conn, "credit.granted") == []


def test_invoice_consumes_credit_before_anything_is_owed(conn, account, march):
    credits.grant(conn, account.id, "100.00")
    invoice = invoices.run_month(conn, account.id, 2026, 3)
    assert invoice["subtotal_usd"] == D("435.00")
    assert invoice["credit_applied_usd"] == D("100.00")
    assert invoice["total_usd"] == D("335.00")
    assert [(l["kind"], l["line_usd"]) for l in invoice["lines"]][-1] == ("credit", D("-100.00"))
    assert credits.balance(conn, account.id) == D("0.00")


def test_credit_larger_than_the_bill_is_only_partly_used(conn, account, march):
    credits.grant(conn, account.id, "500.00", kind="prepaid")
    invoice = invoices.run_month(conn, account.id, 2026, 3)
    assert invoice["credit_applied_usd"] == D("435.00")
    assert invoice["total_usd"] == D("0.00")
    assert credits.balance(conn, account.id) == D("65.00")
    (grant,) = credits.grants(conn, account.id)
    assert grant["remaining_usd"] == D("65.00")


def test_fully_covered_invoice_goes_straight_to_paid(conn, account, march):
    credits.grant(conn, account.id, "500.00", kind="prepaid")
    draft = invoices.run_month(conn, account.id, 2026, 3)
    issued = invoices.issue(conn, draft["id"])
    assert issued["status"] == "paid"
    assert issued["paid_at"] == "2026-04-01T06:00:00Z"
    assert issued["payment_reference"] == "covered by credit"
    assert len(events.history(conn, "invoice.issued")) == 1
    (paid,) = events.history(conn, "invoice.paid")
    assert paid["payload"]["total_usd"] == "0.00"


def test_credit_is_spent_soonest_expiring_first(conn, account, march):
    prepaid = credits.grant(conn, account.id, "200.00", kind="prepaid")
    june = credits.grant(conn, account.id, "150.00", expires_at="2026-06-01T00:00:00Z")
    may = credits.grant(conn, account.id, "100.00", expires_at="2026-05-01T00:00:00Z")
    invoice = invoices.run_month(conn, account.id, 2026, 3)
    assert invoice["credit_applied_usd"] == D("435.00")
    assert invoice["total_usd"] == D("0.00")
    taken = conn.execute(
        "SELECT grant_id, credit_usd FROM credit_ledger WHERE entry = 'consume' ORDER BY id"
    ).fetchall()
    assert [tuple(t) for t in taken] == [
        (may["id"], "-100.00"),
        (june["id"], "-150.00"),
        (prepaid["id"], "-185.00"),
    ]
    assert credits.balance(conn, account.id) == D("15.00")


def test_promotional_credit_goes_before_prepaid_when_neither_expires(conn, account, march):
    credits.grant(conn, account.id, "300.00", kind="prepaid")
    credits.grant(conn, account.id, "300.00", kind="promotional")
    invoices.run_month(conn, account.id, 2026, 3)
    left = {g["kind"]: g["remaining_usd"] for g in credits.grants(conn, account.id)}
    assert left == {"prepaid": D("165.00"), "promotional": D("0.00")}


def test_expired_credit_is_not_spent(conn, account, march):
    clock.freeze(at("2026-03-15 00:00:00"))
    credits.grant(conn, account.id, "100.00", expires_at="2026-04-01T00:00:00Z")
    assert credits.balance(conn, account.id) == D("100.00")
    close_march()
    assert credits.balance(conn, account.id) == D("0.00")
    assert credits.balance(conn, account.id, at="2026-03-31T23:59:59Z") == D("100.00")
    invoice = invoices.run_month(conn, account.id, 2026, 3)
    assert invoice["credit_applied_usd"] == D("0.00")
    assert invoice["total_usd"] == D("435.00")
    (grant,) = credits.grants(conn, account.id)
    assert (grant["expired"], grant["remaining_usd"]) == (1, D("100.00"))


def test_regenerating_a_draft_does_not_consume_credit_twice(conn, account, march):
    credits.grant(conn, account.id, "100.00")
    invoices.run_month(conn, account.id, 2026, 3)
    invoice = invoices.run_month(conn, account.id, 2026, 3)
    assert invoice["credit_applied_usd"] == D("100.00")
    assert invoice["total_usd"] == D("335.00")
    assert entries(conn, account) == [("grant", D("100.00")), ("consume", D("-100.00"))]


def test_credit_granted_after_the_draft_is_picked_up_on_rerun(conn, account, march):
    draft = invoices.run_month(conn, account.id, 2026, 3)
    assert draft["total_usd"] == D("435.00")
    credits.grant(conn, account.id, "50.00")
    again = invoices.run_month(conn, account.id, 2026, 3)
    assert again["id"] == draft["id"]
    assert again["total_usd"] == D("385.00")


def test_issued_invoice_keeps_its_credit_when_the_month_is_rerun(conn, account, march):
    credits.grant(conn, account.id, "100.00")
    issued = invoices.issue(conn, invoices.run_month(conn, account.id, 2026, 3)["id"])
    credits.grant(conn, account.id, "1000.00")
    again = invoices.run_month(conn, account.id, 2026, 3)
    assert again["total_usd"] == issued["total_usd"] == D("335.00")
    assert credits.balance(conn, account.id) == D("1000.00")


def test_void_returns_credit_to_its_grants(conn, account, march):
    prepaid = credits.grant(conn, account.id, "200.00", kind="prepaid")
    promo = credits.grant(conn, account.id, "150.00", expires_at="2026-06-01T00:00:00Z")
    issued = invoices.issue(conn, invoices.run_month(conn, account.id, 2026, 3)["id"])
    assert issued["total_usd"] == D("85.00")
    assert credits.balance(conn, account.id) == D("0.00")

    invoices.void(conn, issued["id"])
    assert credits.balance(conn, account.id) == D("350.00")
    assert credits.applied_to(conn, issued["id"]) == D("0.00")
    left = {g["id"]: g["remaining_usd"] for g in credits.grants(conn, account.id)}
    assert left == {prepaid["id"]: D("200.00"), promo["id"]: D("150.00")}
    assert sorted(entries(conn, account)[-2:]) == [("return", D("150.00")), ("return", D("200.00"))]
    (event,) = events.history(conn, "invoice.voided")
    assert event["payload"]["credit_returned_usd"] == "350.00"
    assert credits.ledger(conn, account.id)[-1]["invoice_number"] == issued["number"]

    rebilled = invoices.run_month(conn, account.id, 2026, 3)
    assert rebilled["credit_applied_usd"] == D("350.00")
    assert rebilled["total_usd"] == D("85.00")
    assert credits.balance(conn, account.id) == D("0.00")


def test_giving_credit_back_twice_returns_it_once(conn, account, march):
    credits.grant(conn, account.id, "100.00")
    draft = invoices.run_month(conn, account.id, 2026, 3)
    assert credits.give_back(conn, draft["id"]) == D("100.00")
    assert credits.give_back(conn, draft["id"]) == D("0.00")
    assert credits.balance(conn, account.id) == D("100.00")


def test_credit_is_applied_per_account(conn, account, aws, march):
    globex = accounts.create(conn, "Globex", "it@globex.test")
    run_evaluation(conn, aws, globex, "swe-long-horizon", 10, "2026-03-20 10:00:00")
    close_march()
    credits.grant(conn, globex.id, "100.00", kind="prepaid")
    credits.grant(conn, globex.id, "15.00")
    made = {i["account_id"]: i for i in invoices.run_all(conn, 2026, 3)}
    assert made[account.id]["total_usd"] == D("435.00")
    assert made[globex.id]["total_usd"] == D("5.00")
    assert credits.balances(conn) == []
    credits.grant(conn, globex.id, "700.00", kind="prepaid")
    credits.grant(conn, account.id, "20.00")
    assert [
        (b["name"], b["balance_usd"], b["prepaid_usd"], b["promotional_usd"])
        for b in credits.balances(conn)
    ] == [
        ("Acme Robotics", D("20.00"), D("0.00"), D("20.00")),
        ("Globex", D("700.00"), D("700.00"), D("0.00")),
    ]
