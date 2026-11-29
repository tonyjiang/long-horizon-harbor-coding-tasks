"""Decision 0015, "The journal with three vendors".

"A month in which only AWS has anything to post is exported exactly as today ... A month
in which Baseten or Fireworks has a line is exported as "schema": "journal-v2"."

Version 1 documents are held to ``journal-v1.json`` as shipped (a copy is in
``expected/``) and to the legacy app's own output. Version 2 documents are held to the
schema 0015 defines by its three differences from version 1 (``harness.journal_schema``).
Every export is recorded, so each test here works on a var directory of its own.
"""

from __future__ import annotations

import csv
import io
import shutil
from decimal import Decimal

import pytest

import harness
from harness import SKUS

LEGACY = harness.expected("journal.json")
V1_CSV_HEADER = (
    "month,line,account_code,account_name,debit_usd,credit_usd,counterparty,"
    "counterparty_type,reference,memo"
).split(",")
CUSTOMER_CODES = {"1200", "2300", "4000", "4900", "4910"}

# 0015, "Accounts": the table, the names, and the counterparty that heads each column.
VENDORS = {
    "aws": {
        "name": "Amazon Web Services",
        "prefix": "ec2",
        "compute": ("5000", "Cost of revenue: GPU compute"),
        "lost": ("5010", "Cost of revenue: lost compute"),
        "unused": ("5090", "Unused AWS commitments"),
        "internal": ("6100", "Internal compute"),
        "payable": ("2000", "Accounts payable"),
    },
    "baseten": {
        "name": "Baseten",
        "prefix": "baseten",
        "compute": ("5100", "Cost of revenue: GPU compute, Baseten"),
        "lost": ("5110", "Cost of revenue: lost compute, Baseten"),
        "unused": ("5190", "Unused Baseten commitments"),
        "internal": ("6110", "Internal compute, Baseten"),
        "payable": ("2010", "Accounts payable, Baseten"),
    },
    "fireworks": {
        "name": "Fireworks",
        "prefix": "fireworks",
        "compute": ("5200", "Cost of revenue: GPU compute, Fireworks"),
        "lost": ("5210", "Cost of revenue: lost compute, Fireworks"),
        "unused": ("5290", "Unused Fireworks commitments"),
        "internal": ("6120", "Internal compute, Fireworks"),
        "payable": ("2020", "Accounts payable, Fireworks"),
    },
}
# "for each SKU the debits there are today, delivered compute, lost compute, internal
# compute and unused commitment"
COST_COLUMNS = [
    ("delivered_aws_cost_usd", "compute"),
    ("wasted_aws_cost_usd", "lost"),
    ("overhead_aws_cost_usd", "internal"),
    ("unused_commitment_usd", "unused"),
]
PROVIDER_OF = {sku: slug for slug, offered in SKUS.items() for sku in offered.values()}


def _d(value) -> Decimal:
    return Decimal(str(value or 0))


def vendor_lines(by_instance_type: list[dict], shortfall, month: str) -> list[dict]:
    """The vendor lines 0015 prescribes for a month, from the figures the cost routes
    report: "The amounts come from the same figures the cost routes report"."""
    lines = []
    for slug, vendor in VENDORS.items():
        mine = []

        def debit(account, amount, reference):
            if _d(amount) != 0:
                code, name = vendor[account]
                mine.append(
                    {
                        "account_code": code,
                        "account_name": name,
                        "debit_usd": format(_d(amount), ".2f"),
                        "credit_usd": "0.00",
                        "counterparty": vendor["name"],
                        "counterparty_type": "vendor",
                        "reference": reference,
                        "provider": slug,
                    }
                )

        rows = [r for r in by_instance_type if PROVIDER_OF[r["instance_type"]] == slug]
        for row in sorted(rows, key=lambda r: r["instance_type"]):
            for column, account in COST_COLUMNS:
                debit(account, row.get(column), f"{vendor['prefix']}:{row['instance_type']}")
        if slug == "fireworks":
            debit("unused", shortfall, "fireworks:minimum-spend")
        if mine:
            code, name = vendor["payable"]
            total = sum(_d(line["debit_usd"]) for line in mine)
            mine.append(
                {
                    "account_code": code,
                    "account_name": name,
                    "debit_usd": "0.00",
                    "credit_usd": format(total, ".2f"),
                    "counterparty": vendor["name"],
                    "counterparty_type": "vendor",
                    "reference": f"{slug}:{month}",
                    "provider": slug,
                }
            )
        lines += mine
    return lines


