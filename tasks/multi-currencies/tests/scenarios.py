"""Scripted dollar-only sessions on the seeded data.

``tools/make_expected.py`` plays each script against the legacy app and keeps
every answer in ``expected/scenarios.json``; ``test_frozen_flows.py`` plays
them against the migrated app and compares answer by answer (containment:
added fields are allowed).

Every script starts from the upgraded seed with every open evaluation
cancelled through the existing admin routes (``World.drain``), so the
evaluations it orders are numbered from 338.

A step is a tuple:

    ("admin", METHOD, path, body)                  an admin API call
    ("customer", account_id, METHOD, path, body)   a customer API call
    ("cli", [args...])                             the plentiful command; "{var}" is the var dir
    ("clock", "YYYY-MM-DDTHH:MM:SSZ")              set the pinned clock
    ("write", filename, text)                      write a file into the var dir
    ("results", evaluation_id, passed)             report every running job of the evaluation
"""

from __future__ import annotations

import json

from harness import HALCYON, MERIDIAN, World

QUINCE = 6  # Quillfeather
KESTREL = 7  # suspended


def _order(account, suite, trials, model="frozen-model"):
    return ("customer", account, "POST", "/evaluations",
            {"suite": suite, "model_name": model, "trials": trials, "priority": 5})


SCENARIOS: dict[str, list[tuple]] = {
    # A month of dollar billing through the API: prices, discounts, credit, orders,
    # delivery, the billing run, issue, pay, void, re-run, receivables, journal.
    "api_billing_month": [
        ("clock", "2026-03-02T09:00:00Z"),
        ("admin", "PUT", "/admin/quota/a10g", {"quota": 30}),
        ("admin", "PUT", "/admin/quota/l4", {"quota": 30}),
        ("admin", "PUT", "/admin/quota/h100", {"quota": 30}),
        ("customer", MERIDIAN, "GET", "/account", None),
        ("customer", MERIDIAN, "GET", "/prices", None),
        ("customer", MERIDIAN, "POST", "/evaluations/quote",
         {"suite": "vision-quick", "trials": 120}),
        ("admin", "PUT", "/admin/suites/vision-quick/price",
         {"usd_per_trial": "4.25", "effective_from": "2026-03-02T08:00:00Z"}),
        ("admin", "GET", "/admin/suites/vision-quick/prices", None),
        ("admin", "GET", "/admin/prices", None),
        ("customer", MERIDIAN, "GET", "/prices", None),
        ("customer", MERIDIAN, "POST", "/evaluations/quote",
         {"suite": "vision-quick", "trials": 120}),
        ("admin", "PUT", "/admin/discounts", {"min_subtotal_usd": "1000.00", "percent": "2.50"}),
        ("admin", "GET", "/admin/discounts", None),
        ("admin", "POST", f"/admin/accounts/{MERIDIAN}/credits",
         {"amount_usd": "250.00", "kind": "promotional", "expires_at": "2026-12-31T23:59:59Z",
          "note": "frozen-flow goodwill"}),
        ("admin", "POST", f"/admin/accounts/{HALCYON}/credits",
         {"amount_usd": "100.00", "kind": "prepaid", "note": "PO 9999"}),
        ("admin", "POST", f"/admin/accounts/{QUINCE}/credits",
         {"amount_usd": "5000.00", "kind": "promotional"}),
        ("admin", "GET", "/admin/credits", None),
        ("customer", MERIDIAN, "GET", "/credits", None),
        _order(MERIDIAN, "vision-quick", 120),
        _order(MERIDIAN, "swe-long-horizon", 25),
        _order(HALCYON, "code-repair", 50),
        _order(QUINCE, "reasoning-xl", 10),
        ("customer", HALCYON, "POST", "/evaluations",
         {"suite": "doc-understanding", "model_name": "frozen-model", "trials": 20}),
        ("admin", "POST", "/admin/scheduler/tick", None),
        ("clock", "2026-03-02T09:40:00Z"),
        ("results", 338, 30),
        ("results", 339, 5),
        ("results", 340, 11),
        ("results", 341, 2),
        ("customer", MERIDIAN, "GET", "/charges/unbilled", None),
        ("customer", HALCYON, "GET", "/charges/unbilled", None),
        ("customer", MERIDIAN, "GET", "/evaluations/338", None),
        ("admin", "GET", "/admin/evaluations/339", None),
        ("clock", "2026-04-01T00:10:00Z"),
        ("admin", "POST", "/admin/invoices/run", {"month": "2026-03"}),
        ("admin", "GET", "/admin/invoices?status=draft&limit=200", None),
        ("admin", "GET", "/admin/invoices/31", None),
        ("admin", "GET", "/admin/invoices/32", None),
        ("admin", "GET", "/admin/invoices/33", None),
        ("customer", MERIDIAN, "GET", "/invoices", None),
        ("customer", MERIDIAN, "GET", "/credits", None),
        ("admin", "GET", f"/admin/accounts/{MERIDIAN}/credits", None),
        ("admin", "POST", "/admin/invoices/31/issue", None),
        ("admin", "POST", "/admin/invoices/32/issue", None),
        ("admin", "POST", "/admin/invoices/33/issue", None),
        ("admin", "GET", "/admin/receivables", None),
        ("clock", "2026-04-09T12:00:00Z"),
        ("admin", "POST", "/admin/invoices/31/pay", {"payment_reference": "WIRE-FROZEN-31"}),
        ("admin", "POST", "/admin/invoices/32/void", {"reason": "wrong PO"}),
        ("admin", "GET", f"/admin/accounts/{HALCYON}/credits", None),
        ("admin", "POST", "/admin/invoices/run", {"month": "2026-03", "account_id": HALCYON}),
        ("admin", "GET", "/admin/invoices?account_id=3&limit=200", None),
        ("customer", MERIDIAN, "GET", "/invoices/31", None),
        ("customer", HALCYON, "GET", "/invoices", None),
        ("customer", QUINCE, "GET", "/invoices/33", None),
        ("customer", QUINCE, "GET", "/credits", None),
        ("admin", "GET", "/admin/receivables", None),
        ("admin", "GET", "/admin/margin/by-account?month=2026-03", None),
        ("admin", "GET", "/admin/margin/by-suite?month=2026-03", None),
        ("admin", "GET", "/admin/margin/by-month", None),
        ("admin", "GET", "/admin/margin/by-evaluation?account_id=2", None),
        ("admin", "GET", "/admin/exports/journal?month=2026-03", None),
        ("admin", "GET", "/admin/exports", None),
        ("admin", "DELETE", "/admin/discounts/1000.00", None),
        ("admin", "DELETE", "/admin/discounts/1000.00", None),
        ("admin", "GET", "/admin/discounts", None),
        ("customer", MERIDIAN, "GET", "/events?limit=200", None),
    ],
    # The same kind of month from the command line.
    "cli_billing_month": [
        ("clock", "2026-03-03T09:00:00Z"),
        ("cli", ["quota", "set", "a10g", "30", "--format", "json"]),
        ("cli", ["quota", "set", "l4", "30", "--format", "json"]),
        ("cli", ["quota", "set", "h100", "30", "--format", "json"]),
        ("cli", ["price", "set", "code-repair", "6.40", "--from", "2026-03-03T08:00:00Z",
                 "--format", "json"]),
        ("cli", ["price", "list", "--format", "json"]),
        ("cli", ["price", "history", "code-repair", "--format", "json"]),
        ("cli", ["discount", "set", "2000.00", "3.00", "--format", "json"]),
        ("cli", ["discount", "list", "--format", "json"]),
        ("cli", ["credit", "grant", str(MERIDIAN), "75.50", "--kind", "prepaid", "--note",
                 "cli prepayment", "--format", "json"]),
        ("cli", ["credit", "grant", "4", "40.00", "--expires", "2026-03-20T00:00:00Z",
                 "--format", "json"]),
        ("cli", ["account", "create", "Frozen Labs", "ops@frozen.example", "--format", "json"]),
        ("cli", ["account", "list", "--format", "json"]),
        _order(MERIDIAN, "code-repair", 75),
        _order(4, "vision-quick", 80),
        _order(4, "agentic-browse", 16),
        _order(5, "swe-long-horizon", 30),
        ("cli", ["scheduler", "tick", "--format", "json"]),
        ("clock", "2026-03-03T10:00:00Z"),
        ("results", 338, 20),
        ("results", 339, 33),
        ("results", 340, 4),
        ("results", 341, 9),
        ("cli", ["credit", "balances", "--format", "json"]),
        ("cli", ["credit", "show", str(MERIDIAN), "--format", "json"]),
        ("clock", "2026-04-01T00:05:00Z"),
        ("cli", ["invoice", "run", "2026-03", "--format", "json"]),
        ("cli", ["invoice", "list", "--status", "draft", "--format", "json"]),
        ("cli", ["invoice", "show", "31", "--format", "json"]),
        ("cli", ["invoice", "show", "32", "--format", "json"]),
        ("cli", ["invoice", "issue", "31", "--format", "json"]),
        ("cli", ["invoice", "issue", "32", "--format", "json"]),
        ("cli", ["invoice", "issue", "33", "--format", "json"]),
        ("cli", ["invoice", "pay", "32", "--reference", "SEPA-ish 123", "--format", "json"]),
        ("cli", ["invoice", "void", "33", "--reason", "reissue", "--format", "json"]),
        ("cli", ["invoice", "run", "2026-03", "--account", "5", "--format", "json"]),
        ("cli", ["invoice", "receivables", "--format", "json"]),
        ("cli", ["credit", "ledger", str(MERIDIAN), "--format", "json"]),
        ("cli", ["credit", "ledger", "4", "--format", "json"]),
        ("cli", ["margin", "by-account", "2026-03", "--format", "json"]),
        ("cli", ["margin", "by-month", "--format", "json"]),
        ("cli", ["export", "journal", "--month", "2026-03", "--format", "csv"]),
        ("cli", ["export", "journal", "--month", "2026-03"]),
        ("cli", ["export", "list", "--format", "json"]),
        ("cli", ["discount", "remove", "2000.00", "--format", "json"]),
        ("cli", ["events", "tail", "--name", "invoice.issued", "-n", "3", "--format", "json"]),
        ("cli", ["events", "tail", "--name", "invoice.paid", "-n", "2", "--format", "json"]),
        ("cli", ["events", "tail", "--name", "invoice.voided", "-n", "1", "--format", "json"]),
        ("cli", ["events", "tail", "--name", "credit.granted", "-n", "3", "--format", "json"]),
        ("cli", ["outbox", "list", "--pending", "--limit", "1000", "--format", "json"]),
        ("cli", ["report", "run", "job_outcomes", "--format", "csv"]),
    ],
}


