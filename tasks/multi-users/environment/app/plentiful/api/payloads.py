"""Request body schemas. ``"int?"`` marks an optional field.

The type names are keys of ``TYPES``. Money is ``"usd"``: a string, never a number.
"""

from __future__ import annotations

import re

from flask import request

from .. import clock, periods

from .errors import ApiError

SCHEMAS = {
    "evaluation_submit": {
        "suite": "str",
        "model_name": "str",
        "trials": "int",
        "priority": "int?",
    },
    "suite_create": {
        "slug": "str",
        "name": "str",
        "description": "str?",
        "gpu_type": "str",
        "gpus_per_shard": "int",
        "trials_per_shard": "int",
        "shard_runtime_s": "int",
    },
    "account_create": {"name": "str", "owner_email": "str"},
    "quota_set": {"quota": "int"},
    "job_fail": {"reason": "str?"},
    "job_result": {"trials_passed": "int"},
    "quote": {"suite": "str", "trials": "int"},
    "suite_price_set": {"usd_per_trial": "usd", "effective_from": "timestamp?"},
    "aws_price_set": {"usd_per_hour": "usd", "effective_from": "timestamp?"},
    "discount_set": {"min_subtotal_usd": "usd", "percent": "usd"},
    "credit_grant": {
        "amount_usd": "usd",
        "kind": "str?",
        "expires_at": "timestamp?",
        "note": "str?",
    },
    "invoice_run": {"month": "month", "account_id": "int?"},
    "invoice_pay": {"payment_reference": "str?"},
    "invoice_void": {"reason": "str?"},
    "commitment_purchase": {
        "instance_type": "str",
        "hours_per_month": "int",
        "usd_per_hour": "usd",
        "start_month": "month",
        "end_month": "month",
        "note": "str?",
    },
    "commitment_end": {"last_month": "month"},
    "budget_set": {"budget_usd": "usd", "note": "str?"},
    "bill_import": {"csv": "str", "month": "month?", "replace": "bool?"},
    "reconcile_run": {"month": "month"},
    "webhook_set": {"url": "str?"},
    "events_ack": {"event_id": "int"},
    "tier_set": {"tier": "str"},
    "tier_limits_set": {"requests_per_minute": "int", "burst": "int"},
    "digest_send": {"day": "date?"},
}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
_USD_RE = re.compile(r"^\d+(\.\d+)?$")


def parse_timestamp(raw) -> str:
    """A ``YYYY-MM-DD`` date or a full UTC timestamp, in stored form."""
    if not isinstance(raw, str):
        raise ValueError("must be a date or a UTC timestamp")
    if _DATE_RE.match(raw):
        raw += "T00:00:00Z"
    try:
        return clock.iso(clock.parse(raw))
    except ValueError:
        raise ValueError("must be a date or a UTC timestamp") from None


def parse_date(raw) -> str:
    """A ``YYYY-MM-DD`` day."""
    if not isinstance(raw, str) or not _DATE_RE.match(raw):
        raise ValueError("must be a day such as 2026-03-02")
    try:
        clock.parse(raw + "T00:00:00Z")
    except ValueError:
        raise ValueError("must be a day such as 2026-03-02") from None
    return raw


def parse_month(raw) -> tuple[int, int]:
    """``'2026-03'`` as ``(2026, 3)``."""
    match = _MONTH_RE.match(raw) if isinstance(raw, str) else None
    if not match:
        raise ValueError("must be a month such as 2026-03")
    year, month = int(match[1]), int(match[2])
    try:
        periods.month_bounds(year, month)
    except ValueError:
        raise ValueError("must be a month such as 2026-03") from None
    return year, month


def _typed(python_type, type_name: str):
    def check(value):
        # bool is an int in Python; "trials": true is not a count.
        if not isinstance(value, python_type) or (
            isinstance(value, bool) and python_type is not bool
        ):
            raise ValueError(f"must be of type {type_name}")
        return value

    return check


def _usd(value) -> str:
    """Dollar amounts arrive as strings such as "12.50". JSON numbers are floats."""
    if not isinstance(value, str) or not _USD_RE.match(value):
        raise ValueError('must be a dollar amount in a string, such as "12.50"')
    return value


# Each checker returns the value to hand on, or raises ValueError saying what is wrong.
TYPES = {
    "str": _typed(str, "str"),
    "int": _typed(int, "int"),
    "bool": _typed(bool, "bool"),
    "usd": _usd,
    "timestamp": parse_timestamp,
    "date": parse_date,
    "month": parse_month,
}


def read(schema_name: str) -> dict:
    """Validate the JSON body against a schema and return only its fields."""
    schema = SCHEMAS[schema_name]
    body = request.get_json(silent=True)
    if body is None:
        if request.get_data(as_text=True).strip():
            raise ApiError(400, "invalid_request", "request body must be valid JSON")
        body = {}
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_request", "request body must be a JSON object")

    unknown = sorted(set(body) - set(schema))
    if unknown:
        raise ApiError(400, "invalid_request", f"unknown field: {unknown[0]}")

    out = {}
    for field, spec in schema.items():
        type_name = spec.rstrip("?")
        if body.get(field) is None:
            if not spec.endswith("?"):
                raise ApiError(400, "invalid_request", f"{field} is required")
            continue
        try:
            out[field] = TYPES[type_name](body[field])
        except ValueError as exc:
            raise ApiError(400, "invalid_request", f"{field} {exc}") from None
    return out
