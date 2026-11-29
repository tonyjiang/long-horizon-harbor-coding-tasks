"""Customer accounts. Each account has one owner, identified by email."""

from __future__ import annotations

import re
import secrets
import sqlite3
from dataclasses import dataclass

from . import clock, events
from .db import transaction

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_URL_RE = re.compile(r"^https?://[^/\s:]+(:\d+)?(/\S*)?$")


class AccountError(ValueError):
    pass


class AccountNotFound(LookupError):
    pass


@dataclass(frozen=True)
class Account:
    id: int
    name: str
    owner_email: str
    api_key: str
    status: str
    created_at: str
    webhook_url: str | None = None
    tier: str = "standard"
    events_cursor: int = 0

    @property
    def is_active(self) -> bool:
        return self.status == "active"


def _from_row(row: sqlite3.Row) -> Account:
    return Account(**{key: row[key] for key in row.keys()})


def create(conn, name: str, owner_email: str) -> Account:
    name = name.strip()
    owner_email = owner_email.strip().lower()
    if not name:
        raise AccountError("account name is required")
    if not _EMAIL_RE.match(owner_email):
        raise AccountError(f"invalid owner email: {owner_email!r}")
    with transaction(conn):
        if conn.execute("SELECT 1 FROM accounts WHERE name = ?", (name,)).fetchone():
            raise AccountError(f"account name already taken: {name!r}")
        cursor = conn.execute(
            "INSERT INTO accounts (name, owner_email, api_key, status, created_at)"
            " VALUES (?, ?, ?, 'active', ?)",
            (name, owner_email, "pk_live_" + secrets.token_hex(16), clock.now_iso()),
        )
        account = get(conn, cursor.lastrowid)
        events.emit(conn, "account.created", {"account_id": account.id, "name": name})
    return account


def get(conn, account_id: int) -> Account:
    row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if row is None:
        raise AccountNotFound(f"no account with id {account_id}")
    return _from_row(row)


def get_by_api_key(conn, api_key: str) -> Account | None:
    row = conn.execute("SELECT * FROM accounts WHERE api_key = ?", (api_key,)).fetchone()
    return _from_row(row) if row else None


def list_all(conn) -> list[Account]:
    rows = conn.execute("SELECT * FROM accounts ORDER BY id").fetchall()
    return [_from_row(r) for r in rows]


def set_status(conn, account_id: int, status: str) -> Account:
    if status not in ("active", "suspended"):
        raise AccountError(f"invalid status: {status!r}")
    with transaction(conn):
        get(conn, account_id)
        conn.execute("UPDATE accounts SET status = ? WHERE id = ?", (status, account_id))
        if status == "suspended":
            events.emit(conn, "account.suspended", {"account_id": account_id})
    return get(conn, account_id)


def set_webhook_url(conn, account_id: int, url: str | None) -> Account:
    """Where the account's evaluation events are posted; ``None`` stops them."""
    if url is not None:
        url = url.strip()
        if not _URL_RE.match(url):
            raise AccountError(f"invalid webhook url: {url!r}")
    with transaction(conn):
        get(conn, account_id)
        conn.execute("UPDATE accounts SET webhook_url = ? WHERE id = ?", (url, account_id))
    return get(conn, account_id)


def set_tier(conn, account_id: int, tier: str) -> Account:
    """Move the account to another contract tier (see ``ratelimit``)."""
    with transaction(conn):
        get(conn, account_id)
        known = conn.execute("SELECT 1 FROM rate_limit_tiers WHERE tier = ?", (tier,)).fetchone()
        if known is None:
            raise AccountError(f"unknown tier: {tier!r}")
        conn.execute("UPDATE accounts SET tier = ? WHERE id = ?", (tier, account_id))
    return get(conn, account_id)
