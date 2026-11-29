"""Requirement 2 (frozen surface, write sessions on seeded data). Decision 0006: "a session
of orders, cancellations, results, suspensions, invoices and payments plays out as it does
today. The account's key is its owner's key and may do everything. There is one planned
difference: issuing an invoice now queues an email (0008), so the outbox gains rows it did
not have."

Each test replays a scripted session from ``scenarios.py``. Every answer is compared with
the legacy app's answer to the same step (``expected/scenarios.json``), by containment;
``scenarios.normalise`` drops the random `api_key` of a new account, the ids of events and
outbox rows, and the planned `invoice.issued` outbox rows.

The operator session also holds requirement 60. 0008: "**Operations.** Emails to
operations, about instances, quota, budget and reconciliation, are unchanged."
"""

from __future__ import annotations

import harness
import scenarios

EXPECTED = harness.expected("scenarios.json")


@harness.cases("name", sorted(scenarios.SCENARIOS))
def test_req002_session_plays_out_as_before(world, name):
    """Requirement 2. 0006: "a session of orders, cancellations, results, suspensions,
    invoices and payments plays out as it does today ... There is one planned difference:
    issuing an invoice now queues an email". (Requirement 60 for the operator session:
    "Emails to operations ... are unchanged"; requirement 54 for the customer session: "A
    customer who cancels their own evaluation is still not emailed about it.")"""
    steps = scenarios.SCENARIOS[name]
    answers = scenarios.play(world, steps)
    problems = []
    for number, (step, wanted, actual) in enumerate(zip(steps, EXPECTED[name], answers), 1):
        if wanted is None:
            continue
        found = harness.differences(wanted, actual, limit=5)
        if found:
            problems.append(
                f"step {number}, {scenarios.describe(step)}:\n      " + "\n      ".join(found)
            )
        if len(problems) >= 3:  # later steps build on earlier ones
            break
    assert not problems, "the session diverged from the legacy app:\n  " + "\n  ".join(problems)


def test_req002_the_only_new_outbox_rows_are_invoice_emails(world):
    """Requirement 2. 0006: "There is one planned difference: issuing an invoice now queues
    an email (0008), so the outbox gains rows it did not have." After the invoicing session
    the outbox holds the legacy rows plus one `invoice.issued` email per invoice issued
    (each seeded account has no billing contact, so its owner is the one recipient)."""
    steps = scenarios.SCENARIOS["invoicing_session"]
    scenarios.play(world, steps)
    rows = world.outbox()
    extra = [row for row in rows if row["event_name"] == "invoice.issued"]
    legacy_last = EXPECTED["invoicing_session"][-1]["out"]
    pending = [row for row in rows if row["sent_at"] is None
               and row["event_name"] != "invoice.issued"]
    assert len(pending) == len(legacy_last), (
        f"{len(pending)} pending emails other than invoice emails; the legacy app has"
        f" {len(legacy_last)}"
    )
    owners = {a["id"]: a["owner_email"] for a in world.accounts().values()}
    got = sorted((row["recipient"], row["subject"]) for row in extra)
    want = sorted([
        (owners[8], "Invoice INV-202602-000029 from Plentiful.ai"),
        (owners[6], "Invoice INV-202602-000027 from Plentiful.ai"),
        (owners[2], "Invoice INV-202603-000032 from Plentiful.ai"),
    ])
    assert got == want, f"invoice emails queued: {got}; expected {want}"
