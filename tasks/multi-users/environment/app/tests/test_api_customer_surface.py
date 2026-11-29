"""Customers buy evaluations. Nothing they can reach may show how we run them,
what running them costs us, or what we make on them."""

import re

from plentiful import budget, clock, exports, reconcile, suites
from plentiful.api import routes, serializers
from plentiful.billing import credits, discounts, invoices, prices
from plentiful.costs import commitments

from api_support import (  # noqa: F401
    ADMIN,
    auth,
    client,
    order,
    other,
    report,
    shard_jobs,
    suite,
    tick,
)
from billing_helpers import SINCE, at, set_aws_prices

# Customers do see money: prices, charges, credit and invoice totals. What they
# must not see is the other side of it (AWS cost, margin) or how the work is run.
FORBIDDEN_KEYS = re.compile(
    r"gpu|instance|region|zone|(^|_)az($|_)|job|quota|capacity|cost|aws|ec2|arn"
    r"|attempt|failure|last_error|shard_id|account_id"
    r"|margin|revenue|wasted|overhead|per_hour|promo|note|payment_reference|void_reason"
    r"|commitment|reserved|budget|forecast|reconcil|billed|booked|drift|journal|vendor"
    r"|debit|loss_percent|avoided|launched"
)
FORBIDDEN_TEXT = re.compile(
    r"gpu|a10g|l4\b|h100|g5\.|g6\.|p5\.|us-east|\bi-[0-9a-f]{8,}|arn:|aws|ec2|instance"
    r"|quota|job|\bcost|margin|on-demand|shard-\d|InsufficientInstanceCapacity"
    r"|commitment|reserv|budget|reconcil|journal|amazon|vendor",
    re.IGNORECASE,
)


