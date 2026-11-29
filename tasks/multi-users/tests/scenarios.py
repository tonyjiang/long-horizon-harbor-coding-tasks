"""Scripted sessions on the seeded data: one owner and one key per account.

``tools/make_expected.py`` plays each script against the legacy app and keeps
every answer in ``expected/scenarios.json``; ``test_frozen_flows.py`` plays
them against the upgraded app and compares answer by answer.

A step is a tuple:

    ("admin", METHOD, path, body)                    an admin API call
    ("customer", account_id, METHOD, path, body)     a customer call with the account's key
    ("customer", account_id, METHOD, path, body, headers)
    ("cli", [args...])                               the plentiful command; "{var}" is the var dir
    ("admin_text", METHOD, path)                     an admin call whose answer is text (CSV)
    ("webhook_file", account_id, delivery_id)        the request a webhook delivery wrote
    ("clock", seconds)                               move the pinned clock forward
    ("interrupt", job_id)                            `plentiful fleet interrupt` on the job's instance

The ids (evaluation 338, jobs 2247..., account 10) follow from the seed, which is
deterministic.

What is left out of the comparison, and why (``normalise``):

- ``api_key`` of the accounts a session creates: it is random.
- ``id`` of events and outbox rows: the upgraded app may record more of both.
- outbox rows whose event is ``invoice.issued``: "There is one planned difference:
  issuing an invoice now queues an email (0008), so the outbox gains rows it did not
  have." (decision 0006)
- the order of the digest emails one run queues, and the ids that order gives them:
  "The emails of one run may be queued in any order." (decision 0018). Digest items
  are compared sorted, without their `id` and `outbox_id`; digest rows of an outbox
  list are compared sorted among themselves.
- ``event_id`` of webhook deliveries, for the same reason as event ids.
"""

from __future__ import annotations

import hashlib
import hmac
import json

from harness import ADMIN_TOKEN, HALCYON, MERIDIAN, World

ORDER = {"suite": "swe-long-horizon", "model_name": "meridian-coder-v9", "trials": 25,
         "priority": 10}
SEEDED_ACCOUNTS = 9  # ids 1 to 9; anything above was created in the session
PENDING = ["outbox", "list", "--pending", "--limit", "1000", "--format", "json"]

