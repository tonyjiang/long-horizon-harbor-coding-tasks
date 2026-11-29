"""Field tables for everything the API returns.

An entry is either a field name, or ``"public_name:source_name"`` when the
JSON key differs from the attribute or column it is read from. Sources may be
dataclasses, ``sqlite3.Row`` objects or plain dicts.

The customer kinds (``CUSTOMER_KINDS``) must never name a GPU, job, instance,
region, zone, quota, AWS cost or margin field. Everything about how an
evaluation is run and what it costs us belongs to the ``*_admin`` kinds and
to ``record``, which only the /v1/admin routes use.

Money leaves as a string with two decimal places ("12.50"), hourly AWS prices
with four ("1.0060"). Never a float. Kinds listed in ``FORMATTERS`` are the
exception: their decimals leave exactly as stored, because AWS states bill
lines to six places and rounding them would hide what reconciliation found.
"""

from __future__ import annotations

import sqlite3
import sys
from decimal import Decimal

from .. import money

EVALUATION_FIELDS = [
    "id",
    "suite:suite_slug",
    "model_name",
    "status",
    "priority",
    "trials_requested",
    "trials_completed",
    "trials_passed",
    "progress",
    "score",
    "submitted_at",
    "started_at",
    "finished_at",
]

INVOICE_FIELDS = [
    "id",
    "number",
    "status",
    "period_start",
    "period_end",
    "bill_to_name",
    "bill_to_email",
    "trials",
    "subtotal_usd",
    "discount_percent",
    "discount_usd",
    "credit_applied_usd",
    "total_usd",
    "issued_at",
    "due_at",
    "paid_at",
    "voided_at",
]

JOB_FIELDS = [
    "id",
    "account_id",
    "evaluation_id",
    "shard_id",
    "name",
    "gpu_type",
    "gpu_count",
    "status",
    "priority",
    "max_runtime_s",
    "submitted_at",
    "started_at",
    "ended_at",
    "failure_reason",
    "start_attempts",
    "last_error",
    "region:aws_region",
    "zone:aws_az",
]

FIELDS = {
    # -- customer --
    "account": [
        "id",
        "name",
        "owner_email",
        "status",
        "created_at",
        "webhook_url",
        "tier",
        "events_cursor",
    ],
    "suite": ["slug", "name", "description"],
    "evaluation": EVALUATION_FIELDS,
    "shard": [
        "index:shard_index",
        "status",
        "trials",
        "trials_completed",
        "trials_passed",
        "finished_at",
    ],
    "event": ["id", "name", "payload", "created_at"],
    "price": ["suite:suite_slug", "name:suite_name", "usd_per_trial", "effective_from"],
    "quote": ["suite", "trials", "usd_per_trial", "charge_usd"],
    "unbilled": ["suite:suite_slug", "evaluations", "trials:trials_charged", "charge_usd"],
    "invoice": INVOICE_FIELDS,
    "invoice_line": [
        "position",
        "kind",
        "suite:suite_slug",
        "description",
        "evaluations",
        "trials",
        "line_usd",
    ],
    "invoice_evaluation": [
        "evaluation_id",
        "suite:suite_slug",
        "model_name",
        "status",
        "trials_requested",
        "trials_charged",
        "charge_usd",
    ],
    "credit_grant": [
        "id",
        "kind",
        "credit_usd",
        "remaining_usd",
        "expires_at",
        "expired",
        "granted_at",
    ],
    "credit_entry": [
        "id",
        "entry",
        "credit_usd",
        "created_at",
        "grant_id",
        "kind",
        "invoice_id",
        "invoice_number",
    ],
    # -- admin --
    "invoice_admin": ["account_id"]
    + INVOICE_FIELDS
    + ["payment_reference", "void_reason", "created_at", "updated_at"],
    "credit_grant_admin": [
        "id",
        "account_id",
        "kind",
        "credit_usd",
        "remaining_usd",
        "expires_at",
        "expired",
        "note",
        "granted_at",
    ],
    "account_admin": [
        "id",
        "name",
        "owner_email",
        "api_key",
        "status",
        "created_at",
        "webhook_url",
        "tier",
        "events_cursor",
    ],
    "suite_admin": [
        "slug",
        "name",
        "description",
        "gpu_type",
        "gpus_per_shard",
        "trials_per_shard",
        "shard_runtime_s",
        "active",
        "created_at",
    ],
    "evaluation_admin": ["account_id"] + EVALUATION_FIELDS,
    "shard_admin": [
        "id",
        "index:shard_index",
        "status",
        "trials",
        "attempts",
        "trials_completed",
        "trials_passed",
        "failure_reason",
        "finished_at",
    ],
    "job_admin": JOB_FIELDS,
    "instance": [
        "instance_id:aws_instance_id",
        "instance_type",
        "zone:az",
        "launched_at",
        "terminated_at",
    ],
    "gpu_type": ["name", "display_name", "instance_type", "vram_gb"],
    "capacity": ["gpu_type", "quota", "in_use", "available"],
    "quota": ["gpu_type", "quota", "in_use", "available", "updated_at"],
    "usage": [
        "id",
        "job_id",
        "account_id",
        "gpu_type",
        "gpu_count",
        "instance_type",
        "started_at",
        "ended_at",
        "gpu_seconds",
        "gpu_hours",
    ],
    "fleet_instance": [
        "instance_id",
        "arn",
        "instance_type",
        "zone:az",
        "state",
        "state_reason",
        "launched_at",
        "terminated_at",
        "job_id",
        "account_id",
    ],
    # -- admin: commitments, budget, reconciliation, journal, zone health --
    "commitment": [
        "id",
        "instance_type",
        "hours_per_month",
        "usd_per_hour",
        "start_month",
        "end_month",
        "note",
        "created_at",
    ],
    "budget": ["month", "budget_usd", "note", "updated_at"],
    "budget_alert": [
        "id",
        "month",
        "threshold_percent",
        "budget_usd",
        "spent_usd",
        "forecast_usd",
        "created_at",
    ],
    "aws_bill": [
        "id",
        "month",
        "source",
        "sha256",
        "usage_lines",
        "fee_lines",
        "usage_usd",
        "fees_usd",
        "total_usd",
        "imported_at",
    ],
    "reconciliation_run": [
        "id",
        "month",
        "bill_id",
        "status",
        "matched",
        "missing_on_ours",
        "missing_on_theirs",
        "drifted",
        "billed_usd",
        "booked_usd",
        "difference_usd",
        "created_at",
    ],
    "reconciliation_item": [
        "kind",
        "status",
        "instance_id:aws_instance_id",
        "job_id",
        "instance_type",
        "billed_seconds",
        "expected_seconds",
        "billed_usd",
        "expected_usd",
        "difference_usd",
    ],
    "journal_export": [
        "id",
        "month",
        "format",
        "lines",
        "debit_usd",
        "credit_usd",
        "sha256",
        "exported_at",
    ],
    "zone_health": ["zone", "window_days", "launched", "lost", "loss_percent", "avoided"],
    # -- admin: webhooks, rate limits, digests, the CRM export --
    "webhook_delivery": [
        "id",
        "account_id",
        "event_id",
        "event_name",
        "url",
        "status",
        "attempts",
        "next_attempt_at",
        "last_error",
        "created_at",
        "delivered_at",
    ],
    "rate_limit_tier": ["tier", "requests_per_minute", "burst", "updated_at"],
    "digest": ["id", "account_id", "day", "recipient", "evaluations", "outbox_id", "created_at"],
    "contact_export": ["id", "month", "format", "accounts", "sha256", "exported_at"],
}

