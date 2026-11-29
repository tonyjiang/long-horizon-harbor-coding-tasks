"""Webhooks: an account's evaluation events, posted to a URL it chose.

An account with a ``webhook_url`` gets one delivery for each customer-visible
``evaluation.*`` event of its own evaluations. The handler subscribed in
``register`` only queues the delivery, inside the transaction that emitted
the event; ``deliver_due`` sends what is due, and is meant for cron like
``budget check`` (``plentiful webhook deliver``).

Each request is signed so that the receiver can tell it came from us: the
``X-Plentiful-Signature`` header is ``sha256=`` followed by the hex
HMAC-SHA256 of the exact body bytes, keyed with the account's API key. The
customer already holds that key, so there is no second secret to hand over
or to rotate. The signature is made when the request is sent, with the key
the account has at that moment.

There is no network here. Like the EC2 stand-in, sending is simulated: a
request is written to ``<webhooks_dir>/<account id>/<delivery id>.json``
(url, headers and body) and counts as delivered. A host under ``.invalid``
never resolves (RFC 2606), so a URL there fails; that is how tests and
rehearsals exercise the retries. A failed attempt is tried again after each
delay in ``RETRY_DELAYS_S`` in turn, by the clock; after the last one the
delivery is ``failed`` and stays so.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from . import accounts, clock, config, events, evaluations
from .db import transaction

PENDING, DELIVERED, FAILED = "pending", "delivered", "failed"
STATUSES = (PENDING, DELIVERED, FAILED)

# The evaluation events a customer sees in GET /v1/events. shard_retried is
# about how we run an evaluation and is never sent.
EVENTS = (
    "evaluation.submitted",
    "evaluation.started",
    "evaluation.completed",
    "evaluation.partial",
    "evaluation.failed",
    "evaluation.cancelled",
)
PAYLOAD_KEYS = ("evaluation_id", "suite", "trials", "trials_completed", "trials_passed")

# Seconds to wait after the 1st, 2nd, ... failed attempt. Six attempts in all.
RETRY_DELAYS_S = (60, 300, 1800, 7200, 43200)

SIGNATURE_HEADER = "X-Plentiful-Signature"
USER_AGENT = "Plentiful-Webhooks/1.0"


class DeliveryFailed(Exception):
    pass


# -- queueing ------------------------------------------------------------------


def queue_for_event(conn, name: str, payload: dict) -> None:
    """Event handler: queue a delivery if the evaluation's account wants one."""
    if name not in EVENTS:
        return
    evaluation = evaluations.get(conn, payload["evaluation_id"])
    account = accounts.get(conn, evaluation.account_id)
    if not account.webhook_url:
        return
    # Handlers are not told the event's id. emit has just inserted it, in this
    # transaction, so it is the newest event of that name.
    event_id = conn.execute(
        "SELECT MAX(id) FROM events WHERE name = ?", (name,)
    ).fetchone()[0]
    with transaction(conn):
        conn.execute(
            "INSERT INTO webhook_deliveries (account_id, event_id, event_name, url, status,"
            " attempts, next_attempt_at, created_at) VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
            (account.id, event_id, name, account.webhook_url, PENDING, clock.now_iso(),
             clock.now_iso()),
        )


def register() -> None:
    if queue_for_event not in events._handlers["evaluation.*"]:
        events.subscribe("evaluation.*", queue_for_event)


# -- the request ---------------------------------------------------------------


def sign(body: bytes, api_key: str) -> str:
    return "sha256=" + hmac.new(api_key.encode(), body, hashlib.sha256).hexdigest()


def body_for(conn, delivery) -> bytes:
    event = conn.execute("SELECT * FROM events WHERE id = ?", (delivery["event_id"],)).fetchone()
    payload = json.loads(event["payload"])
    document = {
        "delivery_id": delivery["id"],
        "account_id": delivery["account_id"],
        "event": {
            "id": event["id"],
            "name": event["name"],
            "payload": {key: payload[key] for key in PAYLOAD_KEYS if key in payload},
            "created_at": event["created_at"],
        },
    }
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode()


def request_for(conn, delivery) -> dict:
    """The request as it is sent now: url, headers and body."""
    body = body_for(conn, delivery)
    api_key = accounts.get(conn, delivery["account_id"]).api_key
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "X-Plentiful-Delivery": str(delivery["id"]),
        "X-Plentiful-Event": delivery["event_name"],
        SIGNATURE_HEADER: sign(body, api_key),
    }
    return {"url": delivery["url"], "headers": headers, "body": body.decode()}


def _post(directory: Path, delivery, request: dict) -> None:
    """The stand-in for an HTTPS POST. Raises ``DeliveryFailed``."""
    host = urlsplit(request["url"]).hostname or ""
    if host == "invalid" or host.endswith(".invalid"):
        raise DeliveryFailed(f"could not resolve {host}")
    folder = directory / str(delivery["account_id"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{delivery['id']}.json").write_text(json.dumps(request, indent=2) + "\n")


# -- sending -------------------------------------------------------------------


def get(conn, delivery_id: int) -> dict:
    row = conn.execute("SELECT * FROM webhook_deliveries WHERE id = ?", (delivery_id,)).fetchone()
    if row is None:
        raise LookupError(f"no webhook delivery with id {delivery_id}")
    return dict(row)


def deliver_due(conn, directory: Path | None = None) -> list[dict]:
    """Attempt every pending delivery that is due, oldest first. Returns them as they end up."""
    directory = Path(directory) if directory is not None else config.load().webhooks_dir
    now = clock.now()
    due = conn.execute(
        "SELECT * FROM webhook_deliveries WHERE status = ? AND next_attempt_at <= ?"
        " ORDER BY next_attempt_at, id",
        (PENDING, clock.iso(now)),
    ).fetchall()
    attempted = []
    for delivery in due:
        attempts = delivery["attempts"] + 1
        with transaction(conn):
            try:
                _post(directory, delivery, request_for(conn, delivery))
            except DeliveryFailed as exc:
                if attempts > len(RETRY_DELAYS_S):
                    status, next_at = FAILED, None
                else:
                    status = PENDING
                    next_at = clock.iso(now + timedelta(seconds=RETRY_DELAYS_S[attempts - 1]))
                conn.execute(
                    "UPDATE webhook_deliveries SET status = ?, attempts = ?,"
                    " next_attempt_at = ?, last_error = ? WHERE id = ?",
                    (status, attempts, next_at, str(exc), delivery["id"]),
                )
            else:
                conn.execute(
                    "UPDATE webhook_deliveries SET status = ?, attempts = ?,"
                    " next_attempt_at = NULL, delivered_at = ? WHERE id = ?",
                    (DELIVERED, attempts, clock.iso(now), delivery["id"]),
                )
        attempted.append(get(conn, delivery["id"]))
    return attempted


def deliveries(
    conn, account_id: int | None = None, status: str | None = None, limit: int = 100
) -> list[dict]:
    """Deliveries, newest first."""
    rows = conn.execute(
        """
        SELECT * FROM webhook_deliveries
         WHERE (:account_id IS NULL OR account_id = :account_id)
           AND (:status IS NULL OR status = :status)
         ORDER BY id DESC
         LIMIT :limit
        """,
        {"account_id": account_id, "status": status, "limit": limit},
    ).fetchall()
    return [dict(row) for row in rows]
