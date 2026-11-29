"""What AWS charges us: the EC2 on-demand price per instance-hour.

A price applies from its ``effective_from`` until the next price for the same
instance type starts. Old prices are kept, because a job costs what its
instances cost when it started. AWS changes its price list a few times a year.
"""

from __future__ import annotations

from .. import money, periods
from ..db import transaction
from ..providers.aws import KNOWN_INSTANCE_TYPES
from .errors import AwsPriceNotFound, CostError


def _check_instance_type(instance_type: str) -> None:
    if instance_type not in KNOWN_INSTANCE_TYPES:
        raise CostError(f"unknown EC2 instance type: {instance_type!r}")


def set_on_demand_price(conn, instance_type: str, usd_per_hour, effective_from=None) -> dict:
    """Record the EC2 on-demand price of an instance type from ``effective_from``.

    Job costs already worked out for jobs this price now covers are dropped,
    so the next ``job_costs.record_costs`` redoes them at the right price.
    """
    _check_instance_type(instance_type)
    price = money.rate(usd_per_hour)
    if price <= 0:
        raise CostError(f"price must be positive, got {price}")
    effective_from = periods.timestamp(effective_from)
    with transaction(conn):
        conn.execute(
            "INSERT INTO aws_instance_prices"
            " (instance_type, usd_per_hour, effective_from, created_at)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT (instance_type, effective_from) DO UPDATE SET"
            " usd_per_hour = excluded.usd_per_hour,"
            " created_at = excluded.created_at",
            (instance_type, money.rate_text(price), effective_from, periods.timestamp(None)),
        )
        conn.execute(
            """
            DELETE FROM job_costs
             WHERE usage_record_id IN (SELECT id FROM usage_records
                                        WHERE instance_type = ? AND started_at >= ?)
            """,
            (instance_type, effective_from),
        )
    row = conn.execute(
        "SELECT * FROM aws_instance_prices WHERE instance_type = ? AND effective_from = ?",
        (instance_type, effective_from),
    ).fetchone()
    return money.record(row)


def on_demand_price_at(conn, instance_type: str, at=None) -> dict:
    _check_instance_type(instance_type)
    at = periods.timestamp(at)
    row = conn.execute(
        "SELECT * FROM aws_instance_prices"
        " WHERE instance_type = ? AND effective_from <= ?"
        " ORDER BY effective_from DESC LIMIT 1",
        (instance_type, at),
    ).fetchone()
    if row is None:
        raise AwsPriceNotFound(f"no on-demand price for {instance_type} at {at}")
    return money.record(row)


def price_list(conn, at=None) -> list[dict]:
    """The on-demand price in effect for every instance type we have a price for."""
    rows = conn.execute(
        """
        SELECT p.instance_type, p.usd_per_hour, p.effective_from
          FROM aws_instance_prices p
         WHERE p.effective_from = (SELECT MAX(q.effective_from)
                                     FROM aws_instance_prices q
                                    WHERE q.instance_type = p.instance_type
                                      AND q.effective_from <= ?)
         ORDER BY p.instance_type
        """,
        (periods.timestamp(at),),
    ).fetchall()
    return money.records(rows)


def history(conn, instance_type: str | None = None) -> list[dict]:
    """Every price ever recorded, oldest first within each instance type."""
    rows = conn.execute(
        """
        SELECT id, instance_type, usd_per_hour, effective_from,
               LEAD(effective_from) OVER (
                   PARTITION BY instance_type ORDER BY effective_from
               ) AS effective_until,
               created_at
          FROM aws_instance_prices
         WHERE ?1 IS NULL OR instance_type = ?1
         ORDER BY instance_type, effective_from
        """,
        (instance_type,),
    ).fetchall()
    return money.records(rows)
