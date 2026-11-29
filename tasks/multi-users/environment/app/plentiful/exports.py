"""The monthly journal for accounting, as JSON and as CSV.

One journal per calendar month, built from the same figures ``finance`` and
``costs.breakdown`` report, with our fixed ledger account codes:

    1200  Accounts receivable            Dr  what each customer owes for the month
    2300  Customer prepayments           Dr  prepaid credit a customer's invoice drew on
    4000  Evaluation revenue             Cr  trial charges, per customer
    4900  Volume discounts               Dr  per customer
    4910  Promotional credit             Dr  per customer
    5000  Cost of revenue: GPU compute   Dr  jobs that delivered, per EC2 instance type
    5010  Cost of revenue: lost compute  Dr  evaluation jobs that delivered nothing
    5090  Unused AWS commitments         Dr  reserved hours nothing ran on
    6100  Internal compute               Dr  jobs that belong to no evaluation
    2000  Accounts payable               Cr  everything we owe Amazon Web Services

Every cost line is for the one vendor we buy GPU time from. Debits equal
credits, or the journal is not produced. The JSON form is checked against
``schemas/journal-v1.json`` before it leaves; the CSV has the same lines.

The CRM gets a contacts file per month in the same two forms: one entry per
account that existed by the month's end, with its primary contact, the
account owner, and what it ordered and was charged that month. The JSON form
is checked against ``schemas/contacts-v1.json``. Status, tier and contact are
as they stand when the file is made; the figures are the month's.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from decimal import Decimal

from . import clock, events, finance, money, periods, schemas
from .costs import breakdown, commitments
from .costs.errors import CostError
from .db import transaction

SCHEMA = "journal-v1"
ENTITY = "Plentiful.ai, Inc."
VENDOR = "Amazon Web Services"

ACCOUNTS = {
    "receivable": ("1200", "Accounts receivable"),
    "payable": ("2000", "Accounts payable"),
    "prepayments": ("2300", "Customer prepayments"),
    "revenue": ("4000", "Evaluation revenue"),
    "discounts": ("4900", "Volume discounts"),
    "promo_credit": ("4910", "Promotional credit"),
    "compute": ("5000", "Cost of revenue: GPU compute"),
    "lost_compute": ("5010", "Cost of revenue: lost compute"),
    "unused_commitment": ("5090", "Unused AWS commitments"),
    "internal_compute": ("6100", "Internal compute"),
}

# column of costs.breakdown.by_instance_type -> ledger account
COST_COLUMNS = {
    "delivered_aws_cost_usd": "compute",
    "wasted_aws_cost_usd": "lost_compute",
    "overhead_aws_cost_usd": "internal_compute",
    "unused_commitment_usd": "unused_commitment",
}

CSV_COLUMNS = [
    "month", "line", "account_code", "account_name", "debit_usd", "credit_usd",
    "counterparty", "counterparty_type", "reference", "memo",
]

FORMATS = ("json", "csv")

CONTACTS_SCHEMA = "contacts-v1"
CONTACT_COLUMNS = [
    "month", "account_id", "account_name", "status", "tier", "customer_since",
    "contact_email", "contact_role", "evaluations", "trials_charged", "charge_usd",
]


class ExportError(CostError):
    pass


class _Journal:
    def __init__(self):
        self.lines: list[dict] = []

    def post(self, account: str, side: str, amount, counterparty, kind, reference, memo) -> None:
        """Add a line. Zero amounts are left out; a negative one changes side."""
        amount = money.usd(amount or 0)
        if amount == 0:
            return
        if amount < 0:
            side, amount = ("credit" if side == "debit" else "debit"), -amount
        code, name = ACCOUNTS[account]
        self.lines.append(
            {
                "line": len(self.lines) + 1,
                "account_code": code,
                "account_name": name,
                "debit_usd": money.text(amount if side == "debit" else 0),
                "credit_usd": money.text(amount if side == "credit" else 0),
                "counterparty": counterparty,
                "counterparty_type": kind,
                "reference": reference,
                "memo": memo,
            }
        )

    def total(self, side: str) -> Decimal:
        return sum((Decimal(line[f"{side}_usd"]) for line in self.lines), Decimal(0))


def _prepaid_applied(conn, start: str) -> dict:
    """Prepaid credit each account's live invoice for the month drew on.

    TODO(ines): only the draw-down is posted. The prepayment arriving (bank
    against 2300) is still entered in the ledger by hand.
    """
    rows = conn.execute(
        """
        SELECT i.account_id, usd_neg(usd_sum(l.credit_usd)) AS applied_usd
          FROM credit_ledger l
          JOIN credit_grants g ON g.id = l.grant_id
          JOIN invoices i ON i.id = l.invoice_id
         WHERE g.kind = 'prepaid' AND i.status != 'void' AND i.period_start = ?
         GROUP BY i.account_id
        """,
        (start,),
    ).fetchall()
    return {row["account_id"]: Decimal(row["applied_usd"]) for row in rows}


def journal(conn, year: int, month: int) -> dict:
    """Build the month's journal. Raises ``ExportError`` if it does not balance."""
    start, end = periods.month_bounds(year, month)
    label = periods.label(start)
    book = _Journal()

    accounts = finance.by_account(conn, year, month)
    prepaid = _prepaid_applied(conn, start)
    for row in accounts:
        if not row["evaluations_charged"]:
            continue
        who, ref = row["account_name"], f"account:{row['account_id']}"
        book.post("revenue", "credit", row["charge_usd"], who, "customer", ref,
                  f"{row['trials_charged']} trials delivered in {label}")
        book.post("discounts", "debit", row["discount_usd"], who, "customer", ref,
                  "Volume discount")
        book.post("promo_credit", "debit", row["promo_credit_usd"], who, "customer", ref,
                  "Promotional credit applied")
        drawn = prepaid.get(row["account_id"], Decimal(0))
        book.post("prepayments", "debit", drawn, who, "customer", ref, "Prepaid credit applied")
        book.post("receivable", "debit", row["revenue_usd"] - drawn, who, "customer", ref,
                  f"Net of discount and credit, {label}")

    payable = Decimal(0)
    for row in breakdown.by_instance_type(conn, year, month):
        ref = f"ec2:{row['instance_type']}"
        for column, account in COST_COLUMNS.items():
            amount = row.get(column) or Decimal(0)
            payable += amount
            book.post(account, "debit", amount, VENDOR, "vendor", ref,
                      f"{ACCOUNTS[account][1]}, {row['instance_type']}, {label}")
    book.post("payable", "credit", payable, VENDOR, "vendor", f"aws:{label}",
              f"EC2 usage and commitments, {label}")

    debit, credit = book.total("debit"), book.total("credit")
    if debit != credit:
        raise ExportError(f"the {label} journal does not balance: {debit} debit, {credit} credit")
    document = {
        "schema": SCHEMA,
        "entity": ENTITY,
        "month": label,
        "currency": "USD",
        "closed": clock.now_iso() >= end,
        "generated_at": clock.now_iso(),
        "lines": book.lines,
        "totals": {"debit_usd": money.text(debit), "credit_usd": money.text(credit)},
    }
    problems = schemas.validate(SCHEMA, document)
    if problems:
        raise ExportError(f"the {label} journal breaks {SCHEMA}: {problems[0]}")
    return document


