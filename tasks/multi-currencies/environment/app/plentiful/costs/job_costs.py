"""Job costs: what each job that ran cost us on AWS, one row per usage record.

- Every usage record is costed: succeeded, failed, lost, cancelled, timed
  out, a retry or the job it replaced. If instances ran, AWS billed us.
- EC2 bills per second with a 60-second minimum per instance, and every job
  runs one instance per GPU.
- The list price is the on-demand price in effect when the job started.
- Seconds a rate source claims (``costs.rates``; in practice the month's AWS
  commitment, drawn down in job start order) cost that source's price, the
  rest the list price. ``aws_effective_usd_per_hour`` is the blend.
- The cost is rounded half-up to the cent per job, once.

The same rule is written out twice more and all three must agree: in SQL, in
the ``expected_job_costs`` view that reports audit against, and instance by
instance in ``reconcile``, which checks AWS's bill.

A job is tied to an evaluation through ``jobs.evaluation_id``. The
``attributed_job_costs`` view adds that, and sorts each cost into delivered,
wasted or overhead; ``breakdown`` totals it.
"""

from __future__ import annotations

from .. import money, periods
from ..db import transaction
from . import rates
from .errors import AwsPriceNotFound

# TODO(jv): reserved capacity is not modelled; every second is on-demand.
EC2_MINIMUM_SECONDS = 60

_PRICE_IN_EFFECT = """
    (SELECT id FROM aws_instance_prices
      WHERE instance_type = u.instance_type AND effective_from <= u.started_at
      ORDER BY effective_from DESC LIMIT 1)
"""

# Usage records with no cost yet, and the price row that applies to each.
_UNCOSTED = f"""
    WITH uncosted AS (
        SELECT u.id AS usage_record_id, u.job_id, u.instance_type, u.started_at,
               u.gpu_count * MAX(u.gpu_seconds / u.gpu_count, :minimum)
                   AS aws_instance_seconds,
               {_PRICE_IN_EFFECT} AS aws_price_id
          FROM usage_records u
          LEFT JOIN job_costs c ON c.usage_record_id = u.id
         WHERE c.id IS NULL
           AND (:start IS NULL OR u.ended_at >= :start)
           AND (:end IS NULL OR u.ended_at < :end)
    )
"""


def _scope(start, end) -> dict:
    return {
        "start": start and periods.timestamp(start),
        "end": end and periods.timestamp(end),
        "minimum": EC2_MINIMUM_SECONDS,
    }


def uncosted(conn, start=None, end=None) -> list[dict]:
    """Usage that ended in ``[start, end)`` and cannot be costed: no AWS price on file."""
    rows = conn.execute(
        _UNCOSTED
        + """
        SELECT usage_record_id, job_id, instance_type, started_at, aws_instance_seconds
          FROM uncosted
         WHERE aws_price_id IS NULL
         ORDER BY usage_record_id
        """,
        _scope(start, end),
    ).fetchall()
    return [dict(row) for row in rows]


def record_costs(conn, start=None, end=None, strict: bool = False) -> int:
    """Cost every usage record that ended in ``[start, end)`` and has no cost yet.

    Returns how many were costed. Usage with no AWS price on file at its start
    is skipped, and picked up by a later call once the price sheet covers it;
    with ``strict`` it raises ``AwsPriceNotFound`` and nothing is costed.
    """
    money.register(conn)
    with transaction(conn):
        if strict:
            gaps = uncosted(conn, start, end)
            if gaps:
                raise AwsPriceNotFound(
                    f"usage record {gaps[0]['usage_record_id']} cannot be costed: no"
                    f" on-demand price for {gaps[0]['instance_type']}"
                    f" at {gaps[0]['started_at']}"
                )
        touched = conn.execute(
            _UNCOSTED
            + """
            SELECT DISTINCT n.instance_type, substr(u.ended_at, 1, 7) AS month
              FROM uncosted n
              JOIN usage_records u ON u.id = n.usage_record_id
             WHERE n.aws_price_id IS NOT NULL
             ORDER BY 2, 1
            """,
            _scope(start, end),
        ).fetchall()
        # INSERT comes before WITH so that sqlite3 reports a rowcount.
        cursor = conn.execute(
            """
            INSERT INTO job_costs (usage_record_id, aws_instance_seconds, aws_price_id,
                                   aws_usd_per_hour, aws_cost_usd, costed_at,
                                   aws_effective_usd_per_hour)
            """
            + _UNCOSTED
            + """
            SELECT n.usage_record_id,
                   n.aws_instance_seconds,
                   p.id,
                   p.usd_per_hour,
                   usd_hourly(n.aws_instance_seconds, p.usd_per_hour),
                   :now,
                   p.usd_per_hour
              FROM uncosted n
              JOIN aws_instance_prices p ON p.id = n.aws_price_id
             ORDER BY n.usage_record_id
            """,
            dict(_scope(start, end), now=periods.timestamp(None)),
        )
        costed = cursor.rowcount
        # A new cost can change what its neighbours drew from the month's
        # reservation, so the whole month of that instance type is gone over.
        for row in touched:
            apply_rate_sources(conn, row["instance_type"], row["month"])
        return costed