# kind -> the function in this module that turns its values into JSON.
# Anything not listed uses ``plain``.
FORMATTERS = {"reconciliation_item": "exact"}

CUSTOMER_KINDS = [
    "account",
    "suite",
    "evaluation",
    "shard",
    "event",
    "price",
    "quote",
    "unbilled",
    "invoice",
    "invoice_line",
    "invoice_evaluation",
    "credit_grant",
    "credit_entry",
]

# The keys of an evaluation.* event payload that a customer may see.
CUSTOMER_EVENT_PAYLOAD = ["evaluation_id", "suite", "trials", "trials_completed", "trials_passed"]

# SQLite hands these back as 0 or 1.
BOOLEAN_FIELDS = ["active", "expired"]


def _read(source, name: str):
    if isinstance(source, (dict, sqlite3.Row)):
        return source[name]
    return getattr(source, name)


def plain(name: str, value):
    """A value as it goes into JSON: money and prices become strings."""
    if isinstance(value, Decimal):
        return money.rate_text(value) if name.endswith("usd_per_hour") else money.text(value)
    if name in BOOLEAN_FIELDS and value is not None:
        return bool(value)
    return value


def exact(name: str, value):
    """Like ``plain``, but a decimal keeps every place it was stored with."""
    if isinstance(value, Decimal):
        return format(value, "f")
    return plain(name, value)


def serialize(kind: str, source) -> dict:
    formatter = getattr(sys.modules[__name__], FORMATTERS.get(kind, "plain"))
    out = {}
    for field in FIELDS[kind]:
        public, _, origin = field.partition(":")
        out[public] = formatter(public, _read(source, origin or public))
    return out


def serialize_many(kind: str, sources) -> list[dict]:
    return [serialize(kind, source) for source in sources]


def record(row: dict) -> dict:
    """Every column of an admin report row, as the query named them."""
    return {name: plain(name, value) for name, value in row.items()}


def records(rows) -> list[dict]:
    return [record(row) for row in rows]


def customer_event(event: dict) -> dict:
    """An event with its payload cut down to ``CUSTOMER_EVENT_PAYLOAD``."""
    payload = {k: event["payload"][k] for k in CUSTOMER_EVENT_PAYLOAD if k in event["payload"]}
    return serialize("event", {**event, "payload": payload})
