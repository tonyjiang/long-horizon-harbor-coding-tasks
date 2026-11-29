"""Gross margin: revenue from ``billing`` beside AWS cost from ``costs``.

This is the only module that reads both sides. It writes to neither, apart
from first asking each side to bring itself up to date (charge delivered
shards, cost usage), and it refuses to report on usage it cannot cost.

Revenue is trial charges, counted in the month their shard finished. For an
account's month the volume discount and any promotional credit spent on that
month's live invoice come off: promotional credit is money we gave away,
prepaid credit is the customer's own money. Per suite and per evaluation,
revenue is the charges alone, because discounts and credit belong to an
invoice as a whole.

AWS cost is the cost of an evaluation's jobs, counted in the month each job
ended, retries and failures included. Jobs that belong to no evaluation are
overhead: no account, suite or evaluation carries them, so they appear only
in the company-wide figures. So does ``unused_commitment_usd``: the reserved
EC2 hours a finished month paid for and nothing ran on.
"""

from __future__ import annotations

from . import clock, config, money, periods
from .billing import charges
from .costs import job_costs

_MARGIN = """
       usd_sub(revenue_usd, aws_cost_usd) AS margin_usd,
       usd_share(usd_sub(revenue_usd, aws_cost_usd), revenue_usd) AS margin_percent
"""

# One row per account per month that has revenue or cost. :month is 'YYYY-MM'.
_ACCOUNT_MONTHS = """
    WITH charged AS (
        SELECT e.account_id,
               substr(s.finished_at, 1, 7) AS month,
               COUNT(DISTINCT e.id) AS evaluations_charged,
               SUM(tc.trials) AS trials_charged,
               usd_sum(tc.charge_usd) AS charge_usd
          FROM trial_charges tc
          JOIN evaluation_shards s ON s.id = tc.shard_id
          JOIN evaluations e ON e.id = s.evaluation_id
         GROUP BY e.account_id, substr(s.finished_at, 1, 7)
    ),
    invoiced AS (
        SELECT i.account_id,
               substr(i.period_start, 1, 7) AS month,
               i.discount_usd,
               COALESCE((SELECT usd_neg(usd_sum(l.credit_usd))
                           FROM credit_ledger l
                           JOIN credit_grants g ON g.id = l.grant_id
                          WHERE l.invoice_id = i.id AND g.kind = 'promotional'),
                        '0.00') AS promo_credit_usd
          FROM invoices i
         WHERE i.status != 'void'
    ),
    spent AS (
        SELECT account_id, month,
               COUNT(*) AS jobs,
               usd_sum(aws_cost_usd) AS aws_cost_usd,
               usd_sum(CASE WHEN outcome = 'wasted' THEN aws_cost_usd END)
                   AS wasted_aws_cost_usd
          FROM attributed_job_costs
         WHERE outcome != 'overhead'
         GROUP BY account_id, month
    ),
    account_months AS (
        SELECT account_id, month FROM charged
        UNION
        SELECT account_id, month FROM spent
    ),
    netted AS (
        SELECT k.month, k.account_id,
               COALESCE(charged.evaluations_charged, 0) AS evaluations_charged,
               COALESCE(charged.trials_charged, 0) AS trials_charged,
               COALESCE(charged.charge_usd, '0.00') AS charge_usd,
               COALESCE(invoiced.discount_usd, '0.00') AS discount_usd,
               COALESCE(invoiced.promo_credit_usd, '0.00') AS promo_credit_usd,
               usd_sub(usd_sub(COALESCE(charged.charge_usd, '0.00'),
                               COALESCE(invoiced.discount_usd, '0.00')),
                       COALESCE(invoiced.promo_credit_usd, '0.00')) AS revenue_usd,
               COALESCE(spent.jobs, 0) AS jobs,
               COALESCE(spent.aws_cost_usd, '0.00') AS aws_cost_usd,
               COALESCE(spent.wasted_aws_cost_usd, '0.00') AS wasted_aws_cost_usd
          FROM account_months k
          LEFT JOIN charged ON charged.account_id = k.account_id AND charged.month = k.month
          LEFT JOIN invoiced ON invoiced.account_id = k.account_id AND invoiced.month = k.month
          LEFT JOIN spent ON spent.account_id = k.account_id AND spent.month = k.month
         WHERE :month IS NULL OR k.month = :month
    )
"""


