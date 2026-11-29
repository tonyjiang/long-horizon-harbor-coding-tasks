"""The customer's event feed, and how far each account has read it.

``GET /v1/events`` lists the events about an account's evaluations. A client
that polls it acknowledges what it has processed with ``POST /v1/events/ack``,
which moves ``accounts.events_cursor`` to that event's id; a later request
without ``since`` starts after the cursor, so every poller of the account
picks up where the last one left off. The cursor only moves forward:
acknowledging an older event changes nothing. ``since=0`` reads from the start.
"""

from __future__ import annotations

from . import accounts
from .db import transaction

# The events a customer sees. evaluation.shard_retried is left out: it
# describes how we run an evaluation.
CUSTOMER_EVENTS = (
    "evaluation.submitted",
    "evaluation.started",
    "evaluation.completed",
    "evaluation.partial",
    "evaluation.failed",
    "evaluation.cancelled",
)


class FeedError(ValueError):
    pass


def cursor(conn, account_id: int) -> int:
    return accounts.get(conn, account_id).events_cursor


def ack(conn, account_id: int, event_id: int) -> int:
    """Acknowledge everything up to ``event_id``. Returns the cursor as it now stands."""
    if event_id < 0:
        raise FeedError("event_id cannot be negative")
    newest = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
    if event_id > newest:
        raise FeedError(f"there is no event {event_id} yet")
    with transaction(conn):
        accounts.get(conn, account_id)
        conn.execute(
            "UPDATE accounts SET events_cursor = MAX(events_cursor, ?) WHERE id = ?",
            (event_id, account_id),
        )
    return cursor(conn, account_id)


def latest(conn, account_id: int) -> int:
    """The id of the newest event the account can see in its feed, or 0."""
    names = ", ".join("?" for _ in CUSTOMER_EVENTS)
    row = conn.execute(
        f"""
        SELECT COALESCE(MAX(id), 0) FROM events
         WHERE name IN ({names})
           AND CAST(json_extract(payload, '$.evaluation_id') AS INTEGER)
               IN (SELECT id FROM evaluations WHERE account_id = ?)
        """,
        (*CUSTOMER_EVENTS, account_id),
    ).fetchone()
    return row[0]
