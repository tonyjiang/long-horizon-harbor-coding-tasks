"""Decision 0008: "Every existing route and command keeps working, with every field and
column it has today, under the same name. Fields and columns may be added." "On a
database where every job ran on AWS, such as a freshly seeded one, every existing route
and command must answer after the migration exactly as it did before, apart from added
fields."

That includes the routes, commands and reports of the newer subsystems. The records
about them say the same of an all-AWS database: 0012 ("Every commitment in the database
today is AWS's"; "A freshly seeded database gets none of this"), 0013 ("On a database
where every job ran on AWS and no provider has a budget, the budget behaves exactly as
it did"), 0014 ("Where a route or command does not say which provider it means, it
means AWS, so everything that exists keeps working as it is"), 0016 ("with the figures
they would show today"), and admin-finance.md ("a request that does not name a provider
gets what it got before").

The expected answers are the legacy app's, kept in ``expected/`` by
``tools/make_expected.py``. An answer matches when it contains the expected one: the same
values under every expected key, lists of the same length in the same order; extra keys
are allowed. CSV reports preserve their existing columns and values. Added columns
are allowed by 0008 unless a later rule fixes the report's shape. Export files keep
their specified schemas.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

import harness

ADMIN = harness.expected("admin_get.json")
CUSTOMER = harness.expected("customer_get.json")
CLI = harness.expected("cli.json")
REPORTS_CSV = harness.expected("reports_csv.json")


def _family(command: str) -> str:
    words = command.split()
    return " ".join(words[:3]) if words[0] == "report" and words[1] == "run" else words[0]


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
        if "text" in entry:  # a route that answers with a file, not JSON
            text = world.admin_text(entry["path"])[1]
            if text != entry["text"]:
                was, now = entry["text"].splitlines(), text.splitlines()
                first = next((n for n, (a, b) in enumerate(zip(was, now), 1) if a != b), None)
                problems.append(
                    f"{label}: the file changed ({len(now)} lines, was {len(was)}"
                    + (f"; line {first}: {now[first - 1]!r} was {was[first - 1]!r})" if first else ")")
                )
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
        proc = shared_world.cli(*command.split(), "--format", "json", check=False)
        return command, proc

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(run, CLI))


def test_new_migrations_come_after_the_last_existing_one(shared_world):
    """0007: "Both ship as new migration files after the last one in
    plentiful/migrations/ today, applied by plentiful db upgrade." The migrations the
    shipped database already carries are untouched, and every added one sorts after
    the last of them."""
    shipped = harness.legacy_migrations()
    applied = shared_world.migrations()
    assert applied[: len(shipped)] == shipped, (
        f"the existing migrations changed: {applied[: len(shipped)]}"
    )
    last = shipped[-1][0]
    assert len(applied) > len(shipped), f"`plentiful db upgrade` applied no migration after {last}"
    assert all(version > last for version, _ in applied[len(shipped):]), applied[len(shipped):]


def test_providers_table_holds_the_three_slugs(shared_world):
    """0007: "The database gets a providers table whose slug column holds aws, baseten
    and fireworks."""
    assert shared_world.provider_slugs() == ["aws", "baseten", "fireworks"]


def test_upgrade_is_idempotent(shared_world):
    """Frozen CLI: a second ``plentiful db upgrade`` has nothing left to apply."""
    proc = shared_world.cli("db", "upgrade")
    assert proc.stdout.strip() == "nothing to apply"


@harness.cases("group", sorted(ADMIN))
def test_admin_get_routes_answer_as_before(shared_world, group):
    """0008: "every existing route ... must answer after the migration exactly as it did
    before, apart from added fields": every existing /v1/admin GET route on the seeded
    data, the commitment, budget, reconciliation, export and zone-health routes among
    them (0012, 0013, 0014, 0016 say each stays as it is for an all-AWS database)."""
    _check_entries(shared_world, lambda entry: harness.ADMIN_TOKEN, ADMIN[group], "admin")


@harness.cases("account_id", sorted(CUSTOMER, key=int))
def test_customer_routes_answer_as_before(shared_world, account_id):
    """Frozen API: every customer GET route (and quotes) for each seeded account,
    including the suspended one."""
    key = shared_world.keys()[int(account_id)]
    _check_entries(
        shared_world, lambda entry: key, CUSTOMER[account_id], f"account {account_id}:"
    )


@harness.cases("family", CLI_FAMILIES)
def test_cli_commands_answer_as_before(cli_answers, family):
    """0008 and admin-finance.md, "Commands": "Existing commands keep their arguments and
    columns and mean what they meant when no provider is named." Read-only
    ``plentiful ... --format json`` commands, on the seeded data."""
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
            actual = harness.json.loads(proc.stdout)
        except ValueError:
            problems.append(f"{label}: did not print JSON")
            continue
        if command == "report list":
            # Titles are prose; the names and parameters are the interface.
            wanted = [{"name": r["name"], "params": r["params"]} for r in wanted]
        for found in harness.differences(wanted, actual, limit=4):
            problems.append(f"{label}: {found}")
    assert not problems, "answers changed:\n  " + "\n  ".join(problems[:25])


@harness.cases(
    "command",
    sorted(REPORTS_CSV),
    ids=[c.replace("report run ", "").replace(" --format csv", "") for c in sorted(REPORTS_CSV)],
)
def test_reports_keep_their_columns_and_figures(shared_world, command):
    """0008: job_outcomes, fleet_utilisation, capacity_headroom and queue_wait "cover all
    providers, with the same columns"; aws_spend stays "unchanged". 0012:
    commitment_utilisation has "one row per commitment and month as today" and
    job_cost_audit "reports no difference and no mismatched job" on a database in
    order. 0013: budget_burn keeps its name and shape. 0016: zone_health stays about
    EC2 zones "with the figures they would show today". 0014: "plentiful reconcile
    expected produce[s] the bill we expect from AWS, in AWS's format, and stay[s]
    that." Existing figures remain identical; 0008 permits added columns on the
    reports whose later rules do not fix their shape."""
    proc = shared_world.cli(*command.split())
    assert proc.returncode == 0, f"`plentiful {command}` failed: {proc.stderr[-500:]}"
    words = command.split()
    harness.assert_csv_matches(
        REPORTS_CSV[command], proc.stdout,
        allow_added_columns=words[:2] == ["report", "run"] and words[2] in harness.ADDITIVE_REPORTS,
    )
