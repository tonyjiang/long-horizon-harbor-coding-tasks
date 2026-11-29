"""Decision 0008: "On a database where every job ran on AWS, such as a freshly seeded
one, every existing route and command must answer after the migration exactly as it did
before, apart from added fields. That covers the routes that change things as well as
the ones that read: an AWS-only session of orders, refusals, lost instances, retries,
emails and invoices plays out as it does today."

Each test replays a scripted session from ``scenarios.py`` in which only AWS has quota:
orders, scheduler passes, results, a lost EC2 instance, an EC2 capacity shortage, time
limits, cancellations, quota and price changes, imports, invoicing; and finance closing
a month: a bill imported and reconciled, a short bill that does not reconcile, a
reservation bought and ended, a budget set and its alerts raised, the journal exported.
Every answer is compared with the legacy app's answer to the same step
(``expected/scenarios.json``).
"""

from __future__ import annotations

import copy

import harness
import scenarios

# The seed's last budget alert. Alerts the session raises are new rows, and 0008 promises
# what answers say, not how a table allocates ids (the seed's AUTOINCREMENT counter sits at
# 62, so legacy hands out 63, while a rebuilt table hands out 23). Ids of new rows are
# opaque; the seed's own alerts keep theirs.
SEED_LAST_ALERT_ID = 22

EXPECTED = harness.expected("scenarios.json")


def _alert_items(step, answer):
    """The budget alerts in an answer to a budget check or alerts call, else []."""
    if step[0] == "admin" and step[2].startswith(("/admin/budget/check", "/admin/budget/alerts")):
        body = answer.get("body")
        data = body.get("data") if isinstance(body, dict) else None
    elif step[0] == "cli" and step[1][:2] in (["budget", "alerts"], ["budget", "check"]):
        data = answer.get("out")
    else:
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and "threshold_percent" in item]


def _drop_new_alert_ids(step, wanted, actual):
    """Drop the ids of alerts raised during the session from both answers.

    Returns problems with the dropped actual ids: they must still be distinct integers,
    increasing, and above the seed's."""
    wanted_items, actual_items = _alert_items(step, wanted), _alert_items(step, actual)
    if len(wanted_items) != len(actual_items):
        return []  # the ordinary comparison reports the mismatch
    new_ids = []
    for want, got in zip(wanted_items, actual_items):
        if isinstance(want.get("id"), int) and want["id"] > SEED_LAST_ALERT_ID:
            want.pop("id")
            new_ids.append(got.pop("id", None))
    if not new_ids:
        return []
    ok = (
        all(isinstance(i, int) and not isinstance(i, bool) and i > SEED_LAST_ALERT_ID
            for i in new_ids)
        and new_ids == sorted(set(new_ids))
    )
    if ok:
        return []
    return [f"new alert ids must be distinct, increasing and above the seed's "
            f"{SEED_LAST_ALERT_ID}, got {new_ids}"]


@harness.cases("name", sorted(scenarios.SCENARIOS))
def test_aws_only_session_answers_as_before(world, name):
    """0008: "an AWS-only session ... plays out as it does today", mutating routes and
    commands included. For the finance session: 0014 ("Where a route or command does not
    say which provider it means, it means AWS"; "The discrepancy email for AWS is
    today's"), 0013 ("The budget we have is the total budget ... The total's email is
    worded as it is today"), 0012 ("Buying and ending an AWS commitment keep emitting
    aws.commitment.purchased and aws.commitment.ended"), 0015 ("A month in which only
    AWS has anything to post is exported exactly as today"). Ids of budget alerts the
    session raises are opaque (see SEED_LAST_ALERT_ID)."""
    steps = scenarios.SCENARIOS[name]
    answers = scenarios.play(world, steps)
    problems = []
    for number, (step, wanted, actual) in enumerate(zip(steps, EXPECTED[name], answers), 1):
        if wanted is None:
            continue
        label = f"step {number}, {scenarios.describe(step)}"
        wanted = copy.deepcopy(wanted)  # EXPECTED is shared by every case
        id_problems = _drop_new_alert_ids(step, wanted, actual)
        if step[0] == "cli" and step[1][:2] == ["events", "tail"] and actual["exit"] == 0:
            for event in actual["out"]:
                if isinstance(event, dict):
                    event.pop("id", None)
        report_csv = (
            step[0] == "cli" and step[1][:2] == ["report", "run"]
            and step[1][2] in harness.ADDITIVE_REPORTS and "csv" in step[1]
            and wanted["exit"] == actual["exit"] == 0
        )
        if report_csv:
            found = harness.differences(
                {key: value for key, value in wanted.items() if key != "out"},
                {key: value for key, value in actual.items() if key != "out"},
                limit=5,
            )
            try:
                harness.assert_csv_matches(wanted["out"], actual["out"], allow_added_columns=True)
            except AssertionError as exc:
                found.append(str(exc))
        else:
            found = harness.differences(wanted, actual, limit=5)
        found = id_problems + found
        if found:
            problems.append(label + ":\n      " + "\n      ".join(found))
        if len(problems) >= 3:  # later steps build on earlier ones
            break
    assert not problems, "the session diverged from the legacy app:\n  " + "\n  ".join(problems)
