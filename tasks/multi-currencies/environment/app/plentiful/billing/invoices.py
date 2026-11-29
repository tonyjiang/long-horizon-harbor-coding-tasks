"""Monthly invoices.

    draft ──issue──> issued ──mark_paid──> paid
      └──────void──────┴──> void

``run_month`` builds the invoice for one account and one calendar month (UTC)
from the trial charges of the shards that finished in that month. An
evaluation that is still running at midnight on the last day is split: the
shards delivered so far go on this invoice, the rest on the next.

Running a month twice is safe. A draft is rebuilt from scratch; an issued or
paid invoice is returned as it is. The partial unique index on
``invoices (account_id, period_start)`` allows one live invoice per account
per month, and ``trial_charges.invoice_id`` ties each charge to at most one
invoice. Voiding clears both, so the month can be run again.

An invoice total is the sum of its lines. Discount and credit lines are
negative.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from .. import accounts, clock, events, money, periods
from ..db import transaction
from . import charges, credits, discounts
from .errors import BillingError, InvoiceNotFound, InvoiceStateError

DRAFT = "draft"
ISSUED = "issued"
PAID = "paid"
VOID = "void"
STATUSES = (DRAFT, ISSUED, PAID, VOID)

NET_DAYS = 30


# -- reads --------------------------------------------------------------------


def get(conn, invoice_id: int) -> dict:
    """An invoice with its lines under ``"lines"``."""
    row = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if row is None:
        raise InvoiceNotFound(f"no invoice with id {invoice_id}")
    invoice = money.record(row)
    invoice["lines"] = money.records(
        conn.execute(
            "SELECT position, kind, suite_slug, description, evaluations, trials, line_usd"
            " FROM invoice_lines WHERE invoice_id = ? ORDER BY position",
            (invoice_id,),
        ).fetchall()
    )
    return invoice


def find(conn, account_id: int, year: int, month: int) -> dict | None:
    """The live (not void) invoice for an account and month, if there is one."""
    start, _ = periods.month_bounds(year, month)
    row = _live(conn, account_id, start)
    return get(conn, row["id"]) if row else None


def list_invoices(
    conn, account_id: int | None = None, status: str | None = None, limit: int = 200
) -> list[dict]:
    """Invoices without their lines, newest period first."""
    if status is not None and status not in STATUSES:
        raise BillingError(f"unknown invoice status: {status!r}")
    rows = conn.execute(
        """
        SELECT * FROM invoices
         WHERE (:account_id IS NULL OR account_id = :account_id)
           AND (:status IS NULL OR status = :status)
         ORDER BY period_start DESC, id DESC
         LIMIT :limit
        """,
        {"account_id": account_id, "status": status, "limit": limit},
    ).fetchall()
    return money.records(rows)


def receivables(conn) -> list[dict]:
    """What each account owes on issued, unpaid invoices, and whom to chase."""
    money.register(conn)
    rows = conn.execute(
        """
        SELECT a.id AS account_id, a.name, a.owner_email,
               COUNT(*) AS open_invoices,
               SUM(i.due_at < :now) AS overdue_invoices,
               usd_sum(i.total_usd) AS outstanding_usd,
               usd_sum(CASE WHEN i.due_at < :now THEN i.total_usd END) AS overdue_usd,
               MIN(i.due_at) AS oldest_due_at
          FROM invoices i
          JOIN accounts a ON a.id = i.account_id
         WHERE i.status = 'issued'
         GROUP BY a.id
         ORDER BY oldest_due_at, a.id
        """,
        {"now": clock.now_iso()},
    ).fetchall()
    return money.records(rows)


def _live(conn, account_id: int, period_start: str):
    return conn.execute(
        "SELECT * FROM invoices WHERE account_id = ? AND period_start = ? AND status != 'void'",
        (account_id, period_start),
    ).fetchone()


def _require(conn, invoice_id: int, *statuses: str):
    row = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if row is None:
        raise InvoiceNotFound(f"no invoice with id {invoice_id}")
    if row["status"] not in statuses:
        raise InvoiceStateError(
            f"invoice {invoice_id} is {row['status']}, expected {' or '.join(statuses)}"
        )
    return row


# -- the billing run ----------------------------------------------------------


def run_month(conn, account_id: int, year: int, month: int) -> dict | None:
    """Build or rebuild the draft invoice for an account and month.

    Returns the invoice, or ``None`` if the account has nothing to bill for
    the month. If the month already has an issued or paid invoice, that
    invoice is returned untouched.
    """
    money.register(conn)
    start, end = periods.month_bounds(year, month)
    if clock.now_iso() < end:
        raise BillingError(f"{periods.label(start)} is not over yet")
    with transaction(conn):
        account = accounts.get(conn, account_id)
        existing = _live(conn, account_id, start)
        if existing is not None and existing["status"] != DRAFT:
            return get(conn, existing["id"])
        if existing is not None:
            _clear_draft(conn, existing["id"])

        charges.recharge(conn, account_id, start, end)
        now = clock.now_iso()
        if existing is not None:
            invoice_id = existing["id"]
        else:
            invoice_id = conn.execute(
                "INSERT INTO invoices (account_id, period_start, period_end, status,"
                " bill_to_name, bill_to_email, created_at, updated_at)"
                " VALUES (?, ?, ?, 'draft', ?, ?, ?, ?)",
                (account_id, start, end, account.name, account.owner_email, now, now),
            ).lastrowid

        attached = conn.execute(
            """
            UPDATE trial_charges SET invoice_id = ?
             WHERE invoice_id IS NULL
               AND shard_id IN (SELECT s.id
                                  FROM evaluation_shards s
                                  JOIN evaluations e ON e.id = s.evaluation_id
                                 WHERE e.account_id = ?
                                   AND s.finished_at >= ? AND s.finished_at < ?)
            """,
            (invoice_id, account_id, start, end),
        ).rowcount
        if attached == 0:
            conn.execute("DELETE FROM invoices WHERE id = ?", (invoice_id,))
            return None

        _write_trial_lines(conn, invoice_id)
        _write_discount_line(conn, invoice_id)
        _write_credit_line(conn, invoice_id, account_id)
        conn.execute(
            """
            UPDATE invoices SET
                bill_to_name = :name,
                bill_to_email = :email,
                trials = (
                    SELECT COALESCE(SUM(trials), 0) FROM invoice_lines
                     WHERE invoice_id = :id AND kind = 'trials'),
                subtotal_usd = (
                    SELECT usd_sum(line_usd) FROM invoice_lines
                     WHERE invoice_id = :id AND kind = 'trials'),
                discount_usd = (
                    SELECT COALESCE(usd_neg(usd_sum(line_usd)), '0.00') FROM invoice_lines
                     WHERE invoice_id = :id AND kind = 'discount'),
                credit_applied_usd = (
                    SELECT COALESCE(usd_neg(usd_sum(line_usd)), '0.00') FROM invoice_lines
                     WHERE invoice_id = :id AND kind = 'credit'),
                total_usd = (
                    SELECT usd_sum(line_usd) FROM invoice_lines WHERE invoice_id = :id),
                updated_at = :now
             WHERE id = :id
            """,
            {"id": invoice_id, "name": account.name, "email": account.owner_email, "now": now},
        )
        return get(conn, invoice_id)


def run_all(conn, year: int, month: int) -> list[dict]:
    """Run the month for every account with delivered trials in it or a draft to refresh."""
    start, end = periods.month_bounds(year, month)
    account_ids = [
        row["account_id"]
        for row in conn.execute(
            """
            SELECT e.account_id
              FROM evaluation_shards s
              JOIN evaluations e ON e.id = s.evaluation_id
             WHERE s.status = 'succeeded'
               AND s.finished_at >= :start AND s.finished_at < :end
            UNION
            SELECT account_id FROM invoices WHERE period_start = :start AND status = 'draft'
            ORDER BY account_id
            """,
            {"start": start, "end": end},
        )
    ]
    with transaction(conn):
        results = [run_month(conn, account_id, year, month) for account_id in account_ids]
    return [invoice for invoice in results if invoice is not None]


def _clear_draft(conn, invoice_id: int) -> None:
    credits.release(conn, invoice_id)
    conn.execute("DELETE FROM invoice_lines WHERE invoice_id = ?", (invoice_id,))
    conn.execute("UPDATE trial_charges SET invoice_id = NULL WHERE invoice_id = ?", (invoice_id,))
    conn.execute(
        "UPDATE invoices SET discount_percent = '0.00' WHERE id = ?", (invoice_id,)
    )


def _write_trial_lines(conn, invoice_id: int) -> None:
    conn.execute(
        """
        INSERT INTO invoice_lines (invoice_id, position, kind, suite_slug, description,
                                   evaluations, trials, line_usd)
        SELECT tc.invoice_id,
               ROW_NUMBER() OVER (ORDER BY e.suite_slug),
               'trials',
               e.suite_slug,
               q.name || ', ' || SUM(tc.trials) || ' trials',
               COUNT(DISTINCT e.id),
               SUM(tc.trials),
               usd_sum(tc.charge_usd)
          FROM trial_charges tc
          JOIN evaluation_shards s ON s.id = tc.shard_id
          JOIN evaluations e ON e.id = s.evaluation_id
          JOIN eval_suites q ON q.slug = e.suite_slug
         WHERE tc.invoice_id = ?
         GROUP BY tc.invoice_id, e.suite_slug
        """,
        (invoice_id,),
    )


def _write_discount_line(conn, invoice_id: int) -> None:
    subtotal = conn.execute(
        "SELECT usd_sum(line_usd) FROM invoice_lines WHERE invoice_id = ? AND kind = 'trials'",
        (invoice_id,),
    ).fetchone()[0]
    tier = discounts.tier_for(conn, subtotal)
    if tier["percent"] == 0:
        return
    conn.execute(
        """
        INSERT INTO invoice_lines (invoice_id, position, kind, description, line_usd)
        SELECT :id, MAX(position) + 1, 'discount',
               'Volume discount, ' || :percent || '% on $' || :threshold || ' or more',
               usd_neg(usd_pct(:subtotal, :percent))
          FROM invoice_lines WHERE invoice_id = :id
        """,
        {
            "id": invoice_id,
            "percent": money.text(tier["percent"]),
            "threshold": money.text(tier["min_subtotal_usd"]),
            "subtotal": subtotal,
        },
    )
    conn.execute(
        "UPDATE invoices SET discount_percent = ? WHERE id = ?",
        (money.text(tier["percent"]), invoice_id),
    )


def _write_credit_line(conn, invoice_id: int, account_id: int) -> None:
    owed = Decimal(
        conn.execute(
            "SELECT usd_sum(line_usd) FROM invoice_lines WHERE invoice_id = ?",
            (invoice_id,),
        ).fetchone()[0]
    )
    applied = credits.consume(conn, account_id, invoice_id, owed)
    if applied == 0:
        return
    conn.execute(
        """
        INSERT INTO invoice_lines (invoice_id, position, kind, description, line_usd)
        SELECT ?, MAX(position) + 1, 'credit', 'Account credit applied', ?
          FROM invoice_lines WHERE invoice_id = ?
        """,
        (invoice_id, money.text(-applied), invoice_id),
    )


# -- status changes -----------------------------------------------------------


def issue(conn, invoice_id: int) -> dict:
    """Finalise a draft: number it, date it and send it to the account owner.

    An invoice that credit covered in full has nothing to collect and goes
    straight to paid.
    """
    with transaction(conn):
        invoice = _require(conn, invoice_id, DRAFT)
        account = accounts.get(conn, invoice["account_id"])
        now = clock.now()
        period = periods.label(invoice["period_start"])
        number = f"INV-{period.replace('-', '')}-{invoice_id:06d}"
        conn.execute(
            "UPDATE invoices SET status = 'issued', number = ?, issued_at = ?, due_at = ?,"
            " bill_to_name = ?, bill_to_email = ?, updated_at = ? WHERE id = ?",
            (
                number,
                clock.iso(now),
                clock.iso(now + timedelta(days=NET_DAYS)),
                account.name,
                account.owner_email,
                clock.iso(now),
                invoice_id,
            ),
        )
        events.emit(
            conn,
            "invoice.issued",
            {
                "invoice_id": invoice_id,
                "account_id": invoice["account_id"],
                "number": number,
                "period": period,
                "total_usd": invoice["total_usd"],
                "bill_to_email": account.owner_email,
            },
        )
        if Decimal(invoice["total_usd"]) == 0:
            _settle(conn, invoice_id, "covered by credit")
    return get(conn, invoice_id)


def mark_paid(conn, invoice_id: int, payment_reference: str | None = None) -> dict:
    """Record that an issued invoice has been paid in full."""
    with transaction(conn):
        _require(conn, invoice_id, ISSUED)
        _settle(conn, invoice_id, payment_reference)
    return get(conn, invoice_id)


def _settle(conn, invoice_id: int, payment_reference: str | None) -> None:
    now = clock.now_iso()
    conn.execute(
        "UPDATE invoices SET status = 'paid', paid_at = ?, payment_reference = ?,"
        " updated_at = ? WHERE id = ?",
        (now, payment_reference, now, invoice_id),
    )
    invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    events.emit(
        conn,
        "invoice.paid",
        {
            "invoice_id": invoice_id,
            "account_id": invoice["account_id"],
            "number": invoice["number"],
            "total_usd": invoice["total_usd"],
        },
    )


def void(conn, invoice_id: int, reason: str = "") -> dict:
    """Cancel a draft or issued invoice.

    Its credit goes back to the grants it came from and its trial charges
    become billable again, so the month can be re-run. A paid invoice cannot be
    voided.
    """
    with transaction(conn):
        invoice = _require(conn, invoice_id, DRAFT, ISSUED)
        returned = credits.give_back(conn, invoice_id)
        conn.execute(
            "UPDATE trial_charges SET invoice_id = NULL WHERE invoice_id = ?", (invoice_id,)
        )
        now = clock.now_iso()
        conn.execute(
            "UPDATE invoices SET status = 'void', voided_at = ?, void_reason = ?,"
            " updated_at = ? WHERE id = ?",
            (now, reason.strip() or None, now, invoice_id),
        )
        events.emit(
            conn,
            "invoice.voided",
            {
                "invoice_id": invoice_id,
                "account_id": invoice["account_id"],
                "number": invoice["number"],
                "credit_returned_usd": money.text(returned),
            },
        )
    return get(conn, invoice_id)
