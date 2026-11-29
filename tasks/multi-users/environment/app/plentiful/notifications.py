"""Email notifications.

Handlers subscribe to events by name and write to ``email_outbox``; nothing
here talks to a mail server. The mailer reads ``pending`` rows, sends them and
calls ``mark_sent``. A handler runs inside the transaction of the code that
emitted the event, so an email is queued only if that change commits.

The account owner hears about their evaluations (completed, partial, failed,
or cancelled by us) and about suspension, at the owner's address. These emails
say nothing about the jobs, GPUs or EC2 instances behind an evaluation.
Operations hears about trouble with EC2 and about quota running low at
``settings.ops_email``. Budget and reconciliation alerts go there too: they
are subscribed by event-name prefix and written from ``OPS_ALERTS``, so a new
alert under ``budget.`` or ``reconcile.`` needs only a template.

Accounts that gave us a webhook URL also get their evaluation events posted
there; ``register`` subscribes ``webhooks`` along with the emails.

Call ``register()`` once at start-up. Calling it again is harmless.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta

from . import accounts, clock, config, evaluations, events, jobs, quota, suites, webhooks
from .db import transaction

# Hours before another low-quota email goes out for the same GPU type.
LOW_QUOTA_REPEAT_HOURS = 24

# What the owner is told when an evaluation ends, keyed by its final status.
OUTCOME_TEXT = {
    "completed": "All of its trials ran.",
    "partial": "Some of its trials could not be run. You pay only for completed trials.",
    "failed": "None of its trials could be run, so there is nothing to pay for it.",
}

_customer_cancelling = False


@contextmanager
def by_customer():
    """Wrap a cancellation the customer asked for, so they are not emailed about it."""
    global _customer_cancelling
    previous, _customer_cancelling = _customer_cancelling, True
    try:
        yield
    finally:
        _customer_cancelling = previous


# -- outbox -------------------------------------------------------------------


def queue(
    conn,
    recipient: str,
    subject: str,
    body: str,
    event_name: str,
    account_id: int | None = None,
    job_id: int | None = None,
    evaluation_id: int | None = None,
) -> int:
    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO email_outbox (recipient, subject, body, event_name, account_id,"
            " job_id, evaluation_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                recipient,
                subject,
                body,
                event_name,
                account_id,
                job_id,
                evaluation_id,
                clock.now_iso(),
            ),
        )
    return cursor.lastrowid


def outbox(
    conn, pending_only: bool = False, account_id: int | None = None, limit: int = 100
) -> list[dict]:
    """Outbox rows, oldest first. With ``limit``, the oldest that many."""
    rows = conn.execute(
        """
        SELECT * FROM email_outbox
         WHERE (NOT :pending_only OR sent_at IS NULL)
           AND (:account_id IS NULL OR account_id = :account_id)
         ORDER BY id
         LIMIT :limit
        """,
        {"pending_only": int(pending_only), "account_id": account_id, "limit": limit},
    ).fetchall()
    return [dict(row) for row in rows]


def pending(conn, limit: int = 100) -> list[dict]:
    return outbox(conn, pending_only=True, limit=limit)


def mark_sent(conn, ids: list[int] | None = None) -> int:
    """Stamp rows as sent; ``None`` means everything pending. Returns how many."""
    now = clock.now_iso()
    with transaction(conn):
        if ids is None:
            cursor = conn.execute(
                "UPDATE email_outbox SET sent_at = ? WHERE sent_at IS NULL", (now,)
            )
            return cursor.rowcount
        marks = ", ".join("?" for _ in ids)
        cursor = conn.execute(
            f"UPDATE email_outbox SET sent_at = ? WHERE sent_at IS NULL AND id IN ({marks})",
            (now, *ids),
        )
        return cursor.rowcount


# -- to the account owner -----------------------------------------------------


def _to_owner(
    conn, account_id: int, subject: str, lines: list[str], event_name: str, evaluation_id=None
) -> int:
    account = accounts.get(conn, account_id)
    body = "\n".join([f"Hello {account.name},", "", *lines, "", "Plentiful.ai"])
    return queue(
        conn,
        account.owner_email,
        subject,
        body,
        event_name,
        account_id,
        evaluation_id=evaluation_id,
    )


def _describe(conn, evaluation: evaluations.Evaluation) -> tuple[str, str]:
    """A subject prefix and a results line for an evaluation."""
    suite = suites.get(conn, evaluation.suite_slug)
    label = f"Evaluation {evaluation.id} ({suite.name})"
    results = (
        f"{evaluation.trials_completed} of {evaluation.trials_requested} trials completed,"
        f" {evaluation.trials_passed} passed."
    )
    return label, results


def evaluation_finished(conn, name: str, payload: dict) -> None:
    evaluation = evaluations.get(conn, payload["evaluation_id"])
    label, results = _describe(conn, evaluation)
    _to_owner(
        conn,
        evaluation.account_id,
        f"{label} {evaluation.status}",
        [
            f"Your evaluation of {evaluation.model_name!r} has finished: {evaluation.status}.",
            OUTCOME_TEXT[evaluation.status],
            results,
        ],
        name,
        evaluation_id=evaluation.id,
    )


def evaluation_cancelled(conn, name: str, payload: dict) -> None:
    if _customer_cancelling:
        return
    evaluation = evaluations.get(conn, payload["evaluation_id"])
    label, results = _describe(conn, evaluation)
    _to_owner(
        conn,
        evaluation.account_id,
        f"{label} was cancelled",
        [
            f"Your evaluation of {evaluation.model_name!r} was cancelled by Plentiful.",
            "You pay only for completed trials.",
            results,
        ],
        name,
        evaluation_id=evaluation.id,
    )


def account_suspended(conn, name: str, payload: dict) -> None:
    _to_owner(
        conn,
        payload["account_id"],
        "Your Plentiful account has been suspended",
        [
            "Your API key no longer works and new evaluations are refused.",
            "Evaluations that are already running are left to finish.",
            "Reply to this email to get the account reactivated.",
        ],
        name,
    )


# -- to operations ------------------------------------------------------------


def _to_ops(conn, subject: str, lines: list[str], event_name: str, **ids) -> int:
    return queue(conn, config.load().ops_email, subject, "\n".join(lines), event_name, **ids)


def instance_lost(conn, name: str, payload: dict) -> None:
    job = jobs.get(conn, payload["job_id"])
    _to_ops(
        conn,
        f"[ops] EC2 instance {payload['instance_id']} lost",
        [
            f"Instance {payload['instance_id']} in {job.aws_az} is no longer running.",
            f"It served job {job.id} ({job.gpu_count} x {job.gpu_type}) of account"
            f" {job.account_id}. The job has been failed.",
        ],
        name,
        account_id=job.account_id,
        job_id=job.id,
    )


def launch_failed(conn, name: str, payload: dict) -> None:
    if payload.get("reason") != "launch_failed":
        return
    job = jobs.get(conn, payload["job_id"])
    _to_ops(
        conn,
        f"[ops] Job {job.id} failed to launch on EC2",
        [
            f"Job {job.id} ({job.gpu_count} x {job.gpu_type}) of account {job.account_id}"
            f" gave up after {job.start_attempts} launch attempts.",
            f"Last error: {job.last_error}",
        ],
        name,
        account_id=job.account_id,
        job_id=job.id,
    )


def _note_if_low(conn, gpu_type: str, available_before: int) -> None:
    """Emit ``quota.low`` when availability has just dropped below the threshold."""
    threshold = config.load().low_quota_threshold
    current = quota.get(conn, gpu_type)
    if current.available < threshold <= available_before:
        events.emit(
            conn,
            "quota.low",
            {
                "gpu_type": gpu_type,
                "quota": current.quota,
                "available": current.available,
                "threshold": threshold,
            },
        )


def quota_after_start(conn, name: str, payload: dict) -> None:
    job = jobs.get(conn, payload["job_id"])
    _note_if_low(conn, job.gpu_type, quota.available(conn, job.gpu_type) + job.gpu_count)


def quota_after_change(conn, name: str, payload: dict) -> None:
    in_use = quota.get(conn, payload["gpu_type"]).in_use
    _note_if_low(conn, payload["gpu_type"], payload["old"] - in_use)


def quota_low(conn, name: str, payload: dict) -> None:
    subject = f"[ops] {payload['gpu_type']} quota is running low"
    since = clock.iso(clock.now() - timedelta(hours=LOW_QUOTA_REPEAT_HOURS))
    recent = conn.execute(
        "SELECT 1 FROM email_outbox WHERE event_name = ? AND subject = ? AND created_at > ?",
        (name, subject, since),
    ).fetchone()
    if recent:
        return
    _to_ops(
        conn,
        subject,
        [
            f"{payload['available']} of {payload['quota']} {payload['gpu_type']} GPUs are"
            f" free, below the threshold of {payload['threshold']}.",
            "New jobs of this type will queue. Consider asking AWS for a limit increase.",
        ],
        name,
    )


# Alerts written from the event payload alone, keyed by event name: a subject
# and the lines of the body, both ``str.format`` templates over the payload.
# An event under a subscribed prefix with no entry here sends nothing.
OPS_ALERTS = {
    "budget.forecast_warning": (
        "[ops] AWS spend for {month} is forecast at {forecast_percent}% of budget",
        [
            "AWS spend for {month} stands at ${spent_usd} and is forecast to reach"
            " ${forecast_usd} by month end, against a budget of ${budget_usd}.",
            "That is past the {threshold_percent}% mark. See `plentiful budget status`.",
        ],
    ),
    "budget.forecast_exceeded": (
        "[ops] AWS spend for {month} is forecast to exceed the budget",
        [
            "AWS spend for {month} stands at ${spent_usd} and is forecast to reach"
            " ${forecast_usd} by month end, against a budget of ${budget_usd}.",
            "Raise the budget or cut EC2 usage. See `plentiful budget status`.",
        ],
    ),
    "reconcile.discrepancies": (
        "[ops] The AWS bill for {month} does not reconcile",
        [
            "Run {run_id}: {matched} lines matched, {missing_on_ours} are on the bill and"
            " not in our records, {missing_on_theirs} are in our records and not on the"
            " bill, {drifted} differ by more than a cent.",
            "The bill is ${difference_usd} away from our job costs for the month.",
            "Instances to look at: {instance_list}",
            "See `plentiful reconcile show {month} --findings`.",
        ],
    ),
}


def ops_alert(conn, name: str, payload: dict) -> None:
    template = OPS_ALERTS.get(name)
    if template is None:
        return
    subject, lines = template
    fields = dict(payload, instance_list=", ".join(payload.get("instances", [])) or "none")
    _to_ops(conn, subject.format(**fields), [line.format(**fields) for line in lines], name)


# -- registration -------------------------------------------------------------

SUBSCRIPTIONS = [
    ("evaluation.completed", evaluation_finished),
    ("evaluation.partial", evaluation_finished),
    ("evaluation.failed", evaluation_finished),
    ("evaluation.cancelled", evaluation_cancelled),
    ("account.suspended", account_suspended),
    ("job.failed", launch_failed),
    ("aws.instance.lost", instance_lost),
    ("job.started", quota_after_start),
    ("quota.changed", quota_after_change),
    ("quota.low", quota_low),
    ("budget.*", ops_alert),
    ("reconcile.*", ops_alert),
]


def register() -> None:
    """Subscribe every handler that is not subscribed already."""
    for name in {name for name, _ in SUBSCRIPTIONS}:
        prefix = name[:-1] if name.endswith(".*") else None
        known = (
            any(event.startswith(prefix) for event in events.EVENT_NAMES)
            if prefix
            else name in events.EVENT_NAMES
        )
        if not known:
            raise ValueError(f"notifications subscribe to an unknown event: {name}")
    for name, handler in SUBSCRIPTIONS:
        if handler not in events._handlers[name]:
            events.subscribe(name, handler)
    webhooks.register()