SCENARIOS: dict[str, list[tuple]] = {
    # A customer orders (with an Idempotency-Key), repeats the order, is delivered to,
    # cancels another order, and reads everything a customer can read.
    "customer_session": [
        ("customer", MERIDIAN, "GET", "/account", None),
        ("customer", MERIDIAN, "POST", "/evaluations/quote",
         {"suite": "swe-long-horizon", "trials": 25}),
        ("customer", MERIDIAN, "POST", "/evaluations", ORDER, {"Idempotency-Key": "walk-1"}),
        ("customer", MERIDIAN, "POST", "/evaluations", ORDER, {"Idempotency-Key": "walk-1"}),
        ("customer", MERIDIAN, "POST", "/evaluations", {**ORDER, "trials": 26},
         {"Idempotency-Key": "walk-1"}),
        ("customer", MERIDIAN, "POST", "/evaluations", {**ORDER, "suite": "no-such-suite"}),
        ("customer", MERIDIAN, "POST", "/evaluations", {**ORDER, "trials": 0}),
        ("customer", HALCYON, "GET", "/evaluations/338", None),
        ("admin", "GET", "/admin/capacity", None),
        ("admin", "PUT", "/admin/quota/a10g", {"quota": 18}),
        ("admin", "POST", "/admin/scheduler/tick", None),
        ("admin", "GET", "/admin/jobs?evaluation_id=338", None),
        ("customer", MERIDIAN, "GET", "/evaluations/338", None),
        ("clock", 1800),
        ("admin", "POST", "/admin/jobs/2247/result", {"trials_passed": 7}),
        ("clock", 45),
        ("admin", "POST", "/admin/jobs/2248/result", {"trials_passed": 9}),
        ("cli", ["job", "result", "2249", "--passed", "4", "--format", "json"]),
        ("customer", MERIDIAN, "GET", "/evaluations/338", None),
        ("customer", MERIDIAN, "GET", "/evaluations?status=completed&limit=3", None),
        ("customer", MERIDIAN, "GET", "/charges/unbilled", None),
        ("customer", MERIDIAN, "GET", "/events?evaluation_id=338", None),
        ("customer", HALCYON, "POST", "/evaluations",
         {"suite": "vision-quick", "model_name": "halcyon-vl-2", "trials": 80}),
        ("customer", MERIDIAN, "POST", "/evaluations/339/cancel", None),
        ("customer", HALCYON, "POST", "/evaluations/339/cancel", None),
        ("customer", HALCYON, "POST", "/evaluations/339/cancel", None),
        ("customer", HALCYON, "GET", "/evaluations/339", None),
        ("admin", "GET", "/admin/evaluations/338", None),
        ("admin", "GET", "/admin/evaluations/339", None),
        ("admin", "GET", "/admin/costs/evaluations/338", None),
        ("admin", "GET", "/admin/margin/by-month", None),
        ("admin", "GET", "/admin/margin/by-account?month=2026-03", None),
        ("cli", ["evaluation", "show", "338", "--format", "json"]),
        ("cli", ["evaluation", "list", "--account", "2", "--limit", "3", "--format", "json"]),
        ("cli", ["events", "tail", "--name", "evaluation.completed", "-n", "2", "--format",
                 "json"]),
        ("cli", ["events", "tail", "--name", "evaluation.cancelled", "-n", "2", "--format",
                 "json"]),
        ("cli", PENDING),
        ("cli", ["outbox", "show", "506", "--format", "json"]),
    ],
    # Operators: orders and cancellations from the command line and the admin API, a
    # suspension and reactivation, new accounts through the old door, credit, a lost
    # EC2 instance.
    "operator_session": [
        ("cli", ["evaluation", "submit", "--account", "3", "--suite", "code-repair", "--model",
                 "ops-check", "--trials", "30", "--format", "json"]),
        ("cli", ["evaluation", "cancel", "337", "--format", "json"]),
        ("admin", "POST", "/admin/evaluations/336/cancel", None),
        ("admin", "POST", "/admin/evaluations/336/cancel", None),
        ("admin", "GET", "/admin/evaluations/336", None),
        ("admin", "POST", "/admin/accounts/3/suspend", None),
        ("customer", HALCYON, "GET", "/account", None),
        ("customer", HALCYON, "POST", "/evaluations",
         {"suite": "vision-quick", "model_name": "halcyon-vl-2", "trials": 8}),
        ("admin", "GET", "/admin/accounts?status=suspended", None),
        ("admin", "POST", "/admin/accounts/3/reactivate", None),
        ("customer", HALCYON, "GET", "/account", None),
        ("cli", ["account", "suspend", "6", "--format", "json"]),
        ("cli", ["account", "activate", "6", "--format", "json"]),
        ("admin", "POST", "/admin/accounts",
         {"name": "Orchard Robotics", "owner_email": "lead@orchard.example"}),
        ("admin", "POST", "/admin/accounts", {"name": "No Owner"}),
        ("cli", ["account", "create", "Pinecone Labs", "cto@pinecone.example", "--format",
                 "json"]),
        ("admin", "GET", "/admin/accounts?sort=-id&limit=3", None),
        ("admin", "POST", "/admin/accounts/10/credits",
         {"amount_usd": "250.00", "kind": "promotional", "note": "Welcome"}),
        ("cli", ["credit", "grant", "11", "100.00", "--kind", "prepaid", "--note", "PO 1",
                 "--format", "json"]),
        ("admin", "GET", "/admin/accounts/10/credits", None),
        ("admin", "GET", "/admin/credits", None),
        ("cli", ["credit", "balances", "--format", "json"]),
        ("clock", 420),  # a clock minute no other session uses: zone health is per minute
        ("interrupt", 2179),
        ("clock", 600),
        ("admin", "POST", "/admin/scheduler/tick", None),
        ("admin", "GET", "/admin/jobs/2179", None),
        ("admin", "GET", "/admin/evaluations/330", None),
        ("cli", ["events", "tail", "--name", "aws.instance.lost", "-n", "1", "--format", "json"]),
        ("cli", ["events", "tail", "--name", "account.suspended", "-n", "3", "--format",
                 "json"]),
        ("cli", ["events", "tail", "--name", "account.created", "-n", "2", "--format", "json"]),
        ("cli", PENDING),
        ("cli", ["outbox", "list", "--account", "3", "--limit", "1000", "--format", "json"]),
    ],
    # Finance: issue, pay and void invoices, receivables, then close March.
    "invoicing_session": [
        ("admin", "POST", "/admin/invoices/29/issue", None),
        ("admin", "POST", "/admin/invoices/29/issue", None),
        ("cli", ["invoice", "issue", "27", "--format", "json"]),
        ("admin", "POST", "/admin/invoices/27/pay", {"payment_reference": "WIRE-77"}),
        ("admin", "POST", "/admin/invoices/29/void", {"reason": "Wrong entity"}),
        ("admin", "POST", "/admin/invoices/run", {"month": "2026-02", "account_id": 8}),
        ("admin", "GET", "/admin/invoices?account_id=8&sort=id", None),
        ("admin", "GET", "/admin/receivables", None),
        ("cli", ["invoice", "receivables", "--format", "json"]),
        ("customer", 8, "GET", "/invoices", None),
        ("customer", 6, "GET", "/invoices/27", None),
        ("customer", MERIDIAN, "POST", "/evaluations",
         {"suite": "vision-quick", "model_name": "march-model", "trials": 80, "priority": 10}),
        ("admin", "PUT", "/admin/quota/l4", {"quota": 40}),
        ("admin", "POST", "/admin/scheduler/tick", None),
        ("clock", 3600),
        ("admin", "POST", "/admin/jobs/2247/result", {"trials_passed": 30}),
        ("admin", "POST", "/admin/jobs/2248/result", {"trials_passed": 12}),
        ("customer", MERIDIAN, "GET", "/charges/unbilled", None),
        ("admin", "POST", "/admin/invoices/run", {"month": "2026-03"}),
        ("clock", 2676600),  # into April: March is over
        ("admin", "POST", "/admin/invoices/run", {"month": "2026-03", "account_id": 2}),
        ("admin", "POST", "/admin/invoices/run", {"month": "2026-03", "account_id": 2}),
        ("cli", ["invoice", "list", "--status", "draft", "--format", "json"]),
        ("admin", "POST", "/admin/invoices/32/issue", None),
        ("customer", MERIDIAN, "GET", "/invoices?limit=2", None),
        ("customer", MERIDIAN, "GET", "/invoices/32", None),
        ("customer", MERIDIAN, "GET", "/charges/unbilled", None),
        ("customer", MERIDIAN, "GET", "/credits", None),
        ("admin", "GET", "/admin/margin/by-account?month=2026-03", None),
        ("admin", "GET", "/admin/exports/journal?month=2026-03", None),
        ("admin", "GET", "/admin/exports/journal?month=2026-02", None),
        ("cli", ["export", "journal", "--month", "2026-01"]),
        ("cli", ["export", "list", "--format", "json"]),
        ("admin", "GET", "/admin/exports", None),
        ("cli", ["events", "tail", "--name", "invoice.issued", "-n", "3", "--format", "json"]),
        ("cli", PENDING),
    ],
    # What customers' systems are sent, on accounts with one owner and one key: the
    # feed cursor, a webhook, the daily digest, the contacts file, rate limit tiers.
    # Decision 0017: "On a database where every account has one key, as a seeded one
    # does, signatures, replays, limits and authentication are exactly what they were."
    # Decision 0018: "On a database where every account has one person ... the digest,
    # the feed and the CRM file are exactly what they were."
    "integrations_session": [
        ("admin", "GET", "/admin/rate-limits", None),
        ("customer", MERIDIAN, "GET", "/account", None),
        ("customer", MERIDIAN, "GET", "/events?limit=3", None),
        ("customer", MERIDIAN, "POST", "/events/ack", {"event_id": 14400}),
        ("customer", MERIDIAN, "POST", "/events/ack", {"event_id": 14600}),
        ("customer", MERIDIAN, "GET", "/events?limit=3", None),
        ("customer", MERIDIAN, "POST", "/events/ack", {"event_id": 999999}),
        ("customer", MERIDIAN, "POST", "/events/ack", {"event_id": -1}),
        ("customer", MERIDIAN, "GET", "/account", None),
        ("customer", HALCYON, "GET", "/events?since=14600&limit=3", None),
        ("admin", "GET", "/admin/accounts?sort=id", None),
        ("admin", "PUT", "/admin/accounts/6/webhook",
         {"url": "https://hooks.quillfeather.example/plentiful"}),
        ("customer", 6, "POST", "/evaluations",
         {"suite": "vision-quick", "model_name": "quill-check", "trials": 80},
         {"Idempotency-Key": "quill-1"}),
        ("customer", 6, "POST", "/evaluations",
         {"suite": "vision-quick", "model_name": "quill-check", "trials": 80},
         {"Idempotency-Key": "quill-1"}),
        ("admin", "PUT", "/admin/quota/l4", {"quota": 40}),
        ("admin", "POST", "/admin/scheduler/tick", None),
        ("clock", 3600),
        ("admin", "POST", "/admin/jobs/2247/result", {"trials_passed": 30}),
        ("admin", "POST", "/admin/jobs/2248/result", {"trials_passed": 12}),
        ("cli", ["webhook", "deliver", "--format", "json"]),
        ("cli", ["webhook", "deliver", "--format", "json"]),
        ("webhook_file", 6, 674),
        ("webhook_file", 6, 677),
        ("cli", ["webhook", "list", "--account", "6", "--format", "json"]),
        ("admin", "GET", "/admin/webhooks/deliveries?account_id=6", None),
        ("customer", 6, "GET", "/events", None),
        ("clock", 86400),  # 2 March: the first of March is over
        ("cli", ["digest", "send", "--format", "json"]),
        ("cli", ["digest", "send", "--format", "json"]),
        ("admin", "GET", "/admin/digests?day=2026-03-01", None),
        ("cli", ["digest", "list", "--day", "2026-03-01", "--format", "json"]),
        ("cli", PENDING),
        ("admin", "GET", "/admin/exports/contacts?month=2026-02&format=json", None),
        ("admin_text", "GET", "/admin/exports/contacts?month=2026-02&format=csv"),
        ("cli", ["export", "contacts", "--month", "2026-01", "--format", "json"]),
        ("cli", ["export", "contacts", "--month", "2026-01", "--format", "csv"]),
        ("cli", ["export", "list", "--kind", "contacts", "--format", "json"]),
        ("cli", ["export", "list", "--format", "json"]),
        ("admin", "PUT", "/admin/accounts/8/tier", {"tier": "growth"}),
        ("customer", 8, "POST", "/evaluations/quote", {"suite": "vision-quick", "trials": 40}),
        ("cli", ["account", "list", "--format", "json"]),
    ],
}


