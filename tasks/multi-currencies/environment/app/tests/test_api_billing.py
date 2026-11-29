"""The customer's side of billing: prices, quotes, charges, credit and issued invoices."""

import pytest

from plentiful import clock, suites
from plentiful.billing import credits, discounts, invoices, prices
from plentiful.costs import AwsPriceNotFound

from api_support import ADMIN, auth, client, error_code, other  # noqa: F401
from billing_helpers import (
    at,
    close_march,
    create_suites,
    deliver,
    run_evaluation,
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
    """Acme's March: 25 SWE trials (300.00) and 30 vision trials (135.00)."""
    run_evaluation(conn, aws, account, SWE, 25, "2026-03-05 10:00:00")
    run_evaluation(conn, aws, account, "vision-quick", 30, "2026-03-12 10:00:00", seconds=900)
    close_march()


def get(client, account, path):
    response = client.get(path, headers=auth(account))
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def issued(conn, account, month=3):
    invoice = invoices.run_month(conn, account.id, 2026, month)
    return invoices.issue(conn, invoice["id"])


def floats(value):
    """Every float anywhere in a JSON value."""
    if isinstance(value, float):
        return [value]
    if isinstance(value, dict):
        return [f for child in value.values() for f in floats(child)]
    if isinstance(value, list):
        return [f for child in value for f in floats(child)]
    return []


# -- prices and quotes ------------------------------------------------------


def test_suites_carry_their_price_per_trial(client, conn, account, priced):
    suites.create(conn, "unpriced", "Not priced yet", "l4", 1, 10, 600)
    listed = {s["slug"]: s["usd_per_trial"] for s in get(client, account, "/v1/suites")["data"]}
    assert listed == {
        "bulk-regression": "10.00",
        "reasoning-xl": "18.00",
        "swe-long-horizon": "12.00",
        "unpriced": None,
        "vision-quick": "4.50",
    }


def test_prices_lists_current_price_of_active_suites(client, conn, account, priced):
    suites.set_active(conn, "bulk-regression", False)
    prices.set_price(conn, SWE, "15.00", "2026-03-01T00:00:00Z")
    prices.set_price(conn, SWE, "99.00", "2026-06-01T00:00:00Z")
    data = get(client, account, "/v1/prices")["data"]
    assert data == [
        {
            "suite": "reasoning-xl",
            "name": "Reasoning XL",
            "usd_per_trial": "18.00",
            "effective_from": "2026-01-01T00:00:00Z",
        },
        {
            "suite": "swe-long-horizon",
            "name": "Long-horizon SWE",
            "usd_per_trial": "15.00",
            "effective_from": "2026-03-01T00:00:00Z",
        },
        {
            "suite": "vision-quick",
            "name": "Vision quick check",
            "usd_per_trial": "4.50",
            "effective_from": "2026-01-01T00:00:00Z",
        },
    ]


def test_quote_is_trials_times_the_current_price(client, account, priced):
    response = client.post(
        "/v1/evaluations/quote", json={"suite": SWE, "trials": 25}, headers=auth(account)
    )
    assert response.status_code == 200
    assert response.get_json()["data"] == {
        "suite": "swe-long-horizon",
        "trials": 25,
        "usd_per_trial": "12.00",
        "charge_usd": "300.00",
    }
    odd = client.post(
        "/v1/evaluations/quote", json={"suite": "vision-quick", "trials": 7}, headers=auth(account)
    )
    assert odd.get_json()["data"]["charge_usd"] == "31.50"


def test_quote_creates_nothing(client, conn, account, priced):
    client.post("/v1/evaluations/quote", json={"suite": SWE, "trials": 25}, headers=auth(account))
    assert conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


@pytest.mark.parametrize(
    "body, status, code",
    [
        ({"suite": "nope", "trials": 5}, 404, "suite_not_found"),
        ({"suite": "swe-long-horizon", "trials": 0}, 400, "invalid_evaluation"),
        ({"suite": "swe-long-horizon", "trials": 5001}, 400, "invalid_evaluation"),
        ({"suite": "swe-long-horizon", "trials": "5"}, 400, "invalid_request"),
        ({"suite": "swe-long-horizon"}, 400, "invalid_request"),
        ({"suite": "retired", "trials": 5}, 400, "invalid_evaluation"),
        ({"suite": "unpriced", "trials": 5}, 409, "suite_not_priced"),
    ],
)
def test_quote_errors(client, conn, account, priced, body, status, code):
    suites.create(conn, "unpriced", "Not priced yet", "l4", 1, 10, 600)
    suites.create(conn, "retired", "Gone", "l4", 1, 10, 600)
    prices.set_price(conn, "retired", "1.00", "2026-01-01T00:00:00Z")
    suites.set_active(conn, "retired", False)
    response = client.post("/v1/evaluations/quote", json=body, headers=auth(account))
    assert (response.status_code, error_code(response)) == (status, code)


# -- unbilled charges -------------------------------------------------------


def test_unbilled_charges_per_suite(client, conn, account, march):
    body = get(client, account, "/v1/charges/unbilled")
    assert body["data"] == [
        {"suite": "swe-long-horizon", "evaluations": 1, "trials": 25, "charge_usd": "300.00"},
        {"suite": "vision-quick", "evaluations": 1, "trials": 30, "charge_usd": "135.00"},
    ]
    assert body["total_usd"] == "435.00"


def test_unbilled_counts_delivered_shards_of_a_running_evaluation(
    client, conn, account, aws, priced
):
    evaluation = start_evaluation(conn, aws, account, SWE, 50, "2026-03-05 10:00:00")
    assert get(client, account, "/v1/charges/unbilled") == {"data": [], "total_usd": "0.00"}
    deliver(conn, aws, evaluation, 1200, shards=1)
    body = get(client, account, "/v1/charges/unbilled")
    assert body["data"] == [
        {"suite": "swe-long-horizon", "evaluations": 1, "trials": 10, "charge_usd": "120.00"}
    ]


def test_unbilled_follows_the_invoice_the_customer_can_see(client, conn, account, march):
    draft = invoices.run_month(conn, account.id, 2026, 3)
    # A draft has not been sent: to the customer these trials are still unbilled.
    assert get(client, account, "/v1/charges/unbilled")["total_usd"] == "435.00"
    invoices.issue(conn, draft["id"])
    assert get(client, account, "/v1/charges/unbilled") == {"data": [], "total_usd": "0.00"}
    invoices.void(conn, draft["id"], "wrong price")
    assert get(client, account, "/v1/charges/unbilled")["total_usd"] == "435.00"


def test_unbilled_is_isolated_between_accounts(client, conn, account, other, aws, march):
    assert get(client, other, "/v1/charges/unbilled") == {"data": [], "total_usd": "0.00"}
    run_evaluation(conn, aws, other, SWE, 10, "2026-04-02 10:00:00")
    assert get(client, other, "/v1/charges/unbilled")["total_usd"] == "120.00"
    assert get(client, account, "/v1/charges/unbilled")["total_usd"] == "435.00"


# -- invoices ---------------------------------------------------------------


def test_draft_invoices_are_not_visible(client, conn, account, march):
    draft = invoices.run_month(conn, account.id, 2026, 3)
    assert get(client, account, "/v1/invoices")["data"] == []
    response = client.get(f"/v1/invoices/{draft['id']}", headers=auth(account))
    assert (response.status_code, error_code(response)) == (404, "invoice_not_found")
    hidden = client.get("/v1/invoices?status=draft", headers=auth(account))
    assert (hidden.status_code, error_code(hidden)) == (400, "invalid_filter")
    # A draft that was voided before it was ever issued stays hidden too.
    invoices.void(conn, draft["id"])
    assert get(client, account, "/v1/invoices")["data"] == []
    assert client.get(f"/v1/invoices/{draft['id']}", headers=auth(account)).status_code == 404


def test_issued_invoice_is_listed_with_exact_amounts(client, conn, account, march):
    invoice = issued(conn, account)
    (listed,) = get(client, account, "/v1/invoices")["data"]
    assert listed == {
        "id": invoice["id"],
        "number": "INV-202603-000001",
        "status": "issued",
        "period_start": "2026-03-01T00:00:00Z",
        "period_end": "2026-04-01T00:00:00Z",
        "bill_to_name": "Acme Robotics",
        "bill_to_email": "ops@acme.test",
        "trials": 55,
        "subtotal_usd": "435.00",
        "discount_percent": "0.00",
        "discount_usd": "0.00",
        "credit_applied_usd": "0.00",
        "total_usd": "435.00",
        "issued_at": "2026-04-01T06:00:00Z",
        "due_at": "2026-05-01T06:00:00Z",
        "paid_at": None,
        "voided_at": None,
    }


def test_invoice_detail_has_lines_and_per_evaluation_charges(client, conn, account, march):
    invoice = issued(conn, account)
    detail = get(client, account, f"/v1/invoices/{invoice['id']}")["data"]
    assert detail["total_usd"] == "435.00"
    assert detail["lines"] == [
        {
            "position": 1,
            "kind": "trials",
            "suite": "swe-long-horizon",
            "description": "Long-horizon SWE, 25 trials",
            "evaluations": 1,
            "trials": 25,
            "line_usd": "300.00",
        },
        {
            "position": 2,
            "kind": "trials",
            "suite": "vision-quick",
            "description": "Vision quick check, 30 trials",
            "evaluations": 1,
            "trials": 30,
            "line_usd": "135.00",
        },
    ]
    assert detail["evaluations"] == [
        {
            "evaluation_id": 1,
            "suite": "swe-long-horizon",
            "model_name": "acme-coder-v3",
            "status": "completed",
            "trials_requested": 25,
            "trials_charged": 25,
            "charge_usd": "300.00",
        },
        {
            "evaluation_id": 2,
            "suite": "vision-quick",
            "model_name": "acme-coder-v3",
            "status": "completed",
            "trials_requested": 30,
            "trials_charged": 30,
            "charge_usd": "135.00",
        },
    ]
    assert floats(detail) == []


def test_discount_and_credit_show_on_the_invoice(client, conn, account, march):
    discounts.set_tier(conn, "400.00", "10.00")
    credits.grant(conn, account.id, "100.00", "promotional")
    invoice = issued(conn, account)
    detail = get(client, account, f"/v1/invoices/{invoice['id']}")["data"]
    assert (detail["subtotal_usd"], detail["discount_percent"], detail["discount_usd"]) == (
        "435.00",
        "10.00",
        "43.50",
    )
    assert (detail["credit_applied_usd"], detail["total_usd"]) == ("100.00", "291.50")
    assert [(line["kind"], line["line_usd"]) for line in detail["lines"]] == [
        ("trials", "300.00"),
        ("trials", "135.00"),
        ("discount", "-43.50"),
        ("credit", "-100.00"),
    ]


def test_another_accounts_invoice_is_404(client, conn, account, other, aws, march):
    run_evaluation(conn, aws, other, SWE, 10, "2026-04-02 10:00:00")
    clock.freeze(at("2026-05-01 06:00:00"))
    mine = issued(conn, account)
    theirs = issued(conn, other, month=4)
    response = client.get(f"/v1/invoices/{theirs['id']}", headers=auth(account))
    assert (response.status_code, error_code(response)) == (404, "invoice_not_found")
    assert [i["id"] for i in get(client, account, "/v1/invoices")["data"]] == [mine["id"]]
    assert [i["total_usd"] for i in get(client, other, "/v1/invoices")["data"]] == ["120.00"]
    assert client.get("/v1/invoices/999", headers=auth(account)).status_code == 404


def test_invoice_list_filters_sorts_and_paginates(client, conn, account, aws, march):
    run_evaluation(conn, aws, account, SWE, 10, "2026-04-02 10:00:00")
    run_evaluation(conn, aws, account, SWE, 20, "2026-05-02 10:00:00")
    clock.freeze(at("2026-06-01 06:00:00"))
    first, second, third = (issued(conn, account, month=m) for m in (3, 4, 5))
    invoices.mark_paid(conn, first["id"], "wire 4471")
    invoices.void(conn, third["id"], "sent twice")

    everything = get(client, account, "/v1/invoices")
    assert [(i["id"], i["status"], i["total_usd"]) for i in everything["data"]] == [
        (third["id"], "void", "240.00"),
        (second["id"], "issued", "120.00"),
        (first["id"], "paid", "435.00"),
    ]
    assert everything["pagination"]["mode"] == "cursor"
    paid = get(client, account, "/v1/invoices?status=paid")["data"]
    assert [(i["id"], i["paid_at"]) for i in paid] == [(first["id"], "2026-06-01T06:00:00Z")]
    assert "payment_reference" not in paid[0] and "void_reason" not in everything["data"][0]

    page = get(client, account, "/v1/invoices?limit=2")
    rest = get(client, account, f"/v1/invoices?limit=2&cursor={page['pagination']['next_cursor']}")
    assert [i["id"] for i in page["data"] + rest["data"]] == [
        third["id"],
        second["id"],
        first["id"],
    ]
    oldest = get(client, account, "/v1/invoices?sort=period_start&per_page=1")
    assert [i["period_start"] for i in oldest["data"]] == ["2026-03-01T00:00:00Z"]
    assert oldest["pagination"]["total"] == 3
    bad = client.get("/v1/invoices?sort=total_usd", headers=auth(account))
    assert (bad.status_code, error_code(bad)) == (400, "invalid_sort")


def test_voided_invoice_keeps_its_lines_but_not_its_charges(client, conn, account, march):
    invoice = issued(conn, account)
    invoices.void(conn, invoice["id"], "wrong price")
    detail = get(client, account, f"/v1/invoices/{invoice['id']}")["data"]
    assert (detail["status"], detail["voided_at"]) == ("void", "2026-04-01T06:00:00Z")
    assert len(detail["lines"]) == 2
    assert detail["evaluations"] == []


# -- credit -----------------------------------------------------------------


def test_credit_balance_grants_and_ledger(client, conn, account, other, priced):
    credits.grant(conn, account.id, "100.00", "promotional", note="launch promo")
    credits.grant(conn, account.id, "50.00", "prepaid", "2026-06-01T00:00:00Z", note="wire 22")
    credits.grant(conn, other.id, "999.00", "prepaid")
    body = get(client, account, "/v1/credits")["data"]
    assert body["balance_usd"] == "150.00"
    assert body["grants"] == [
        {
            "id": 1,
            "kind": "promotional",
            "credit_usd": "100.00",
            "remaining_usd": "100.00",
            "expires_at": None,
            "expired": False,
            "granted_at": "2026-03-02T09:00:00Z",
        },
        {
            "id": 2,
            "kind": "prepaid",
            "credit_usd": "50.00",
            "remaining_usd": "50.00",
            "expires_at": "2026-06-01T00:00:00Z",
            "expired": False,
            "granted_at": "2026-03-02T09:00:00Z",
        },
    ]
    assert [(e["entry"], e["credit_usd"], e["grant_id"]) for e in body["ledger"]] == [
        ("grant", "100.00", 1),
        ("grant", "50.00", 2),
    ]
    assert "note" not in body["grants"][0] and "note" not in body["ledger"][0]
    assert get(client, other, "/v1/credits")["data"]["balance_usd"] == "999.00"


def test_expired_credit_is_shown_but_not_in_the_balance(client, conn, account, priced):
    credits.grant(conn, account.id, "40.00", "promotional", "2026-03-10T00:00:00Z")
    credits.grant(conn, account.id, "60.00", "prepaid")
    clock.freeze(at("2026-03-11 00:00:00"))
    body = get(client, account, "/v1/credits")["data"]
    assert body["balance_usd"] == "60.00"
    assert [(g["remaining_usd"], g["expired"]) for g in body["grants"]] == [
        ("40.00", True),
        ("60.00", False),
    ]


def test_credit_held_by_a_draft_still_shows_as_the_customers(client, conn, account, march):
    credits.grant(conn, account.id, "100.00", "promotional")
    credits.grant(conn, account.id, "50.00", "prepaid")
    draft = invoices.run_month(conn, account.id, 2026, 3)
    assert (draft["credit_applied_usd"], credits.balance(conn, account.id)) == (150, 0)

    before = get(client, account, "/v1/credits")["data"]
    assert before["balance_usd"] == "150.00"
    assert [g["remaining_usd"] for g in before["grants"]] == ["100.00", "50.00"]
    assert [e["entry"] for e in before["ledger"]] == ["grant", "grant"]

    invoices.issue(conn, draft["id"])
    after = get(client, account, "/v1/credits")["data"]
    assert after["balance_usd"] == "0.00"
    assert [g["remaining_usd"] for g in after["grants"]] == ["0.00", "0.00"]
    assert [(e["entry"], e["credit_usd"], e["invoice_number"]) for e in after["ledger"]] == [
        ("grant", "100.00", None),
        ("grant", "50.00", None),
        ("consume", "-100.00", "INV-202603-000001"),
        ("consume", "-50.00", "INV-202603-000001"),
    ]
    (invoice,) = get(client, account, "/v1/invoices")["data"]
    assert (invoice["credit_applied_usd"], invoice["total_usd"]) == ("150.00", "285.00")


def test_voiding_returns_credit(client, conn, account, march):
    credits.grant(conn, account.id, "100.00", "promotional")
    invoice = issued(conn, account)
    assert get(client, account, "/v1/credits")["data"]["balance_usd"] == "0.00"
    invoices.void(conn, invoice["id"])
    body = get(client, account, "/v1/credits")["data"]
    assert body["balance_usd"] == "100.00"
    assert [(e["entry"], e["credit_usd"]) for e in body["ledger"]] == [
        ("grant", "100.00"),
        ("consume", "-100.00"),
        ("return", "100.00"),
    ]


# -- what customers must not learn ------------------------------------------


def test_missing_aws_price_never_reaches_a_customer(client, conn, account, aws, fleet, monkeypatch):
    """No AWS price sheet at all: the revenue side works and says nothing about it."""
    create_suites(conn)
    run_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    close_march()
    invoice = issued(conn, account)
    for path in ("/v1/charges/unbilled", "/v1/invoices", f"/v1/invoices/{invoice['id']}",
                 "/v1/credits", "/v1/prices", "/v1/suites"):
        assert client.get(path, headers=auth(account)).status_code == 200, path
    as_admin = client.get("/v1/admin/margin/by-account?month=2026-03", headers=ADMIN)
    assert (as_admin.status_code, error_code(as_admin)) == (409, "aws_price_missing")

    from plentiful.api import billing_handlers

    def broken(*args, **kwargs):
        raise AwsPriceNotFound("no on-demand price for g5.xlarge at 2026-03-05T10:00:00Z")

    monkeypatch.setattr(billing_handlers.charges, "charge_trials", broken)
    response = client.get("/v1/charges/unbilled", headers=auth(account))
    assert response.status_code == 503
    assert response.get_json() == {
        "error": {
            "code": "unavailable",
            "message": "the request could not be completed; try again later",
        }
    }


def test_unpriced_evaluation_blocks_unbilled_with_a_plain_conflict(
    client, conn, account, aws, fleet
):
    create_suites(conn, priced=False)
    run_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    response = client.get("/v1/charges/unbilled", headers=auth(account))
    assert (response.status_code, error_code(response)) == (409, "suite_not_priced")


def test_customer_money_is_always_a_two_decimal_string(client, conn, account, march):
    discounts.set_tier(conn, "400.00", "7.50")
    credits.grant(conn, account.id, "33.33", "promotional")
    invoice = issued(conn, account)
    quote = client.post(
        "/v1/evaluations/quote", json={"suite": SWE, "trials": 3}, headers=auth(account)
    ).get_json()
    bodies = [quote] + [
        get(client, account, path)
        for path in ("/v1/suites", "/v1/prices", "/v1/charges/unbilled", "/v1/invoices",
                     f"/v1/invoices/{invoice['id']}", "/v1/credits")
    ]

    def money_values(value, key=""):
        if isinstance(value, dict):
            return [m for k, child in value.items() for m in money_values(child, k)]
        if isinstance(value, list):
            return [m for child in value for m in money_values(child, key)]
        return [value] if "usd" in key and value is not None else []

    found = [m for body in bodies for m in money_values(body)]
    assert len(found) == 30
    for value in found:
        assert isinstance(value, str) and value.lstrip("-").split(".")[1].isdigit(), value
        assert len(value.split(".")[1]) == 2, value
    assert [f for body in bodies for f in floats(body)] == []
    # 435.00 less 7.5% (32.63, half-up from 32.625) less 33.33 of credit.
    detail = bodies[5]["data"]
    assert (detail["discount_usd"], detail["total_usd"]) == ("32.63", "369.04")