def _redact_keys(value):
    """API keys of accounts made during a session are random; leave them out."""
    if isinstance(value, dict):
        return {k: ("<api key>" if k == "api_key" else _redact_keys(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_keys(v) for v in value]
    return value


def play(world: World, steps: list[tuple]) -> list:
    """Run the steps and return one JSON-ready answer per step (None for set-up steps)."""
    return [_redact_keys(answer) for answer in _play(world, steps)]


def _play(world: World, steps: list[tuple]) -> list:
    answers = []
    for step in steps:
        kind = step[0]
        if kind == "admin":
            _, method, path, body = step
            status, payload = world.admin_raw(method, path, body)
            answers.append({"status": status, "body": payload})
        elif kind == "customer":
            _, account_id, method, path, body = step
            status, payload = world.customer_raw(account_id, method, path, body)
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
        elif kind == "clock":
            world.set_now(step[1])
            answers.append(None)
        elif kind == "write":
            (world.var_dir / step[1]).write_text(step[2])
            answers.append(None)
        elif kind == "results":
            _, evaluation_id, passed = step
            out = []
            for job in world.evaluation(evaluation_id)["jobs"]:
                if job["status"] == "running":
                    status, payload = world.admin_raw(
                        "POST", f"/admin/jobs/{job['id']}/result",
                        {"trials_passed": min(passed, 5)},
                    )
                    out.append({"status": status, "body": payload})
            answers.append(out)
        else:
            raise ValueError(f"unknown step: {step!r}")
    return answers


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
    return repr(step)
