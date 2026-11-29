"""Reconciliation: AWS's monthly bill against our own books.

The bill arrives as CSV, a cut-down Cost and Usage export::

    line_type,instance_id,instance_type,zone,start,end,billed_seconds,rate,amount
    Usage,i-0f3a...,g5.xlarge,us-east-1a,2026-02-03T10:00:00Z,2026-02-03T12:00:00Z,7200,1.006000,2.012000
    CommitmentFee,,p5.4xlarge,,2026-02-01T00:00:00Z,2026-03-01T00:00:00Z,86400,4.300000,103.200000

- ``Usage``: one line per EC2 instance, in the bill of the month the instance
  stopped. ``rate`` is dollars per hour after any reservation, ``amount`` is
  what AWS charged for it, both to six places.
- ``CommitmentFee``: one line per reserved instance type. ``billed_seconds``
  are the reserved seconds nothing ran on, ``rate`` the reserved price.

``import_bill`` stores a month's bill whole or not at all. ``run`` works out,
instance by instance, what AWS should have billed (``expected_lines``, the
costing rule written a third time, on purpose independent of ``job_costs``)
and sorts every line into matched, missing on our side, missing on theirs or
drifted by more than a cent. It then compares the bill, booked to the cent per
job the way ``job_costs`` books it, with the month's job costs plus unused
commitment. A month is ``reconciled`` only when nothing is missing or drifted
and that difference is zero.
"""

from __future__ import annotations

import csv
import hashlib
import io
import random
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import clock, config, ec2_billing, events, money, periods
from .costs import aws_prices, commitments, job_costs
from .costs.errors import AwsPriceNotFound, CostError
from .db import transaction
from .imports import RowError
from .providers.aws import AZ_SUFFIXES, KNOWN_INSTANCE_TYPES

HEADER = [
    "line_type", "instance_id", "instance_type", "zone", "start", "end",
    "billed_seconds", "rate", "amount",
]
USAGE, FEE = "Usage", "CommitmentFee"

MATCHED = "matched"
MISSING_ON_OURS = "missing_on_ours"
MISSING_ON_THEIRS = "missing_on_theirs"
DRIFT = "drift"
ITEM_STATUSES = (MATCHED, MISSING_ON_OURS, MISSING_ON_THEIRS, DRIFT)

RECONCILED, DISCREPANCIES = "reconciled", "discrepancies"

# AWS and we may differ by rounding on one line; more than this is a finding.
TOLERANCE = Decimal("0.01")

# How many instance ids a discrepancy notice quotes.
EXAMPLES = 5

_INSTANCE_ID_RE = re.compile(r"^i-[0-9a-f]{17}$")


class ReconcileError(CostError):
    pass


class BillNotFound(ReconcileError):
    pass


class BillRejected(ReconcileError):
    """The file is not a bill we can store. ``errors`` lists every problem."""

    def __init__(self, errors: list[RowError]):
        super().__init__(
            f"{len(errors)} problem(s) in the bill; nothing was imported. First: {errors[0]}"
        )
        self.errors = errors


# -- reading a bill -----------------------------------------------------------


def _timestamp(text: str) -> str:
    try:
        return clock.iso(clock.parse(text))
    except ValueError:
        raise ValueError(f"not a UTC timestamp: {text!r}") from None