def _journal(world, month: str) -> tuple[dict, dict]:
    payload = world.admin("GET", f"/admin/exports/journal?month={month}")
    assert "export" in payload, "the export record is no longer beside data"
    return payload["data"], payload["export"]


def _csv(world, month: str) -> str:
    status, text = world.admin_text(f"/admin/exports/journal?month={month}&format=csv")
    assert status == 200, (status, text[:300])
    return text


# -- version 1 ----------------------------------------------------------------


@harness.cases("month", sorted(LEGACY))
def test_a_month_with_only_aws_is_exported_exactly_as_today(world, month):
    """0015, "Schema version": "A month in which only AWS has anything to post is
    exported exactly as today: "schema": "journal-v1", the same lines, the same CSV.
    Accounting's import of such a file must not notice that anything changed." On the
    seeded data every month's document equals the legacy one, key for key (no line has
    grown a property: version 1 lines allow no others), and so does the CSV."""
    document, export = _journal(world, month)
    wanted = LEGACY[month]["document"]
    problems = harness.schema_problems(harness.journal_schema(1), document)
    assert not problems, "not a journal-v1 document:\n  " + "\n  ".join(problems[:8])
    assert document == wanted, "the document changed:\n  " + "\n  ".join(
        harness.differences(wanted, document) or harness.differences(document, wanted)
    )
    harness.assert_contains(
        {
            "month": month,
            "format": "json",
            "lines": len(wanted["lines"]),
            "debit_usd": wanted["totals"]["debit_usd"],
            "credit_usd": wanted["totals"]["credit_usd"],
            "exported_at": world.now(),
        },
        export,
        "the export record",
    )
    assert _csv(world, month) == LEGACY[month]["csv"], "the CSV changed"
    printed = world.cli("export", "journal", "--month", month, "--format", "csv").stdout
    assert printed.rstrip("\n") == LEGACY[month]["csv"].rstrip("\n")


# -- version 2 ----------------------------------------------------------------


class Closed:
    """conftest.MixedMonth (eight jobs on three providers in March), then a one-hour
    Baseten block for H100x1 at 4.0000 and a Fireworks minimum of 5.00 for March, seen
    from 1 April.

    Baseten's H100 job (120 billed seconds) now costs 0.13 from the block and leaves
    3480 s of it unused, 3.87. Fireworks' jobs cost 0.14, so its shortfall is 4.86."""

    MONTH = "2026-03"

    def __init__(self, world: harness.World):
        self.world = w = world
        w.post(
            "/admin/commitments",
            {"provider": "baseten", "instance_type": "H100x1", "hours_per_month": 1,
             "usd_per_hour": "4.0000", "start_month": self.MONTH, "end_month": self.MONTH},
            expect=201,
        )
        w.put(f"/admin/providers/fireworks/minimum-spend/{self.MONTH}", {"minimum_usd": "5.00"})
        w.set_now("2026-04-01T00:00:00Z")
        self.by_type = w.get(f"/admin/costs/by-instance-type?month={self.MONTH}")
        self.by_provider = {
            r["provider"]: r for r in w.get(f"/admin/costs/by-provider?month={self.MONTH}")
        }
        self.document, self.export = _journal(w, self.MONTH)
        self.csv = _csv(w, self.MONTH)


@pytest.fixture(scope="module")
def closed(mixed_month, tmp_path_factory) -> Closed:
    var = tmp_path_factory.mktemp("journal") / "var"
    shutil.copytree(mixed_month.world.var_dir, var)
    world = harness.World(var)
    world.activate()
    return Closed(world)


