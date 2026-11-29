"""Operators' side of money: prices, AWS prices, discounts, credit, invoices, cost, margin."""

import pytest

from plentiful import clock
from plentiful.api import breakdowns, routes
from plentiful.billing import credits

from api_support import ADMIN, auth, client, error_code, other  # noqa: F401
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
def march(conn, account, other, aws, priced):
    """March for two accounts, a retried shard and one job that belongs to no evaluation.

    Acme:    25 SWE (300.00, AWS 3.03), 30 vision (135.00, AWS 0.40),
             10 SWE with a lost first job (120.00, AWS 0.34 wasted + 0.50)
    Globex:  10 SWE (120.00, AWS 1.01)
    Overhead: one l4 job for an hour (AWS 0.80)
    """
    run_evaluation(conn, aws, account, SWE, 25, "2026-03-05 10:00:00")
    run_evaluation(conn, aws, account, "vision-quick", 30, "2026-03-12 10:00:00", seconds=900)
    retried = start_evaluation(conn, aws, account, SWE, 10, "2026-03-20 10:00:00")
    lose_instance(conn, aws, running_jobs(conn, retried)[0], 600)
    deliver(conn, aws, retried, 900)
    run_evaluation(conn, aws, other, SWE, 10, "2026-03-22 10:00:00")
    run_job(conn, aws, account, "2026-03-25 10:00:00", 3600, gpu_type="l4")
    close_march()
    return {"retried": retried.id}


def get(client, path, status=200):
    response = client.get(path, headers=ADMIN)
    assert response.status_code == status, response.get_json()
    return response.get_json()


def post(client, path, body=None, status=200):
    response = client.post(path, json=body, headers=ADMIN)
    assert response.status_code == status, response.get_json()
    return response.get_json()


def run(client, month="2026-03", **extra):
    return post(client, "/v1/admin/invoices/run", {"month": month, **extra})["data"]


# -- suite prices -----------------------------------------------------------


def test_set_suite_price_and_read_its_history(client, conn, priced):
    response = client.put(
        f"/v1/admin/suites/{SWE}/price",
        json={"usd_per_trial": "15.5", "effective_from": "2026-04-01"},
        headers=ADMIN,
    )
    assert response.status_code == 200
    assert response.get_json()["data"]["usd_per_trial"] == "15.50"
    assert response.get_json()["data"]["effective_from"] == "2026-04-01T00:00:00Z"
    history = get(client, f"/v1/admin/suites/{SWE}/prices")["data"]
    assert [(p["usd_per_trial"], p["effective_from"], p["effective_until"]) for p in history] == [
        ("12.00", "2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z"),
        ("15.50", "2026-04-01T00:00:00Z", None),
    ]
    current = {p["suite_slug"]: p for p in get(client, "/v1/admin/prices")["data"]}
    assert current[SWE]["usd_per_trial"] == "12.00"
    assert current[SWE]["effective_until"] == "2026-04-01T00:00:00Z"
    assert current[SWE]["active"] is True


@pytest.mark.parametrize(
    "body, status, code",
    [
        ({"usd_per_trial": 12.5}, 400, "invalid_request"),
        ({"usd_per_trial": 12}, 400, "invalid_request"),
        ({"usd_per_trial": "twelve"}, 400, "invalid_request"),
        ({"usd_per_trial": "-1.00"}, 400, "invalid_request"),
        ({"usd_per_trial": "0.00"}, 400, "invalid_billing"),
        ({"usd_per_trial": "12.00", "effective_from": "next week"}, 400, "invalid_request"),
        ({}, 400, "invalid_request"),
    ],
)
def test_set_suite_price_validation(client, priced, body, status, code):
    response = client.put(f"/v1/admin/suites/{SWE}/price", json=body, headers=ADMIN)
    assert (response.status_code, error_code(response)) == (status, code)


def test_price_of_an_unknown_suite_is_404(client, priced):
    response = client.put(
        "/v1/admin/suites/nope/price", json={"usd_per_trial": "1.00"}, headers=ADMIN
    )
    assert (response.status_code, error_code(response)) == (404, "suite_not_found")
    assert get(client, "/v1/admin/suites/nope/prices", status=404)["error"]["code"] == (
        "suite_not_found"
    )


# -- AWS prices -------------------------------------------------------------