def _seconds(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise ValueError(f"not a whole number: {text!r}") from None
    if value < 0:
        raise ValueError("cannot be negative")
    return value


def _micro(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"not an amount: {text!r}") from None
    if not value.is_finite() or value < 0:
        raise ValueError(f"not an amount: {text!r}")
    return ec2_billing.micro(value)


def _zone(text: str) -> str:
    region = config.load().aws_region
    if text[:-1] != region or text[-1:] not in AZ_SUFFIXES:
        raise ValueError(f"not an availability zone of {region}: {text!r}")
    return text


def _instance_type(text: str) -> str:
    if text not in KNOWN_INSTANCE_TYPES:
        raise ValueError(f"unknown EC2 instance type: {text!r}")
    return text


def _instance_id(text: str) -> str:
    if not _INSTANCE_ID_RE.match(text):
        raise ValueError(f"not an EC2 instance id: {text!r}")
    return text


def _blank(text: str) -> None:
    if text:
        raise ValueError("must be empty on a CommitmentFee line")
    return None


# line type -> column -> parser
LINE_PARSERS = {
    USAGE: {
        "instance_id": _instance_id,
        "instance_type": _instance_type,
        "zone": _zone,
        "start": _timestamp,
        "end": _timestamp,
        "billed_seconds": _seconds,
        "rate": _micro,
        "amount": _micro,
    },
    FEE: {
        "instance_id": _blank,
        "instance_type": _instance_type,
        "zone": _blank,
        "start": _timestamp,
        "end": _timestamp,
        "billed_seconds": _seconds,
        "rate": _micro,
        "amount": _micro,
    },
}


def parse_bill(text: str, month: str | None = None) -> tuple[str, list[dict]]:
    """Check a bill and return ``(month, lines)``. Raises ``BillRejected``."""
    reader = csv.reader(io.StringIO(text))
    header = [cell.strip().lower() for cell in next(reader, [])]
    if header != HEADER:
        raise BillRejected([RowError(1, None, f"the header must be {','.join(HEADER)}")])

    lines, errors, seen = [], [], {}
    for cells in reader:
        number = reader.line_num
        cells = [cell.strip() for cell in cells]
        if not any(cells):
            continue
        if len(cells) != len(HEADER):
            errors.append(RowError(number, None, f"expected {len(HEADER)} cells, got {len(cells)}"))
            continue
        raw = dict(zip(HEADER, cells))
        parsers = LINE_PARSERS.get(raw["line_type"])
        if parsers is None:
            errors.append(RowError(number, "line_type", f"unknown line type {raw['line_type']!r}"))
            continue
        line, bad = {"line_no": number, "line_type": raw["line_type"]}, False
        for column, parser in parsers.items():
            try:
                line[column] = parser(raw[column])
            except ValueError as exc:
                errors.append(RowError(number, column, str(exc)))
                bad = True
        if bad:
            continue
        if line["end"] < line["start"]:
            errors.append(RowError(number, "end", "is before start"))
            continue
        if line["line_type"] == USAGE and line["billed_seconds"] < ec2_billing.MINIMUM_SECONDS:
            errors.append(RowError(number, "billed_seconds", "EC2 bills at least 60 seconds"))
            continue
        key = line["instance_id"] or (FEE, line["instance_type"])
        if key in seen:
            errors.append(RowError(number, None, f"repeats line {seen[key]}"))
            continue
        seen[key] = number
        lines.append(line)

    if not lines and not errors:
        errors.append(RowError(1, None, "the bill has no lines"))
    if lines:
        month = month or _line_month(lines[0])
        for line in lines:
            if _line_month(line) != month:
                errors.append(
                    RowError(line["line_no"], None, f"belongs to {_line_month(line)}, not {month}")
                )
    if errors:
        raise BillRejected(sorted(errors, key=lambda error: error.line))
    return commitments.month_label(month), lines


def _line_month(line: dict) -> str:
    """Usage is billed in the month the instance stopped; a fee in the month it is for."""
    return (line["end"] if line["line_type"] == USAGE else line["start"])[:7]


# -- storing a bill -----------------------------------------------------------


def import_bill(
    conn, text: str, month: str | None = None, source: str = "", replace: bool = False
) -> dict:
    """Store one month's bill. A month is imported once unless ``replace``."""
    imported_at = clock.now_iso()
    month, lines = parse_bill(text, month and commitments.month_label(month))
    usage = [line for line in lines if line["line_type"] == USAGE]
    fees = [line for line in lines if line["line_type"] == FEE]
    usage_usd = money.usd(sum((line["amount"] for line in usage), Decimal(0)))
    fees_usd = money.usd(sum((line["amount"] for line in fees), Decimal(0)))
    with transaction(conn):
        existing = conn.execute("SELECT id FROM aws_bills WHERE month = ?", (month,)).fetchone()
        if existing and not replace:
            raise ReconcileError(f"the bill for {month} is already imported; replace it to redo")
        if existing:
            _forget_bill(conn, existing["id"])
        cursor = conn.execute(
            "INSERT INTO aws_bills (month, source, sha256, usage_lines, fee_lines, usage_usd,"
            " fees_usd, total_usd, imported_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                month,
                source,
                hashlib.sha256(text.encode()).hexdigest(),
                len(usage),
                len(fees),
                money.text(usage_usd),
                money.text(fees_usd),
                money.text(usage_usd + fees_usd),
                imported_at,
            ),
        )
        conn.executemany(
            "INSERT INTO aws_bill_lines (bill_id, line_no, line_type, aws_instance_id,"
            " instance_type, az, started_at, ended_at, billed_seconds, rate_usd_per_hour,"
            " amount_usd) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    cursor.lastrowid,
                    line["line_no"],
                    line["line_type"],
                    line["instance_id"],
                    line["instance_type"],
                    line["zone"],
                    line["start"],
                    line["end"],
                    line["billed_seconds"],
                    str(line["rate"]),
                    str(line["amount"]),
                )
                for line in lines
            ],
        )
        events.emit(
            conn,
            "aws.bill.imported",
            {
                "month": month,
                "bill_id": cursor.lastrowid,
                "lines": len(lines),
                "total_usd": money.text(usage_usd + fees_usd),
            },
        )
    return get_bill(conn, month)


