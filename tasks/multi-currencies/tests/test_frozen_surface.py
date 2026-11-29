"""The frozen surface on the seeded, all-dollar data.

Decision 0007: "On a database where every account has always been a USD account, such as
a freshly seeded one, every existing route and command answers after the upgrade exactly
as it did before, apart from added fields and columns." Instruction: "The existing API
and CLI are frozen: every existing route and command keeps working, with every field and
column it has today, under the same name."

The expected answers are the legacy app's, kept in ``expected/`` by
``tools/make_expected.py``. An answer matches when it contains the expected one: the same
values under every expected key, lists of the same length in the same order; extra keys
are allowed (fields "may be added").
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

import harness

ADMIN = harness.expected("admin_get.json")
CUSTOMER = harness.expected("customer_get.json")
CLI = harness.expected("cli.json")
TABLES = harness.expected("cli_tables.json")
REPORTS_CSV = harness.expected("reports_csv.json")
JOURNALS = harness.expected("journals.json")
V1_SCHEMA = harness.expected("journal-v1.schema.json")


def _family(command: str) -> str:
    words = command.split()
    return " ".join(words[:2])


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


@harness.cases("group", sorted(ADMIN))
def test_admin_get_routes_answer_as_before(shared_world, group):
    """0007: on an all-dollar database every existing /v1/admin GET route answers as
    before, apart from added fields."""
    _check_entries(shared_world, lambda entry: harness.ADMIN_TOKEN, ADMIN[group], "admin")


@harness.cases("account_id", sorted(CUSTOMER, key=int))
def test_customer_routes_answer_as_before(shared_world, account_id):
    """0007: "A customer on a dollar account notices nothing." Every customer GET route
    (and quotes) for each seeded account, including the suspended one."""
    key = shared_world.keys()[int(account_id)]
    _check_entries(
        shared_world, lambda entry: key, CUSTOMER[account_id], f"account {account_id}:"
    )


@harness.cases("family", CLI_FAMILIES)
def test_cli_commands_answer_as_before(cli_answers, family):
    """0007: every existing command answers as before on an all-dollar database
    (``--format json``; added fields allowed)."""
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
            # A report is added (0008); the existing ones are still listed as they were.
            names = {r.get("name"): r for r in actual}
            for report in wanted:
                if report["name"] not in names:
                    problems.append(f"{label}: report {report['name']} is gone")
                elif names[report["name"]].get("params") != report["params"]:
                    problems.append(f"{label}: parameters of {report['name']} changed")
            continue
        for found in harness.differences(wanted, actual, limit=4):
            problems.append(f"{label}: {found}")
    assert not problems, "answers changed:\n  " + "\n  ".join(problems[:25])


TABLES_WITH_CURRENCY = sorted(TABLES)
# The blocks of `invoice show` that 0007 does not list (lines and evaluations).
_UNLISTED_HEADERS = ("POSITION", "EVALUATION_ID")


def _rows_block_problems(want_lines, got_lines, needs_currency: bool) -> list[str]:
    """A table of rows: every legacy line is a prefix of the new one (columns keep their
    widths when one is added at the end); the first added column is CURRENCY, holding USD."""
    if len(got_lines) != len(want_lines):
        return [f"{len(got_lines)} lines, was {len(want_lines)}"]
    problems = []
    for number, (want, got) in enumerate(zip(want_lines, got_lines)):
        if not got.startswith(want):
            problems.append(f"line {number + 1}: {got!r} was {want!r}")
            continue
        added = got[len(want):].split()
        if needs_currency:
            first = added[0] if added else None
            if first != ("CURRENCY" if number == 0 else "USD"):
                problems.append(f"line {number + 1}: no trailing currency column: {got!r}")
    return problems[:5]


def _record_block_problems(want_lines, got_lines) -> list[str]:
    """A record printed as key/value lines: every key keeps its value; currency is added."""
    def pairs(lines):
        out = {}
        for line in lines:
            key, _, value = line.partition(" ")
            out[key] = value.strip()
        return out

    want, got = pairs(want_lines), pairs(got_lines)
    problems = [f"{k}: {got.get(k)!r} was {v!r}" for k, v in want.items() if got.get(k) != v]
    if got.get("currency") != "USD":
        problems.append(f"currency is {got.get('currency')!r}, expected 'USD'")
    return problems


@harness.cases("command", TABLES_WITH_CURRENCY)
def test_cli_table_gains_currency_after_its_columns(shared_world, command):
    """0007, "The CLI": "Where a table gains a currency it is a column named currency,
    added after the columns the table has today; this applies to the tables of accounts,
    invoices (list and detail), credit grants, credit balances, ledger entries and
    receivables." On the seeded data every legacy line is still there with its cells, and
    the first column added is CURRENCY, holding USD."""
    out = shared_world.cli(*command.split()).stdout
    want_blocks = TABLES[command].rstrip("\n").split("\n\n")
    got_blocks = out.rstrip("\n").split("\n\n")
    assert len(got_blocks) == len(want_blocks), f"`plentiful {command}` printed:\n{out[:1500]}"
    problems = []
    for want, got in zip(want_blocks, got_blocks):
        want_lines, got_lines = want.splitlines(), got.splitlines()
        header = want_lines[0].split()[0]
        if header.isupper():
            problems += _rows_block_problems(
                want_lines, got_lines, needs_currency=header not in _UNLISTED_HEADERS
            )
        else:
            problems += _record_block_problems(want_lines, got_lines)
    assert not problems, f"`plentiful {command}`:\n  " + "\n  ".join(problems)


@harness.cases(
    "command",
    sorted(REPORTS_CSV),
    ids=[c.replace("report run ", "").replace(" --format csv", "") for c in sorted(REPORTS_CSV)],
)
def test_reports_answer_as_before(shared_world, command):
    """0007: the reports are in dollars and answer as before on an all-dollar database:
    the CSV of every existing report holds the legacy columns and rows."""
    proc = shared_world.cli(*command.split())
    problems = harness.csv_contains(REPORTS_CSV[command], proc.stdout)
    assert not problems, f"`plentiful {command}` changed:\n  " + "\n  ".join(problems)


@harness.cases("month", sorted(JOURNALS))
def test_default_journal_is_journal_v1_as_before(world, month):
    """0012: "Asked for a journal without saying which, the route and the command produce
    journal-v1 exactly as today, valid against the journal-v1 schema as it ships today."
    On the seeded data the route's document equals the legacy one (and validates against
    the shipped schema, which allows no added field) and the CSV is identical."""
    wanted = JOURNALS[month]
    status, body = world.admin_raw("GET", f"/admin/exports/journal?month={month}")
    assert status == wanted["status"], (status, body)
    if status != 200:
        return
    document = body["data"]
    assert document == wanted["json"]["data"], "the journal-v1 document changed"
    problems = harness.schema_problems(V1_SCHEMA, document)
    assert not problems, problems[:5]
    csv_text = world.cli("export", "journal", "--month", month, "--format", "csv").stdout
    assert csv_text == wanted["csv"], "the journal-v1 CSV changed"
