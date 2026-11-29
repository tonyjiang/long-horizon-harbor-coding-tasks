from decimal import Decimal as D

import pytest

from plentiful import accounts, clock, evaluations, events, scheduler
from plentiful.billing import (
    BillingError,
    InvoiceNotFound,
    InvoiceStateError,
    charges,
    invoices,
    prices,
)

from billing_helpers import (
    SINCE,
    at,
    close_march,
    create_suites,
    deliver,
    lose_instance,
    run_evaluation,
    running_jobs,
    start_evaluation,
)

SWE = "swe-long-horizon"


@pytest.fixture
def catalog(conn, fleet):
    create_suites(conn)


@pytest.fixture
def march(conn, account, aws, catalog):
    """25 trials at 12.00 (300.00) and 30 trials at 4.50 (135.00) delivered in March."""
    run_evaluation(conn, aws, account, SWE, 25, "2026-03-05 10:00:00")
    run_evaluation(conn, aws, account, "vision-quick", 30, "2026-03-12 10:00:00", seconds=900)
    close_march()


def lines(invoice):
    return [
        (l["kind"], l["suite_slug"], l["evaluations"], l["trials"], l["line_usd"])
        for l in invoice["lines"]
    ]


def test_run_month_builds_a_draft_with_a_line_per_suite(conn, account, march):
    invoice = invoices.run_month(conn, account.id, 2026, 3)
    assert invoice["status"] == "draft"
    assert invoice["number"] is None
    assert (invoice["period_start"], invoice["period_end"]) == (
        "2026-03-01T00:00:00Z",
        "2026-04-01T00:00:00Z",
    )
    assert lines(invoice) == [
        ("trials", SWE, 1, 25, D("300.00")),
        ("trials", "vision-quick", 1, 30, D("135.00")),
    ]
    assert invoice["lines"][0]["description"] == "Long-horizon SWE, 25 trials"
    assert invoice["trials"] == 55
    assert invoice["subtotal_usd"] == D("435.00")
    assert invoice["discount_usd"] == D("0.00")
    assert invoice["credit_applied_usd"] == D("0.00")
    assert invoice["total_usd"] == D("435.00")
    stored = conn.execute("SELECT total_usd, typeof(total_usd) FROM invoices").fetchone()
    assert tuple(stored) == ("435.00", "text")


def test_invoice_is_addressed_to_the_account_owner(conn, account, march):
    invoice = invoices.run_month(conn, account.id, 2026, 3)
    assert invoice["bill_to_name"] == "Acme Robotics"
    assert invoice["bill_to_email"] == "ops@acme.test"


def test_month_must_be_over(conn, account, aws, catalog):
    run_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    clock.freeze(at("2026-03-31 23:59:59"))
    with pytest.raises(BillingError, match="2026-03 is not over"):
        invoices.run_month(conn, account.id, 2026, 3)
    clock.freeze(at("2026-04-01 00:00:00"))
    assert invoices.run_month(conn, account.id, 2026, 3)["total_usd"] == D("120.00")


def test_nothing_delivered_means_no_invoice(conn, account, aws, catalog):
    evaluation = start_evaluation(conn, aws, account, SWE, 5, "2026-03-05 10:00:00")
    clock.advance(3600)
    scheduler.tick(conn, aws)
    assert evaluations.get(conn, evaluation.id).status == "failed"
    close_march()
    assert invoices.run_month(conn, account.id, 2026, 3) is None
    assert invoices.list_invoices(conn) == []
    with pytest.raises(ValueError):
        invoices.run_month(conn, account.id, 2026, 13)


def test_evaluation_spanning_a_month_boundary_is_split_over_two_invoices(
    conn, account, aws, catalog
):
    evaluation = start_evaluation(conn, aws, account, SWE, 60, "2026-03-31 23:00:00")
    evaluation = deliver(conn, aws, evaluation, 1800)  # 40 trials at 23:30
    evaluation = deliver(conn, aws, evaluation, 3000)  # 20 trials at 00:20 on 1 April
    clock.freeze(at("2026-05-01 06:00:00"))
    march = invoices.run_month(conn, account.id, 2026, 3)
    april = invoices.run_month(conn, account.id, 2026, 4)
    assert lines(march) == [("trials", SWE, 1, 40, D("480.00"))]
    assert lines(april) == [("trials", SWE, 1, 20, D("240.00"))]
    assert march["total_usd"] + april["total_usd"] == D("720.00")
    on_march = charges.list_charges(conn, invoice_id=march["id"])
    assert {c["finished_at"] for c in on_march} == {"2026-03-31T23:30:00Z"}


def test_price_change_mid_month_bills_each_evaluation_at_its_own_price(
    conn, account, aws, catalog
):
    prices.set_price(conn, SWE, "15.00", "2026-03-15T00:00:00Z")
    run_evaluation(conn, aws, account, SWE, 10, "2026-03-10 10:00:00")
    run_evaluation(conn, aws, account, SWE, 10, "2026-03-20 10:00:00")
    close_march()
    invoice = invoices.run_month(conn, account.id, 2026, 3)
    assert lines(invoice) == [("trials", SWE, 2, 20, D("270.00"))]
    assert invoice["total_usd"] == D("270.00")


