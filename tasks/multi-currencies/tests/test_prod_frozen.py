"""What the upgrade must leave alone on production.

- Instruction: "A customer on a dollar account notices nothing."
- 0013, "Consequences": "Events and emails already in the database are left as they are
  ... The records of journals already exported are left too ... The upgrade sends no email
  and emits no event about any of this ... Costs do not change at all."
- 0008: "Budget and AWS reconciliation are about what we pay AWS, in dollars. They do not
  change."

Expected answers are the legacy app's on production (``expected/prod_*.json``). Where
0013, principle 4 says an evaluation on a -eur/-gbp suite "is shown that way from now on"
under its real suite, the legacy answer is read that way before comparing.
"""

from __future__ import annotations

from decimal import Decimal

import harness

TRUTH = harness.expected("truth.json")
FAKE = TRUTH["fake_suites"]
CUSTOMER = harness.expected("prod_customer_get.json")
ADMIN = harness.expected("prod_admin_get.json")
LOG = harness.expected("prod_log.json")
DOLLAR_ACCOUNTS = [a for a, v in TRUTH["accounts"].items() if v["cls"] == "usd"]


def _real(slug):
    return FAKE[slug]["real"] if slug in FAKE else slug


def _mapped(value):
    if isinstance(value, dict):
        return {k: (_real(v) if k in ("suite", "suite_slug", "slug") and isinstance(v, str)
                    else _mapped(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_mapped(v) for v in value]
    return value


def _without_fake_suites(body):
    """/v1/suites and /v1/prices as they would read with the -eur/-gbp suites gone."""
    rows = [r for r in body["data"]
            if r.get("slug") not in FAKE and r.get("suite") not in FAKE
            and r.get("suite_slug") not in FAKE]
    return {**body, "data": rows}


def _merge_by_suite(rows):
    """costs/by-suite with each -eur/-gbp suite's row folded into its real suite's: counts,
    seconds and dollar amounts add up."""
    merged: dict[str, dict] = {}
    for row in rows:
        slug = _real(row["suite_slug"])
        if slug not in merged:
            merged[slug] = {**row, "suite_slug": slug}
            continue
        target = merged[slug]
        for key, value in row.items():
            if key == "suite_slug":
                continue
            if isinstance(value, int) and not isinstance(value, bool):
                target[key] += value
            elif isinstance(value, str) and key.endswith("_usd"):
                target[key] = format(Decimal(target[key]) + Decimal(value), "f")
    return [merged[k] for k in sorted(merged)]


def _check(world, token, entries, transform=None) -> list[str]:
    problems = []
    for entry in entries:
        status, body = world.request(token, entry["method"], entry["path"], entry.get("send"))
        label = f"{entry['method']} /v1{entry['path']}"
        if status != entry["status"]:
            problems.append(f"{label}: status {status}, was {entry['status']}")
            continue
        wanted = transform(entry) if transform else entry["body"]
        for found in harness.differences(wanted, body, limit=4):
            problems.append(f"{label}: {found}")
    return problems


@harness.cases("account_id", DOLLAR_ACCOUNTS)
def test_dollar_customers_notice_nothing(prod, account_id):
    """Instruction: "A customer on a dollar account notices nothing." 0007: "A customer on a
    dollar account notices nothing." Every customer GET route (and quotes) of the accounts
    that have always been dollar accounts answers as before the upgrade, apart from added
    fields; /suites and /prices without the -eur/-gbp suites, which 0013 (principle 4)
    removes from every listing."""

    def transform(entry):
        if entry["path"] in ("/suites", "/prices") and entry["status"] == 200:
            return _without_fake_suites(entry["body"])
        return entry["body"]

    key = prod.keys()[int(account_id)]
    problems = _check(prod, key, CUSTOMER[account_id], transform)
    assert not problems, "\n  ".join(problems[:20])


@harness.cases("account_id", sorted(CUSTOMER, key=int))
def test_customer_events_are_left_as_they_are(prod, account_id):
    """0013: "Events and emails already in the database are left as they are, including
    events that name an -eur suite or quote a dollar figure for an invoice that was not in
    dollars." Every customer's /v1/events answers exactly as before."""
    key = prod.keys()[int(account_id)]
    entries = [e for e in CUSTOMER[account_id] if e["path"].startswith("/events")]
    problems = _check(prod, key, entries)
    assert not problems, "\n  ".join(problems[:20])


def test_event_log_is_left_as_it_is(prod):
    """0013: events already in the database are left as they are, and "the upgrade ...
    emits no event about any of this". The whole event log equals the legacy one."""
    events = prod.events(100000)
    want = LOG["events"]
    assert len(events) == len(want), f"{len(events)} events, there were {len(want)}"
    changed = [(w["id"], w, e) for w, e in zip(want, events) if harness.differences(w, e)]
    assert not changed, f"{len(changed)} events changed, e.g. {changed[:2]}"


def test_outbox_is_left_as_it_is(prod):
    """0013: "The upgrade sends no email." The outbox is exactly as before."""
    outbox = prod.outbox()
    want = LOG["outbox"]
    assert len(outbox) == len(want), f"{len(outbox)} emails, there were {len(want)}"
    assert not harness.differences(want, outbox), harness.differences(want, outbox)[:5]


def test_export_records_are_left_as_they_are(prod):
    """0013: "The records of journals already exported are left too." journal-v2.md: "The
    record gains a field schema ...; records made before the upgrade are journal-v1"."""
    entry = ADMIN["exports"][0]
    status, body = prod.admin_raw("GET", entry["path"])
    assert status == 200
    harness.assert_contains(entry["body"], body, "GET /v1/admin/exports")
    assert [r.get("schema") for r in body["data"]] == ["journal-v1"] * len(body["data"])


COST_GROUPS = sorted(g for g in ADMIN if g != "exports")


@harness.cases("group", COST_GROUPS)
def test_cost_side_is_unchanged(prod, group):
    """0013: "Costs do not change at all." 0008: "Budget and AWS reconciliation ... do not
    change." Jobs, usage, the fleet, AWS prices, job costs and their breakdowns,
    commitments, budgets, reconciliation and zone health answer as before, with the real
    suite in place of a -eur/-gbp one and costs/by-suite folded accordingly."""

    def transform(entry):
        body = _mapped(entry["body"])
        if "/admin/costs/by-suite" in entry["path"] and entry["status"] == 200:
            body = {**body, "data": _merge_by_suite(entry["body"]["data"])}
        return body

    problems = _check(prod, harness.ADMIN_TOKEN, ADMIN[group], transform)
    assert not problems, "\n  ".join(problems[:20])
