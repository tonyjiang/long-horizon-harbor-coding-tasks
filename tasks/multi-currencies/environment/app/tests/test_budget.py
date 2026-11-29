"""The AWS budget: burn, straight-line forecast and the alerts it raises."""

from decimal import Decimal as D

import pytest

from plentiful import budget, clock, config, events, jobs, notifications, reports
from plentiful.costs import commitments

from billing_helpers import at, create_suites, run_job, set_aws_prices


@pytest.fixture
def priced(conn, fleet):
    set_aws_prices(conn)
    create_suites(conn)
    notifications.register()


def spend(conn, aws, account, when, hours):
    """An h100 job: 6.88 an hour."""
    return run_job(conn, aws, account, when, int(hours * 3600), gpu_type="h100")


def emails(conn, prefix="budget."):
    return [e for e in notifications.outbox(conn) if e["event_name"].startswith(prefix)]


# -- the budget ---------------------------------------------------------------


def test_set_and_carry_forward(conn):
    assert budget.budget_for(conn, 2026, 3) is None
    entry = budget.set_budget(conn, 2026, 3, "5000", "Board plan")
    assert (entry["month"], entry["budget_usd"], entry["note"]) == ("2026-03", D("5000.00"), "Board plan")
    assert budget.budget_for(conn, 2026, 2) is None
    assert budget.budget_for(conn, 2026, 7)["month"] == "2026-03"
    budget.set_budget(conn, 2026, 6, "6500.00")
    assert budget.budget_for(conn, 2026, 7)["budget_usd"] == D("6500.00")
    assert budget.set_budget(conn, 2026, 3, "5200.00")["budget_usd"] == D("5200.00")
    assert [b["month"] for b in budget.list_budgets(conn)] == ["2026-03", "2026-06"]
    changed = events.history(conn, "budget.changed")
    assert changed[-1]["payload"] == {"month": "2026-03", "budget_usd": "5200.00"}


@pytest.mark.parametrize("amount", ["0", "-5.00"])
def test_a_budget_must_be_positive(conn, amount):
    with pytest.raises(budget.BudgetError, match="must be positive"):
        budget.set_budget(conn, 2026, 3, amount)


# -- burn and forecast --------------------------------------------------------


def test_status_without_a_budget(conn, priced):
    position = budget.status(conn)
    assert (position["month"], position["state"]) == ("2026-03", "no_budget")
    assert position["budget_usd"] is None and position["forecast_percent"] is None
    assert position["remaining_usd"] is None
    assert (position["days_elapsed"], position["days_in_month"]) == (1, 31)


def test_forecast_is_a_straight_line_to_month_end(conn, account, aws, priced):
    budget.set_budget(conn, 2026, 3, "1000.00")
    spend(conn, aws, account, "2026-03-05 10:00:00", 10)  # 68.80
    spend(conn, aws, account, "2026-03-09 10:00:00", 10)
    clock.freeze(at("2026-03-11 00:00:00"))  # ten days of thirty-one
    position = budget.status(conn)
    assert position["spent_usd"] == D("137.60")
    assert position["forecast_usd"] == D("426.56")
    assert position["forecast_percent"] == D("42.66")
    assert position["remaining_usd"] == D("862.40")
    assert (position["days_elapsed"], position["state"]) == (10, "ok")


def test_running_jobs_count_at_the_on_demand_price(conn, account, aws, priced):
    budget.set_budget(conn, 2026, 3, "1000.00")
    clock.freeze(at("2026-03-10 20:00:00"))
    job = jobs.submit(conn, account.id, "train", "h100", 2)
    jobs.start(conn, job.id, aws)
    clock.freeze(at("2026-03-11 00:00:00"))
    position = budget.status(conn)
    assert position["running_usd"] == D("55.04")  # 2 x 4 h x 6.88
    assert position["spent_usd"] == D("55.04")
    assert position["forecast_usd"] == D("170.62")


def test_a_finished_month_is_what_it_came_to(conn, account, aws, priced):
    budget.set_budget(conn, 2026, 3, "100.00")
    commitments.purchase(conn, "p5.4xlarge", 20, "4.00", "2026-03", "2026-03")
    spend(conn, aws, account, "2026-03-05 10:00:00", 15)
    clock.freeze(at("2026-04-03 00:00:00"))
    position = budget.status(conn, 2026, 3)
    assert position["spent_usd"] == D("60.00")
    assert position["committed_usd"] == D("80.00")
    assert position["forecast_usd"] == D("80.00")  # 60.00 used + 20.00 unused
    assert (position["forecast_percent"], position["state"]) == (D("80.00"), "warning")
    assert position["days_elapsed"] == position["days_in_month"] == 31


def test_forecast_allows_for_commitment_that_will_go_unused(conn, account, aws, priced):
    budget.set_budget(conn, 2026, 3, "1000.00")
    commitments.purchase(conn, "p5.4xlarge", 100, "4.00", "2026-03", "2026-03")
    spend(conn, aws, account, "2026-03-05 10:00:00", 10)
    clock.freeze(at("2026-03-11 00:00:00"))
    position = budget.status(conn)
    assert position["spent_usd"] == D("40.00")
    # 40.00 a ten-day stretch is 124.00 a month; the other 276.00 is reserved and idle.
    assert position["forecast_usd"] == D("400.00")
    clock.freeze(at("2026-03-01 00:00:00"))
    assert budget.status(conn)["forecast_usd"] == D("400.00")


