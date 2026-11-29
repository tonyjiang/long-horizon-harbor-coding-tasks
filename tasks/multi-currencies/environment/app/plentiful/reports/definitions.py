"""Report definitions: one YAML file per report in ``definitions/``.

    name: queue_wait                # must match the file name
    title: Queue wait by GPU type and priority
    params:
      start: {type: date, default: today-30d}
      slow_after_s: {type: int, default: 300}
    from: jobs j
    joins:
      - {table: gpu_quota q, type: left, condition: q.gpu_type = j.gpu_type}
    where:
      - j.submitted_at >= :start
    group_by: [gpu_type]
    columns:                        # in output order; each is one of three kinds
      - {name: gpu_type, expr: j.gpu_type}                            # SQL
      - {name: jobs, expr: COUNT(*), type: int}
      - {name: delayed, expr: SUM(...), type: int, hidden: true}
      - {name: delayed_percent, op: percent, of: [delayed, jobs], type: percent}
      - {name: p95_wait_s, transform: wait_percentiles, type: seconds}
    totals: {label: TOTAL, sum: [jobs]}
    sort: [gpu_type, -jobs]

Joins are ``inner`` unless ``type: left``. Date defaults may be relative:
``today``, ``today-30d``, ``today+1d``. ``:now`` and ``:today`` are always
available to the SQL.

``load`` checks everything that can be checked from the file alone.
``check_schema`` checks tables and ``alias.column`` references against the
database, and runs before every query. A view may stand wherever a table may.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .. import db
from . import columns as column_types
from .transforms import TRANSFORMS

DEFINITIONS_DIR = Path(__file__).parent / "definitions"

BUILTIN_PARAMS = ("now", "today")
PARAM_TYPES = ("date", "int", "text")
JOIN_TYPES = {"inner": "JOIN", "left": "LEFT JOIN"}

TOP_LEVEL_KEYS = {
    "name", "title", "description", "params", "from", "joins", "where", "group_by",
    "columns", "totals", "sort",
}
REQUIRED_KEYS = ("name", "title", "from", "columns")
PARAM_KEYS = {"type", "default", "required", "choices", "help"}
JOIN_KEYS = {"table", "condition", "type"}
COLUMN_KEYS = {"name", "type", "expr", "op", "of", "transform", "hidden"}

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_TABLE_RE = re.compile(r"^([a-z_][a-z0-9_]*)\s+([a-z][a-z0-9_]*)$")
_LITERAL_RE = re.compile(r"'[^']*'")
_QUALIFIED_RE = re.compile(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b")
_BIND_RE = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")


class ReportError(ValueError):
    pass


class UnknownReport(ReportError):
    pass


@dataclass(frozen=True)
class Param:
    name: str
    type: str
    default: object = None
    required: bool = False
    choices: tuple = ()
    help: str = ""


@dataclass(frozen=True)
class Join:
    table: str
    alias: str
    condition: str
    type: str = "inner"


@dataclass(frozen=True)
class Column:
    name: str
    type: str = "text"
    expr: str | None = None
    op: str | None = None
    of: tuple = ()
    transform: str | None = None
    hidden: bool = False


@dataclass(frozen=True)
class Definition:
    name: str
    title: str
    description: str
    table: str
    alias: str
    columns: tuple[Column, ...]
    params: tuple[Param, ...] = ()
    joins: tuple[Join, ...] = ()
    where: tuple[str, ...] = ()
    group_by: tuple[str, ...] = ()
    totals_label: str | None = None
    totals_sum: tuple[str, ...] = ()
    sort: tuple[str, ...] = ()
    tables: dict = field(default_factory=dict, compare=False)

    def column(self, name: str) -> Column:
        return next(c for c in self.columns if c.name == name)

    @property
    def sql_columns(self) -> list[Column]:
        return [c for c in self.columns if c.expr is not None]

    @property
    def visible_columns(self) -> list[Column]:
        return [c for c in self.columns if not c.hidden]

    def sql_fragments(self) -> list[str]:
        """Every piece of SQL the definition contains."""
        return [
            *(c.expr for c in self.sql_columns),
            *(j.condition for j in self.joins),
            *self.where,
        ]


# -- loading ------------------------------------------------------------------


def names() -> list[str]:
    return sorted(path.stem for path in DEFINITIONS_DIR.glob("*.yml"))


def load(name: str) -> Definition:
    path = DEFINITIONS_DIR / f"{name}.yml"
    if not _NAME_RE.match(name) or not path.exists():
        raise UnknownReport(f"no report named {name!r}; try one of: {', '.join(names())}")
    return parse(yaml.safe_load(path.read_text()), expected_name=name)


def load_all() -> list[Definition]:
    return [load(name) for name in names()]


def _unknown_keys(what: str, given: dict, allowed: set) -> None:
    unknown = sorted(set(given) - allowed)
    if unknown:
        raise ReportError(f"{what}: unknown key {unknown[0]!r}")


def _strings(report: str, key: str, value) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ReportError(f"{report}: {key} must be a list of strings")
    return tuple(item.strip() for item in value)


def _table(report: str, text) -> tuple[str, str]:
    match = _TABLE_RE.match(text.strip()) if isinstance(text, str) else None
    if not match:
        raise ReportError(f"{report}: expected '<table> <alias>', got {text!r}")
    return match[1], match[2]


def parse(raw, expected_name: str | None = None) -> Definition:
    """Build a ``Definition`` from parsed YAML, or raise ``ReportError``."""
    if not isinstance(raw, dict):
        raise ReportError("a report definition must be a mapping")
    name = raw.get("name") or expected_name or "report"
    for key in REQUIRED_KEYS:
        if not raw.get(key):
            raise ReportError(f"{name}: {key} is required")
    _unknown_keys(name, raw, TOP_LEVEL_KEYS)
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ReportError(f"{name}: not a valid report name")
    if expected_name is not None and name != expected_name:
        raise ReportError(f"{expected_name}.yml: name is {name!r}, expected {expected_name!r}")

    table, alias = _table(name, raw["from"])
    totals = raw.get("totals") or {}
    if not isinstance(totals, dict):
        raise ReportError(f"{name}: totals must be a mapping")
    _unknown_keys(f"{name}: totals", totals, {"label", "sum"})
    definition = Definition(
        name=name,
        title=str(raw["title"]),
        description=" ".join(str(raw.get("description") or "").split()),
        table=table,
        alias=alias,
        columns=_columns(name, raw["columns"]),
        params=_params(name, raw.get("params") or {}),
        joins=_joins(name, raw.get("joins") or []),
        where=_strings(name, "where", raw.get("where")),
        group_by=_strings(name, "group_by", raw.get("group_by")),
        totals_label=str(totals.get("label", "TOTAL")) if totals else None,
        totals_sum=_strings(name, "totals.sum", totals.get("sum")),
        sort=_strings(name, "sort", raw.get("sort")),
    )
    definition.tables.update({alias: table}, **{j.alias: j.table for j in definition.joins})
    _check_references(definition)
    return definition


def _params(report: str, raw) -> tuple[Param, ...]:
    if not isinstance(raw, dict):
        raise ReportError(f"{report}: params must be a mapping")
    params = []
    for name, spec in raw.items():
        what = f"{report}: param {name}"
        if not _NAME_RE.match(str(name)) or name in BUILTIN_PARAMS:
            raise ReportError(f"{what}: not a usable parameter name")
        if not isinstance(spec, dict):
            raise ReportError(f"{what}: expected a mapping")
        _unknown_keys(what, spec, PARAM_KEYS)
        if spec.get("type", "text") not in PARAM_TYPES:
            raise ReportError(f"{what}: unknown type {spec.get('type')!r}")
        choices = spec.get("choices") or []
        if not isinstance(choices, list):
            raise ReportError(f"{what}: choices must be a list")
        params.append(
            Param(
                name=name,
                type=spec.get("type", "text"),
                default=spec.get("default"),
                required=bool(spec.get("required", False)),
                choices=tuple(str(choice) for choice in choices),
                help=str(spec.get("help", "")),
            )
        )
    return tuple(params)


def _joins(report: str, raw) -> tuple[Join, ...]:
    if not isinstance(raw, list):
        raise ReportError(f"{report}: joins must be a list")
    joins = []
    for spec in raw:
        # The key is not "on" because YAML reads a bare ``on`` as true.
        if not isinstance(spec, dict) or not spec.get("table") or not spec.get("condition"):
            raise ReportError(f"{report}: a join needs a table and a condition")
        _unknown_keys(f"{report}: join {spec['table']}", spec, JOIN_KEYS)
        table, alias = _table(report, spec["table"])
        if spec.get("type", "inner") not in JOIN_TYPES:
            raise ReportError(f"{report}: join {alias}: unknown type {spec['type']!r}")
        joins.append(
            Join(table, alias, " ".join(str(spec["condition"]).split()), spec.get("type", "inner"))
        )
    return tuple(joins)


def _columns(report: str, raw) -> tuple[Column, ...]:
    if not isinstance(raw, list):
        raise ReportError(f"{report}: columns must be a list")
    columns: list[Column] = []
    for spec in raw:
        if not isinstance(spec, dict) or not _NAME_RE.match(str(spec.get("name", ""))):
            raise ReportError(f"{report}: every column needs a lower-case name")
        what = f"{report}: column {spec['name']}"
        _unknown_keys(what, spec, COLUMN_KEYS)
        if sum(key in spec for key in ("expr", "op", "transform")) != 1:
            raise ReportError(f"{what}: give exactly one of expr, op, transform")
        if spec.get("type", "text") not in column_types.TYPES:
            raise ReportError(f"{what}: unknown type {spec.get('type')!r}")
        if any(c.name == spec["name"] for c in columns):
            raise ReportError(f"{what}: defined twice")
        of = spec.get("of") or []
        if "op" in spec:
            _check_op(what, spec["op"], of, columns)
        elif of:
            raise ReportError(f"{what}: 'of' only goes with 'op'")
        if "transform" in spec and spec["transform"] not in TRANSFORMS:
            raise ReportError(f"{what}: unknown transform {spec['transform']!r}")
        columns.append(
            Column(
                name=spec["name"],
                type=spec.get("type", "text"),
                expr=" ".join(str(spec["expr"]).split()) if "expr" in spec else None,
                op=spec.get("op"),
                of=tuple(of),
                transform=spec.get("transform"),
                hidden=bool(spec.get("hidden", False)),
            )
        )
    return tuple(columns)


def _check_op(what: str, op, of, earlier: list[Column]) -> None:
    if op not in column_types.OPS:
        raise ReportError(f"{what}: unknown op {op!r}")
    arity = column_types.OPS[op]["arity"]
    if not isinstance(of, list) or len(of) != arity:
        raise ReportError(f"{what}: op {op} takes {arity} column(s) in 'of'")
    by_name = {c.name: c for c in earlier}
    for name in of:
        if name not in by_name:
            raise ReportError(f"{what}: {name!r} is not a column defined above it")
        if by_name[name].type not in column_types.NUMERIC:
            raise ReportError(f"{what}: {name!r} is not numeric")


def _check_references(definition: Definition) -> None:
    """Names that point at other parts of the same file."""
    report = definition.name
    by_name = {c.name: c for c in definition.columns}
    params = {p.name: p for p in definition.params}

    if len(definition.tables) != 1 + len(definition.joins):
        raise ReportError(f"{report}: two tables share an alias")
    for name in definition.group_by:
        if name not in by_name or by_name[name].expr is None:
            raise ReportError(f"{report}: group_by {name!r} is not a SQL column")
    for name in definition.sort:
        if name.lstrip("-") not in by_name:
            raise ReportError(f"{report}: sort {name!r} is not a column")
    for name in definition.totals_sum:
        if name not in by_name or by_name[name].type not in column_types.ADDITIVE:
            raise ReportError(f"{report}: totals cannot sum {name!r}")

    for fragment in definition.sql_fragments():
        bare = _LITERAL_RE.sub("''", fragment)
        for bind in _BIND_RE.findall(bare):
            if bind not in params and bind not in BUILTIN_PARAMS:
                raise ReportError(f"{report}: :{bind} is not a declared parameter")
        for alias, _ in _QUALIFIED_RE.findall(bare):
            if alias not in definition.tables:
                raise ReportError(f"{report}: unknown table alias {alias!r} in {fragment!r}")


def check_schema(conn, definition: Definition) -> None:
    """Every table and ``alias.column`` the definition names must exist."""
    known = {}
    for alias, table in definition.tables.items():
        if not db.relation_exists(conn, table):
            raise ReportError(f"{definition.name}: no such table {table!r}")
        known[alias] = set(db.columns(conn, table))
    for fragment in definition.sql_fragments():
        for alias, column in _QUALIFIED_RE.findall(_LITERAL_RE.sub("''", fragment)):
            if column not in known[alias]:
                raise ReportError(
                    f"{definition.name}: {definition.tables[alias]} has no column {column!r}"
                )
