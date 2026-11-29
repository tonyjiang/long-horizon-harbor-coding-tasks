"""List endpoints: filter, sort and paginate from a table of column names.

Each resource whitelists the query parameters it filters on (parameter name
to SQL column) and the columns it can be sorted by. Nothing from the request
reaches SQL except through these tables.

Pagination has two modes. Sorting by ``id`` (the default) pages with an opaque
``cursor``; any other sort, or an explicit ``page`` parameter, pages with
``page`` and ``per_page`` and reports a total.
"""

from __future__ import annotations

import base64
import binascii

from .. import evaluations, gpu, jobs
from ..billing import invoices
from . import settings
from .errors import ApiError

# evaluation.shard_retried is left out: it describes how we run an evaluation.
CUSTOMER_EVENTS = [
    "evaluation.submitted",
    "evaluation.started",
    "evaluation.completed",
    "evaluation.partial",
    "evaluation.failed",
    "evaluation.cancelled",
]

EVALUATION_SORTS = [
    "id",
    "priority",
    "trials_requested",
    "submitted_at",
    "started_at",
    "finished_at",
]

RESOURCES = {
    "evaluations": {
        "table": "evaluations",
        "filters": {"status": "status", "suite": "suite_slug"},
        "choices": {"status": evaluations.STATUSES},
        "sortable": EVALUATION_SORTS,
        "default_sort": "-id",
    },
    "events": {
        "table": "events",
        "filters": {
            "name": "name",
            "evaluation_id": "CAST(json_extract(payload, '$.evaluation_id') AS TEXT)",
        },
        "choices": {"name": CUSTOMER_EVENTS},
        "sortable": ["id"],
        "default_sort": "id",
    },
    "admin_evaluations": {
        "table": "evaluations",
        "filters": {"status": "status", "suite": "suite_slug", "account_id": "account_id"},
        "choices": {"status": evaluations.STATUSES},
        "sortable": EVALUATION_SORTS + ["account_id"],
        "default_sort": "-id",
    },
    "admin_jobs": {
        "table": "jobs",
        "filters": {
            "status": "status",
            "gpu_type": "gpu_type",
            "account_id": "account_id",
            "evaluation_id": "evaluation_id",
        },
        "choices": {"status": jobs.STATUSES, "gpu_type": gpu.names()},
        "sortable": [
            "id",
            "name",
            "priority",
            "gpu_count",
            "submitted_at",
            "started_at",
            "ended_at",
        ],
        "default_sort": "-id",
    },
    # Customers see an invoice once it has been issued, and from then on.
    "invoices": {
        "table": "invoices",
        "filters": {"status": "status"},
        "choices": {"status": ("issued", "paid", "void")},
        "sortable": ["id", "period_start", "issued_at", "due_at"],
        "default_sort": "-id",
    },
    "admin_invoices": {
        "table": "invoices",
        "filters": {"status": "status", "account_id": "account_id"},
        "choices": {"status": invoices.STATUSES},
        "sortable": ["id", "account_id", "period_start", "issued_at", "due_at"],
        "default_sort": "-id",
    },
    "accounts": {
        "table": "accounts",
        "filters": {"status": "status"},
        "choices": {"status": ("active", "suspended")},
        "sortable": ["id", "name", "created_at"],
        "default_sort": "id",
    },
}


def int_arg(
    args, name: str, default: int | None, minimum: int = 1, maximum: int | None = None
) -> int | None:
    raw = args.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ApiError(400, "invalid_parameter", f"{name} must be an integer") from None
    if value < minimum:
        raise ApiError(400, "invalid_parameter", f"{name} must be at least {minimum}")
    return min(value, maximum) if maximum is not None else value


def parse_sort(spec: dict, raw: str | None) -> tuple[str, str]:
    raw = raw or spec["default_sort"]
    column = raw.lstrip("-")
    if column not in spec["sortable"]:
        allowed = ", ".join(spec["sortable"])
        raise ApiError(400, "invalid_sort", f"cannot sort by {column!r}; use one of: {allowed}")
    return column, "DESC" if raw.startswith("-") else "ASC"


def encode_cursor(row_id: int) -> str:
    return base64.urlsafe_b64encode(f"id:{row_id}".encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> int:
    try:
        text = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        prefix, _, row_id = text.partition(":")
        if prefix != "id":
            raise ValueError(text)
        return int(row_id)
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise ApiError(400, "invalid_cursor", "cursor is not valid") from None


def _filters(spec: dict, args) -> tuple[list[str], list]:
    clauses, params = [], []
    for param, column in spec["filters"].items():
        value = args.get(param)
        if value is None or value == "":
            continue
        choices = spec.get("choices", {}).get(param)
        if choices is not None and value not in choices:
            raise ApiError(400, "invalid_filter", f"unknown {param}: {value!r}")
        clauses.append(f"{column} = ?")
        params.append(value)
    return clauses, params


def select(conn, resource: str, args, where: list[str] = (), params: list = ()):
    """Run a list query. ``where`` and ``params`` scope it, e.g. to one account.

    Returns ``(rows, pagination)``.
    """
    spec = RESOURCES[resource]
    limits = settings.load()
    clauses, values = _filters(spec, args)
    clauses = list(where) + clauses
    values = list(params) + values
    column, direction = parse_sort(spec, args.get("sort"))

    if "page" in args or column != "id":
        if args.get("cursor"):
            raise ApiError(400, "invalid_cursor", "cursor only works when sorting by id")
        return _select_page(conn, spec, args, clauses, values, column, direction, limits)
    return _select_cursor(conn, spec, args, clauses, values, direction, limits)


def _where(clauses: list[str]) -> str:
    return (" WHERE " + " AND ".join(clauses)) if clauses else ""


def _select_cursor(conn, spec, args, clauses, values, direction, limits):
    limit = int_arg(args, "limit", limits.default_page_size, maximum=limits.max_page_size)
    if args.get("cursor"):
        clauses = clauses + ["id < ?" if direction == "DESC" else "id > ?"]
        values = values + [decode_cursor(args["cursor"])]
    rows = conn.execute(
        f"SELECT * FROM {spec['table']}{_where(clauses)} ORDER BY id {direction} LIMIT ?",
        (*values, limit + 1),
    ).fetchall()
    has_more = len(rows) > limit
    rows = rows[:limit]
    return rows, {
        "mode": "cursor",
        "limit": limit,
        "has_more": has_more,
        "next_cursor": encode_cursor(rows[-1]["id"]) if has_more else None,
    }


def _select_page(conn, spec, args, clauses, values, column, direction, limits):
    page = int_arg(args, "page", 1)
    per_page = int_arg(
        args, "per_page", limits.default_page_size, maximum=limits.max_page_size
    )
    where = _where(clauses)
    total = conn.execute(
        f"SELECT COUNT(*) FROM {spec['table']}{where}", values
    ).fetchone()[0]
    rows = conn.execute(
        f"SELECT * FROM {spec['table']}{where}"
        f" ORDER BY {column} {direction}, id {direction} LIMIT ? OFFSET ?",
        (*values, per_page, (page - 1) * per_page),
    ).fetchall()
    return rows, {
        "mode": "page",
        "page": page,
        "per_page": per_page,
        "total": total,
        "total_pages": (total + per_page - 1) // per_page,
    }