def _forget_bill(conn, bill_id: int) -> None:
    conn.execute(
        "DELETE FROM reconciliation_items WHERE run_id IN"
        " (SELECT id FROM reconciliation_runs WHERE bill_id = ?)",
        (bill_id,),
    )
    conn.execute("DELETE FROM reconciliation_runs WHERE bill_id = ?", (bill_id,))
    conn.execute("DELETE FROM aws_bill_lines WHERE bill_id = ?", (bill_id,))
    conn.execute("DELETE FROM aws_bills WHERE id = ?", (bill_id,))


def import_file(conn, path, month: str | None = None, replace: bool = False) -> dict:
    with open(path, newline="", encoding="utf-8-sig") as handle:
        return import_bill(conn, handle.read(), month, source=str(path), replace=replace)


def keep_upload(text: str, month: str) -> Path:
    """Keep a copy of a bill that arrived over the API, for the auditors."""
    folder = config.load().aws_bills_dir
    folder.mkdir(parents=True, exist_ok=True)
    stamp = clock.now().strftime("%Y%m%dT%H%M%S")
    path = folder / f"upload-{month}-{stamp}-{random.randrange(100):02d}.csv"
    path.write_text(text)
    return path


def bills(conn) -> list[dict]:
    return money.records(conn.execute("SELECT * FROM aws_bills ORDER BY month").fetchall())


def get_bill(conn, month) -> dict:
    month = commitments.month_label(month)
    row = conn.execute("SELECT * FROM aws_bills WHERE month = ?", (month,)).fetchone()
    if row is None:
        raise BillNotFound(f"no AWS bill imported for {month}")
    return money.record(row)


def bill_lines(conn, month, line_type: str | None = None) -> list[dict]:
    bill = get_bill(conn, month)
    rows = conn.execute(
        "SELECT * FROM aws_bill_lines WHERE bill_id = ? AND (?2 IS NULL OR line_type = ?2)"
        " ORDER BY line_no",
        (bill["id"], line_type),
    ).fetchall()
    return money.records(rows)


# -- what AWS should bill -----------------------------------------------------


def expected_lines(conn, year: int, month: int) -> list[dict]:
    """The bill we expect for a month, in the shape of ``parse_bill`` lines.

    Worked out from ``job_instances`` one instance at a time: each instance's
    own seconds with the 60-second minimum, the on-demand price at its job's
    start, and the month's commitment drawn down job by job in start order.
    A job's instances share its reserved seconds in proportion to their time.
    Jobs with no price on file are left out, as ``job_costs`` leaves them out.
    """
    start, end = periods.month_bounds(year, month)
    rows = conn.execute(
        """
        SELECT i.aws_instance_id, i.instance_type, i.az, i.launched_at,
               COALESCE(i.terminated_at, u.ended_at) AS terminated_at,
               i.job_id, u.started_at AS job_started_at
          FROM job_instances i
          JOIN usage_records u ON u.job_id = i.job_id
         WHERE u.ended_at >= ? AND u.ended_at < ?
         ORDER BY u.started_at, i.job_id, i.id
        """,
        (start, end),
    ).fetchall()
    by_job: dict[int, list] = {}
    for row in rows:
        by_job.setdefault(row["job_id"], []).append(row)

    reserved = {
        row["instance_type"]: row
        for row in commitments.list_commitments(conn, month=(year, month))
    }
    left = {name: row["hours_per_month"] * 3600 for name, row in reserved.items()}

    lines = []
    for job_id, instances in by_job.items():
        instance_type = instances[0]["instance_type"]
        try:
            price = aws_prices.on_demand_price_at(
                conn, instance_type, instances[0]["job_started_at"]
            )
        except AwsPriceNotFound:
            continue
        seconds = [
            ec2_billing.billable_seconds(row["launched_at"], row["terminated_at"])
            for row in instances
        ]
        total = sum(seconds)
        drawn = min(total, left.get(instance_type, 0))
        amount = ec2_billing.unrounded(total - drawn, price["usd_per_hour"])
        if drawn:
            left[instance_type] -= drawn
            amount += ec2_billing.unrounded(drawn, reserved[instance_type]["usd_per_hour"])
        for row, own in zip(instances, seconds):
            share = amount * own / total
            lines.append(
                {
                    "line_type": USAGE,
                    "instance_id": row["aws_instance_id"],
                    "instance_type": instance_type,
                    "zone": row["az"],
                    "start": row["launched_at"],
                    "end": row["terminated_at"],
                    "billed_seconds": own,
                    "rate": ec2_billing.micro(share * 3600 / own),
                    "amount": ec2_billing.micro(share),
                    "job_id": job_id,
                }
            )
    for instance_type in sorted(reserved):
        commitment = reserved[instance_type]
        lines.append(
            {
                "line_type": FEE,
                "instance_id": None,
                "instance_type": instance_type,
                "zone": None,
                "start": start,
                "end": end,
                "billed_seconds": left[instance_type],
                "rate": ec2_billing.micro(commitment["usd_per_hour"]),
                "amount": ec2_billing.micro(
                    ec2_billing.unrounded(left[instance_type], commitment["usd_per_hour"])
                ),
                "job_id": None,
            }
        )
    return lines