def test_aws_prices_have_four_decimals(client, priced):
    listed = get(client, "/v1/admin/aws-prices")["data"]
    assert [(p["instance_type"], p["usd_per_hour"]) for p in listed] == [
        ("g5.xlarge", "1.0060"),
        ("g6.xlarge", "0.8048"),
        ("p5.4xlarge", "6.8800"),
    ]
    response = client.put(
        "/v1/admin/aws-prices/g5.xlarge",
        json={"usd_per_hour": "1.2125", "effective_from": "2026-04-01T00:00:00Z"},
        headers=ADMIN,
    )
    assert response.status_code == 200
    assert response.get_json()["data"]["usd_per_hour"] == "1.2125"
    history = get(client, "/v1/admin/aws-prices/g5.xlarge/history")["data"]
    assert [(p["usd_per_hour"], p["effective_until"]) for p in history] == [
        ("1.0060", "2026-04-01T00:00:00Z"),
        ("1.2125", None),
    ]


def test_aws_price_errors(client, priced):
    unknown = client.put(
        "/v1/admin/aws-prices/m5.large", json={"usd_per_hour": "0.10"}, headers=ADMIN
    )
    assert (unknown.status_code, error_code(unknown)) == (400, "invalid_cost")
    as_number = client.put(
        "/v1/admin/aws-prices/g5.xlarge", json={"usd_per_hour": 1.006}, headers=ADMIN
    )
    assert (as_number.status_code, error_code(as_number)) == (400, "invalid_request")
    assert get(client, "/v1/admin/aws-prices/m5.large/history", status=400)["error"]["code"] == (
        "invalid_cost"
    )


def test_aws_price_history_before_any_price_is_a_conflict(client, fleet):
    body = get(client, "/v1/admin/aws-prices/g5.xlarge/history", status=409)
    assert body["error"]["code"] == "aws_price_missing"


# -- discounts --------------------------------------------------------------


def test_discount_tiers_list_set_remove(client, priced):
    tiers = get(client, "/v1/admin/discounts")["data"]
    assert tiers == [
        {"min_subtotal_usd": "0.00", "below_subtotal_usd": "10000.00", "percent": "0.00"},
        {"min_subtotal_usd": "10000.00", "below_subtotal_usd": "50000.00", "percent": "5.00"},
        {"min_subtotal_usd": "50000.00", "below_subtotal_usd": None, "percent": "10.00"},
    ]
    response = client.put(
        "/v1/admin/discounts", json={"min_subtotal_usd": "400", "percent": "7.5"}, headers=ADMIN
    )
    assert response.get_json()["data"]["percent"] == "7.50"
    removed = client.delete("/v1/admin/discounts/10000.00", headers=ADMIN)
    assert [t["min_subtotal_usd"] for t in removed.get_json()["data"]] == [
        "0.00",
        "400.00",
        "50000.00",
    ]
    missing = client.delete("/v1/admin/discounts/10000.00", headers=ADMIN)
    assert (missing.status_code, error_code(missing)) == (404, "discount_not_found")
    junk = client.delete("/v1/admin/discounts/lots", headers=ADMIN)
    assert (junk.status_code, error_code(junk)) == (400, "invalid_amount")
    too_much = client.put(
        "/v1/admin/discounts", json={"min_subtotal_usd": "1.00", "percent": "100"}, headers=ADMIN
    )
    assert (too_much.status_code, error_code(too_much)) == (400, "invalid_billing")


# -- credit -----------------------------------------------------------------


def test_grant_credit_and_read_balances(client, conn, account, other, priced):
    granted = post(
        client,
        f"/v1/admin/accounts/{account.id}/credits",
        {"amount_usd": "250", "kind": "prepaid", "expires_at": "2026-12-31", "note": "wire 22"},
        status=201,
    )["data"]
    assert granted == {
        "id": 1,
        "account_id": account.id,
        "kind": "prepaid",
        "credit_usd": "250.00",
        "remaining_usd": "250.00",
        "expires_at": "2026-12-31T00:00:00Z",
        "expired": False,
        "note": "wire 22",
        "granted_at": "2026-03-02T09:00:00Z",
    }
    post(client, f"/v1/admin/accounts/{account.id}/credits", {"amount_usd": "40.50"}, status=201)
    assert get(client, "/v1/admin/credits")["data"] == [
        {
            "account_id": account.id,
            "name": "Acme Robotics",
            "balance_usd": "290.50",
            "prepaid_usd": "250.00",
            "promotional_usd": "40.50",
        }
    ]
    shown = get(client, f"/v1/admin/accounts/{account.id}/credits")["data"]
    assert shown["balance_usd"] == "290.50"
    assert [g["note"] for g in shown["grants"]] == ["wire 22", ""]
    assert [(e["entry"], e["credit_usd"]) for e in shown["ledger"]] == [
        ("grant", "250.00"),
        ("grant", "40.50"),
    ]
    assert get(client, f"/v1/admin/accounts/{other.id}/credits")["data"]["balance_usd"] == "0.00"


