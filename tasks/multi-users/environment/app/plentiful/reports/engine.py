"""Runs a report definition.

    resolve parameters -> one SELECT -> typed rows
        -> transforms -> totals -> computed columns -> sort

Computed columns are worked out for the totals row too, from its sums, so a
percentage in the last row is the percentage of the whole and not a sum.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .. import clock, money
from ..costs import job_costs
from . import columns as column_types
from .definitions import (
    JOIN_TYPES,
    Column,
    Definition,
    Param,
    ReportError,
    check_schema,
    load,
)
from .transforms import TRANSFORMS

# Tables and views whose figures depend on job costs being up to date.
COSTED_RELATIONS = ("job_costs", "attributed_job_costs", "aws_commitment_months")

_RELATIVE_RE = re.compile(r"^today(?:([+-]\d+)d)?$")


@dataclass
class Result:
    definition: Definition
    params: dict
    columns: list[Column]
    rows: list[dict]
    totals: dict | None = None

    def all_rows(self) -> list[dict]:
        return self.rows + ([self.totals] if self.totals is not None else [])


# -- parameters ---------------------------------------------------------------


def _date(text: str) -> str:
    return datetime.strptime(text, "%Y-%m-%d").date().isoformat()


PARSERS = {"date": _date, "int": int, "text": str}


def _relative(text: str, today: date) -> str | None:
    """'today' and 'today-30d' style dates, resolved against the clock."""
    match = _RELATIVE_RE.match(text)
    if not match:
        return None
    return (today + timedelta(days=int(match[1] or 0))).isoformat()


def _value(report: str, param: Param, raw, today: date):
    if param.type == "date":
        raw = str(raw).strip()
        raw = _relative(raw, today) or raw
    try:
        value = PARSERS[param.type](raw)
    except (TypeError, ValueError):
        raise ReportError(f"{report}: {param.name} must be a {param.type}, got {raw!r}") from None
    if param.choices and str(value) not in param.choices:
        raise ReportError(
            f"{report}: {param.name} must be one of {', '.join(param.choices)}, got {raw!r}"
        )
    return value


def resolve_params(definition: Definition, given: dict | None = None) -> dict:
    """Parse the caller's parameters, fill in defaults and add ``now`` and ``today``."""
    given = dict(given or {})
    today = clock.now().date()
    resolved = {"now": clock.now_iso(), "today": today.isoformat()}
    for param in definition.params:
        raw = given.pop(param.name, None)
        if raw is None or raw == "":
            raw = param.default
        if raw is None:
            if param.required:
                raise ReportError(f"{definition.name}: {param.name} is required")
            resolved[param.name] = None
            continue
        resolved[param.name] = _value(definition.name, param, raw, today)
    if given:
        raise ReportError(f"{definition.name}: unknown parameter {sorted(given)[0]!r}")
    return resolved


# -- SQL ----------------------------------------------------------------------


def build_sql(definition: Definition) -> str:
    select = ",\n       ".join(f"{c.expr} AS {c.name}" for c in definition.sql_columns)
    lines = [f"SELECT {select}", f"  FROM {definition.table} {definition.alias}"]
    for join in definition.joins:
        lines.append(f"  {JOIN_TYPES[join.type]} {join.table} {join.alias} ON {join.condition}")
    if definition.where:
        lines.append(" WHERE " + "\n   AND ".join(f"({clause})" for clause in definition.where))
    if definition.group_by:
        grouped = ", ".join(definition.column(name).expr for name in definition.group_by)
        lines.append(f" GROUP BY {grouped}")
    return "\n".join(lines)


# -- post-processing ----------------------------------------------------------


def _typed(definition: Definition, row) -> dict:
    return {
        c.name: column_types.coerce(c.type, row[c.name], null_is_zero=True)
        for c in definition.sql_columns
    }


def _transform(conn, definition: Definition, rows: list[dict], params: dict) -> None:
    filled_by: dict[str, list[Column]] = {}
    for column in definition.columns:
        if column.transform:
            filled_by.setdefault(column.transform, []).append(column)
    for name, columns in filled_by.items():
        TRANSFORMS[name](conn, rows, params)
        for row in rows:
            for column in columns:
                if column.name not in row:
                    raise ReportError(
                        f"{definition.name}: transform {name} did not fill {column.name!r}"
                    )
                row[column.name] = column_types.coerce(column.type, row[column.name])


def _totals(definition: Definition, rows: list[dict]) -> dict:
    totals = {column.name: None for column in definition.columns}
    for name in definition.totals_sum:
        column = definition.column(name)
        present = [row[name] for row in rows if row.get(name) is not None]
        totals[name] = column_types.coerce(column.type, sum(present))
    return totals


def _compute(definition: Definition, rows: list[dict], totals: dict) -> None:
    for column in definition.columns:
        if column.op is None:
            continue
        of_total = column_types.OPS[column.op].get("of_total")
        whole = sum(r[column.of[0]] for r in rows if r[column.of[0]] is not None) if of_total else 0
        for row in [*rows, totals]:
            values = [row[name] for name in column.of]
            if of_total:
                values.append(whole)
            row[column.name] = column_types.coerce(
                column.type, column_types.apply(column.op, values)
            )


def _sort(definition: Definition, rows: list[dict]) -> None:
    """Sort by each key in turn, last key first. Missing values go last."""
    for key in reversed(definition.sort):
        name, descending = key.lstrip("-"), key.startswith("-")
        present = [row for row in rows if row[name] is not None]
        missing = [row for row in rows if row[name] is None]
        present.sort(key=lambda row: row[name], reverse=descending)
        rows[:] = present + missing


def _label(definition: Definition, totals: dict) -> None:
    first = definition.visible_columns[0]
    if first.name not in definition.totals_sum:
        totals[first.name] = definition.totals_label


def run(conn, report: str | Definition, params: dict | None = None) -> Result:
    """Run a report by name. ``params`` are the user's strings, e.g. from the CLI."""
    definition = load(report) if isinstance(report, str) else report
    check_schema(conn, definition)
    resolved = resolve_params(definition, params)
    money.register(conn)
    if set(COSTED_RELATIONS) & set(definition.tables.values()):
        # Job costs are worked out on demand; cost whatever has none yet.
        job_costs.record_costs(conn)

    rows = [_typed(definition, row) for row in conn.execute(build_sql(definition), resolved)]
    _transform(conn, definition, rows, resolved)
    totals = _totals(definition, rows)
    _compute(definition, rows, totals)
    _sort(definition, rows)

    visible = definition.visible_columns
    result = Result(
        definition=definition,
        params=resolved,
        columns=visible,
        rows=[{c.name: row[c.name] for c in visible} for row in rows],
    )
    if definition.totals_label is not None:
        _label(definition, totals)
        result.totals = {c.name: totals[c.name] for c in visible}
    return result
