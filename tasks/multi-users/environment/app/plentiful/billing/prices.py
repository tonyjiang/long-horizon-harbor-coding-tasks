"""Suite prices: US dollars per completed trial, for each evaluation suite.

A price applies from its ``effective_from`` until the next price for the same
suite starts. Old prices are never deleted, because an evaluation is charged
at the price in effect when it was submitted, however long it then runs.
"""

from __future__ import annotations

from decimal import Decimal

from .. import money, periods, suites
from ..db import transaction
from .errors import BillingError, SuitePriceNotFound


def set_price(conn, suite_slug: str, usd_per_trial, effective_from=None) -> dict:
    """Set a suite's price per trial from ``effective_from`` (default: now)."""
    suites.get(conn, suite_slug)
    price = money.usd(usd_per_trial)
    if price <= 0:
        raise BillingError(f"price per trial must be positive, got {price}")
    effective_from = periods.timestamp(effective_from)
    with transaction(conn):
        conn.execute(
            "INSERT INTO suite_prices (suite_slug, usd_per_trial, effective_from, created_at)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT (suite_slug, effective_from) DO UPDATE SET"
            " usd_per_trial = excluded.usd_per_trial,"
            " created_at = excluded.created_at",
            (suite_slug, money.text(price), effective_from, periods.timestamp(None)),
        )
    row = conn.execute(
        "SELECT * FROM suite_prices WHERE suite_slug = ? AND effective_from = ?",
        (suite_slug, effective_from),
    ).fetchone()
    return money.record(row)


def price_at(conn, suite_slug: str, at=None) -> dict:
    """The price in effect for a suite at ``at`` (default: now)."""
    suites.get(conn, suite_slug)
    at = periods.timestamp(at)
    row = conn.execute(
        "SELECT * FROM suite_prices"
        " WHERE suite_slug = ? AND effective_from <= ?"
        " ORDER BY effective_from DESC LIMIT 1",
        (suite_slug, at),
    ).fetchone()
    if row is None:
        raise SuitePriceNotFound(f"no price for suite {suite_slug!r} at {at}")
    return money.record(row)


def quote(conn, suite_slug: str, trials: int, at=None) -> Decimal:
    """What ``trials`` trials of a suite would be charged if all were delivered."""
    if trials < 1:
        raise BillingError("trials must be at least 1")
    return money.usd(trials * price_at(conn, suite_slug, at)["usd_per_trial"])


def price_list(conn, at=None) -> list[dict]:
    """The price in effect for every priced suite, and when each one ends."""
    rows = conn.execute(
        """
        SELECT p.suite_slug, s.name AS suite_name, s.active, p.usd_per_trial,
               p.effective_from,
               (SELECT MIN(n.effective_from) FROM suite_prices n
                 WHERE n.suite_slug = p.suite_slug
                   AND n.effective_from > p.effective_from) AS effective_until
          FROM suite_prices p
          JOIN eval_suites s ON s.slug = p.suite_slug
         WHERE p.effective_from = (SELECT MAX(q.effective_from) FROM suite_prices q
                                    WHERE q.suite_slug = p.suite_slug
                                      AND q.effective_from <= ?)
         ORDER BY p.suite_slug
        """,
        (periods.timestamp(at),),
    ).fetchall()
    return money.records(rows)


def history(conn, suite_slug: str | None = None) -> list[dict]:
    """Every price ever set, oldest first within each suite."""
    rows = conn.execute(
        """
        SELECT id, suite_slug, usd_per_trial, effective_from,
               LEAD(effective_from) OVER (
                   PARTITION BY suite_slug ORDER BY effective_from
               ) AS effective_until,
               created_at
          FROM suite_prices
         WHERE ?1 IS NULL OR suite_slug = ?1
         ORDER BY suite_slug, effective_from
        """,
        (suite_slug,),
    ).fetchall()
    return money.records(rows)