@pytest.mark.parametrize(
    "body, status, code",
    [
        ({"amount_usd": 25.0}, 400, "invalid_request"),
        ({"amount_usd": "0"}, 400, "invalid_billing"),
        ({"amount_usd": "5.00", "kind": "gift"}, 400, "invalid_billing"),
        ({"amount_usd": "5.00", "expires_at": "2026-01-01"}, 400, "invalid_billing"),
        ({"amount_usd": "5.00", "expires_at": "soon"}, 400, "invalid_request"),
    ],
)
def test_grant_credit_validation(client, account, body, status, code):
    response = client.post(
        f"/v1/admin/accounts/{account.id}/credits", json=body, headers=ADMIN
    )
    assert (response.status_code, error_code(response)) == (status, code)


def test_credit_for_an_unknown_account_is_404(client):
    response = client.post(
        "/v1/admin/accounts/99/credits", json={"amount_usd": "5.00"}, headers=ADMIN
    )
    assert (response.status_code, error_code(response)) == (404, "account_not_found")
    assert get(client, "/v1/admin/accounts/99/credits", status=404)


# -- invoices ---------------------------------------------------------------


def test_run_a_month_for_one_account(client, conn, account, march):
    (draft,) = run(client, account_id=account.id)
    assert (draft["account_id"], draft["status"], draft["number"]) == (account.id, "draft", None)
    assert (draft["trials"], draft["subtotal_usd"], draft["total_usd"]) == (65, "555.00", "555.00")
    assert [(line["suite"], line["trials"], line["line_usd"]) for line in draft["lines"]] == [
        ("swe-long-horizon", 35, "420.00"),
        ("vision-quick", 30, "135.00"),
    ]
    assert [(e["evaluation_id"], e["charge_usd"]) for e in draft["evaluations"]] == [
        (1, "300.00"),
        (2, "135.00"),
        (march["retried"], "120.00"),
    ]


def test_running_a_month_twice_is_idempotent(client, conn, account, march):
    credits.grant(conn, account.id, "55.00", "promotional")
    (first,) = run(client, account_id=account.id)
    (second,) = run(client, account_id=account.id)
    assert second == first
    assert (first["credit_applied_usd"], first["total_usd"]) == ("55.00", "500.00")
    assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM trial_charges").fetchone()[0] == 6
    assert conn.execute("SELECT COUNT(*) FROM invoice_lines").fetchone()[0] == 3
    assert conn.execute(
        "SELECT COUNT(*) FROM credit_ledger WHERE entry = 'consume'"
    ).fetchone()[0] == 1

    # Running every account picks up Globex and leaves Acme's draft as it was.
    everyone = run(client)
    assert [(i["account_id"], i["total_usd"]) for i in everyone] == [
        (account.id, "500.00"),
        (2, "120.00"),
    ]
    assert everyone[0]["id"] == first["id"]
    assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 2

    # Once issued, a run returns the invoice untouched, even if prices change.
    issued = post(client, f"/v1/admin/invoices/{first['id']}/issue")["data"]
    client.put(
        f"/v1/admin/suites/{SWE}/price",
        json={"usd_per_trial": "99.00", "effective_from": "2026-01-01"},
        headers=ADMIN,
    )
    (again,) = run(client, account_id=account.id)
    assert again == issued
    assert again["total_usd"] == "500.00"


