"""CSV imports: GPU quota and the AWS on-demand price sheet.

    quota        gpu_type,quota
    aws_prices   instance_type,usd_per_hour,effective_from

``usd_per_hour`` is the EC2 on-demand price in US dollars. ``effective_from``
is a date or a UTC timestamp and may be left empty, or left out, for "now".

A file is all or nothing. Every row is checked and then applied through the
same functions the CLI uses; if any row fails, nothing is kept and the result
lists each problem with its line number. ``dry_run`` does the same work and
keeps nothing either way. Call these outside any open transaction.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

from . import clock, events, gpu, money, quota
from .costs import aws_prices
from .db import transaction
from .providers.aws import KNOWN_INSTANCE_TYPES

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# What the functions we apply rows with raise for bad input.
ROW_ERRORS = (ValueError, quota.QuotaError)


@dataclass(frozen=True)
class RowError:
    line: int
    column: str | None
    message: str

    def __str__(self) -> str:
        where = f"line {self.line}" + (f", {self.column}" if self.column else "")
        return f"{where}: {self.message}"


@dataclass
class ImportResult:
    kind: str
    dry_run: bool
    rows: int = 0
    imported: int = 0
    errors: list[RowError] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


class _Discard(Exception):
    """Raised inside the import's transaction to roll it back."""


# -- cell parsers -------------------------------------------------------------


def _gpu_type(text: str) -> str:
    return gpu.get(text).name


def _instance_type(text: str) -> str:
    if text not in KNOWN_INSTANCE_TYPES:
        raise ValueError(f"unknown EC2 instance type: {text!r}")
    return text


def _count(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise ValueError(f"not a whole number: {text!r}") from None
    if value < 0:
        raise ValueError("cannot be negative")
    return value


def _usd_per_hour(text: str):
    price = money.rate(text.lstrip("$"))
    if price <= 0:
        raise money.MoneyError(f"price must be positive, got {price}")
    return price


def _moment(text: str) -> str:
    if _DATE_RE.match(text):
        text += "T00:00:00Z"
    try:
        return clock.iso(clock.parse(text))
    except ValueError:
        raise ValueError(f"not a date or UTC timestamp: {text!r}") from None


# -- applying a row -----------------------------------------------------------


def _apply_quota(conn, row: dict) -> None:
    quota.set_quota(conn, row["gpu_type"], row["quota"])


def _apply_aws_price(conn, row: dict) -> None:
    aws_prices.set_on_demand_price(
        conn, row["instance_type"], row["usd_per_hour"], row.get("effective_from")
    )


# ``columns`` maps each header to its parser. ``unique`` names the columns
# that may not repeat within one file.
IMPORTERS = {
    "quota": {
        "columns": {"gpu_type": _gpu_type, "quota": _count},
        "optional": (),
        "unique": ("gpu_type",),
        "apply": _apply_quota,
    },
    "aws_prices": {
        "columns": {
            "instance_type": _instance_type,
            "usd_per_hour": _usd_per_hour,
            "effective_from": _moment,
        },
        "optional": ("effective_from",),
        "unique": ("instance_type", "effective_from"),
        "apply": _apply_aws_price,
    },
}


# -- reading ------------------------------------------------------------------


def _read(kind: str, text: str) -> tuple[list[tuple[int, dict]], list[RowError]]:
    """Parse every row. Returns ``(line, values)`` pairs and the problems found."""
    spec = IMPORTERS[kind]
    reader = csv.reader(io.StringIO(text))
    header = [cell.strip().lower() for cell in next(reader, [])]
    errors = []
    for column in spec["columns"]:
        if column not in header and column not in spec["optional"]:
            errors.append(RowError(1, column, "column is missing"))
    for column in header:
        if column not in spec["columns"]:
            errors.append(RowError(1, column or None, "unknown column"))
    if len(set(header)) != len(header):
        errors.append(RowError(1, None, "a column appears twice"))
    if errors:
        return [], errors

    parsed, seen = [], {}
    for cells in reader:
        line = reader.line_num
        cells = [cell.strip() for cell in cells]
        if not any(cells):
            continue
        if len(cells) > len(header):
            errors.append(RowError(line, None, f"expected {len(header)} cells, got {len(cells)}"))
            continue
        values, bad = {}, False
        for column, cell in zip(header, cells + [""] * (len(header) - len(cells))):
            if not cell:
                if column not in spec["optional"]:
                    errors.append(RowError(line, column, "value is required"))
                    bad = True
                continue
            try:
                values[column] = spec["columns"][column](cell)
            except ROW_ERRORS as exc:
                errors.append(RowError(line, column, str(exc)))
                bad = True
        if bad:
            continue
        if spec["unique"]:
            key = tuple(values.get(column) for column in spec["unique"])
            if key in seen:
                errors.append(RowError(line, None, f"repeats line {seen[key]}"))
                continue
            seen[key] = line
        parsed.append((line, values))
    return parsed, errors


def run(
    conn,
    kind: str,
    text: str,
    dry_run: bool = False,
    source: str = "",
) -> ImportResult:
    """Import one CSV file given as text."""
    if kind not in IMPORTERS:
        raise ValueError(f"unknown import: {kind!r}; use one of {', '.join(IMPORTERS)}")

    result = ImportResult(kind=kind, dry_run=dry_run)
    parsed, result.errors = _read(kind, text)
    result.rows = len(parsed) + len({e.line for e in result.errors if e.line > 1})
    if not parsed and not result.errors:
        result.errors.append(RowError(1, None, "the file has no rows"))
    apply = IMPORTERS[kind]["apply"]
    try:
        with transaction(conn):
            for line, values in parsed:
                try:
                    apply(conn, values)
                except ROW_ERRORS as exc:
                    result.errors.append(RowError(line, None, str(exc)))
            if result.errors or dry_run:
                raise _Discard
            events.emit(
                conn,
                "import.completed",
                {"kind": kind, "rows": len(parsed), "source": source},
            )
    except _Discard:
        pass
    else:
        result.imported = len(parsed)
    result.errors.sort(key=lambda error: error.line)
    return result


def run_file(conn, kind: str, path, dry_run: bool = False) -> ImportResult:
    with open(path, newline="", encoding="utf-8-sig") as handle:
        return run(conn, kind, handle.read(), dry_run, source=str(path))

