"""The daily digest: one email per account owner and day, listing the
evaluations that finished that day.

``send`` is meant for a morning cron, like ``budget check``: run on any day,
it covers the UTC day before. An account gets a digest for a day only if at
least one of its evaluations ended that day (completed, partial, failed or
cancelled), and never two for the same day: ``daily_digests`` remembers
which were queued. The email goes to the owner's address through the outbox,
like every other email, and says nothing about jobs or GPUs.
"""

from __future__ import annotations

from datetime import date, timedelta

from . import accounts, clock, evaluations, notifications, suites
from .db import transaction

EVENT_NAME = "digest.daily"
FINISHED = evaluations.TERMINAL


class DigestError(ValueError):
    pass


def _long(day: date) -> str:
    return f"{day.day} {day.strftime('%B %Y')}"


def _line(conn, evaluation: evaluations.Evaluation) -> str:
    suite = suites.get(conn, evaluation.suite_slug)
    return (
        f"  Evaluation {evaluation.id} ({suite.name}), {evaluation.model_name}:"
        f" {evaluation.status}, {evaluation.trials_completed} of"
        f" {evaluation.trials_requested} trials completed, {evaluation.trials_passed} passed."
    )


def finished_on(conn, day: date) -> dict[int, list[evaluations.Evaluation]]:
    """Evaluations that ended on ``day``, by account, in the order they ended."""
    start = f"{day.isoformat()}T00:00:00Z"
    end = f"{(day + timedelta(days=1)).isoformat()}T00:00:00Z"
    marks = ", ".join("?" for _ in FINISHED)
    rows = conn.execute(
        f"SELECT * FROM evaluations WHERE status IN ({marks})"
        " AND finished_at >= ? AND finished_at < ? ORDER BY finished_at, id",
        (*FINISHED, start, end),
    ).fetchall()
    found: dict[int, list] = {}
    for row in rows:
        found.setdefault(row["account_id"], []).append(evaluations.Evaluation(**dict(row)))
    return found


def send(conn, day: date | None = None) -> list[dict]:
    """Queue the digests for ``day`` (default: yesterday) not yet sent. Returns the new ones."""
    today = clock.now().date()
    day = day or today - timedelta(days=1)
    if day >= today:
        raise DigestError(f"{day} is not over yet")
    created = []
    with transaction(conn):
        for account_id, finished in finished_on(conn, day).items():
            already = conn.execute(
                "SELECT 1 FROM daily_digests WHERE account_id = ? AND day = ?",
                (account_id, day.isoformat()),
            ).fetchone()
            if already:
                continue
            account = accounts.get(conn, account_id)
            count = len(finished)
            noun = "evaluation" if count == 1 else "evaluations"
            body = "\n".join(
                [
                    f"Hello {account.name},",
                    "",
                    f"{count} {noun} finished on {_long(day)}:",
                    "",
                    *(_line(conn, evaluation) for evaluation in finished),
                    "",
                    "You pay only for completed trials.",
                    "",
                    "Plentiful.ai",
                ]
            )
            outbox_id = notifications.queue(
                conn,
                account.owner_email,
                f"Your Plentiful evaluations on {_long(day)}",
                body,
                EVENT_NAME,
                account.id,
            )
            cursor = conn.execute(
                "INSERT INTO daily_digests (account_id, day, recipient, evaluations, outbox_id,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (account.id, day.isoformat(), account.owner_email, count, outbox_id,
                 clock.now_iso()),
            )
            created.append(get(conn, cursor.lastrowid))
    return created


def get(conn, digest_id: int) -> dict:
    row = conn.execute("SELECT * FROM daily_digests WHERE id = ?", (digest_id,)).fetchone()
    return dict(row)


def history(conn, day: str | None = None, account_id: int | None = None) -> list[dict]:
    rows = conn.execute(
        """
        SELECT * FROM daily_digests
         WHERE (:day IS NULL OR day = :day)
           AND (:account_id IS NULL OR account_id = :account_id)
         ORDER BY day, id
        """,
        {"day": day, "account_id": account_id},
    ).fetchall()
    return [dict(row) for row in rows]
