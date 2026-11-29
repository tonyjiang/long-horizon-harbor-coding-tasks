"""Admin routes for commitments, the budget, bill reconciliation, the journal and zone health."""

import pytest

from plentiful import clock, config, reconcile
from plentiful.api import finops, routes
from plentiful.costs import commitments

from api_support import ADMIN, auth, client, error_code, other  # noqa: F401
from billing_helpers import at, close_march, create_suites, run_evaluation, run_job, set_aws_prices

SWE = "swe-long-horizon"


@pytest.fixture
def priced(conn, fleet):
    set_aws_prices(conn)
    create_suites(conn)


@pytest.fixture
def march(conn, account, aws, priced):
    """A g5 commitment of ten hours, one evaluation (300.00, three g5 hours) and
    an h100 job of our own, then April."""
    commitments.purchase(conn, "g5.xlarge", 10, "0.60", "2026-03", "2026-03")
    run_evaluation(conn, aws, account, SWE, 25, "2026-03-05 10:00:00")
    run_job(conn, aws, account, "2026-03-25 10:00:00", 3600, gpu_type="h100")
    close_march()


def get(client, url, status=200):
    response = client.get(url, headers=ADMIN)
    assert response.status_code == status, response.get_data(as_text=True)
    return response.get_json()


def send(client, method, url, body=None, status=200):
    response = client.open(url, method=method, json=body or {}, headers=ADMIN)
    assert response.status_code == status, response.get_data(as_text=True)
    return response.get_json()


def march_bill(conn):
    return reconcile.render_csv(reconcile.expected_lines(conn, 2026, 3))


# -- the table ----------------------------------------------------------------


def test_every_finops_route_is_registered_for_admins_only(client, account):
    assert "plentiful.api.finops:ROUTE_TABLE" in routes.EXTRA_ROUTE_TABLES
    for endpoint, method, path, handler, defaults in finops.ROUTE_TABLE:
        route = routes.ROUTES[endpoint]
        assert (route["method"], route["path"], route["auth"]) == (method, path, "admin")
        assert routes.resolve(handler) is getattr(finops, handler)
        url = "/v1" + path.replace("<int:commitment_id>", "1").replace("<month>", "2026-03")
        assert client.open(url, method=method, headers=auth(account)).status_code == 401
        customer_url = "/v1" + url[len("/v1/admin"):]
        assert client.open(customer_url, method=method, headers=auth(account)).status_code in (
            404, 405,
        )
    for resource, spec in finops.RESOURCES.items():
        assert spec["kind"] in finops.serialize.__globals__["FIELDS"], resource


# -- commitments --------------------------------------------------------------


def test_commitment_purchase_list_and_end(client, conn):
    body = {
        "instance_type": "p5.4xlarge",
        "hours_per_month": 400,
        "usd_per_hour": "4.472",
        "start_month": "2026-03",
        "end_month": "2026-08",
        "note": "1-year reservation",
    }
    bought = send(client, "POST", "/v1/admin/commitments", body, 201)["data"]
    assert bought == {
        "id": 1,
        "instance_type": "p5.4xlarge",
        "hours_per_month": 400,
        "usd_per_hour": "4.4720",
        "start_month": "2026-03",
        "end_month": "2026-08",
        "note": "1-year reservation",
        "created_at": "2026-03-02T09:00:00Z",
    }
    assert get(client, "/v1/admin/commitments")["data"] == [bought]
    assert get(client, "/v1/admin/commitments?month=2026-09")["data"] == []
    assert get(client, "/v1/admin/commitments?instance_type=g5.xlarge")["data"] == []
    clash = send(client, "POST", "/v1/admin/commitments", body, 400)
    assert clash["error"]["code"] == "invalid_cost"
    ended = send(client, "POST", "/v1/admin/commitments/1/end", {"last_month": "2026-05"})
    assert ended["data"]["end_month"] == "2026-05"
    missing = send(client, "POST", "/v1/admin/commitments/9/end", {"last_month": "2026-05"}, 404)
    assert missing["error"]["code"] == "commitment_not_found"
    assert get(client, "/v1/admin/commitments?month=March", 400)["error"]["code"] == (
        "invalid_parameter"
    )
    bad = send(client, "POST", "/v1/admin/commitments", {**body, "usd_per_hour": 4.472}, 400)
    assert bad["error"]["message"].startswith("usd_per_hour must be a dollar amount")


def test_commitment_utilisation(client, march):
    (row,) = get(client, "/v1/admin/commitments/utilisation?month=2026-03")["data"]
    assert row == {
        "commitment_id": 1,
        "month": "2026-03",
        "instance_type": "g5.xlarge",
        "hours_per_month": 10,
        "usd_per_hour": "0.6000",
        "reserved_seconds": 36000,
        "used_seconds": 10800,
        "unused_seconds": 25200,
        "commitment_usd": "6.00",
        "unused_commitment_usd": "4.20",
        "used_percent": "30.00",
    }
    by_month = get(client, "/v1/admin/margin/by-month")["data"]
    assert [(m["month"], m["unused_commitment_usd"], m["margin_usd"]) for m in by_month] == [
        ("2026-03", "4.20", "287.12"),
    ]
    costs = get(client, "/v1/admin/costs/by-month")["data"][0]
    assert (costs["aws_cost_usd"], costs["aws_reserved_seconds"]) == ("8.68", 10800)
    assert costs["unused_commitment_usd"] == "4.20"


