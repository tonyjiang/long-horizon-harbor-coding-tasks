"""Event log and in-process event bus.

``emit`` appends to the ``events`` table and then calls every handler
subscribed to that name. Handlers are looked up by string, so a typo in an
event name fails silently: check the names in ``EVENT_NAMES`` before adding one.

A handler that raises does not break the caller. The error is logged and the
remaining handlers still run.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections import defaultdict
from typing import Callable

from . import clock

log = logging.getLogger("plentiful.events")

Handler = Callable[[sqlite3.Connection, str, dict], None]

EVENT_NAMES = (
    "account.created",
    "account.suspended",
    "quota.changed",
    "evaluation.submitted",
    "evaluation.started",
    "evaluation.completed",
    "evaluation.partial",
    "evaluation.failed",
    "evaluation.cancelled",
    "evaluation.shard_retried",
    "job.submitted",
    "job.started",
    "job.start_deferred",
    "job.succeeded",
    "job.failed",
    "job.cancelled",
    "aws.instance.launched",
    "aws.instance.terminated",
    "aws.instance.lost",
    "aws.commitment.purchased",
    "aws.commitment.ended",
    "aws.bill.imported",
    "invoice.issued", "invoice.paid", "invoice.voided", "credit.granted",
    "quota.low",
    "import.completed",
    "budget.changed",
    "budget.forecast_warning",
    "budget.forecast_exceeded",
    "reconcile.completed",
    "reconcile.discrepancies",
    "export.journal",
    "export.contacts",
)

_handlers: dict[str, list[Handler]] = defaultdict(list)


def subscribe(name: str, handler: Handler) -> None:
    """Subscribe to an event name, or to a prefix such as ``job.*``."""
    _handlers[name].append(handler)


def reset_handlers() -> None:
    _handlers.clear()


def _matching(name: str) -> list[Handler]:
    matched = list(_handlers.get(name, ()))
    parts = name.split(".")
    for i in range(len(parts) - 1, 0, -1):
        matched.extend(_handlers.get(".".join(parts[:i]) + ".*", ()))
    matched.extend(_handlers.get("*", ()))
    return matched


def emit(conn: sqlite3.Connection, name: str, payload: dict) -> int:
    cursor = conn.execute(
        "INSERT INTO events (name, payload, created_at) VALUES (?, ?, ?)",
        (name, json.dumps(payload, sort_keys=True), clock.now_iso()),
    )
    for handler in _matching(name):
        try:
            handler(conn, name, payload)
        except Exception:  # noqa: BLE001 - a bad handler must not fail the job
            log.exception("handler failed for %s", name)
    return cursor.lastrowid


def history(conn: sqlite3.Connection, name: str | None = None, limit: int = 100) -> list[dict]:
    if name is None:
        rows = conn.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM events WHERE name = ? ORDER BY id DESC LIMIT ?", (name, limit)
        ).fetchall()
    return [
        {
            "id": r["id"],
            "name": r["name"],
            "payload": json.loads(r["payload"]),
            "created_at": r["created_at"],
        }
        for r in reversed(rows)
    ]
