"""AWS cost totals, cut the ways people ask for them.

A cost falls in the calendar month (UTC) in which its job ended. Each cost is
one of:

    delivered   the job that delivered its shard's trials
    wasted      an evaluation job that delivered nothing: lost, failed, timed
                out, cancelled, or finished without a result
    overhead    a job that belongs to no evaluation

Every function here first costs whatever usage has no cost yet. Usage with no
AWS price on file stays out of the totals; see ``job_costs.uncosted``.

Job costs are at effective rates: ``aws_reserved_seconds`` of them were drawn
from a commitment. The reserved hours a finished month did not use are not
any job's cost; ``by_month`` and ``by_instance_type`` show them beside the
job costs as ``unused_commitment_usd``.
"""

from __future__ import annotations

from .. import money, periods
from . import commitments, job_costs

_TOTALS = """
       COUNT(*) AS jobs,
       SUM(outcome = 'wasted') AS wasted_jobs,
       SUM(aws_instance_seconds) AS aws_instance_seconds,
       SUM(aws_reserved_seconds) AS aws_reserved_seconds,
       usd_sum(aws_cost_usd) AS aws_cost_usd,
       usd_sum(CASE WHEN outcome = 'delivered' THEN aws_cost_usd END)
           AS delivered_aws_cost_usd,
       usd_sum(CASE WHEN outcome = 'wasted' THEN aws_cost_usd END) AS wasted_aws_cost_usd
"""


def _prepare(conn, start=None, end=None) -> None:
    money.register(conn)
    job_costs.record_costs(conn, start, end)


def for_evaluation(conn, evaluation_id: int) -> dict:
    """What one evaluation has cost so far, across all of its jobs."""
    _prepare(conn)
    row = conn.execute(
        """
        SELECT ? AS evaluation_id,
               COUNT(*) AS jobs,
               COALESCE(SUM(outcome = 'wasted'), 0) AS wasted_jobs,
               COALESCE(SUM(aws_instance_seconds), 0) AS aws_instance_seconds,
               COALESCE(usd_sum(aws_cost_usd), '0.00') AS aws_cost_usd,
               COALESCE(usd_sum(CASE WHEN outcome = 'wasted' THEN aws_cost_usd END), '0.00')
                   AS wasted_aws_cost_usd
          FROM attributed_job_costs
         WHERE evaluation_id = ?
        """,
        (evaluation_id, evaluation_id),
    ).fetchone()
    return money.record(row)


def by_evaluation(conn, account_id: int | None = None) -> list[dict]:
    """Cost per evaluation, all time, optionally for one account."""
    _prepare(conn)
    rows = conn.execute(
        f"""
        SELECT evaluation_id, account_id, suite_slug, {_TOTALS}
          FROM attributed_job_costs
         WHERE evaluation_id IS NOT NULL
           AND (?1 IS NULL OR account_id = ?1)
         GROUP BY evaluation_id
         ORDER BY evaluation_id
        """,
        (account_id,),
    ).fetchall()
    return money.records(rows)


def by_account(conn, year: int, month: int) -> list[dict]:
    """Cost of each account's evaluations in one month. Overhead has no account."""
    start, end = periods.month_bounds(year, month)
    _prepare(conn, start, end)
    rows = conn.execute(
        f"""
        SELECT c.account_id, a.name AS account_name,
               COUNT(DISTINCT c.evaluation_id) AS evaluations, {_TOTALS}
          FROM attributed_job_costs c
          JOIN accounts a ON a.id = c.account_id
         WHERE c.ended_at >= ? AND c.ended_at < ?
         GROUP BY c.account_id
         ORDER BY c.account_id
        """,
        (start, end),
    ).fetchall()
    return money.records(rows)


def by_suite(conn, year: int, month: int) -> list[dict]:
    """Cost per evaluation suite in one month."""
    start, end = periods.month_bounds(year, month)
    _prepare(conn, start, end)
    rows = conn.execute(
        f"""
        SELECT suite_slug, COUNT(DISTINCT evaluation_id) AS evaluations, {_TOTALS}
          FROM attributed_job_costs
         WHERE suite_slug IS NOT NULL AND ended_at >= ? AND ended_at < ?
         GROUP BY suite_slug
         ORDER BY suite_slug
        """,
        (start, end),
    ).fetchall()
    return money.records(rows)


def by_instance_type(conn, year: int, month: int) -> list[dict]:
    """Cost per EC2 instance type in one month, overhead included."""
    start, end = periods.month_bounds(year, month)
    _prepare(conn, start, end)
    rows = conn.execute(
        f"""
        SELECT instance_type, {_TOTALS},
               usd_sum(CASE WHEN outcome = 'overhead' THEN aws_cost_usd END)
                   AS overhead_aws_cost_usd
          FROM attributed_job_costs
         WHERE ended_at >= ? AND ended_at < ?
         GROUP BY instance_type
         ORDER BY instance_type
        """,
        (start, end),
    ).fetchall()
    found = money.records(rows)
    unused = commitments.unused_by_instance_type(conn, year, month)
    for row in found:
        row["unused_commitment_usd"] = unused.pop(row["instance_type"], money.ZERO)
    # A reserved instance type that ran nothing all month still cost us.
    for instance_type, amount in unused.items():
        found.append(_idle(found, instance_type=instance_type, unused_commitment_usd=amount))
    return sorted(found, key=lambda row: row["instance_type"])


def _idle(like: list[dict], **known) -> dict:
    """A row for a month or instance type with a commitment and no job costs."""
    counts = ("jobs", "wasted_jobs", "overhead_jobs", "aws_instance_seconds", "aws_reserved_seconds")
    row = {}
    for key in (like[0] if like else known):
        row[key] = 0 if key in counts else (money.ZERO if key.endswith("_usd") else None)
    row.update(known)
    return row


def by_month(conn) -> list[dict]:
    """Everything we spent on AWS per month, oldest first, split by outcome."""
    _prepare(conn)
    rows = conn.execute(
        f"""
        SELECT month, {_TOTALS},
               SUM(outcome = 'overhead') AS overhead_jobs,
               usd_sum(CASE WHEN outcome = 'overhead' THEN aws_cost_usd END)
                   AS overhead_aws_cost_usd
          FROM attributed_job_costs
         GROUP BY month
         ORDER BY month
        """
    ).fetchall()
    found = money.records(rows)
    unused = commitments.unused_by_month(conn)
    for row in found:
        row["unused_commitment_usd"] = unused.pop(row["month"], money.ZERO)
    for month, amount in unused.items():
        found.append(_idle(found, month=month, unused_commitment_usd=amount))
    return sorted(found, key=lambda row: row["month"])


def wasted(conn, year: int, month: int) -> list[dict]:
    """Cost of evaluation jobs that delivered nothing, by how the job ended."""
    start, end = periods.month_bounds(year, month)
    _prepare(conn, start, end)
    rows = conn.execute(
        """
        SELECT job_ending,
               COUNT(*) AS wasted_jobs,
               SUM(aws_instance_seconds) AS wasted_aws_instance_seconds,
               usd_sum(aws_cost_usd) AS wasted_aws_cost_usd
          FROM attributed_job_costs
         WHERE outcome = 'wasted' AND ended_at >= ? AND ended_at < ?
         GROUP BY job_ending
         ORDER BY job_ending
        """,
        (start, end),
    ).fetchall()
    return money.records(rows)