def test_retried_shard_is_invoiced_once(conn, account, aws, catalog):
    evaluation = start_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    lose_instance(conn, aws, running_jobs(conn, evaluation)[0], 600)
    deliver(conn, aws, evaluation, 900)
    close_march()
    invoice = invoices.run_month(conn, account.id, 2026, 3)
    assert lines(invoice) == [("trials", SWE, 1, 10, D("120.00"))]


def test_cancelled_evaluation_is_invoiced_for_what_it_delivered(conn, account, aws, catalog):
    evaluation = start_evaluation(conn, aws, account, SWE, 50, "2026-03-05 10:00:00")
    deliver(conn, aws, evaluation, 1200, shards=1)
    clock.advance(300)
    evaluations.cancel(conn, evaluation.id, aws)
    close_march()
    invoice = invoices.run_month(conn, account.id, 2026, 3)
    assert lines(invoice) == [("trials", SWE, 1, 10, D("120.00"))]
    assert invoice["total_usd"] == D("120.00")


def test_rerunning_a_draft_month_does_not_double_bill(conn, account, march):
    first = invoices.run_month(conn, account.id, 2026, 3)
    second = invoices.run_month(conn, account.id, 2026, 3)
    assert second["id"] == first["id"]
    assert second["total_usd"] == D("435.00")
    assert len(second["lines"]) == 2
    assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM invoice_lines").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM trial_charges").fetchone()[0] == 5


def test_draft_is_regenerated_with_corrected_prices(conn, account, march):
    draft = invoices.run_month(conn, account.id, 2026, 3)
    prices.set_price(conn, SWE, "11.00", SINCE)
    again = invoices.run_month(conn, account.id, 2026, 3)
    assert again["id"] == draft["id"]
    assert again["subtotal_usd"] == D("410.00")
    assert again["total_usd"] == D("410.00")


def test_issued_invoice_is_never_regenerated(conn, account, march):
    issued = invoices.issue(conn, invoices.run_month(conn, account.id, 2026, 3)["id"])
    prices.set_price(conn, SWE, "11.00", SINCE)
    again = invoices.run_month(conn, account.id, 2026, 3)
    assert again["id"] == issued["id"]
    assert again["status"] == "issued"
    assert again["total_usd"] == D("435.00")
    assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 1
    on_invoice = charges.list_charges(conn, invoice_id=issued["id"])
    assert sorted(c["charge_usd"] for c in on_invoice) == [
        D("45.00"), D("60.00"), D("90.00"), D("120.00"), D("120.00"),
    ]


def test_issue_numbers_dates_and_announces_the_invoice(conn, account, march):
    draft = invoices.run_month(conn, account.id, 2026, 3)
    issued = invoices.issue(conn, draft["id"])
    assert issued["status"] == "issued"
    assert issued["number"] == f"INV-202603-{draft['id']:06d}"
    assert issued["issued_at"] == "2026-04-01T06:00:00Z"
    assert issued["due_at"] == "2026-05-01T06:00:00Z"
    (event,) = events.history(conn, "invoice.issued")
    assert event["payload"] == {
        "invoice_id": draft["id"],
        "account_id": account.id,
        "number": issued["number"],
        "period": "2026-03",
        "total_usd": "435.00",
        "bill_to_email": "ops@acme.test",
    }
    assert events.history(conn, "invoice.paid") == []


def test_mark_paid(conn, account, march):
    issued = invoices.issue(conn, invoices.run_month(conn, account.id, 2026, 3)["id"])
    clock.advance(hours=48)
    paid = invoices.mark_paid(conn, issued["id"], "wire 20260403-77")
    assert paid["status"] == "paid"
    assert paid["paid_at"] == "2026-04-03T06:00:00Z"
    assert paid["payment_reference"] == "wire 20260403-77"
    (event,) = events.history(conn, "invoice.paid")
    assert event["payload"]["total_usd"] == "435.00"
    assert event["payload"]["number"] == issued["number"]


def test_status_changes_follow_the_lifecycle(conn, account, march):
    draft = invoices.run_month(conn, account.id, 2026, 3)
    with pytest.raises(InvoiceStateError):
        invoices.mark_paid(conn, draft["id"])
    invoices.issue(conn, draft["id"])
    with pytest.raises(InvoiceStateError):
        invoices.issue(conn, draft["id"])
    invoices.mark_paid(conn, draft["id"])
    with pytest.raises(InvoiceStateError, match="is paid"):
        invoices.void(conn, draft["id"])
    with pytest.raises(InvoiceNotFound):
        invoices.issue(conn, 999)
    assert invoices.get(conn, draft["id"])["status"] == "paid"
    assert len(events.history(conn, "invoice.issued")) == 1