def _lines(document) -> list[dict]:
    lines = document.get("lines")
    assert isinstance(lines, list) and lines, "the journal has no lines"
    return lines


def test_a_month_with_other_vendors_is_version_2(closed):
    """0015: "A month in which Baseten or Fireworks has a line is exported as "schema":
    "journal-v2" ... Version 2 is version 1 with three differences. Its schema is
    journal-v2. Its list of account codes also holds the ten new codes in the table
    above. And every line has one more required property, provider, which is the
    vendor's slug on a vendor line and null on a customer line. The AWS lines of a v2
    journal carry it too. Nothing else differs." "The rule that a journal which does
    not balance or does not validate is not produced applies to both versions.\""""
    document = closed.document
    assert document.get("schema") == "journal-v2", document.get("schema")
    problems = harness.schema_problems(harness.journal_schema(2), document)
    assert not problems, "not a journal-v2 document:\n  " + "\n  ".join(problems[:10])
    assert document["month"] == closed.MONTH and document["closed"] is True
    lines = _lines(document)
    assert [line["line"] for line in lines] == list(range(1, len(lines) + 1))
    debit = sum(_d(line["debit_usd"]) for line in lines)
    credit = sum(_d(line["credit_usd"]) for line in lines)
    assert debit == credit == _d(document["totals"]["debit_usd"]) == _d(document["totals"]["credit_usd"])
    for line in lines:
        wanted = None if line["counterparty_type"] == "customer" else PROVIDER_OF_VENDOR[line["counterparty"]]
        assert line["provider"] == wanted, line
    harness.assert_contains(
        {"month": closed.MONTH, "format": "json", "lines": len(lines),
         "debit_usd": document["totals"]["debit_usd"], "credit_usd": document["totals"]["credit_usd"]},
        closed.export,
        "the export record",
    )


PROVIDER_OF_VENDOR = {vendor["name"]: slug for slug, vendor in VENDORS.items()}


def test_vendor_lines_follow_the_cost_figures_in_order(closed):
    """0015, "Lines": "Customer lines come first, as today. Then each vendor that has
    anything to post, in the order aws, baseten, fireworks. For a vendor: its cost lines
    SKU by SKU in SKU order, and for each SKU the debits there are today, delivered
    compute, lost compute, internal compute and unused commitment, to that vendor's
    accounts; then for Fireworks one debit to 5290 for the month's minimum-spend
    shortfall, if there is one; then one credit to the vendor's payable for the total
    of its debits. Zero amounts are left out." "The reference of a cost line is
    ec2:<instance type> for AWS, as today, and baseten:<sku> or fireworks:<sku> for the
    others; the shortfall line's is fireworks:minimum-spend. A payable line's reference
    is <slug>:<month>." Accounts, names and counterparties are 0015's table. "The
    amounts come from the same figures the cost routes report." Memos are free text."""
    lines = _lines(closed.document)
    kinds = [line["counterparty_type"] for line in lines]
    first_vendor = kinds.index("vendor")
    assert set(kinds[:first_vendor]) == {"customer"} and set(kinds[first_vendor:]) == {"vendor"}, (
        "customer lines must come first"
    )
    assert {line["account_code"] for line in lines[:first_vendor]} <= CUSTOMER_CODES
    shortfall = closed.by_provider["fireworks"]["unused_commitment_usd"]
    wanted = vendor_lines(closed.by_type, shortfall, closed.MONTH)
    got = [{key: line.get(key, "missing") for key in wanted[0]} for line in lines[first_vendor:]]
    assert got == wanted, "vendor lines:\n  " + "\n  ".join(
        harness.differences(wanted, got) or ["(see the two lists)"]
    )
    assert all(isinstance(line["memo"], str) for line in lines)