def play(world: World, steps: list[tuple]) -> list:
    """Run the steps and return one JSON-ready answer per step (None for set-up steps)."""
    answers = []
    keys: dict[int, str] = {}
    for step in steps:
        kind = step[0]
        if kind == "admin":
            _, method, path, body = step
            status, payload = world.admin_raw(method, path, body)
            answers.append({"status": status, "body": payload})
        elif kind == "customer":
            _, account_id, method, path, body, *rest = step
            if account_id not in keys:
                keys[account_id] = world.account_key(account_id)
            status, payload = world.request(
                keys[account_id], method, path, body, rest[0] if rest else None
            )
            answers.append({"status": status, "body": payload})
        elif kind == "cli":
            args = [a.replace("{var}", str(world.var_dir)) for a in step[1]]
            proc = world.cli(*args, check=False)
            out = proc.stdout
            if "json" in args:
                try:
                    out = json.loads(out)
                except ValueError:
                    pass
            answers.append({"exit": proc.returncode, "out": out})
        elif kind == "admin_text":
            _, method, path = step
            response = world.client.open(
                "/v1" + path, method=method,
                headers={"Authorization": f"Bearer {ADMIN_TOKEN}"})
            answers.append({"status": response.status_code,
                            "text": response.get_data(as_text=True)})
        elif kind == "webhook_file":
            _, account_id, delivery_id = step
            if account_id not in keys:
                keys[account_id] = world.account_key(account_id)
            answers.append(webhook_request(world, account_id, delivery_id, keys[account_id]))
        elif kind == "clock":
            world.advance(step[1])
            answers.append(None)
        elif kind == "interrupt":
            instance = world.get(f"/admin/jobs/{step[1]}")["instances"][-1]["instance_id"]
            world.cli("fleet", "interrupt", instance)
            answers.append(None)
        else:
            raise ValueError(f"unknown step: {step!r}")
    return [normalise(step, answer) for step, answer in zip(steps, answers)]


