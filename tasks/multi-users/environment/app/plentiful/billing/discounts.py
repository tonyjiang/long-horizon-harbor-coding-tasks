"""Volume discount tiers.

A tier says: an account whose evaluations in a calendar month come to at
least ``min_subtotal_usd`` gets ``percent`` off that month's invoice. The
highest tier reached applies to the whole subtotal, not just to the part
above the threshold.
"""

from __future__ import annotations

from decimal import Decimal

from .. import money, periods
from ..db import transaction
from .errors import BillingError


def set_tier(conn, min_subtotal_usd, percent) -> dict:
    """Create a tier, or change the percentage of the tier at that threshold."""
    try:
        threshold, percent = money.usd(min_subtotal_usd), money.usd(percent)
    except money.MoneyError as exc:
        raise BillingError(str(exc)) from None
    if threshold < 0:
        raise BillingError("min_subtotal_usd cannot be negative")
    if not Decimal(0) <= percent < Decimal(100):
        raise BillingError(f"percent must be at least 0 and below 100, got {percent}")
    with transaction(conn):
        conn.execute(
            "INSERT INTO discount_tiers (min_subtotal_usd, percent, updated_at)"
            " VALUES (?, ?, ?)"
            " ON CONFLICT (min_subtotal_usd) DO UPDATE SET"
            " percent = excluded.percent, updated_at = excluded.updated_at",
            (money.text(threshold), money.text(percent), periods.timestamp(None)),
        )
    row = conn.execute(
        "SELECT * FROM discount_tiers WHERE min_subtotal_usd = ?", (money.text(threshold),)
    ).fetchone()
    return money.record(row)


def remove_tier(conn, min_subtotal_usd) -> bool:
    with transaction(conn):
        cursor = conn.execute(
            "DELETE FROM discount_tiers WHERE min_subtotal_usd = ?",
            (money.text(min_subtotal_usd),),
        )
    return cursor.rowcount == 1


# Thresholds are TEXT; the cast is only for putting them in order.
_BY_THRESHOLD = "CAST(min_subtotal_usd AS REAL)"


def tiers(conn) -> list[dict]:
    """All tiers, lowest threshold first, with the threshold where each one ends."""
    rows = conn.execute(
        f"""
        SELECT min_subtotal_usd,
               LEAD(min_subtotal_usd) OVER (ORDER BY {_BY_THRESHOLD}) AS below_subtotal_usd,
               percent
          FROM discount_tiers
         ORDER BY {_BY_THRESHOLD}
        """
    ).fetchall()
    return money.records(rows)


def tier_for(conn, subtotal_usd) -> dict:
    """The tier reached by a month's evaluation subtotal. No tier means 0%."""
    money.register(conn)
    row = conn.execute(
        f"""
        SELECT min_subtotal_usd, percent
          FROM discount_tiers
         WHERE usd_cmp(min_subtotal_usd, ?) <= 0
         ORDER BY {_BY_THRESHOLD} DESC
         LIMIT 1
        """,
        (money.text(subtotal_usd),),
    ).fetchone()
    if row is None:
        return {"min_subtotal_usd": money.ZERO, "percent": money.ZERO}
    return money.record(row)


def for_invoice(conn, invoice_id: int) -> tuple[str, dict]:
    """An invoice's subtotal, as text, and the tier it reaches."""
    money.register(conn)
    subtotal = conn.execute(
        "SELECT usd_sum(line_usd) FROM invoice_lines WHERE invoice_id = ? AND kind = 'trials'",
        (invoice_id,),
    ).fetchone()[0]
    return subtotal, tier_for(conn, subtotal)