def test_run_errors(client, conn, account, march):
    clock.freeze(at("2026-03-31 23:59:59"))
    early = client.post("/v1/admin/invoices/run", json={"month": "2026-03"}, headers=ADMIN)
    assert (early.status_code, error_code(early)) == (400, "invalid_billing")
    assert "2026-03 is not over yet" in early.get_json()["error"]["message"]
    for month in ("2026-13", "March", "2026-3", 202603):
        bad = client.post("/v1/admin/invoices/run", json={"month": month}, headers=ADMIN)
        assert (bad.status_code, error_code(bad)) == (400, "invalid_request"), month
    close_march()
    nobody = client.post(
        "/v1/admin/invoices/run", json={"month": "2026-03", "account_id": 99}, headers=ADMIN
    )
    assert (nobody.status_code, error_code(nobody)) == (404, "account_not_found")
    assert run(client, month="2026-02") == []


def test_issue_pay_and_the_lifecycle(client, conn, account, march):
    (draft,) = run(client, account_id=account.id)
    url = f"/v1/admin/invoices/{draft['id']}"
    early = client.post(url + "/pay", headers=ADMIN)
    assert (early.status_code, error_code(early)) == (409, "invoice_state")

    issued = post(client, url + "/issue")["data"]
    assert (issued["status"], issued["number"]) == ("issued", "INV-202603-000001")
    assert (issued["issued_at"], issued["due_at"]) == (
        "2026-04-01T06:00:00Z",
        "2026-05-01T06:00:00Z",
    )
    twice = client.post(url + "/issue", headers=ADMIN)
    assert (twice.status_code, error_code(twice)) == (409, "invoice_state")

    clock.advance(hours=24)
    paid = post(client, url + "/pay", {"payment_reference": "wire 4471"})["data"]
    assert (paid["status"], paid["paid_at"], paid["payment_reference"]) == (
        "paid",
        "2026-04-02T06:00:00Z",
        "wire 4471",
    )
    too_late = client.post(url + "/void", json={"reason": "oops"}, headers=ADMIN)
    assert (too_late.status_code, error_code(too_late)) == (409, "invoice_state")
    missing = client.post("/v1/admin/invoices/999/issue", headers=ADMIN)
    assert (missing.status_code, error_code(missing)) == (404, "invoice_not_found")


def test_void_returns_credit_and_frees_the_month(client, conn, account, march):
    credits.grant(conn, account.id, "55.00", "promotional")
    (draft,) = run(client, account_id=account.id)
    post(client, f"/v1/admin/invoices/{draft['id']}/issue")
    assert credits.balance(conn, account.id) == 0

    voided = post(client, f"/v1/admin/invoices/{draft['id']}/void", {"reason": "wrong price"})
    voided = voided["data"]
    assert (voided["status"], voided["void_reason"], voided["voided_at"]) == (
        "void",
        "wrong price",
        "2026-04-01T06:00:00Z",
    )
    assert (voided["total_usd"], voided["evaluations"]) == ("500.00", [])
    assert get(client, f"/v1/admin/invoices/{draft['id']}")["data"]["charges"] == []
    assert get(client, f"/v1/admin/accounts/{account.id}/credits")["data"]["balance_usd"] == (
        "55.00"
    )

    (rerun,) = run(client, account_id=account.id)
    assert rerun["id"] != draft["id"]
    assert (rerun["status"], rerun["credit_applied_usd"], rerun["total_usd"]) == (
        "draft",
        "55.00",
        "500.00",
    )
    statuses = get(client, f"/v1/admin/invoices?account_id={account.id}&sort=id")["data"]
    assert [i["status"] for i in statuses] == ["void", "draft"]


def test_admin_lists_invoices_across_accounts_including_drafts(client, conn, account, other, march):
    acme, globex = run(client)
    post(client, f"/v1/admin/invoices/{globex['id']}/issue")
    everything = get(client, "/v1/admin/invoices")
    assert [(i["account_id"], i["status"], i["total_usd"]) for i in everything["data"]] == [
        (other.id, "issued", "120.00"),
        (account.id, "draft", "555.00"),
    ]
    drafts = get(client, "/v1/admin/invoices?status=draft")["data"]
    assert [i["id"] for i in drafts] == [acme["id"]]
    theirs = get(client, f"/v1/admin/invoices?account_id={other.id}")["data"]
    assert [i["bill_to_email"] for i in theirs] == ["it@globex.test"]
    paged = get(client, "/v1/admin/invoices?sort=account_id&per_page=1")
    assert (paged["data"][0]["account_id"], paged["pagination"]["total"]) == (account.id, 2)
    # The customer sees the issued one only.
    assert client.get("/v1/invoices", headers=auth(account)).get_json()["data"] == []
    assert len(client.get("/v1/invoices", headers=auth(other)).get_json()["data"]) == 1