def webhook_request(world: World, account_id: int, delivery_id: int, secret: str) -> dict:
    """The request a delivery wrote to ``var/webhooks/<account>/<delivery>.json``, its body
    parsed without the event id, and whether its signature is HMAC-SHA256 of the body
    keyed with ``secret``."""
    path = world.var_dir / "webhooks" / str(account_id) / f"{delivery_id}.json"
    if not path.exists():
        return {"missing": str(path.relative_to(world.var_dir))}
    sent = json.loads(path.read_text())
    headers = dict(sent.get("headers") or {})
    signature = headers.pop("X-Plentiful-Signature", None)
    body = json.loads(sent["body"])
    if isinstance(body.get("event"), dict):
        body["event"].pop("id", None)
    want = "sha256=" + hmac.new(secret.encode(), sent["body"].encode(), hashlib.sha256).hexdigest()
    return {"url": sent.get("url"), "headers": headers, "body": body,
            "signed_with_the_account_key": signature == want}


def _digest_items(rows):
    """Digest items without the ids the order of queueing gives them, sorted."""
    if not isinstance(rows, list):
        return rows
    plain = []
    for row in rows:
        if isinstance(row, dict):
            row = {k: v for k, v in row.items() if k not in ("id", "outbox_id")}
        plain.append(row)
    return sorted(plain, key=lambda r: json.dumps(r, sort_keys=True))