def to_json(document: dict) -> str:
    return json.dumps(document, indent=2) + "\n"


def to_csv(document: dict) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for line in document["lines"]:
        writer.writerow([document["month"], *(line[column] for column in CSV_COLUMNS[1:])])
    return out.getvalue()


RENDERERS = {"json": "to_json", "csv": "to_csv"}


def render(document: dict, fmt: str = "json") -> str:
    if fmt not in RENDERERS:
        raise ExportError(f"unknown journal format {fmt!r}; use one of {', '.join(FORMATS)}")
    return globals()[RENDERERS[fmt]](document)


def export_journal(conn, year: int, month: int, fmt: str = "json") -> tuple[str, dict]:
    """Render the month's journal and record that it was handed over.

    Returns ``(text, record)``; the record is the new ``journal_exports`` row.
    """
    document = journal(conn, year, month)
    text = render(document, fmt)
    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO journal_exports (month, format, lines, debit_usd, credit_usd, sha256,"
            " exported_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                document["month"],
                fmt,
                len(document["lines"]),
                document["totals"]["debit_usd"],
                document["totals"]["credit_usd"],
                hashlib.sha256(text.encode()).hexdigest(),
                clock.now_iso(),
            ),
        )
        events.emit(
            conn,
            "export.journal",
            {"month": document["month"], "format": fmt, "lines": len(document["lines"])},
        )
    row = conn.execute("SELECT * FROM journal_exports WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return text, money.record(row)


def history(conn, month: str | None = None) -> list[dict]:
    month = month and commitments.month_label(month)
    rows = conn.execute(
        "SELECT * FROM journal_exports WHERE (?1 IS NULL OR month = ?1) ORDER BY id", (month,)
    ).fetchall()
    return money.records(rows)


# -- contacts for the CRM ------------------------------------------------------


def contacts(conn, year: int, month: int) -> dict:
    """The month's contacts document. Raises ``ExportError`` if it breaks the schema."""
    start, end = periods.month_bounds(year, month)
    label = periods.label(start)
    money.register(conn)
    ordered = {
        row["account_id"]: row["evaluations"]
        for row in conn.execute(
            "SELECT account_id, COUNT(*) AS evaluations FROM evaluations"
            " WHERE submitted_at >= ? AND submitted_at < ? GROUP BY account_id",
            (start, end),
        )
    }
    # Charged in the month the shard finished, as finance and the invoices count them.
    charged = {
        row["account_id"]: row
        for row in conn.execute(
            """
            SELECT e.account_id, SUM(tc.trials) AS trials, usd_sum(tc.charge_usd) AS charge_usd
              FROM trial_charges tc
              JOIN evaluation_shards s ON s.id = tc.shard_id
              JOIN evaluations e ON e.id = s.evaluation_id
             WHERE s.finished_at >= ? AND s.finished_at < ?
             GROUP BY e.account_id
            """,
            (start, end),
        )
    }
    entries = []
    for account in conn.execute(
        "SELECT * FROM accounts WHERE created_at < ? ORDER BY id", (end,)
    ).fetchall():
        money_row = charged.get(account["id"])
        entries.append(
            {
                "account_id": account["id"],
                "account_name": account["name"],
                "status": account["status"],
                "tier": account["tier"],
                "customer_since": account["created_at"],
                "primary_contact": {"email": account["owner_email"], "role": "owner"},
                "evaluations": ordered.get(account["id"], 0),
                "trials_charged": money_row["trials"] if money_row else 0,
                "charge_usd": money_row["charge_usd"] if money_row else "0.00",
            }
        )
    document = {
        "schema": CONTACTS_SCHEMA,
        "entity": ENTITY,
        "month": label,
        "closed": clock.now_iso() >= end,
        "generated_at": clock.now_iso(),
        "accounts": entries,
    }
    problems = schemas.validate(CONTACTS_SCHEMA, document)
    if problems:
        raise ExportError(f"the {label} contacts break {CONTACTS_SCHEMA}: {problems[0]}")
    return document


def contacts_csv(document: dict) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(CONTACT_COLUMNS)
    for entry in document["accounts"]:
        contact = entry["primary_contact"]
        writer.writerow(
            [
                document["month"], entry["account_id"], entry["account_name"], entry["status"],
                entry["tier"], entry["customer_since"], contact["email"], contact["role"],
                entry["evaluations"], entry["trials_charged"], entry["charge_usd"],
            ]
        )
    return out.getvalue()


CONTACT_RENDERERS = {"json": "to_json", "csv": "contacts_csv"}


def export_contacts(conn, year: int, month: int, fmt: str = "json") -> tuple[str, dict]:
    """Render the month's contacts and record that the CRM was given them.

    Returns ``(text, record)``; the record is the new ``contact_exports`` row.
    """
    if fmt not in CONTACT_RENDERERS:
        raise ExportError(f"unknown contacts format {fmt!r}; use one of {', '.join(FORMATS)}")
    document = contacts(conn, year, month)
    text = globals()[CONTACT_RENDERERS[fmt]](document)
    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO contact_exports (month, format, accounts, sha256, exported_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                document["month"],
                fmt,
                len(document["accounts"]),
                hashlib.sha256(text.encode()).hexdigest(),
                clock.now_iso(),
            ),
        )
        events.emit(
            conn,
            "export.contacts",
            {"month": document["month"], "format": fmt, "accounts": len(document["accounts"])},
        )
    row = conn.execute("SELECT * FROM contact_exports WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return text, dict(row)


def contact_history(conn, month: str | None = None) -> list[dict]:
    month = month and commitments.month_label(month)
    rows = conn.execute(
        "SELECT * FROM contact_exports WHERE (?1 IS NULL OR month = ?1) ORDER BY id", (month,)
    ).fetchall()
    return [dict(row) for row in rows]