def test_admin_invoice_detail_lists_every_charge(client, conn, account, march):
    (draft,) = run(client, account_id=account.id)
    detail = get(client, f"/v1/admin/invoices/{draft['id']}")["data"]
    assert len(detail["charges"]) == 6
    first = detail["charges"][0]
    assert (first["evaluation_id"], first["shard_index"], first["trials"]) == (1, 0, 10)
    assert (first["usd_per_trial"], first["charge_usd"]) == ("12.00", "120.00")
    assert sum(c["trials"] for c in detail["charges"]) == 65
    assert get(client, "/v1/admin/invoices/999", status=404)["error"]["code"] == (
        "invoice_not_found"
    )


def test_receivables(client, conn, account, other, march):
    acme, globex = run(client)
    for invoice in (acme, globex):
        post(client, f"/v1/admin/invoices/{invoice['id']}/issue")
    post(client, f"/v1/admin/invoices/{globex['id']}/pay")
    clock.freeze(at("2026-05-02 00:00:00"))
    assert get(client, "/v1/admin/receivables")["data"] == [
        {
            "account_id": account.id,
            "name": "Acme Robotics",
            "owner_email": "ops@acme.test",
            "open_invoices": 1,
            "overdue_invoices": 1,
            "outstanding_usd": "555.00",
            "overdue_usd": "555.00",
            "oldest_due_at": "2026-05-01T06:00:00Z",
        }
    ]


# -- AWS cost ---------------------------------------------------------------


def test_cost_by_account_and_suite(client, account, other, march):
    acme, globex = get(client, "/v1/admin/costs/by-account?month=2026-03")["data"]
    assert acme == {
        "account_id": account.id,
        "account_name": "Acme Robotics",
        "evaluations": 3,
        "jobs": 7,
        "wasted_jobs": 1,
        "aws_instance_seconds": 3 * 3600 + 2 * 900 + 1200 + 1800,
        "aws_reserved_seconds": 0,
        "aws_cost_usd": "4.27",
        "delivered_aws_cost_usd": "3.93",
        "wasted_aws_cost_usd": "0.34",
    }
    assert (globex["account_name"], globex["jobs"], globex["aws_cost_usd"]) == ("Globex", 1, "1.01")
    by_suite = get(client, "/v1/admin/costs/by-suite?month=2026-03")["data"]
    assert [
        (r["suite_slug"], r["evaluations"], r["jobs"], r["aws_cost_usd"]) for r in by_suite
    ] == [
        ("swe-long-horizon", 3, 6, "4.88"),
        ("vision-quick", 1, 2, "0.40"),
    ]
    assert get(client, "/v1/admin/costs/by-account?month=2026-04")["data"] == []


def test_cost_by_instance_type_month_and_wasted(client, march):
    by_type = get(client, "/v1/admin/costs/by-instance-type?month=2026-03")["data"]
    assert [
        (r["instance_type"], r["jobs"], r["aws_cost_usd"], r["overhead_aws_cost_usd"])
        for r in by_type
    ] == [("g5.xlarge", 6, "4.88", "0.00"), ("g6.xlarge", 3, "1.20", "0.80")]
    (month,) = get(client, "/v1/admin/costs/by-month")["data"]
    assert (month["month"], month["jobs"], month["wasted_jobs"], month["overhead_jobs"]) == (
        "2026-03",
        9,
        1,
        1,
    )
    assert (
        month["aws_cost_usd"],
        month["delivered_aws_cost_usd"],
        month["wasted_aws_cost_usd"],
        month["overhead_aws_cost_usd"],
    ) == ("6.08", "4.94", "0.34", "0.80")
    assert get(client, "/v1/admin/costs/wasted?month=2026-03")["data"] == [
        {
            "job_ending": "instance_lost",
            "wasted_jobs": 1,
            "wasted_aws_instance_seconds": 1200,
            "wasted_aws_cost_usd": "0.34",
        }
    ]


