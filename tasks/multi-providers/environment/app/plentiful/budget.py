"""The monthly AWS spend budget, how fast we are burning it, and where the month will end.

    spent      job costs of jobs that ended this month, plus what the jobs
               still running have run up so far at the on-demand price
    forecast   spent carried in a straight line to the end of the month, plus
               the commitment hours the month looks like leaving unused

``check`` compares the forecast with the budget and emits
``budget.forecast_warning`` at 80% and ``budget.forecast_exceeded`` at 100%,
each once per month; ``notifications`` turns them into email for operations.
A month with no budget of its own uses the latest earlier one.

Run ``plentiful budget check`` from cron, daily.
"""

from __future__ import annotations

from decimal import Decimal

from . import clock, ec2_billing, events, jobs, money, periods
from .costs import aws_prices, commitments, job_costs
from .costs.errors import AwsPriceNotFound, CostError
from .db import transaction

# threshold percent -> the event emitted the first time a month's forecast reaches it
THRESHOLDS = {80: "budget.forecast_warning", 100: "budget.forecast_exceeded"}

# A straight line through the first days of a month says nothing.
MIN_ELAPSED_DAYS = 7

NO_BUDGET, OK, WARNING, EXCEEDED = "no_budget", "ok", "warning", "exceeded"


class BudgetError(CostError):
    pass


def _label(year: int, month: int) -> str:
    return periods.label(periods.month_bounds(year, month)[0])


def _this_month() -> tuple[int, int]:
    now = clock.now()
    return now.year, now.month


# -- the budget itself --------------------------------------------------------


def set_budget(conn, year: int, month: int, budget_usd, note: str = "") -> dict:
    amount = money.usd(budget_usd)
    if amount <= 0:
        raise BudgetError(f"a budget must be positive, got {amount}")
    label = _label(year, month)
    with transaction(conn):
        conn.execute(
            "INSERT INTO aws_budgets (month, budget_usd, note, updated_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (month) DO UPDATE SET budget_usd = excluded.budget_usd,"
            " note = excluded.note, updated_at = excluded.updated_at",
            (label, money.text(amount), note, clock.now_iso()),
        )
        events.emit(conn, "budget.changed", {"month": label, "budget_usd": money.text(amount)})
    return budget_for(conn, year, month)


def budget_for(conn, year: int, month: int) -> dict | None:
    """The budget in force for a month: its own, or the latest earlier one."""
    row = conn.execute(
        "SELECT * FROM aws_budgets WHERE month <= ? ORDER BY month DESC LIMIT 1",
        (_label(year, month),),
    ).fetchone()
    return money.record(row)


def list_budgets(conn) -> list[dict]:
    return money.records(conn.execute("SELECT * FROM aws_budgets ORDER BY month").fetchall())


# -- burn and forecast --------------------------------------------------------


def _running_usd(conn) -> Decimal:
    """What the jobs running right now have cost so far.

    FIXME(ines): on-demand price only. A running job that will end up on
    reserved hours is overstated here until it ends and is costed properly.
    """
    now = clock.now_iso()
    total = Decimal(0)
    for job in jobs.list_jobs(conn, status=jobs.RUNNING, limit=10_000):
        for instance in jobs.instances(conn, job.id, active_only=True):
            try:
                price = aws_prices.on_demand_price_at(
                    conn, instance["instance_type"], job.started_at
                )
            except AwsPriceNotFound:
                continue
            seconds = ec2_billing.billable_seconds(instance["launched_at"], now)
            total += ec2_billing.unrounded(seconds, price["usd_per_hour"])
    return money.usd(total)


