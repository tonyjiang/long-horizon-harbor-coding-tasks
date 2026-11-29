"""Account credit, in US dollars.

A grant is either ``prepaid`` (the customer wired us money up front) or
``promotional`` (we gave it away), and may expire. ``credit_ledger`` holds
every movement against a grant as a signed amount: the grant itself and any
return are positive, consumption by an invoice is negative. What is left of a
grant is the sum of its ledger rows; nothing stores a balance.

Credit is spent soonest-expiring first. Among grants that expire together,
promotional credit goes before prepaid.
"""

from __future__ import annotations

from decimal import Decimal

from .. import accounts, events, money, periods
from ..db import transaction
from .errors import BillingError

KINDS = ("prepaid", "promotional")


def grant(
    conn,
    account_id: int,
    amount,
    kind: str = "promotional",
    expires_at=None,
    note: str = "",
) -> dict:
    """Give an account credit. Emits ``credit.granted``."""
    if kind not in KINDS:
        raise BillingError(f"credit kind must be one of {KINDS}, got {kind!r}")
    try:
        amount = money.usd(amount)
    except money.MoneyError as exc:
        raise BillingError(str(exc)) from None
    if amount <= 0:
        raise BillingError(f"credit amount must be positive, got {amount}")
    now = periods.timestamp(None)
    if expires_at is not None:
        expires_at = periods.timestamp(expires_at)
        if expires_at <= now:
            raise BillingError(f"credit would already be expired at {expires_at}")
    with transaction(conn):
        accounts.get(conn, account_id)
        cursor = conn.execute(
            "INSERT INTO credit_grants (account_id, kind, credit_usd, expires_at, note,"
            " granted_at) VALUES (?, ?, ?, ?, ?, ?)",
            (account_id, kind, money.text(amount), expires_at, note.strip(), now),
        )
        grant_id = cursor.lastrowid
        conn.execute(
            "INSERT INTO credit_ledger (account_id, grant_id, entry, credit_usd, created_at)"
            " VALUES (?, ?, 'grant', ?, ?)",
            (account_id, grant_id, money.text(amount), now),
        )
        events.emit(
            conn,
            "credit.granted",
            {
                "account_id": account_id,
                "grant_id": grant_id,
                "kind": kind,
                "credit_usd": money.text(amount),
                "expires_at": expires_at,
            },
        )
    return get_grant(conn, grant_id)


_GRANTS = """
    SELECT g.id, g.account_id, g.kind, g.credit_usd, g.expires_at, g.note, g.granted_at,
           usd_sum(l.credit_usd) AS remaining_usd,
           (g.expires_at IS NOT NULL AND g.expires_at <= :now) AS expired
      FROM credit_grants g
      JOIN credit_ledger l ON l.grant_id = g.id
"""


def get_grant(conn, grant_id: int) -> dict:
    money.register(conn)
    row = conn.execute(
        _GRANTS + " WHERE g.id = :grant_id GROUP BY g.id",
        {"grant_id": grant_id, "now": periods.timestamp(None)},
    ).fetchone()
    if row is None:
        raise LookupError(f"no credit grant with id {grant_id}")
    return money.record(row)


def grants(conn, account_id: int) -> list[dict]:
    """Every grant an account has had, with what is left of each."""
    money.register(conn)
    rows = conn.execute(
        _GRANTS + " WHERE g.account_id = :account_id GROUP BY g.id ORDER BY g.id",
        {"account_id": account_id, "now": periods.timestamp(None)},
    ).fetchall()
    return money.records(rows)


def balance(conn, account_id: int, at=None) -> Decimal:
    """Credit an account can spend at ``at`` (default: now). Expired credit is gone."""
    money.register(conn)
    row = conn.execute(
        """
        SELECT COALESCE(usd_sum(l.credit_usd), '0.00') AS balance_usd
          FROM credit_ledger l
          JOIN credit_grants g ON g.id = l.grant_id
         WHERE g.account_id = ?1
           AND (g.expires_at IS NULL OR g.expires_at > ?2)
        """,
        (account_id, periods.timestamp(at)),
    ).fetchone()
    return Decimal(row["balance_usd"])