def _bring_up_to_date(conn, start=None, end=None) -> None:
    money.register(conn)
    charges.charge_trials(conn, None, start, end)
    job_costs.record_costs(conn, start, end, strict=True)


def by_account(conn, year: int, month: int) -> list[dict]:
    """Revenue, AWS cost and gross margin per account for one month."""
    start, end = periods.month_bounds(year, month)
    _bring_up_to_date(conn, start, end)
    rows = conn.execute(
        _ACCOUNT_MONTHS
        + f"""
        SELECT a.name AS account_name, n.*, {_MARGIN}
          FROM netted n
          JOIN accounts a ON a.id = n.account_id
         ORDER BY n.account_id
        """,
        {"month": periods.label(start)},
    ).fetchall()
    return money.records(rows)


def by_month(conn) -> list[dict]:
    """Company-wide margin per month, oldest first, after overhead.

    ``aws_cost_usd`` is the cost of evaluation jobs; ``overhead_aws_cost_usd``
    is the cost of jobs that belong to no evaluation; ``unused_commitment_usd``
    is reserved capacity the month paid for and did not use, known once the
    month is over. Margin is revenue less all three.
    """
    _bring_up_to_date(conn)
    rows = conn.execute(
        _ACCOUNT_MONTHS
        + """
        , evaluated AS (
            SELECT month,
                   COUNT(*) AS accounts,
                   SUM(trials_charged) AS trials_charged,
                   usd_sum(charge_usd) AS charge_usd,
                   usd_sum(discount_usd) AS discount_usd,
                   usd_sum(promo_credit_usd) AS promo_credit_usd,
                   usd_sum(revenue_usd) AS revenue_usd,
                   usd_sum(aws_cost_usd) AS aws_cost_usd,
                   usd_sum(wasted_aws_cost_usd) AS wasted_aws_cost_usd
              FROM netted
             GROUP BY month
        ),
        overhead AS (
            SELECT month, usd_sum(aws_cost_usd) AS overhead_aws_cost_usd
              FROM attributed_job_costs
             WHERE outcome = 'overhead'
             GROUP BY month
        ),
        unused AS (
            SELECT month,
                   usd_sum(usd_hourly(reserved_seconds - used_seconds, usd_per_hour))
                       AS unused_commitment_usd
              FROM aws_commitment_months
             WHERE month < :open_month AND NOT :legacy
             GROUP BY month
        ),
        months AS (
            SELECT month FROM evaluated UNION SELECT month FROM overhead
            UNION SELECT month FROM unused
        ),
        company AS (
            SELECT m.month,
                   COALESCE(v.accounts, 0) AS accounts,
                   COALESCE(v.trials_charged, 0) AS trials_charged,
                   COALESCE(v.charge_usd, '0.00') AS charge_usd,
                   COALESCE(v.discount_usd, '0.00') AS discount_usd,
                   COALESCE(v.promo_credit_usd, '0.00') AS promo_credit_usd,
                   COALESCE(v.revenue_usd, '0.00') AS revenue_usd,
                   COALESCE(v.aws_cost_usd, '0.00') AS aws_cost_usd,
                   COALESCE(v.wasted_aws_cost_usd, '0.00') AS wasted_aws_cost_usd,
                   COALESCE(o.overhead_aws_cost_usd, '0.00') AS overhead_aws_cost_usd,
                   COALESCE(n.unused_commitment_usd, '0.00') AS unused_commitment_usd
              FROM months m
              LEFT JOIN evaluated v ON v.month = m.month
              LEFT JOIN overhead o ON o.month = m.month
              LEFT JOIN unused n ON n.month = m.month
        ),
        costed AS (
            SELECT company.*,
                   usd_sub(usd_sub(usd_sub(revenue_usd, aws_cost_usd), overhead_aws_cost_usd),
                           unused_commitment_usd) AS margin_usd
              FROM company
        )
        SELECT costed.*, usd_share(margin_usd, revenue_usd) AS margin_percent
          FROM costed
         ORDER BY month
        """,
        {
            "month": None,
            "open_month": clock.now_iso()[:7],
            "legacy": int(config.load().legacy_costing),
        },
    ).fetchall()
    return money.records(rows)


