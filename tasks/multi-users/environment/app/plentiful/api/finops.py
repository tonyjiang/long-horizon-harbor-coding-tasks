"""Admin routes for AWS commitments, the budget, bill reconciliation, the
accounting journal and zone health.

These came after the main route table and carry their own: ``ROUTE_TABLE``
is merged into ``routes.ROUTES`` because this module is named in
``routes.EXTRA_ROUTE_TABLES``. Plain listings are not written out one handler
each; ``admin_finops_list`` serves every entry of ``RESOURCES``.

All of it is for operators. Nothing here may be reachable from a customer
route: what we reserve, spend and owe AWS is ours.
"""

from __future__ import annotations

import importlib

from flask import Response, g, request

from .. import budget, exports, health, reconcile
from ..costs import commitments, job_costs
from ..providers import aws as aws_mod
from . import payloads, query
from .errors import ApiError
from .handlers import ok
from .serializers import record, records, serialize, serialize_many

# (endpoint, method, path, handler, fixed arguments)
ROUTE_TABLE = [
    ("admin.commitments.list", "GET", "/admin/commitments", "admin_finops_list",
     {"resource": "commitments"}),
    ("admin.commitments.purchase", "POST", "/admin/commitments", "admin_commitment_purchase", {}),
    ("admin.commitments.end", "POST", "/admin/commitments/<int:commitment_id>/end",
     "admin_commitment_end", {}),
    ("admin.commitments.utilisation", "GET", "/admin/commitments/utilisation",
     "admin_commitment_utilisation", {}),
    ("admin.budgets.list", "GET", "/admin/budgets", "admin_finops_list", {"resource": "budgets"}),
    ("admin.budgets.set", "PUT", "/admin/budgets/<month>", "admin_budget_set", {}),
    ("admin.budget.status", "GET", "/admin/budget/status", "admin_budget_status", {}),
    ("admin.budget.check", "POST", "/admin/budget/check", "admin_budget_check", {}),
    ("admin.budget.alerts", "GET", "/admin/budget/alerts", "admin_finops_list",
     {"resource": "budget_alerts"}),
    ("admin.reconcile.bills.list", "GET", "/admin/reconcile/bills", "admin_finops_list",
     {"resource": "aws_bills"}),
    ("admin.reconcile.bills.import", "POST", "/admin/reconcile/bills", "admin_bill_import", {}),
    ("admin.reconcile.runs.list", "GET", "/admin/reconcile/runs", "admin_finops_list",
     {"resource": "reconciliation_runs"}),
    ("admin.reconcile.runs.create", "POST", "/admin/reconcile/runs", "admin_reconcile_run", {}),
    ("admin.reconcile.show", "GET", "/admin/reconcile/<month>", "admin_reconcile_show", {}),
    ("admin.reconcile.expected", "GET", "/admin/reconcile/<month>/expected",
     "admin_reconcile_expected", {}),
    ("admin.exports.list", "GET", "/admin/exports", "admin_finops_list",
     {"resource": "journal_exports"}),
    ("admin.exports.journal", "GET", "/admin/exports/journal", "admin_export_journal", {}),
    ("admin.zones.health", "GET", "/admin/zones/health", "admin_zone_health", {}),
]

# What ``admin_finops_list`` can list. ``source`` is "module:function"; the
# function takes the connection and the filters as keyword arguments.
# ``kind`` names the field table in ``serializers.FIELDS``.
RESOURCES = {
    "commitments": {
        "source": "plentiful.costs.commitments:list_commitments",
        "kind": "commitment",
        "filters": ("instance_type", "month"),
    },
    "budgets": {"source": "plentiful.budget:list_budgets", "kind": "budget", "filters": ()},
    "budget_alerts": {
        "source": "plentiful.budget:alerts",
        "kind": "budget_alert",
        "filters": ("month",),
    },
    "aws_bills": {"source": "plentiful.reconcile:bills", "kind": "aws_bill", "filters": ()},
    "reconciliation_runs": {
        "source": "plentiful.reconcile:runs",
        "kind": "reconciliation_run",
        "filters": ("month",),
    },
    "journal_exports": {
        "source": "plentiful.exports:history",
        "kind": "journal_export",
        "filters": ("month",),
    },
}


def _month(raw, what: str = "month") -> tuple[int, int]:
    try:
        return payloads.parse_month(raw)
    except ValueError as exc:
        raise ApiError(400, "invalid_parameter", f"{what} {exc}") from None