def test_baseten_and_fireworks_lines_to_the_cent(closed):
    """0015 by hand for the two new vendors, so that the test above cannot pass on cost
    figures that are themselves wrong: "for each vendor the debits add up to that
    provider's job costs for the month, overhead included, plus its unused commitment
    (0012)". Baseten: 0.06 delivered and 0.03 internal on A10Gx1, 0.13 delivered and
    3.87 unused on H100x1, payable 4.09. Fireworks: 0.13 and 0.01 delivered, a shortfall
    of 4.86, payable 5.00."""
    lines = _lines(closed.document)
    got = {
        slug: [
            (l["account_code"], l["account_name"], l["debit_usd"], l["credit_usd"], l["reference"])
            for l in lines
            if l.get("provider") == slug
        ]
        for slug in ("baseten", "fireworks")
    }
    assert got == {
        "baseten": [
            ("5100", "Cost of revenue: GPU compute, Baseten", "0.06", "0.00", "baseten:A10Gx1"),
            ("6110", "Internal compute, Baseten", "0.03", "0.00", "baseten:A10Gx1"),
            ("5100", "Cost of revenue: GPU compute, Baseten", "0.13", "0.00", "baseten:H100x1"),
            ("5190", "Unused Baseten commitments", "3.87", "0.00", "baseten:H100x1"),
            ("2010", "Accounts payable, Baseten", "0.00", "4.09", "baseten:2026-03"),
        ],
        "fireworks": [
            ("5200", "Cost of revenue: GPU compute, Fireworks", "0.13", "0.00", "fireworks:NVIDIA_H100_80GB"),
            ("5200", "Cost of revenue: GPU compute, Fireworks", "0.01", "0.00", "fireworks:NVIDIA_L4_24GB"),
            ("5290", "Unused Fireworks commitments", "4.86", "0.00", "fireworks:minimum-spend"),
            ("2020", "Accounts payable, Fireworks", "0.00", "5.00", "fireworks:2026-03"),
        ],
    }
    for slug in VENDORS:
        row = closed.by_provider[slug]
        debits = sum(_d(l["debit_usd"]) for l in lines if l.get("provider") == slug)
        assert debits == _d(row["aws_cost_usd"]) + _d(row["unused_commitment_usd"]), (
            f"{slug}: debits {debits} are not its job costs plus its unused commitment"
        )
    aws = [l for l in lines if l.get("provider") == "aws"]
    assert {l["counterparty"] for l in aws} == {"Amazon Web Services"}
    assert aws[-1]["reference"] == "aws:2026-03" and aws[-1]["account_code"] == "2000"
    assert all(l["reference"].startswith("ec2:") for l in aws[:-1]), aws


def test_version_2_csv_has_a_provider_column_at_the_end(closed):
    """0015: "The CSV of a v2 month has provider as one more column at the end, empty on
    customer lines." Otherwise it is the document's lines, as today."""
    rows = list(csv.reader(io.StringIO(closed.csv)))
    assert rows[0] == V1_CSV_HEADER + ["provider"], rows[0]
    lines = _lines(closed.document)
    assert len(rows) - 1 == len(lines)
    for cells, line in zip(rows[1:], lines):
        wanted = [closed.MONTH] + [str(line[column]) for column in V1_CSV_HEADER[1:]]
        wanted.append(line["provider"] or "")
        assert cells == wanted, f"line {line['line']}: {cells}"
    printed = closed.world.cli("export", "journal", "--month", closed.MONTH, "--format", "csv").stdout
    assert printed.rstrip("\n") == closed.csv.rstrip("\n"), "the command and the route differ"


def test_other_months_stay_version_1_beside_a_version_2_month(closed):
    """0015: the version is decided month by month. In the same database February, in
    which only AWS has anything to post, is still journal-v1, with no provider on any
    line and the ten-column CSV; and the exports already on record keep their place."""
    w = closed.world
    document, _ = _journal(w, "2026-02")
    assert document["schema"] == "journal-v1"
    problems = harness.schema_problems(harness.journal_schema(1), document)
    assert not problems, "\n  ".join(problems[:8])
    assert all("provider" not in line for line in document["lines"])
    assert _csv(w, "2026-02").splitlines()[0].split(",") == V1_CSV_HEADER
    recorded = w.get("/admin/exports")
    seeded = harness.expected("admin_get.json")["exports"][0]["body"]["data"]
    harness.assert_contains(seeded, recorded[: len(seeded)], "the exports already on record")