def _sort_digest_rows(rows: list) -> list:
    """Outbox rows with the digest emails sorted among themselves, in their places."""
    places = [i for i, row in enumerate(rows)
              if isinstance(row, dict) and row.get("event_name") == "digest.daily"]
    digests = sorted((rows[i] for i in places), key=lambda r: json.dumps(r, sort_keys=True))
    rows = list(rows)
    for i, row in zip(places, digests):
        rows[i] = row
    return rows


def _no_event_ids(rows):
    for row in rows if isinstance(rows, list) else [rows]:
        if isinstance(row, dict):
            row.pop("event_id", None)
    return rows


def normalise(step: tuple, answer):
    """Drop what the documents allow to differ (see the module docstring)."""
    if answer is None:
        return None
    if step[0] == "admin" and step[2].startswith("/admin/digests"):
        body = answer.get("body")
        if isinstance(body, dict) and "data" in body:
            body["data"] = _digest_items(body["data"])
    if step[0] == "admin" and step[2].startswith("/admin/webhooks"):
        body = answer.get("body")
        if isinstance(body, dict) and "data" in body:
            _no_event_ids(body["data"])
    if step[0] == "cli" and step[1][:1] == ["digest"] and isinstance(answer.get("out"), list):
        answer["out"] = _digest_items(answer["out"])
    if step[0] == "cli" and step[1][:1] == ["webhook"] and isinstance(answer.get("out"), list):
        _no_event_ids(answer["out"])
    if step[0] == "admin" and step[2].startswith("/admin/accounts"):
        data = (answer.get("body") or {}).get("data")
        for row in data if isinstance(data, list) else [data]:
            if isinstance(row, dict) and row.get("id", 0) > SEEDED_ACCOUNTS:
                row.pop("api_key", None)
    if step[0] == "cli" and isinstance(answer.get("out"), (dict, list)):
        args, out = step[1], answer["out"]
        if args[:2] == ["account", "create"] and isinstance(out, dict):
            out.pop("api_key", None)
        if args[:2] == ["events", "tail"]:
            for event in out:
                if isinstance(event, dict):
                    event.pop("id", None)
        if args[:2] == ["outbox", "list"]:
            out = [row for row in out
                   if not (isinstance(row, dict) and row.get("event_name") == "invoice.issued")]
            for row in out:
                if isinstance(row, dict):
                    row.pop("id", None)
            answer["out"] = _sort_digest_rows(out)
    return answer


def describe(step: tuple) -> str:
    kind = step[0]
    if kind == "admin":
        return f"admin {step[1]} /v1{step[2]}" + (f" {json.dumps(step[3])}" if step[3] else "")
    if kind == "customer":
        return f"customer {step[1]}: {step[2]} /v1{step[3]}" + (
            f" {json.dumps(step[4])}" if step[4] else ""
        )
    if kind == "cli":
        return "plentiful " + " ".join(step[1])
    if kind == "webhook_file":
        return f"the webhook request in var/webhooks/{step[1]}/{step[2]}.json"
    if kind == "admin_text":
        return f"admin {step[1]} /v1{step[2]} (text)"
    return repr(step)
