"""Trial charges: one charge per delivered shard, into ``trial_charges``.

Rules, all applied by the INSERT in ``charge_trials``:

- A shard is charged when it delivered (``evaluation_shards.status =
  'succeeded'``): its completed trials times the price per trial.
- Failed and cancelled shards are not charged. A shard that was retried is
  charged once, when a job finally delivers it; how many jobs it took is our
  problem.
- The price is the suite's price when the evaluation was submitted, even if
  the price has changed since.
- Delivered shards are charged whatever became of the evaluation as a whole:
  completed, partial or cancelled.
- A charge belongs to the calendar month (UTC) in which its shard finished,
  so a long evaluation can be charged across two invoices.
"""

from __future__ import annotations

from .. import money, periods
from ..db import transaction
from .errors import SuitePriceNotFound

# Delivered shards in scope that have no charge yet, with the price row that
# applies to each.
_UNCHARGED = """
    WITH uncharged AS (
        SELECT s.id AS shard_id, s.trials_completed AS trials, e.id AS evaluation_id,
               e.suite_slug, e.submitted_at,
               (SELECT id FROM suite_prices
                 WHERE suite_slug = e.suite_slug AND effective_from <= e.submitted_at
                 ORDER BY effective_from DESC LIMIT 1) AS suite_price_id
          FROM evaluation_shards s
          JOIN evaluations e ON e.id = s.evaluation_id
          LEFT JOIN trial_charges tc ON tc.shard_id = s.id
         WHERE s.status = 'succeeded'
           AND tc.id IS NULL
           AND (:account_id IS NULL OR e.account_id = :account_id)
           AND (:start IS NULL OR s.finished_at >= :start)
           AND (:end IS NULL OR s.finished_at < :end)
    )
"""


def charge_trials(conn, account_id: int | None = None, start=None, end=None) -> int:
    """Charge every delivered shard that finished in ``[start, end)`` and has no charge.

    Returns how many shards were charged. Raises ``SuitePriceNotFound``, and
    charges nothing, if any of them belongs to an evaluation submitted when
    its suite had no price.
    """
    money.register(conn)
    params = {
        "account_id": account_id,
        "start": start and periods.timestamp(start),
        "end": end and periods.timestamp(end),
        "now": periods.timestamp(None),
    }
    with transaction(conn):
        gap = conn.execute(
            _UNCHARGED
            + """
            SELECT evaluation_id, suite_slug, submitted_at
              FROM uncharged
             WHERE suite_price_id IS NULL
             ORDER BY shard_id
             LIMIT 1
            """,
            params,
        ).fetchone()
        if gap is not None:
            raise SuitePriceNotFound(
                f"evaluation {gap['evaluation_id']} cannot be charged: no price for"
                f" suite {gap['suite_slug']!r} at {gap['submitted_at']}"
            )
        # INSERT comes before WITH so that sqlite3 reports a rowcount.
        cursor = conn.execute(
            """
            INSERT INTO trial_charges (shard_id, trials, suite_price_id, usd_per_trial,
                                       charge_usd, charged_at)
            """
            + _UNCHARGED
            + """
            SELECT n.shard_id,
                   n.trials,
                   p.id,
                   p.usd_per_trial,
                   usd_times(n.trials, p.usd_per_trial),
                   :now
              FROM uncharged n
              JOIN suite_prices p ON p.id = n.suite_price_id
             ORDER BY n.shard_id
            """,
            params,
        )
        return cursor.rowcount


def recharge(conn, account_id: int, start, end) -> int:
    """Throw away and redo the charges that are not on an invoice.

    A price entered late, or corrected, with an ``effective_from`` in the
    past reaches open charges this way. A charge on an invoice keeps the price
    it was invoiced at.
    """
    start, end = periods.timestamp(start), periods.timestamp(end)
    with transaction(conn):
        conn.execute(
            """
            DELETE FROM trial_charges
             WHERE invoice_id IS NULL
               AND shard_id IN (SELECT s.id
                                  FROM evaluation_shards s
                                  JOIN evaluations e ON e.id = s.evaluation_id
                                 WHERE e.account_id = ?
                                   AND s.finished_at >= ? AND s.finished_at < ?)
            """,
            (account_id, start, end),
        )
        return charge_trials(conn, account_id, start, end)


_FILTER = """
         WHERE (:account_id IS NULL OR e.account_id = :account_id)
           AND (:evaluation_id IS NULL OR e.id = :evaluation_id)
           AND (:start IS NULL OR s.finished_at >= :start)
           AND (:end IS NULL OR s.finished_at < :end)
           AND (:invoice_id IS NULL OR tc.invoice_id = :invoice_id)
"""


def _filter(account_id, evaluation_id, start, end, invoice_id) -> dict:
    return {
        "account_id": account_id,
        "evaluation_id": evaluation_id,
        "start": start and periods.timestamp(start),
        "end": end and periods.timestamp(end),
        "invoice_id": invoice_id,
    }


def list_charges(
    conn,
    account_id: int | None = None,
    start=None,
    end=None,
    invoice_id: int | None = None,
    evaluation_id: int | None = None,
) -> list[dict]:
    """Trial charges, one row per delivered shard, oldest first. The invoice detail."""
    rows = conn.execute(
        """
        SELECT tc.id, tc.shard_id, s.shard_index, e.id AS evaluation_id, e.account_id,
               e.suite_slug, e.model_name, s.finished_at, tc.trials, tc.usd_per_trial,
               tc.charge_usd, tc.invoice_id, tc.charged_at
          FROM trial_charges tc
          JOIN evaluation_shards s ON s.id = tc.shard_id
          JOIN evaluations e ON e.id = s.evaluation_id
        """
        + _FILTER
        + " ORDER BY s.finished_at, tc.shard_id",
        _filter(account_id, evaluation_id, start, end, invoice_id),
    ).fetchall()
    return money.records(rows)


def by_evaluation(
    conn, account_id: int | None = None, start=None, end=None, invoice_id: int | None = None
) -> list[dict]:
    """Charges totalled per evaluation: trials charged and the sum charged."""
    money.register(conn)
    rows = conn.execute(
        """
        SELECT e.id AS evaluation_id, e.account_id, e.suite_slug, e.model_name, e.status,
               e.trials_requested,
               SUM(tc.trials) AS trials_charged,
               usd_sum(tc.charge_usd) AS charge_usd
          FROM trial_charges tc
          JOIN evaluation_shards s ON s.id = tc.shard_id
          JOIN evaluations e ON e.id = s.evaluation_id
        """
        + _FILTER
        + " GROUP BY e.id ORDER BY e.id",
        _filter(account_id, None, start, end, invoice_id),
    ).fetchall()
    return money.records(rows)


def by_suite(
    conn, account_id: int, start=None, end=None, unbilled_only: bool = False
) -> list[dict]:
    """An account's charges totalled per suite."""
    money.register(conn)
    rows = conn.execute(
        """
        SELECT e.suite_slug,
               COUNT(DISTINCT e.id) AS evaluations,
               SUM(tc.trials) AS trials_charged,
               usd_sum(tc.charge_usd) AS charge_usd
          FROM trial_charges tc
          JOIN evaluation_shards s ON s.id = tc.shard_id
          JOIN evaluations e ON e.id = s.evaluation_id
        """
        + _FILTER
        + """
           AND (NOT :unbilled_only OR tc.invoice_id IS NULL)
         GROUP BY e.suite_slug
         ORDER BY e.suite_slug
        """,
        dict(_filter(account_id, None, start, end, None), unbilled_only=int(unbilled_only)),
    ).fetchall()
    return money.records(rows)