def test_cost_per_evaluation(client, account, other, march):
    rows = get(client, "/v1/admin/costs/by-evaluation")["data"]
    assert [(r["evaluation_id"], r["jobs"], r["aws_cost_usd"]) for r in rows] == [
        (1, 3, "3.03"),
        (2, 2, "0.40"),
        (march["retried"], 2, "0.84"),
        (4, 1, "1.01"),
    ]
    assert len(get(client, f"/v1/admin/costs/by-evaluation?account_id={other.id}")["data"]) == 1

    one = get(client, f"/v1/admin/costs/evaluations/{march['retried']}")["data"]
    assert (one["jobs"], one["wasted_jobs"], one["aws_cost_usd"], one["wasted_aws_cost_usd"]) == (
        2,
        1,
        "0.84",
        "0.34",
    )
    assert [
        (j["outcome"], j["job_ending"], j["aws_instance_seconds"], j["aws_usd_per_hour"],
         j["aws_cost_usd"])
        for j in one["jobs_costed"]
    ] == [
        ("wasted", "instance_lost", 1200, "1.0060", "0.34"),
        ("delivered", "succeeded", 1800, "1.0060", "0.50"),
    ]
    assert get(client, "/v1/admin/costs/evaluations/99", status=404)["error"]["code"] == (
        "evaluation_not_found"
    )


def test_uncosted_usage_is_listed_until_a_price_arrives(client, conn, account, aws, fleet):
    create_suites(conn)
    run_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    close_march()
    (gap,) = get(client, "/v1/admin/costs/uncosted")["data"]
    assert (gap["instance_type"], gap["aws_instance_seconds"]) == ("g5.xlarge", 3600)
    assert get(client, "/v1/admin/costs/uncosted?start=2026-04-01")["data"] == []
    assert get(client, "/v1/admin/costs/by-month")["data"] == []
    margin = get(client, "/v1/admin/margin/by-month", status=409)
    assert margin["error"]["code"] == "aws_price_missing"
    assert "g5.xlarge" in margin["error"]["message"]

    client.put(
        "/v1/admin/aws-prices/g5.xlarge",
        json={"usd_per_hour": "1.006", "effective_from": "2026-01-01"},
        headers=ADMIN,
    )
    assert get(client, "/v1/admin/costs/uncosted")["data"] == []
    (month,) = get(client, "/v1/admin/margin/by-month")["data"]
    assert (month["revenue_usd"], month["aws_cost_usd"], month["margin_usd"]) == (
        "120.00",
        "1.01",
        "118.99",
    )


# -- margin -----------------------------------------------------------------


def test_margin_by_account(client, account, other, march):
    acme, globex = get(client, "/v1/admin/margin/by-account?month=2026-03")["data"]
    assert acme == {
        "account_name": "Acme Robotics",
        "month": "2026-03",
        "account_id": account.id,
        "evaluations_charged": 3,
        "trials_charged": 65,
        "charge_usd": "555.00",
        "discount_usd": "0.00",
        "promo_credit_usd": "0.00",
        "revenue_usd": "555.00",
        "jobs": 7,
        "aws_cost_usd": "4.27",
        "wasted_aws_cost_usd": "0.34",
        "margin_usd": "550.73",
        "margin_percent": "99.23",
    }
    assert (globex["revenue_usd"], globex["aws_cost_usd"], globex["margin_usd"]) == (
        "120.00",
        "1.01",
        "118.99",
    )
    assert globex["margin_percent"] == "99.16"


def test_margin_counts_discounts_and_promotional_credit_against_revenue(
    client, conn, account, march
):
    client.put(
        "/v1/admin/discounts", json={"min_subtotal_usd": "500", "percent": "10"}, headers=ADMIN
    )
    credits.grant(conn, account.id, "50.00", "promotional")
    credits.grant(conn, account.id, "100.00", "prepaid")
    (invoice,) = run(client, account_id=account.id)
    assert (invoice["discount_usd"], invoice["credit_applied_usd"], invoice["total_usd"]) == (
        "55.50",
        "150.00",
        "349.50",
    )
    acme = get(client, "/v1/admin/margin/by-account?month=2026-03")["data"][0]
    assert (acme["charge_usd"], acme["discount_usd"], acme["promo_credit_usd"]) == (
        "555.00",
        "55.50",
        "50.00",
    )
    assert (acme["revenue_usd"], acme["margin_usd"]) == ("449.50", "445.23")