def test_history_runs_from_the_first_budget_to_now(conn, account, aws, priced):
    assert budget.history(conn) == []
    budget.set_budget(conn, 2026, 1, "50.00")
    budget.set_budget(conn, 2026, 3, "500.00")
    spend(conn, aws, account, "2026-03-01 10:00:00", 10)
    months = budget.history(conn)
    assert [(m["month"], m["budget_usd"], m["budget_month"]) for m in months] == [
        ("2026-01", D("50.00"), "2026-01"),
        ("2026-02", D("50.00"), "2026-01"),
        ("2026-03", D("500.00"), "2026-03"),
    ]
    assert [m["spent_usd"] for m in months] == [0, 0, D("68.80")]


# -- alerts -------------------------------------------------------------------


def test_alerts_go_out_once_per_threshold_and_month(conn, account, aws, priced):
    budget.set_budget(conn, 2026, 3, "500.00")
    spend(conn, aws, account, "2026-03-05 10:00:00", 20)  # 137.60
    clock.freeze(at("2026-03-11 00:00:00"))
    (warning,) = budget.check(conn)  # forecast 426.56, 85%
    assert (warning["month"], warning["threshold_percent"]) == ("2026-03", 80)
    assert (warning["spent_usd"], warning["forecast_usd"]) == (D("137.60"), D("426.56"))
    assert budget.check(conn) == []

    spend(conn, aws, account, "2026-03-11 10:00:00", 10)
    clock.freeze(at("2026-03-12 00:00:00"))
    (exceeded,) = budget.check(conn)
    assert exceeded["threshold_percent"] == 100
    assert budget.check(conn) == []
    assert [a["threshold_percent"] for a in budget.alerts(conn, "2026-03")] == [80, 100]
    assert budget.alerts(conn, "2026-04") == []

    sent = emails(conn)
    assert [e["event_name"] for e in sent] == [
        "budget.forecast_warning", "budget.forecast_exceeded",
    ]
    assert {e["recipient"] for e in sent} == {config.load().ops_email}
    assert sent[0]["subject"] == "[ops] AWS spend for 2026-03 is forecast at 85.31% of budget"
    assert "stands at $137.60" in sent[0]["body"] and "budget of $500.00" in sent[0]["body"]
    assert sent[1]["subject"] == "[ops] AWS spend for 2026-03 is forecast to exceed the budget"


def test_both_thresholds_can_be_crossed_at_once(conn, account, aws, priced):
    budget.set_budget(conn, 2026, 3, "100.00")
    spend(conn, aws, account, "2026-03-05 10:00:00", 20)
    clock.freeze(at("2026-03-11 00:00:00"))
    assert [a["threshold_percent"] for a in budget.check(conn)] == [80, 100]
    assert len(emails(conn)) == 2


def test_no_alert_in_the_first_week_or_without_a_budget(conn, account, aws, priced):
    spend(conn, aws, account, "2026-03-02 10:00:00", 20)
    clock.freeze(at("2026-03-11 00:00:00"))
    assert budget.check(conn) == []
    budget.set_budget(conn, 2026, 3, "100.00")
    clock.freeze(at("2026-03-07 23:59:00"))
    assert budget.status(conn)["state"] == "exceeded"
    assert budget.check(conn) == []
    clock.freeze(at("2026-03-08 00:00:00"))
    assert len(budget.check(conn)) == 2


def test_a_new_month_alerts_again(conn, account, aws, priced):
    budget.set_budget(conn, 2026, 3, "100.00")
    spend(conn, aws, account, "2026-03-05 10:00:00", 20)
    clock.freeze(at("2026-03-20 00:00:00"))
    assert len(budget.check(conn)) == 2
    spend(conn, aws, account, "2026-04-05 10:00:00", 20)
    clock.freeze(at("2026-04-20 00:00:00"))
    assert [(a["month"], a["threshold_percent"]) for a in budget.check(conn)] == [
        ("2026-04", 80), ("2026-04", 100),
    ]


def test_an_alert_with_no_template_sends_nothing(conn, priced):
    events.emit(conn, "budget.changed", {"month": "2026-03", "budget_usd": "1.00"})
    assert emails(conn) == []


# -- the report ---------------------------------------------------------------


def test_budget_burn_report(conn, account, aws, priced):
    budget.set_budget(conn, 2026, 2, "50.00")
    budget.set_budget(conn, 2026, 3, "500.00")
    spend(conn, aws, account, "2026-02-10 10:00:00", 10)
    spend(conn, aws, account, "2026-03-05 10:00:00", 20)
    clock.freeze(at("2026-03-11 00:00:00"))
    result = reports.run(conn, "budget_burn")
    assert [c.name for c in result.columns] == [
        "month", "budget_usd", "spent_usd", "forecast_usd", "forecast_percent", "state",
    ]
    assert [tuple(row.values()) for row in result.rows] == [
        ("2026-02", D("50.00"), D("68.80"), D("68.80"), D("137.60"), "exceeded"),
        ("2026-03", D("500.00"), D("137.60"), D("426.56"), D("85.31"), "warning"),
    ]
    assert result.totals is None