def render_csv(lines: list[dict]) -> str:
    """Lines as a bill file. What we send AWS when we dispute theirs."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADER)
    for line in lines:
        writer.writerow(["" if line[column] is None else line[column] for column in HEADER])
    return out.getvalue()


# -- comparing ----------------------------------------------------------------


def _item(kind, status, theirs: dict | None, ours: dict | None) -> dict:
    line = theirs or ours
    billed = theirs["amount"] if theirs else None
    expected = ours["amount"] if ours else None
    return {
        "kind": kind,
        "status": status,
        "aws_instance_id": line["instance_id"],
        "job_id": ours["job_id"] if ours else None,
        "instance_type": line["instance_type"],
        "billed_seconds": theirs["billed_seconds"] if theirs else None,
        "expected_seconds": ours["billed_seconds"] if ours else None,
        "billed_usd": billed,
        "expected_usd": expected,
        "difference_usd": (billed or Decimal(0)) - (expected or Decimal(0)),
    }


def _compare(kind: str, theirs: dict, ours: dict) -> list[dict]:
    """Pair lines by key, theirs in bill order first, then what only we have."""
    items = []
    for key, line in theirs.items():
        mine = ours.get(key)
        if mine is None:
            items.append(_item(kind, MISSING_ON_OURS, line, None))
        elif abs(line["amount"] - mine["amount"]) > TOLERANCE:
            items.append(_item(kind, DRIFT, line, mine))
        else:
            items.append(_item(kind, MATCHED, line, mine))
    for key, mine in ours.items():
        if key not in theirs:
            items.append(_item(kind, MISSING_ON_THEIRS, None, mine))
    return items


def _booked(conn, usage: list[dict], fees: list[dict]) -> Decimal:
    """The bill to the cent the way we book it: per job, then per fee line."""
    owners = dict(
        conn.execute("SELECT aws_instance_id, job_id FROM job_instances").fetchall()
    )
    per_job: dict = {}
    for line in usage:
        key = owners.get(line["instance_id"], line["instance_id"])
        per_job[key] = per_job.get(key, Decimal(0)) + line["amount"]
    total = sum((money.usd(amount) for amount in per_job.values()), Decimal(0))
    return total + sum((money.usd(line["amount"]) for line in fees), Decimal(0))


def run(conn, year: int, month: int) -> dict:
    """Reconcile a month's imported bill. Returns the run; see ``items`` for the lines."""
    start, end = periods.month_bounds(year, month)
    label = periods.label(start)
    bill = get_bill(conn, label)
    job_costs.record_costs(conn, start, end)

    theirs = [
        {
            "line_type": row["line_type"],
            "instance_id": row["aws_instance_id"],
            "instance_type": row["instance_type"],
            "billed_seconds": row["billed_seconds"],
            "amount": row["amount_usd"],
        }
        for row in bill_lines(conn, label)
    ]
    ours = expected_lines(conn, year, month)
    their_usage = [line for line in theirs if line["line_type"] == USAGE]
    their_fees = [line for line in theirs if line["line_type"] == FEE]
    items = _compare(
        "instance",
        {line["instance_id"]: line for line in their_usage},
        {line["instance_id"]: line for line in ours if line["line_type"] == USAGE},
    )
    items += _compare(
        "commitment",
        {line["instance_type"]: line for line in their_fees},
        {line["instance_type"]: line for line in ours if line["line_type"] == FEE},
    )

    billed = _booked(conn, their_usage, their_fees)
    costed = conn.execute(
        "SELECT COALESCE(usd_sum(aws_cost_usd), '0.00') FROM attributed_job_costs"
        " WHERE month = ?",
        (label,),
    ).fetchone()[0]
    unused = sum(
        (
            row["unused_commitment_usd"]
            for row in commitments.utilisation(conn, label, include_open=True)
        ),
        Decimal(0),
    )
    booked = Decimal(costed) + unused
    counts = {status: sum(item["status"] == status for item in items) for status in ITEM_STATUSES}
    clean = counts[MATCHED] == len(items) and billed == booked
    status = RECONCILED if clean else DISCREPANCIES

    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO reconciliation_runs (bill_id, month, status, matched, missing_on_ours,"
            " missing_on_theirs, drifted, billed_usd, booked_usd, difference_usd, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                bill["id"],
                label,
                status,
                counts[MATCHED],
                counts[MISSING_ON_OURS],
                counts[MISSING_ON_THEIRS],
                counts[DRIFT],
                money.text(billed),
                money.text(booked),
                money.text(billed - booked),
                clock.now_iso(),
            ),
        )
        run_id = cursor.lastrowid
        conn.executemany(
            "INSERT INTO reconciliation_items (run_id, kind, status, aws_instance_id, job_id,"
            " instance_type, billed_seconds, expected_seconds, billed_usd, expected_usd,"
            " difference_usd) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    run_id,
                    item["kind"],
                    item["status"],
                    item["aws_instance_id"],
                    item["job_id"],
                    item["instance_type"],
                    item["billed_seconds"],
                    item["expected_seconds"],
                    None if item["billed_usd"] is None else str(item["billed_usd"]),
                    None if item["expected_usd"] is None else str(item["expected_usd"]),
                    str(item["difference_usd"]),
                )
                for item in items
            ],
        )
        summary = {
            "month": label,
            "run_id": run_id,
            "status": status,
            "matched": counts[MATCHED],
            "missing_on_ours": counts[MISSING_ON_OURS],
            "missing_on_theirs": counts[MISSING_ON_THEIRS],
            "drifted": counts[DRIFT],
            "difference_usd": money.text(billed - booked),
        }
        events.emit(conn, "reconcile.completed", summary)
        if status == DISCREPANCIES:
            suspects = {
                item["aws_instance_id"]
                for item in items
                if item["status"] != MATCHED and item["aws_instance_id"]
            }
            events.emit(
                conn,
                "reconcile.discrepancies",
                dict(summary, instances=sorted(suspects)[:EXAMPLES], suspects=len(suspects)),
            )
    return get_run(conn, run_id)


