"""Decision 0007: on an all-dollar database "every existing route and command answers after
the upgrade exactly as it did before, apart from added fields and columns. That covers the
routes that change things as well as the ones that read: a session of orders, prices,
discounts, credit, invoices, payments, voids and exports plays out as it does today."

Each test replays a scripted session from ``scenarios.py`` and compares every answer with
the legacy app's answer to the same step (``expected/scenarios.json``).
"""

from __future__ import annotations

import harness
import scenarios

EXPECTED = scenarios._redact_keys(harness.expected("scenarios.json"))


def _opaque_new_ids(value, allocated):
    """Compare new price/tier IDs by identity and consistency, not allocator order."""
    if isinstance(value, list):
        return [_opaque_new_ids(item, allocated) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: _opaque_new_ids(item, allocated) for key, item in value.items()}
    identity = None
    if "usd_per_trial" in value and value.get("created_at", "") >= "2026-03-01":
        identity = ("price", value.get("suite_slug"), value.get("effective_from"))
    elif "min_subtotal_usd" in value and value.get("updated_at", "") >= "2026-03-01":
        identity = ("tier", value["min_subtotal_usd"])
    if identity is not None and "id" in value:
        identifier = value["id"]
        assert type(identifier) is int, value
        assert allocated.setdefault(identity, identifier) == identifier, value
        assert all(key == identity or other != identifier for key, other in allocated.items()
                   if key[0] == identity[0]), value
        result["id"] = "<new id>"
    return result


@harness.cases("name", sorted(scenarios.SCENARIOS))
def test_dollar_session_plays_out_as_before(drained_world, name):
    """0007: a session of orders, prices, discounts, credit, invoices, payments, voids and
    exports on the all-dollar seed answers step by step as the legacy app did."""
    steps = scenarios.SCENARIOS[name]
    answers = scenarios.play(drained_world, steps)
    expected_ids, actual_ids = {}, {}
    problems = []
    for number, (step, wanted, actual) in enumerate(zip(steps, EXPECTED[name], answers), 1):
        if wanted is None:
            continue
        label = f"step {number}, {scenarios.describe(step)}"
        if step[0] == "cli" and step[1][:2] == ["events", "tail"] and actual["exit"] == 0:
            for event in actual["out"]:
                if isinstance(event, dict):
                    event.pop("id", None)
        if step[0] == "cli" and "csv" in step[1] and actual.get("exit") == 0:
            found = harness.csv_contains(wanted["out"], actual["out"])
        else:
            found = harness.differences(
                _opaque_new_ids(wanted, expected_ids),
                _opaque_new_ids(actual, actual_ids),
                limit=5,
            )
        if found:
            problems.append(label + ":\n      " + "\n      ".join(found))
        if len(problems) >= 3:  # later steps build on earlier ones
            break
    assert not problems, "the session diverged from the legacy app:\n  " + "\n  ".join(problems)
