"""A report result as an aligned text table, CSV or JSON."""

from __future__ import annotations

import csv
import io
import json
from decimal import Decimal

from .columns import NUMERIC
from .engine import Result


def _text(value, thousands: bool = False) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return f"{value:,.2f}" if thousands else f"{value:.2f}"
    return str(value)


def to_csv(result: Result) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([c.name for c in result.columns])
    for row in result.all_rows():
        writer.writerow([_text(row[c.name]) for c in result.columns])
    return out.getvalue()


def to_json(result: Result) -> str:
    return json.dumps(
        {
            "report": result.definition.name,
            "params": result.params,
            "rows": result.rows,
            "totals": result.totals,
        },
        indent=2,
        default=str,
    )


def to_table(result: Result) -> str:
    """Numbers right-aligned, a rule above the totals row, '-' for no value."""
    columns = result.columns
    body = [
        [_text(row[c.name], thousands=True) or "-" for c in columns]
        for row in result.all_rows()
    ]
    widths = [
        max(len(c.name), *(len(cells[i]) for cells in body)) if body else len(c.name)
        for i, c in enumerate(columns)
    ]

    def line(cells: list[str]) -> str:
        aligned = [
            cell.rjust(width) if column.type in NUMERIC else cell.ljust(width)
            for cell, width, column in zip(cells, widths, columns)
        ]
        return "  ".join(aligned).rstrip()

    lines = [line([c.name.upper() for c in columns])]
    lines.append("  ".join("-" * width for width in widths))
    if not result.rows:
        return "\n".join([*lines, "(no rows)"])
    lines += [line(cells) for cells in body]
    if result.totals is not None:
        lines.insert(-1, lines[1])
    return "\n".join(lines)


FORMATS = {"table": to_table, "csv": to_csv, "json": to_json}


def render(result: Result, fmt: str = "table") -> str:
    return FORMATS[fmt](result)