def _label(year_month: tuple[int, int]) -> str:
    return commitments.month_label(year_month)


def _optional_month() -> tuple[int, int] | None:
    raw = request.args.get("month")
    return _month(raw) if raw else None


def admin_finops_list(resource: str):
    spec = RESOURCES[resource]
    module_name, _, function_name = spec["source"].partition(":")
    function = getattr(importlib.import_module(module_name), function_name)
    filters = {}
    for name in spec["filters"]:
        value = request.args.get(name) or None
        if value is not None and name == "month":
            value = _label(_month(value))
        filters[name] = value
    return ok(serialize_many(spec["kind"], function(g.conn, **filters)))


# -- commitments --------------------------------------------------------------


def admin_commitment_purchase():
    params = payloads.read("commitment_purchase")
    commitment = commitments.purchase(
        g.conn,
        params["instance_type"],
        params["hours_per_month"],
        params["usd_per_hour"],
        params["start_month"],
        params["end_month"],
        params.get("note", ""),
    )
    return ok(serialize("commitment", commitment), 201)


def admin_commitment_end(commitment_id: int):
    params = payloads.read("commitment_end")
    return ok(serialize("commitment", commitments.end(g.conn, commitment_id, params["last_month"])))


def admin_commitment_utilisation():
    month = _optional_month()
    job_costs.record_costs(g.conn)
    include_open = request.args.get("open") in ("1", "true")
    rows = commitments.utilisation(g.conn, month and _label(month), include_open=include_open)
    return ok(records(rows))


# -- budget -------------------------------------------------------------------


def admin_budget_set(month: str):
    params = payloads.read("budget_set")
    entry = budget.set_budget(g.conn, *_month(month), params["budget_usd"], params.get("note", ""))
    return ok(serialize("budget", entry))


def admin_budget_status():
    month = _optional_month()
    return ok(record(budget.status(g.conn, *(month or (None, None)))))


def admin_budget_check():
    return ok(serialize_many("budget_alert", budget.check(g.conn)))


# -- reconciliation -----------------------------------------------------------


def admin_bill_import():
    params = payloads.read("bill_import")
    month = _label(params["month"]) if "month" in params else None
    bill = reconcile.import_bill(
        g.conn, params["csv"], month, source="api", replace=params.get("replace", False)
    )
    kept = reconcile.keep_upload(params["csv"], bill["month"])
    return ok(serialize("aws_bill", bill), 201, kept_as=kept.name)


def admin_reconcile_run():
    params = payloads.read("reconcile_run")
    run = reconcile.run(g.conn, *params["month"])
    return ok(serialize("reconciliation_run", run), 201)


def admin_reconcile_show(month: str):
    """The latest run for a month with its findings; ``?all=1`` adds matched lines."""
    run = reconcile.latest(g.conn, _label(_month(month)))
    status = request.args.get("status") or None
    everything = request.args.get("all") in ("1", "true") or status is not None
    found = reconcile.items(g.conn, run["id"], status, findings_only=not everything)
    data = serialize("reconciliation_run", run)
    data["items"] = serialize_many("reconciliation_item", found)
    return ok(data)


def admin_reconcile_expected(month: str):
    lines = reconcile.expected_lines(g.conn, *_month(month))
    return Response(reconcile.render_csv(lines), mimetype="text/csv")


# -- journal ------------------------------------------------------------------


def admin_export_journal():
    month = _optional_month()
    if month is None:
        raise ApiError(400, "invalid_parameter", "month is required")
    fmt = request.args.get("format", "json")
    if fmt not in exports.FORMATS:
        raise ApiError(400, "invalid_parameter", f"format must be one of {', '.join(exports.FORMATS)}")
    text, entry = exports.export_journal(g.conn, *month, fmt)
    if fmt == "csv":
        return Response(text, mimetype="text/csv")
    return ok(exports.journal(g.conn, *month), export=serialize("journal_export", entry))


# -- zone health --------------------------------------------------------------


def admin_zone_health():
    window_days = query.int_arg(request.args, "window_days", None)
    if window_days is not None and window_days < 1:
        raise ApiError(400, "invalid_parameter", "window_days must be at least 1")
    scores = health.zone_scores(g.conn, aws_mod.get_client(), window_days)
    return ok(serialize_many("zone_health", scores))