# -- budget -------------------------------------------------------------------


def test_budget_routes(client, conn, march):
    entry = send(client, "PUT", "/v1/admin/budgets/2026-03", {"budget_usd": "10.00"})["data"]
    assert entry == {
        "month": "2026-03", "budget_usd": "10.00", "note": "", "updated_at": "2026-04-01T06:00:00Z",
    }
    assert get(client, "/v1/admin/budgets")["data"] == [entry]
    position = get(client, "/v1/admin/budget/status?month=2026-03")["data"]
    assert position == {
        "month": "2026-03",
        "budget_usd": "10.00",
        "budget_month": "2026-03",
        "spent_usd": "8.68",
        "running_usd": "0.00",
        "committed_usd": "6.00",
        "days_elapsed": 31,
        "days_in_month": 31,
        "forecast_usd": "12.88",
        "forecast_percent": "128.80",
        "remaining_usd": "1.32",
        "state": "exceeded",
    }
    assert get(client, "/v1/admin/budget/status")["data"]["month"] == "2026-04"
    assert send(client, "POST", "/v1/admin/budget/check")["data"] == []
    no_month = send(client, "PUT", "/v1/admin/budgets/2026-13", {"budget_usd": "1.00"}, 400)
    assert no_month["error"]["code"] == "invalid_parameter"
    zero = send(client, "PUT", "/v1/admin/budgets/2026-04", {"budget_usd": "0.00"}, 400)
    assert zero["error"]["code"] == "invalid_budget"


def test_budget_check_raises_alerts_once(client, conn, account, aws, priced):
    send(client, "PUT", "/v1/admin/budgets/2026-03", {"budget_usd": "100.00"})
    run_job(conn, aws, account, "2026-03-05 10:00:00", 36000, gpu_type="h100")
    clock.freeze(at("2026-03-11 00:00:00"))
    raised = send(client, "POST", "/v1/admin/budget/check")["data"]
    assert [(a["month"], a["threshold_percent"], a["forecast_usd"]) for a in raised] == [
        ("2026-03", 80, "213.28"), ("2026-03", 100, "213.28"),
    ]
    assert send(client, "POST", "/v1/admin/budget/check")["data"] == []
    assert get(client, "/v1/admin/budget/alerts?month=2026-03")["data"] == raised
    assert get(client, "/v1/admin/budget/alerts?month=2026-02")["data"] == []


# -- reconciliation -----------------------------------------------------------


def test_bill_import_run_and_show(client, conn, march):
    text = march_bill(conn)
    imported = send(client, "POST", "/v1/admin/reconcile/bills", {"csv": text}, 201)
    bill = imported["data"]
    assert (bill["month"], bill["usage_lines"], bill["fee_lines"]) == ("2026-03", 7, 1)
    assert (bill["total_usd"], bill["source"]) == ("12.88", "api")
    assert (config.load().aws_bills_dir / imported["kept_as"]).read_text() == text
    assert get(client, "/v1/admin/reconcile/bills")["data"] == [bill]

    run = send(client, "POST", "/v1/admin/reconcile/runs", {"month": "2026-03"}, 201)["data"]
    assert run == {
        "id": 1,
        "month": "2026-03",
        "bill_id": bill["id"],
        "status": "reconciled",
        "matched": 8,
        "missing_on_ours": 0,
        "missing_on_theirs": 0,
        "drifted": 0,
        "billed_usd": "12.88",
        "booked_usd": "12.88",
        "difference_usd": "0.00",
        "created_at": "2026-04-01T06:00:00Z",
    }
    assert get(client, "/v1/admin/reconcile/runs?month=2026-03")["data"] == [run]
    shown = get(client, "/v1/admin/reconcile/2026-03")["data"]
    assert shown["items"] == [] and shown["status"] == "reconciled"
    everything = get(client, "/v1/admin/reconcile/2026-03?all=1")["data"]["items"]
    assert len(everything) == 8
    assert everything[-1] == {
        "kind": "commitment",
        "status": "matched",
        "instance_id": None,
        "job_id": None,
        "instance_type": "g5.xlarge",
        "billed_seconds": 25200,
        "expected_seconds": 25200,
        "billed_usd": "4.200000",
        "expected_usd": "4.200000",
        "difference_usd": "0.000000",
    }
    assert get(client, "/v1/admin/reconcile/2026-03?status=drift")["data"]["items"] == []
    expected = client.get("/v1/admin/reconcile/2026-03/expected", headers=ADMIN)
    assert expected.mimetype == "text/csv" and expected.get_data(as_text=True) == text