def test_void_frees_charges_to_be_billed_again(conn, account, march):
    first = invoices.issue(conn, invoices.run_month(conn, account.id, 2026, 3)["id"])
    voided = invoices.void(conn, first["id"], "wrong price")
    assert voided["status"] == "void"
    assert voided["void_reason"] == "wrong price"
    assert voided["total_usd"] == D("435.00")
    assert charges.list_charges(conn, invoice_id=first["id"]) == []
    (event,) = events.history(conn, "invoice.voided")
    assert event["payload"]["invoice_id"] == first["id"]
    assert event["payload"]["credit_returned_usd"] == "0.00"

    prices.set_price(conn, SWE, "11.00", SINCE)
    second = invoices.run_month(conn, account.id, 2026, 3)
    assert second["id"] != first["id"]
    assert second["status"] == "draft"
    assert second["total_usd"] == D("410.00")
    assert invoices.find(conn, account.id, 2026, 3)["id"] == second["id"]
    assert [i["status"] for i in invoices.list_invoices(conn, account.id)] == ["draft", "void"]
    with pytest.raises(InvoiceStateError):
        invoices.void(conn, first["id"])


def test_a_charge_is_never_on_two_invoices(conn, account, aws, march):
    march_invoice = invoices.issue(conn, invoices.run_month(conn, account.id, 2026, 3)["id"])
    run_evaluation(conn, aws, account, SWE, 10, "2026-04-10 10:00:00")
    clock.freeze(at("2026-05-01 06:00:00"))
    april = invoices.run_month(conn, account.id, 2026, 4)
    assert invoices.run_month(conn, account.id, 2026, 3)["id"] == march_invoice["id"]
    assert april["total_usd"] == D("120.00")
    counts = conn.execute(
        "SELECT invoice_id, COUNT(*) AS n FROM trial_charges GROUP BY invoice_id ORDER BY invoice_id"
    ).fetchall()
    assert [tuple(c) for c in counts] == [(march_invoice["id"], 5), (april["id"], 1)]
    billed = conn.execute(
        "SELECT SUM(CAST(REPLACE(total_usd, '.', '') AS INTEGER)) FROM invoices"
    ).fetchone()[0]
    assert billed == 43500 + 12000


def test_only_one_live_invoice_per_account_and_month(conn, account, march):
    invoices.run_month(conn, account.id, 2026, 3)
    with pytest.raises(Exception, match="UNIQUE"):
        conn.execute(
            "INSERT INTO invoices (account_id, period_start, period_end, bill_to_name,"
            " bill_to_email, created_at, updated_at) SELECT account_id, period_start,"
            " period_end, bill_to_name, bill_to_email, created_at, updated_at FROM invoices"
        )
    conn.rollback()


def test_draft_disappears_when_its_charges_do(conn, account, march):
    draft = invoices.run_month(conn, account.id, 2026, 3)
    conn.execute("UPDATE evaluation_shards SET status = 'failed'")
    conn.commit()
    assert invoices.run_month(conn, account.id, 2026, 3) is None
    with pytest.raises(InvoiceNotFound):
        invoices.get(conn, draft["id"])


def test_run_all_bills_every_account_with_deliveries(conn, account, aws, march):
    globex = accounts.create(conn, "Globex", "it@globex.test")
    accounts.create(conn, "Idle Inc", "cfo@idle.test")
    run_evaluation(conn, aws, globex, "reasoning-xl", 5, "2026-03-20 10:00:00")
    close_march()
    made = invoices.run_all(conn, 2026, 3)
    assert [(i["account_id"], i["total_usd"]) for i in made] == [
        (account.id, D("435.00")),
        (globex.id, D("90.00")),
    ]
    assert [i["id"] for i in invoices.run_all(conn, 2026, 3)] == [i["id"] for i in made]
    assert len(invoices.list_invoices(conn, status="draft")) == 2


def test_receivables_lists_unpaid_issued_invoices(conn, account, aws, march):
    globex = accounts.create(conn, "Globex", "it@globex.test")
    run_evaluation(conn, aws, globex, "reasoning-xl", 5, "2026-03-20 10:00:00")
    run_evaluation(conn, aws, account, SWE, 10, "2026-04-10 10:00:00")
    close_march()
    for invoice in invoices.run_all(conn, 2026, 3):
        invoices.issue(conn, invoice["id"])
    clock.freeze(at("2026-05-02 06:00:00"))
    invoices.issue(conn, invoices.run_month(conn, account.id, 2026, 4)["id"])
    invoices.mark_paid(conn, invoices.find(conn, globex.id, 2026, 3)["id"])
    (owed,) = invoices.receivables(conn)
    assert (owed["name"], owed["owner_email"]) == ("Acme Robotics", "ops@acme.test")
    assert (owed["open_invoices"], owed["overdue_invoices"]) == (2, 1)
    assert owed["outstanding_usd"] == D("555.00")
    assert owed["overdue_usd"] == D("435.00")
    assert owed["oldest_due_at"] == "2026-05-01T06:00:00Z"