def status(conn, year: int | None = None, month: int | None = None) -> dict:
    """Budget, burn and forecast for one month; the current month by default."""
    if year is None or month is None:
        year, month = _this_month()
    start, end = periods.month_bounds(year, month)
    label = periods.label(start)
    now = clock.now_iso()
    job_costs.record_costs(conn, start, end)

    costed = conn.execute(
        "SELECT COALESCE(usd_sum(aws_cost_usd), '0.00') FROM attributed_job_costs"
        " WHERE month = ?",
        (label,),
    ).fetchone()[0]
    is_open = start <= now < end
    running = _running_usd(conn) if is_open else money.ZERO
    spent = Decimal(costed) + running

    reserved = commitments.utilisation(conn, (year, month), include_open=True)
    committed = sum((row["commitment_usd"] for row in reserved), money.ZERO)
    drawn = sum(
        (row["commitment_usd"] - row["unused_commitment_usd"] for row in reserved), money.ZERO
    )

    length = clock.seconds_between(start, end)
    elapsed = min(max(clock.seconds_between(start, now), 0), length)
    if elapsed == length:
        forecast = spent + (committed - drawn)
    elif elapsed == 0:
        forecast = committed
    else:
        scale = Decimal(length) / elapsed
        unused = max(committed - drawn * scale, Decimal(0))
        forecast = spent * scale + unused
    forecast = money.usd(forecast)

    budget = budget_for(conn, year, month)
    limit = budget["budget_usd"] if budget else None
    percent = money.usd(forecast * 100 / limit) if limit else None
    if limit is None:
        state = NO_BUDGET
    elif percent >= 100:
        state = EXCEEDED
    elif percent >= 80:
        state = WARNING
    else:
        state = OK
    return {
        "month": label,
        "budget_usd": limit,
        "budget_month": budget["month"] if budget else None,
        "spent_usd": money.usd(spent),
        "running_usd": running,
        "committed_usd": committed,
        "days_elapsed": elapsed // 86400,
        "days_in_month": length // 86400,
        "forecast_usd": forecast,
        "forecast_percent": percent,
        "remaining_usd": money.usd(limit - spent) if limit is not None else None,
        "state": state,
    }


def history(conn) -> list[dict]:
    """Every month from the first budget to now, with where it stands or ended."""
    budgets = list_budgets(conn)
    if not budgets:
        return []
    year, month = int(budgets[0]["month"][:4]), int(budgets[0]["month"][5:])
    months = []
    while (year, month) <= _this_month():
        months.append(status(conn, year, month))
        year, month = year + month // 12, month % 12 + 1
    return months


# -- alerts -------------------------------------------------------------------


def _alerts(rows) -> list[dict]:
    # money.records reads any *_percent column as a decimal; a threshold is 80 or 100.
    return [dict(alert, threshold_percent=int(alert["threshold_percent"]))
            for alert in money.records(rows)]


def alerts(conn, month: str | None = None) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM aws_budget_alerts WHERE (?1 IS NULL OR month = ?1) ORDER BY id",
        (month,),
    ).fetchall()
    return _alerts(rows)


def check(conn) -> list[dict]:
    """Raise this month's forecast alerts that are due and not yet raised."""
    position = status(conn)
    if position["state"] == NO_BUDGET or position["days_elapsed"] < MIN_ELAPSED_DAYS:
        return []
    raised = []
    with transaction(conn):
        for threshold, event_name in sorted(THRESHOLDS.items()):
            if position["forecast_percent"] < threshold:
                continue
            cursor = conn.execute(
                "INSERT OR IGNORE INTO aws_budget_alerts (month, threshold_percent,"
                " budget_usd, spent_usd, forecast_usd, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    position["month"],
                    threshold,
                    money.text(position["budget_usd"]),
                    money.text(position["spent_usd"]),
                    money.text(position["forecast_usd"]),
                    clock.now_iso(),
                ),
            )
            if cursor.rowcount != 1:
                continue
            events.emit(
                conn,
                event_name,
                {
                    "month": position["month"],
                    "threshold_percent": threshold,
                    "budget_usd": money.text(position["budget_usd"]),
                    "spent_usd": money.text(position["spent_usd"]),
                    "forecast_usd": money.text(position["forecast_usd"]),
                    "forecast_percent": money.text(position["forecast_percent"]),
                },
            )
            raised.append(conn.execute(
                "SELECT * FROM aws_budget_alerts WHERE id = ?", (cursor.lastrowid,)
            ).fetchone())
    return _alerts(raised)