def balances(conn) -> list[dict]:
    """Spendable credit per account, split by kind. Accounts with none are left out."""
    money.register(conn)
    rows = conn.execute(
        """
        SELECT a.id AS account_id, a.name,
               usd_sum(l.credit_usd) AS balance_usd,
               usd_sum(CASE WHEN g.kind = 'prepaid' THEN l.credit_usd END) AS prepaid_usd,
               usd_sum(CASE WHEN g.kind = 'promotional' THEN l.credit_usd END)
                   AS promotional_usd
          FROM accounts a
          JOIN credit_grants g ON g.account_id = a.id
          JOIN credit_ledger l ON l.grant_id = g.id
         WHERE g.expires_at IS NULL OR g.expires_at > ?
         GROUP BY a.id
        HAVING usd_sum(l.credit_usd) != '0.00'
         ORDER BY a.id
        """,
        (periods.timestamp(None),),
    ).fetchall()
    return money.records(rows)


def ledger(conn, account_id: int) -> list[dict]:
    """Every credit movement for an account, oldest first."""
    rows = conn.execute(
        """
        SELECT l.id, l.entry, l.credit_usd, l.created_at, l.grant_id, g.kind, g.note,
               l.invoice_id, i.number AS invoice_number
          FROM credit_ledger l
          JOIN credit_grants g ON g.id = l.grant_id
          LEFT JOIN invoices i ON i.id = l.invoice_id
         WHERE l.account_id = ?
         ORDER BY l.id
        """,
        (account_id,),
    ).fetchall()
    return money.records(rows)


def consume(conn, account_id: int, invoice_id: int, amount) -> Decimal:
    """Spend up to ``amount`` of an account's credit on an invoice.

    Returns what was actually applied, which is less than ``amount`` when the
    account does not hold enough.
    """
    money.register(conn)
    owed = money.usd(amount)
    applied = money.ZERO
    now = periods.timestamp(None)
    with transaction(conn):
        open_grants = conn.execute(
            """
            SELECT g.id, usd_sum(l.credit_usd) AS remaining_usd
              FROM credit_grants g
              JOIN credit_ledger l ON l.grant_id = g.id
             WHERE g.account_id = ?
               AND (g.expires_at IS NULL OR g.expires_at > ?)
             GROUP BY g.id
            HAVING usd_sum(l.credit_usd) != '0.00'
             ORDER BY g.expires_at IS NULL, g.expires_at, g.kind = 'prepaid', g.id
            """,
            (account_id, now),
        ).fetchall()
        for row in open_grants:
            if owed <= 0:
                break
            take = min(Decimal(row["remaining_usd"]), owed)
            conn.execute(
                "INSERT INTO credit_ledger (account_id, grant_id, invoice_id, entry,"
                " credit_usd, created_at) VALUES (?, ?, ?, 'consume', ?, ?)",
                (account_id, row["id"], invoice_id, money.text(-take), now),
            )
            owed -= take
            applied += take
    return applied


def applied_to(conn, invoice_id: int) -> Decimal:
    """Net credit currently spent on an invoice."""
    money.register(conn)
    row = conn.execute(
        "SELECT COALESCE(usd_neg(usd_sum(credit_usd)), '0.00') AS applied_usd"
        " FROM credit_ledger WHERE invoice_id = ?",
        (invoice_id,),
    ).fetchone()
    return Decimal(row["applied_usd"])


def give_back(conn, invoice_id: int) -> Decimal:
    """Return the credit an invoice consumed, each amount to the grant it came from.

    Safe to call twice: the second call finds nothing left to return. Credit
    returned to a grant that has expired in the meantime stays expired.
    """
    money.register(conn)
    with transaction(conn):
        returned = applied_to(conn, invoice_id)
        conn.execute(
            """
            INSERT INTO credit_ledger (account_id, grant_id, invoice_id, entry,
                                       credit_usd, created_at)
            SELECT account_id, grant_id, invoice_id, 'return',
                   usd_neg(usd_sum(credit_usd)), ?
              FROM credit_ledger
             WHERE invoice_id = ?
             GROUP BY account_id, grant_id
            HAVING usd_sum(credit_usd) != '0.00'
            """,
            (periods.timestamp(None), invoice_id),
        )
    return returned


def release(conn, invoice_id: int) -> None:
    """Forget a draft invoice's consumption, as if it never happened.

    Only for drafts, whose numbers are provisional. Once an invoice has been
    issued its credit moves only through ``give_back``, which leaves a trail.
    """
    with transaction(conn):
        conn.execute("DELETE FROM credit_ledger WHERE invoice_id = ?", (invoice_id,))