def test_margin_by_month_suite_and_evaluation(client, account, other, march):
    (month,) = get(client, "/v1/admin/margin/by-month")["data"]
    assert (month["month"], month["accounts"], month["trials_charged"]) == ("2026-03", 2, 75)
    assert (month["revenue_usd"], month["aws_cost_usd"], month["overhead_aws_cost_usd"]) == (
        "675.00",
        "5.28",
        "0.80",
    )
    assert (month["margin_usd"], month["margin_percent"]) == ("668.92", "99.10")

    by_suite = get(client, "/v1/admin/margin/by-suite?month=2026-03")["data"]
    assert [
        (r["suite_slug"], r["trials_charged"], r["revenue_usd"], r["aws_cost_usd"], r["margin_usd"])
        for r in by_suite
    ] == [
        ("swe-long-horizon", 45, "540.00", "4.88", "535.12"),
        ("vision-quick", 30, "135.00", "0.40", "134.60"),
    ]

    by_evaluation = get(client, f"/v1/admin/margin/by-evaluation?account_id={account.id}")["data"]
    assert [(r["evaluation_id"], r["revenue_usd"], r["margin_usd"]) for r in by_evaluation] == [
        (1, "300.00", "296.97"),
        (2, "135.00", "134.60"),
        (march["retried"], "120.00", "119.16"),
    ]
    assert len(get(client, "/v1/admin/margin/by-evaluation")["data"]) == 4


def test_admin_evaluation_detail_carries_cost_and_margin(client, account, march):
    detail = get(client, f"/v1/admin/evaluations/{march['retried']}")["data"]
    assert detail["cost"] == {
        "jobs": 2,
        "wasted_jobs": 1,
        "aws_instance_seconds": 3000,
        "aws_cost_usd": "0.84",
        "wasted_aws_cost_usd": "0.34",
    }
    assert detail["margin"] == {
        "trials_charged": 10,
        "revenue_usd": "120.00",
        "aws_cost_usd": "0.84",
        "margin_usd": "119.16",
        "margin_percent": "99.30",
    }
    assert "margin_unavailable" not in detail
    # The customer's view of the same evaluation has none of it.
    mine = client.get(f"/v1/evaluations/{march['retried']}", headers=auth(account)).get_json()
    assert not {"cost", "margin", "gpu_seconds", "jobs"} & set(mine["data"])


def test_evaluation_detail_survives_a_missing_price(client, conn, account, aws, fleet):
    create_suites(conn)
    evaluation = run_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    detail = get(client, f"/v1/admin/evaluations/{evaluation.id}")["data"]
    assert detail["status"] == "completed"
    assert detail["cost"]["aws_cost_usd"] == "0.00"
    assert detail["margin"] is None
    assert "no on-demand price for g5.xlarge" in detail["margin_unavailable"]


# -- the breakdown table ----------------------------------------------------


@pytest.mark.parametrize("name", sorted(breakdowns.BREAKDOWNS))
def test_every_breakdown_is_an_admin_route(client, account, march, name):
    route = routes.ROUTES[f"admin.{name}"]
    assert (route["auth"], route["method"]) == ("admin", "GET")
    assert route["path"] == "/admin/" + name.replace(".", "/").replace("_", "-")
    query = "?month=2026-03" if breakdowns.BREAKDOWNS[name]["args"] == "month" else ""
    url = "/v1" + route["path"] + query
    rows = get(client, url)["data"]
    assert rows, name
    assert client.get(url, headers=auth(account)).status_code == 401
    customer_url = "/v1" + route["path"][len("/admin"):] + query
    assert client.get(customer_url, headers=auth(account)).status_code == 404

    def has_float(value):
        if isinstance(value, dict):
            return any(has_float(v) for v in value.values())
        return isinstance(value, float)

    assert not any(has_float(row) for row in rows)


@pytest.mark.parametrize("query", ["", "?month=2026-13", "?month=March", "?month=2026-3"])
def test_monthly_breakdowns_need_a_month(client, march, query):
    for path in ("/v1/admin/costs/by-account", "/v1/admin/margin/by-suite"):
        body = get(client, path + query, status=400)
        assert body["error"]["code"] == "invalid_parameter"