def apply_rate_sources(conn, instance_type: str, month: str) -> int:
    """Re-rate one instance type's job costs for one month ('YYYY-MM').

    Offers each job's seconds to the rate sources in job start order and
    rewrites the rows whose split or cost changes. Returns how many changed.
    """
    year, number = int(month[:4]), int(month[5:])
    start, end = periods.month_bounds(year, number)
    sources = rates.chain(conn, instance_type, year, number)
    rows = conn.execute(
        """
        SELECT c.id, c.aws_instance_seconds, c.aws_usd_per_hour, c.aws_cost_usd,
               c.aws_reserved_seconds, c.aws_commitment_id
          FROM job_costs c
          JOIN usage_records u ON u.id = c.usage_record_id
         WHERE u.instance_type = ? AND u.ended_at >= ? AND u.ended_at < ?
         ORDER BY u.started_at, u.job_id
        """,
        (instance_type, start, end),
    ).fetchall()
    changed = 0
    with transaction(conn):
        for row in rows:
            seconds = row["aws_instance_seconds"]
            claims = rates.split(sources, seconds, row["aws_usd_per_hour"])
            reserved = [claim for claim in claims if claim.commitment_id is not None]
            reserved_seconds = sum(claim.seconds for claim in reserved)
            unrounded = sum(claim.seconds * claim.usd_per_hour for claim in claims) / 3600
            cost = money.text(unrounded)
            commitment_id = reserved[0].commitment_id if reserved else None
            if (cost, reserved_seconds, commitment_id) == (
                row["aws_cost_usd"], row["aws_reserved_seconds"], row["aws_commitment_id"]
            ):
                continue
            conn.execute(
                "UPDATE job_costs SET aws_cost_usd = ?, aws_reserved_seconds = ?,"
                " aws_reserved_usd_per_hour = ?, aws_effective_usd_per_hour = ?,"
                " aws_commitment_id = ? WHERE id = ?",
                (
                    cost,
                    reserved_seconds,
                    money.rate_text(reserved[0].usd_per_hour) if reserved else None,
                    money.rate_text(unrounded * 3600 / seconds),
                    commitment_id,
                    row["id"],
                ),
            )
            changed += 1
    return changed


def cost_for_job(conn, job_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM attributed_job_costs WHERE job_id = ?", (job_id,)
    ).fetchone()
    return money.record(row)


def list_costs(
    conn,
    evaluation_id: int | None = None,
    account_id: int | None = None,
    start=None,
    end=None,
    outcome: str | None = None,
) -> list[dict]:
    """Job costs, one row per job, oldest first.

    ``outcome`` is 'delivered', 'wasted' or 'overhead'. ``account_id`` matches
    the account of the job's evaluation, so it never returns overhead.
    """
    rows = conn.execute(
        """
        SELECT * FROM attributed_job_costs
         WHERE (:evaluation_id IS NULL OR evaluation_id = :evaluation_id)
           AND (:account_id IS NULL OR account_id = :account_id)
           AND (:start IS NULL OR ended_at >= :start)
           AND (:end IS NULL OR ended_at < :end)
           AND (:outcome IS NULL OR outcome = :outcome)
         ORDER BY ended_at, job_id
        """,
        {
            "evaluation_id": evaluation_id,
            "account_id": account_id,
            "start": start and periods.timestamp(start),
            "end": end and periods.timestamp(end),
            "outcome": outcome,
        },
    ).fetchall()
    return money.records(rows)
