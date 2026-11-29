"""Requirement 1 (frozen surface, seeded data). Decision 0006: "On a database where every
account has one owner and one key, such as a freshly seeded one, every existing route and
command answers after the upgrade exactly as it did before, apart from added fields".
Instruction: "every existing route and command keeps working, with every field and column
it has today, under the same name."

The expected answers are the legacy app's, kept in ``expected/`` by
``tools/make_expected.py``. An answer matches when it contains the expected one: the same
values under every expected key, lists of the same length in the same order; extra keys
are allowed. Reports rendered as CSV must be identical, because their columns are fixed.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

import harness

ADMIN = harness.expected("admin_get.json")
CUSTOMER = harness.expected("customer_get.json")
CLI = harness.expected("cli.json")
REPORTS_CSV = harness.expected("reports_csv.json")


def _family(command: str) -> str:
    words = command.split()
    return " ".join(words[:2]) if words[0] in ("events", "outbox") else words[0]


CLI_FAMILIES = sorted({_family(command) for command in CLI})


def _check_entries(world, token_for, entries, who: str) -> None:
    problems = []
    for entry in entries:
        status, body = world.request(
            token_for(entry), entry["method"], entry["path"], entry.get("send")
        )
        label = f"{who} {entry['method']} /v1{entry['path']}"
        if status != entry["status"]:
            problems.append(f"{label}: status {status}, was {entry['status']}")
            continue
        for found in harness.differences(entry["body"], body, limit=4):
            problems.append(f"{label}: {found}")
        if len(problems) > 25:
            break
    assert not problems, "answers changed:\n  " + "\n  ".join(problems[:25])


@pytest.fixture(scope="module")
def cli_answers(shared_world) -> dict:
    """Every snapshotted read-only command, run once (four at a time)."""

    def run(command: str):
        return command, shared_world.cli(*command.split(), "--format", "json", check=False)

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(run, CLI))


def test_req001_upgrade_adds_migrations_after_the_last_existing_one(shared_world):
    """Requirement 1 / instruction: "Schema and data changes ship as new migration files
    after the last existing one, applied by `plentiful db upgrade`"."""
    rows = shared_world.cli_json("db", "status")
    legacy = [row["version"] for row in CLI["db status"]]
    assert [row["version"] for row in rows[: len(legacy)]] == legacy, (
        "the existing migrations changed"
    )
    added = rows[len(legacy):]
    assert added, "`plentiful db upgrade` applied no migration after " + legacy[-1]
    assert all(row["version"] > legacy[-1] for row in added), added
    assert all(row["state"] == "applied" for row in rows), rows


def test_req001_upgrade_twice_has_nothing_left_to_apply(shared_world):
    """Requirement 1, frozen CLI: a second `plentiful db upgrade` has nothing to apply, as
    today."""
    proc = shared_world.cli("db", "upgrade")
    assert proc.stdout.strip() == "nothing to apply"


@harness.cases("group", sorted(ADMIN))
def test_req001_admin_get_routes_answer_as_before(shared_world, group):
    """Requirement 1. 0006: "every existing route and command answers after the upgrade
    exactly as it did before, apart from added fields" - every existing /v1/admin GET
    route on the seeded data. This also holds requirements 3, 4 and 5 on seeded data:
    `owner_email` and `api_key` read as they did, because the one member is the owner."""
    _check_entries(shared_world, lambda entry: harness.ADMIN_TOKEN, ADMIN[group], "admin")


@harness.cases("account_id", sorted(CUSTOMER, key=int))
def test_req001_customer_routes_answer_as_before(shared_world, account_id):
    """Requirement 1. 0006: "A key that worked yesterday works today ... The account's key
    is its owner's key and may do everything." Every customer GET route (and quotes) for
    each seeded account with its own key, including the suspended one (403)."""
    key = shared_world.account_key(int(account_id))
    _check_entries(
        shared_world, lambda entry: key, CUSTOMER[account_id], f"account {account_id}:"
    )


@harness.cases("family", CLI_FAMILIES)
def test_req001_cli_commands_answer_as_before(cli_answers, family):
    """Requirement 1. 0006: "every existing route and command answers after the upgrade
    exactly as it did before, apart from added fields" - read-only
    `plentiful ... --format json` commands on the seeded data. (The event log and the
    outbox are among them: the upgrade of a seeded database adds nothing to either.)"""
    problems = []
    for command, wanted in CLI.items():
        if _family(command) != family:
            continue
        proc = cli_answers[command]
        label = f"plentiful {command} --format json"
        if proc.returncode != 0:
            problems.append(f"{label}: exit {proc.returncode}: {proc.stderr.strip()[-300:]}")
            continue
        try:
            actual = json.loads(proc.stdout)
        except ValueError:
            problems.append(f"{label}: did not print JSON")
            continue
        if command == "report list":
            # Reports may be added; titles are prose. Names and parameters are the interface.
            listed = {row.get("name"): row for row in actual}
            for row in wanted:
                if row["name"] not in listed:
                    problems.append(f"{label}: report {row['name']} is no longer listed")
                elif listed[row["name"]].get("params") != row["params"]:
                    problems.append(f"{label}: parameters of {row['name']} changed")
            continue
        if command == "db status":
            actual = actual[: len(wanted)]  # migrations are added after the existing ones
        for found in harness.differences(wanted, actual, limit=4):
            problems.append(f"{label}: {found}")
    assert not problems, "answers changed:\n  " + "\n  ".join(problems[:25])


@harness.cases(
    "command",
    sorted(REPORTS_CSV),
    ids=[c.replace("report run ", "").replace(" --format csv", "") for c in sorted(REPORTS_CSV)],
)
def test_req001_reports_keep_their_columns_and_figures(shared_world, command):
    """Requirement 1. 0006: "with every field and column it has today, under the same
    name": each existing report as CSV on the seeded data is identical to before."""
    proc = shared_world.cli(*command.split())
    wanted = REPORTS_CSV[command].splitlines()
    actual = proc.stdout.splitlines()
    assert actual[:1] == wanted[:1], f"columns changed: {actual[:1]} was {wanted[:1]}"
    changed = [
        f"line {n}: {a!r} was {w!r}"
        for n, (w, a) in enumerate(zip(wanted, actual), start=1)
        if w != a
    ]
    assert len(actual) == len(wanted) and not changed, (
        f"`plentiful {command}` changed ({len(actual)} lines, was {len(wanted)}):\n  "
        + "\n  ".join(changed[:10])
    )