def by_suite(conn, year: int, month: int) -> list[dict]:
    """Margin per evaluation suite for one month, before discounts and credit."""
    start, end = periods.month_bounds(year, month)
    _bring_up_to_date(conn, start, end)
    rows = conn.execute(
        f"""
        WITH charged AS (
            SELECT e.suite_slug,
                   SUM(tc.trials) AS trials_charged,
                   usd_sum(tc.charge_usd) AS revenue_usd
              FROM trial_charges tc
              JOIN evaluation_shards s ON s.id = tc.shard_id
              JOIN evaluations e ON e.id = s.evaluation_id
             WHERE s.finished_at >= :start AND s.finished_at < :end
             GROUP BY e.suite_slug
        ),
        spent AS (
            SELECT suite_slug,
                   COUNT(*) AS jobs,
                   usd_sum(aws_cost_usd) AS aws_cost_usd,
                   usd_sum(CASE WHEN outcome = 'wasted' THEN aws_cost_usd END)
                       AS wasted_aws_cost_usd
              FROM attributed_job_costs
             WHERE outcome != 'overhead' AND ended_at >= :start AND ended_at < :end
             GROUP BY suite_slug
        ),
        suites AS (
            SELECT suite_slug FROM charged UNION SELECT suite_slug FROM spent
        ),
        joined AS (
            SELECT k.suite_slug,
                   COALESCE(charged.trials_charged, 0) AS trials_charged,
                   COALESCE(charged.revenue_usd, '0.00') AS revenue_usd,
                   COALESCE(spent.jobs, 0) AS jobs,
                   COALESCE(spent.aws_cost_usd, '0.00') AS aws_cost_usd,
                   COALESCE(spent.wasted_aws_cost_usd, '0.00') AS wasted_aws_cost_usd
              FROM suites k
              LEFT JOIN charged ON charged.suite_slug = k.suite_slug
              LEFT JOIN spent ON spent.suite_slug = k.suite_slug
        )
        SELECT joined.*, {_MARGIN}
          FROM joined
         ORDER BY suite_slug
        """,
        {"start": start, "end": end},
    ).fetchall()
    return money.records(rows)


def by_evaluation(
    conn, account_id: int | None = None, evaluation_id: int | None = None
) -> list[dict]:
    """Margin per evaluation over its whole life, before discounts and credit.

    Every evaluation is listed, including ones that delivered nothing and so
    only cost us money.
    """
    _bring_up_to_date(conn)
    rows = conn.execute(
        f"""
        WITH charged AS (
            SELECT s.evaluation_id,
                   SUM(tc.trials) AS trials_charged,
                   usd_sum(tc.charge_usd) AS revenue_usd
              FROM trial_charges tc
              JOIN evaluation_shards s ON s.id = tc.shard_id
             GROUP BY s.evaluation_id
        ),
        spent AS (
            SELECT evaluation_id,
                   COUNT(*) AS jobs,
                   usd_sum(aws_cost_usd) AS aws_cost_usd,
                   usd_sum(CASE WHEN outcome = 'wasted' THEN aws_cost_usd END)
                       AS wasted_aws_cost_usd
              FROM attributed_job_costs
             WHERE outcome != 'overhead'
             GROUP BY evaluation_id
        ),
        joined AS (
            SELECT e.id AS evaluation_id, e.account_id, e.suite_slug, e.model_name,
                   e.status, e.trials_requested,
                   COALESCE(charged.trials_charged, 0) AS trials_charged,
                   COALESCE(charged.revenue_usd, '0.00') AS revenue_usd,
                   COALESCE(spent.jobs, 0) AS jobs,
                   COALESCE(spent.aws_cost_usd, '0.00') AS aws_cost_usd,
                   COALESCE(spent.wasted_aws_cost_usd, '0.00') AS wasted_aws_cost_usd
              FROM evaluations e
              LEFT JOIN charged ON charged.evaluation_id = e.id
              LEFT JOIN spent ON spent.evaluation_id = e.id
             WHERE (:account_id IS NULL OR e.account_id = :account_id)
               AND (:evaluation_id IS NULL OR e.id = :evaluation_id)
        )
        SELECT joined.*, {_MARGIN}
          FROM joined
         ORDER BY evaluation_id
        """,
        {"account_id": account_id, "evaluation_id": evaluation_id},
    ).fetchall()
    return money.records(rows)


def for_evaluation(conn, evaluation_id: int) -> dict:
    """Margin of one evaluation. Raises ``LookupError`` if there is no such evaluation."""
    rows = by_evaluation(conn, evaluation_id=evaluation_id)
    if not rows:
        raise LookupError(f"no evaluation with id {evaluation_id}")
    return rows[0]