def test_bill_import_refusals(client, conn, march):
    text = march_bill(conn)
    rejected = send(client, "POST", "/v1/admin/reconcile/bills", {"csv": "nope\n"}, 400)
    assert rejected["error"]["code"] == "aws_bill_rejected"
    assert get(client, "/v1/admin/reconcile/2026-03", 404)["error"]["code"] == "aws_bill_not_found"
    send(client, "POST", "/v1/admin/reconcile/bills", {"csv": text, "month": "2026-03"}, 201)
    again = send(client, "POST", "/v1/admin/reconcile/bills", {"csv": text}, 409)
    assert again["error"]["code"] == "reconcile_conflict"
    assert get(client, "/v1/admin/reconcile/2026-03", 409)["error"]["code"] == "reconcile_conflict"
    wrong = send(client, "POST", "/v1/admin/reconcile/bills", {"csv": text, "replace": "yes"}, 400)
    assert wrong["error"]["message"] == "replace must be of type bool"
    send(client, "POST", "/v1/admin/reconcile/bills", {"csv": text, "replace": True}, 201)
    none = send(client, "POST", "/v1/admin/reconcile/runs", {"month": "2026-02"}, 404)
    assert none["error"]["code"] == "aws_bill_not_found"


def test_every_upload_of_a_bill_is_kept(client, conn, march):
    text = march_bill(conn)
    names = []
    for _ in range(6):
        body = {"csv": text, "replace": True}
        names.append(send(client, "POST", "/v1/admin/reconcile/bills", body, 201)["kept_as"])
    kept = sorted(path.name for path in config.load().aws_bills_dir.glob("upload-2026-03-*.csv"))
    assert kept == sorted(names)
    assert len(kept) == 6


# -- journal ------------------------------------------------------------------


def test_journal_export(client, conn, account, march):
    body = get(client, "/v1/admin/exports/journal?month=2026-03")
    document = body["data"]
    assert (document["schema"], document["month"], document["closed"]) == (
        "journal-v1", "2026-03", True,
    )
    assert document["totals"] == {"debit_usd": "312.88", "credit_usd": "312.88"}
    assert [line["account_code"] for line in document["lines"]] == [
        "4000", "1200", "5000", "5090", "6100", "2000",
    ]
    assert (body["export"]["format"], body["export"]["lines"]) == ("json", 6)
    as_csv = client.get("/v1/admin/exports/journal?month=2026-03&format=csv", headers=ADMIN)
    assert as_csv.mimetype == "text/csv"
    assert as_csv.get_data(as_text=True).splitlines()[1].startswith(
        "2026-03,1,4000,Evaluation revenue,0.00,300.00,Acme Robotics,customer,"
    )
    listed = get(client, "/v1/admin/exports?month=2026-03")["data"]
    assert [entry["format"] for entry in listed] == ["json", "csv"]
    assert get(client, "/v1/admin/exports/journal", 400)["error"]["message"] == "month is required"
    bad = get(client, "/v1/admin/exports/journal?month=2026-03&format=xml", 400)
    assert bad["error"]["code"] == "invalid_parameter"


def test_contacts_export(client, conn, account, march):
    body = get(client, "/v1/admin/exports/contacts?month=2026-03")
    assert body["data"]["schema"] == "contacts-v1"
    assert [a["account_name"] for a in body["data"]["accounts"]] == ["Acme Robotics"]
    assert (body["export"]["format"], body["export"]["accounts"]) == ("json", 1)
    as_csv = client.get("/v1/admin/exports/contacts?month=2026-03&format=csv", headers=ADMIN)
    assert as_csv.mimetype == "text/csv"
    assert as_csv.get_data(as_text=True).splitlines()[1].startswith(
        f"2026-03,{account.id},Acme Robotics,active,standard,"
    )
    assert get(client, "/v1/admin/exports/contacts", 400)["error"]["message"] == "month is required"
    bad = get(client, "/v1/admin/exports/contacts?month=2026-03&format=xml", 400)
    assert bad["error"]["code"] == "invalid_parameter"


# -- zone health --------------------------------------------------------------


def test_zone_health(client, conn, march):
    zones = get(client, "/v1/admin/zones/health?window_days=40")["data"]
    assert [zone["zone"] for zone in zones] == ["us-east-1a", "us-east-1b", "us-east-1c"]
    assert sum(zone["launched"] for zone in zones) == 7
    assert {(zone["lost"], zone["avoided"], zone["window_days"]) for zone in zones} == {
        (0, False, 40)
    }
    # Only the h100 job is within the default week, and it went to the first zone.
    week = get(client, "/v1/admin/zones/health")["data"]
    assert [(zone["launched"], zone["loss_percent"]) for zone in week] == [
        (1, "0.00"), (0, None), (0, None),
    ]
    assert get(client, "/v1/admin/zones/health?window_days=0", 400)["error"]["code"] == (
        "invalid_parameter"
    )