# -- reading runs -------------------------------------------------------------


def get_run(conn, run_id: int) -> dict:
    row = conn.execute("SELECT * FROM reconciliation_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise ReconcileError(f"no reconciliation run with id {run_id}")
    return money.record(row)


def runs(conn, month=None) -> list[dict]:
    month = month and commitments.month_label(month)
    rows = conn.execute(
        "SELECT * FROM reconciliation_runs WHERE (?1 IS NULL OR month = ?1) ORDER BY id",
        (month,),
    ).fetchall()
    return money.records(rows)


def latest(conn, month) -> dict:
    """The newest run for a month. Raises ``ReconcileError`` if there is none."""
    found = runs(conn, month)
    if not found:
        get_bill(conn, month)
        raise ReconcileError(f"the bill for {commitments.month_label(month)} has not been reconciled")
    return found[-1]


def items(conn, run_id: int, status: str | None = None, findings_only: bool = False) -> list[dict]:
    if status is not None and status not in ITEM_STATUSES:
        raise ReconcileError(f"unknown status {status!r}; use one of {', '.join(ITEM_STATUSES)}")
    rows = conn.execute(
        """
        SELECT * FROM reconciliation_items
         WHERE run_id = :run_id
           AND (:status IS NULL OR status = :status)
           AND (NOT :findings_only OR status != 'matched')
         ORDER BY id
        """,
        {"run_id": run_id, "status": status, "findings_only": int(findings_only)},
    ).fetchall()
    return money.records(rows)