def walk(value, path="$"):
    """Yield ``(path, key_or_None, scalar)`` for everything in a JSON value."""
    if isinstance(value, dict):
        for key, child in value.items():
            yield path, key, None
            yield from walk(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from walk(child, f"{path}[{index}]")
    else:
        yield path, None, value


def leaks(body):
    found = []
    for path, key, scalar in walk(body):
        if key is not None and FORBIDDEN_KEYS.search(key):
            found.append(f"key {path}.{key}")
        if isinstance(scalar, str) and FORBIDDEN_TEXT.search(scalar):
            found.append(f"text at {path}: {scalar!r}")
    return found


def test_the_leak_check_itself_catches_internals():
    assert leaks({"data": {"gpu_type": "x"}}) == ["key $.data.gpu_type"]
    assert leaks({"data": [{"zone": "x"}]}) == ["key $.data[0].zone"]
    assert leaks({"data": {"job_id": 1, "aws_az": "y", "quota": 3}})
    for key in ("aws_cost_usd", "wasted_aws_cost_usd", "margin_usd", "margin_percent",
                "revenue_usd", "usd_per_hour", "aws_instance_seconds", "instance_type"):
        assert leaks({"data": [{key: "1.00"}]}), key
    assert leaks({"error": {"message": "no on-demand price for g5.xlarge at 2026-03-05"}})
    money = {"usd_per_trial": "12.00", "charge_usd": "120.00", "total_usd": "1.00"}
    assert leaks({"data": money}) == []
    assert leaks({"error": {"message": "cannot launch 2 x g5.xlarge in us-east-1"}})
    assert leaks({"error": {"message": "job needs 4 h100 but the fleet quota is 2"}})
    assert leaks({"data": {"name": "eval-3-shard-0"}})
    assert leaks({"data": {"status": "running", "trials": 10, "score": 0.5}}) == []
    # Commitments, the budget, reconciliation, the journal and zone health are ours too.
    for key in ("unused_commitment_usd", "aws_reserved_seconds", "budget_usd", "forecast_usd",
                "billed_usd", "booked_usd", "drifted", "debit_usd", "loss_percent", "avoided",
                "reconciliation_run"):
        assert leaks({"data": [{key: "1.00"}]}), key
    assert leaks({"error": {"message": "commitment 1 already covers g5.xlarge"}})
    assert leaks({"error": {"message": "no AWS bill imported for 2026-03"}})
    assert leaks({"error": {"message": "the 2026-03 journal does not balance"}})
    assert leaks({"data": {"counterparty": "Amazon Web Services"}})
    assert leaks({"data": {"credit_usd": "5.00", "ledger": [], "bill_to_name": "Acme"}}) == []


def test_customer_field_tables_name_no_internals():
    for kind in serializers.CUSTOMER_KINDS:
        for field in serializers.FIELDS[kind]:
            public, _, source = field.partition(":")
            for name in (public, source):
                assert not FORBIDDEN_KEYS.search(name), f"{kind}: {field}"
    assert not any(FORBIDDEN_KEYS.search(k) for k in serializers.CUSTOMER_EVENT_PAYLOAD)


def test_no_customer_response_shows_gpus_jobs_or_cost(client, conn, account, other, suite, aws):
    """Drive evaluations through every outcome, then walk every customer route."""
    suites.create(conn, "huge", "Huge", "h100", 4, 10, 600)
    suites.create(conn, "unpriced", "Not priced yet", "l4", 1, 10, 600)
    prices.set_price(conn, "swe-long-horizon", "12.00", SINCE)
    set_aws_prices(conn)
    discounts.set_tier(conn, "200.00", "5.00")
    credits.grant(conn, account.id, "25.00", "promotional", note="launch promo")
    credits.grant(conn, account.id, "40.00", "prepaid", note="wire 22")
    headers = auth(account)

    completed = order(client, account, trials=10)
    retried = order(client, account, trials=10)
    partial = order(client, account, trials=20)
    tick(client)
    report(client, shard_jobs(client, completed["id"])[0], 9)
    # One shard loses its instance and is retried.
    (lost,) = shard_jobs(client, retried["id"])
    lost_job = client.get(f"/v1/admin/jobs/{lost}", headers=ADMIN).get_json()["data"]
    aws.interrupt(lost_job["instances"][0]["instance_id"])
    # One shard of another evaluation fails for good.
    good, bad = shard_jobs(client, partial["id"])
    report(client, good, 4)
    client.post(f"/v1/admin/jobs/{bad}/fail", json={"reason": "oom_killed"}, headers=ADMIN)
    clock.advance(600)
    tick(client)
    # EC2 has no capacity left: the next evaluation's shards fail to launch for good.
    aws.set_capacity("g5.xlarge", 0)
    failed = order(client, account, trials=5)
    for _ in range(9):
        tick(client)
    aws.set_capacity("g5.xlarge", None)
    someone_elses = order(client, other, trials=10)
    tick(client)
    report(client, shard_jobs(client, someone_elses["id"])[0], 10)

    # March is invoiced and issued for both accounts. April's delivery (the retried
    # shard) sits on a draft that holds the rest of the credit; one more shard is
    # delivered in May and is on no invoice at all.
    clock.freeze(at("2026-04-02 09:00:00"))
    march = invoices.issue(conn, invoices.run_month(conn, account.id, 2026, 3)["id"])
    theirs = invoices.issue(conn, invoices.run_month(conn, other.id, 2026, 3)["id"])
    report(client, shard_jobs(client, retried["id"])[0], 7)
    credits.grant(conn, account.id, "50.00", "prepaid", note="wire 23")
    clock.freeze(at("2026-05-02 09:00:00"))
    april_draft = invoices.run_month(conn, account.id, 2026, 4)
    assert (march["status"], april_draft["status"]) == ("issued", "draft")
    assert (march["total_usd"], april_draft["total_usd"]) == (163, 70)
    assert credits.balance(conn, account.id) == 0
    cancelled = order(client, account, trials=5)
    queued = order(client, account, trials=5, priority=2)
    tick(client)
    report(client, shard_jobs(client, queued["id"])[0], 5)

    # Finance has been at work too: a commitment, a budget blown, March's bill
    # disputed and its journal handed over. None of it is the customer's business.
    commitments.purchase(conn, "g5.xlarge", 1, "0.60", "2026-03", "2026-05")
    budget.set_budget(conn, 2026, 5, "0.01")
    clock.freeze(at("2026-05-09 09:00:00"))
    assert len(budget.check(conn)) == 2
    reconcile.import_bill(conn, reconcile.render_csv(reconcile.expected_lines(conn, 2026, 3)[1:]))
    assert reconcile.run(conn, 2026, 3)["status"] == "discrepancies"
    exports.export_journal(conn, 2026, 3)

    ids = {
        "completed": completed["id"],
        "retried": retried["id"],
        "partial": partial["id"],
        "failed": failed["id"],
        "cancelled": cancelled["id"],
        "delivered_late": queued["id"],
    }
    new = {"model_name": "m", "trials": 3}
    calls = {
        "account.show": [("GET", "/v1/account", None)],
        "suites.list": [("GET", "/v1/suites", None)],
        "evaluations.submit": [
            ("POST", "/v1/evaluations", {**new, "suite": "swe-long-horizon"}),
            ("POST", "/v1/evaluations", {**new, "suite": "huge"}),
            ("POST", "/v1/evaluations", {**new, "suite": "nope"}),
            ("POST", "/v1/evaluations", {**new, "suite": "swe-long-horizon", "trials": 0}),
            ("POST", "/v1/evaluations", {"suite": "swe-long-horizon", "spot": True}),
        ],
        "evaluations.list": [
            ("GET", "/v1/evaluations", None),
            ("GET", "/v1/evaluations?page=1&sort=-priority", None),
            ("GET", "/v1/evaluations?sort=nope", None),
            ("GET", "/v1/evaluations?status=failed", None),
        ],
        "evaluations.show": [("GET", f"/v1/evaluations/{i}", None) for i in ids.values()]
        + [("GET", f"/v1/evaluations/{someone_elses['id']}", None)],
        "evaluations.cancel": [
            ("POST", f"/v1/evaluations/{ids['cancelled']}/cancel", None),
            ("POST", f"/v1/evaluations/{ids['cancelled']}/cancel", None),
            ("POST", f"/v1/evaluations/{ids['partial']}/cancel", None),
            ("POST", f"/v1/evaluations/{someone_elses['id']}/cancel", None),
        ],
        "events.list": [
            ("GET", "/v1/events", None),
            ("GET", f"/v1/events?evaluation_id={ids['retried']}", None),
            ("GET", "/v1/events?name=nope", None),
        ],
        "events.ack": [
            ("POST", "/v1/events/ack", {"event_id": 1}),
            ("POST", "/v1/events/ack", {"event_id": 10**6}),
        ],
        "prices.list": [("GET", "/v1/prices", None)],
        "evaluations.quote": [
            ("POST", "/v1/evaluations/quote", {"suite": "swe-long-horizon", "trials": 40}),
            ("POST", "/v1/evaluations/quote", {"suite": "unpriced", "trials": 40}),
            ("POST", "/v1/evaluations/quote", {"suite": "nope", "trials": 40}),
            ("POST", "/v1/evaluations/quote", {"suite": "swe-long-horizon", "trials": 0}),
        ],
        "charges.unbilled": [("GET", "/v1/charges/unbilled", None)],
        "invoices.list": [
            ("GET", "/v1/invoices", None),
            ("GET", "/v1/invoices?status=issued&page=1", None),
            ("GET", "/v1/invoices?status=draft", None),
        ],
        "invoices.show": [
            ("GET", f"/v1/invoices/{march['id']}", None),
            ("GET", f"/v1/invoices/{april_draft['id']}", None),
            ("GET", f"/v1/invoices/{theirs['id']}", None),
        ],
        "credits.show": [("GET", "/v1/credits", None)],
    }
    customer = {name for name, route in routes.ROUTES.items() if route["auth"] == "account"}
    assert set(calls) == customer, "every customer route must be walked here"

    statuses = set()
    for endpoint, requests in calls.items():
        for method, path, body in requests:
            response = client.open(path, method=method, json=body, headers=headers)
            statuses.add(response.status_code)
            found = leaks(response.get_json())
            assert not found, f"{endpoint} {method} {path} -> {response.status_code}: {found}"
            assert not FORBIDDEN_TEXT.search(str(dict(response.headers))), endpoint

    # The walk saw successes and every kind of refusal, not just empty lists.
    assert statuses == {200, 201, 400, 404, 409, 503}
    seen = {
        name: client.get(f"/v1/evaluations/{i}", headers=headers).get_json()["data"]["status"]
        for name, i in ids.items()
    }
    assert seen == {
        "completed": "completed",
        "retried": "completed",
        "partial": "partial",
        "failed": "failed",
        "cancelled": "cancelled",
        "delivered_late": "completed",
    }
    # The walk went over real money, not empty lists.
    invoice = client.get(f"/v1/invoices/{march['id']}", headers=headers).get_json()["data"]
    assert (invoice["subtotal_usd"], invoice["discount_usd"], invoice["credit_applied_usd"]) == (
        "240.00",
        "12.00",
        "65.00",
    )
    assert invoice["total_usd"] == "163.00"
    unbilled = client.get("/v1/charges/unbilled", headers=headers).get_json()
    assert unbilled["total_usd"] == "180.00"
    credit = client.get("/v1/credits", headers=headers).get_json()["data"]
    # The draft's 50.00 is still shown as the customer's, and its ledger row is not.
    assert (credit["balance_usd"], len(credit["ledger"])) == ("50.00", 5)
    # The same scenario is full of internals when an operator looks at it.
    admin_view = client.get(f"/v1/admin/evaluations/{ids['retried']}", headers=ADMIN).get_json()
    assert leaks(admin_view)
    assert admin_view["data"]["cost"]["wasted_jobs"] == 1
    assert admin_view["data"]["margin"]["revenue_usd"] == "120.00"
