"""Decision 0013, "A budget for each provider, and one for all of them", and the
"Budgets" section of ``docs/api/admin-finance.md``.

"The budget we have is the total budget ... Each provider may have a budget of its own,
set per month and carried forward exactly as the total is."

The figures are worked out here from the record's own words. Where a figure is AWS's
(whose March on the quiet copy of the seed holds the jobs that were cancelled to quiet
it), its inputs are read from the cost and utilisation routes and the record's formula
is applied to them.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

import harness
from harness import OPS_EMAIL

SLUGS = ("aws", "baseten", "fireworks")
NAMES = {"aws": "AWS", "baseten": "Baseten", "fireworks": "Fireworks"}
STATUS_FIELDS = (
    "month", "budget_usd", "budget_month", "spent_usd", "running_usd", "committed_usd",
    "days_elapsed", "days_in_month", "forecast_usd", "forecast_percent", "remaining_usd", "state",
)
ALERT_FIELDS = ("id", "month", "threshold_percent", "budget_usd", "spent_usd", "forecast_usd", "created_at")


def _d(value) -> Decimal:
    return Decimal(str(value))


def _usd(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")


def _status(world, provider=None, month=None) -> dict:
    query = [f"provider={provider}"] if provider else []
    query += [f"month={month}"] if month else []
    return world.get("/admin/budget/status" + ("?" + "&".join(query) if query else ""))


def _error(world, method, path, body, status):
    got, payload = world.admin_raw(method, path, body)
    assert got == status, f"{method} /v1{path} {body} answered {got}, expected {status}: {payload}"
    assert isinstance((payload or {}).get("error"), dict), payload


# -- the budgets themselves ---------------------------------------------------


def test_the_existing_budget_is_the_total(world):
    """0013: "The budget we have is the total budget." admin-finance.md: "GET
    /v1/admin/budgets lists the total's entries ... each entry gains "provider": null";
    the status "has today's fields plus provider (null for the total)"; an alert "has
    today's fields plus provider (null for the total)". 0013: "Alerts raised before the
    upgrade stay as they are and count as the total's.\""""
    entries = world.get("/admin/budgets")
    assert [(e["month"], e["budget_usd"]) for e in entries] == [
        ("2025-11", "4000.00"),
        ("2026-01", "4200.00"),
    ]
    assert all("provider" in e and e["provider"] is None for e in entries), entries
    status = _status(world)
    assert "provider" in status and status["provider"] is None, status
    assert set(STATUS_FIELDS) <= set(status)
    alerts = world.get("/admin/budget/alerts")
    assert len(alerts) == 4 and all("provider" in a and a["provider"] is None for a in alerts), alerts
    for slug in SLUGS:
        assert world.get(f"/admin/budget/alerts?provider={slug}") == []
        assert world.get(f"/admin/providers/{slug}/budgets") == []


def test_provider_budgets_are_set_and_carried_forward(world):
    """admin-finance.md: "GET /v1/admin/providers/<slug>/budgets and PUT
    /v1/admin/providers/<slug>/budgets/<month> do the same for one provider's budget,
    with the same body and checks, and the entries carry the slug in provider." 0013:
    "a month without its own figure uses that provider's latest earlier one ...
    Provider budgets are separate from the total and from each other ... AWS can be
    given a budget of its own like the other two. It is not the total.\""""
    w = world
    total_before = w.get("/admin/budgets")
    entry = w.put("/admin/providers/baseten/budgets/2026-02", {"budget_usd": "300.00", "note": "pilot"})
    harness.assert_contains(
        {
            "provider": "baseten",
            "month": "2026-02",
            "budget_usd": "300.00",
            "note": "pilot",
            "updated_at": w.now(),
        },
        entry,
        "the entry",
    )
    later = w.put("/admin/providers/baseten/budgets/2026-04", {"budget_usd": "450.00"})
    assert w.get("/admin/providers/baseten/budgets") == [entry, later]
    own = w.put("/admin/providers/aws/budgets/2026-03", {"budget_usd": "3500.00"})
    assert own["provider"] == "aws"
    assert w.get("/admin/providers/aws/budgets") == [own]
    assert w.get("/admin/providers/fireworks/budgets") == []
    assert w.get("/admin/budgets") == total_before, "a provider's budget changed the total's"

    carried = {
        month: (s["budget_usd"], s["budget_month"], s["state"] == "no_budget")
        for month in ("2026-01", "2026-02", "2026-03", "2026-04", "2026-06")
        for s in [_status(w, "baseten", month)]
    }
    assert carried == {
        "2026-01": (None, None, True),
        "2026-02": ("300.00", "2026-02", False),
        "2026-03": ("300.00", "2026-02", False),
        "2026-04": ("450.00", "2026-04", False),
        "2026-06": ("450.00", "2026-04", False),
    }
    total = _status(w, None, "2026-03")
    assert (total["budget_usd"], total["budget_month"], total["provider"]) == ("4200.00", "2026-01", None)
    aws = _status(w, "aws", "2026-03")
    assert (aws["budget_usd"], aws["budget_month"], aws["provider"]) == ("3500.00", "2026-03", "aws")
    nobody = _status(w, "fireworks", "2026-03")
    assert (nobody["budget_usd"], nobody["forecast_percent"], nobody["remaining_usd"], nobody["state"]) == (
        None, None, None, "no_budget",
    ), nobody

    _error(w, "PUT", "/admin/providers/coreweave/budgets/2026-03", {"budget_usd": "1.00"}, 404)
    _error(w, "GET", "/admin/providers/coreweave/budgets", None, 404)
    _error(w, "PUT", "/admin/providers/baseten/budgets/March", {"budget_usd": "1.00"}, 400)
    _error(w, "PUT", "/admin/providers/baseten/budgets/2026-05", {"budget_usd": 100}, 400)
    _error(w, "PUT", "/admin/providers/baseten/budgets/2026-05", {"budget_usd": "0.00"}, 400)
    _error(w, "PUT", "/admin/providers/baseten/budgets/2026-05", {}, 400)
    _error(w, "GET", "/admin/budget/status?provider=coreweave", None, 400)
    _error(w, "GET", "/admin/budget/alerts?provider=coreweave", None, 400)
    assert w.get("/admin/providers/baseten/budgets") == [entry, later]


# -- status -------------------------------------------------------------------


def _mid_march(w):
    """Half-way through March (16 March, 12:00), with on each provider one job that
    ended at 11:29:30 after 1770 s and one that has been running for 1830 s since:

        baseten    a10g at 1.2000, a 10-hour block at 0.6000, budget 10.00
        fireworks  h100 at 5.0000, minimum spend 30.00, no budget
        aws        l4 (g6.xlarge at 0.8048, which has no reservation)
    """
    w.set_now("2026-03-16T11:00:00Z")
    w.set_aws_quota("l4", 1)
    w.offer("baseten", "a10g", 1, "1.2000")
    w.offer("fireworks", "h100", 1, "5.0000")
    w.post(
        "/admin/commitments",
        {"provider": "baseten", "instance_type": "A10Gx1", "hours_per_month": 10,
         "usd_per_hour": "0.6000", "start_month": "2026-03", "end_month": "2026-04"},
        expect=201,
    )
    w.put("/admin/providers/fireworks/minimum-spend/2026-03", {"minimum_usd": "30.00"})
    w.put("/admin/providers/baseten/budgets/2026-03", {"budget_usd": "10.00"})
    rounds = []
    for wait in (1770, 1830):
        evaluations = [w.submit(suite) for suite in ("code-repair", "reasoning-xl", "vision-quick")]
        w.tick()
        jobs = [w.eval_jobs(e)[0] for e in evaluations]
        placed = [(j["status"], j.get("provider")) for j in jobs]
        assert placed == [("running", "baseten"), ("running", "fireworks"), ("running", "aws")], placed
        rounds.append(jobs)
        w.advance(wait)
        if wait == 1770:
            for job in jobs:
                w.result(job["id"], 1)
    assert w.now() == "2026-03-16T12:00:00Z"
    return rounds


def _aws_forecast(w, running: Decimal, scale: int) -> tuple[Decimal, Decimal, Decimal]:
    """(spent, committed, forecast) for AWS in March by 0013's formula, from AWS's job
    costs and its reservations' utilisation as the routes report them."""
    row = next(r for r in w.get("/admin/costs/by-provider?month=2026-03") if r["provider"] == "aws")
    used = [
        r for r in w.get("/admin/commitments/utilisation?month=2026-03&open=1")
        if r["provider"] == "aws"
    ]
    committed = sum(_d(r["commitment_usd"]) for r in used)
    drawn = sum(_d(r["commitment_usd"]) - _d(r["unused_commitment_usd"]) for r in used)
    spent = _d(row["aws_cost_usd"]) + running
    forecast = spent * scale + max(committed - drawn * scale, Decimal(0))
    return spent, committed, _d(_usd(forecast))


def test_provider_status_in_the_middle_of_a_month(quiet_world):
    """0013: "spent_usd is the cost of the provider's jobs that ended in the month, plus
    running_usd, what its running jobs have run up so far. Running jobs are priced ...
    at the provider's list price at the job's start with no commitment taken into
    account, and on that provider's billing rule up to now (0010): per second with the
    60-second minimum for an EC2 instance, whole minutes per replica on Baseten, plain
    seconds on Fireworks. committed_usd is what the provider's commitments cost for the
    month whether used or not (0012): for AWS and Baseten their reserved hours at the
    reserved price, for Fireworks the minimum spend. forecast_usd for AWS and for
    Baseten is today's formula on that provider's own figures: ... in between, spent
    carried in a straight line to month end plus whatever of the commitment the same
    straight line leaves undrawn. For Fireworks the forecast is the straight-line spend
    or the minimum, whichever is larger."

    At exactly half the month the straight line doubles. Baseten: the ended job billed
    30 minutes from the block (0.30); the running one 31 minutes at list, 0.62; spent
    0.92; committed 10 h x 0.6000 = 6.00, of which 0.30 is drawn; forecast 2 x 0.92 +
    (6.00 - 2 x 0.30) = 7.24. Fireworks: 1770 s and 1830 s at 5.0000 are 2.46 and 2.54;
    forecast max(10.00, 30.00)."""
    w = quiet_world
    _mid_march(w)
    baseten = _status(w, "baseten")
    harness.assert_contains(
        {
            "provider": "baseten",
            "month": "2026-03",
            "budget_usd": "10.00",
            "budget_month": "2026-03",
            "spent_usd": "0.92",
            "running_usd": "0.62",
            "committed_usd": "6.00",
            "days_elapsed": 15,
            "days_in_month": 31,
            "forecast_usd": "7.24",
            "forecast_percent": "72.40",
            "remaining_usd": "9.08",
            "state": "ok",
        },
        baseten,
        "Baseten's status",
    )
    fireworks = _status(w, "fireworks")
    harness.assert_contains(
        {
            "provider": "fireworks",
            "budget_usd": None,
            "spent_usd": "5.00",
            "running_usd": "2.54",
            "committed_usd": "30.00",
            "forecast_usd": "30.00",
            "forecast_percent": None,
            "remaining_usd": None,
            "state": "no_budget",
        },
        fireworks,
        "Fireworks' status",
    )
    aws = _status(w, "aws")
    spent, committed, forecast = _aws_forecast(w, Decimal("0.41"), 2)
    harness.assert_contains(
        {
            "provider": "aws",
            "spent_usd": _usd(spent),
            "running_usd": "0.41",
            "committed_usd": _usd(committed),
            "forecast_usd": _usd(forecast),
            "state": "no_budget",
        },
        aws,
        "AWS's status",
    )

    # "The straight-line spend or the minimum, whichever is larger."
    w.put("/admin/providers/fireworks/minimum-spend/2026-03", {"minimum_usd": "8.00"})
    lower = _status(w, "fireworks")
    assert (lower["committed_usd"], lower["forecast_usd"]) == ("8.00", "10.00"), lower


def test_total_status_is_the_sum_of_the_providers(quiet_world):
    """0013: "Every figure in a total status is the sum of the three providers' figures
    for the month as their own statuses show them: spent, running, committed and
    forecast. Percent, remaining and state follow from those sums as they do today."
    The total's budget is the one on file (4,200.00 from January)."""
    w = quiet_world
    _mid_march(w)
    parts = [_status(w, slug) for slug in SLUGS]
    total = _status(w)
    assert total["provider"] is None
    sums = {
        name: sum(_d(part[name]) for part in parts)
        for name in ("spent_usd", "running_usd", "committed_usd", "forecast_usd")
    }
    got = {name: _d(total[name]) for name in sums}
    assert got == sums, f"the total is not the sum of {SLUGS}"
    assert sums["running_usd"] == Decimal("3.57") and sums["committed_usd"] > Decimal("36.00")
    percent = _usd(sums["forecast_usd"] * 100 / Decimal("4200.00"))
    wanted = {
        "budget_usd": "4200.00",
        "budget_month": "2026-01",
        "forecast_percent": percent,
        "remaining_usd": _usd(Decimal("4200.00") - sums["spent_usd"]),
        "state": "exceeded" if _d(percent) >= 100 else "warning" if _d(percent) >= 80 else "ok",
        "days_elapsed": 15,
        "days_in_month": 31,
    }
    harness.assert_contains(wanted, total, "the total status")


def test_status_before_a_month_starts_and_after_it_ends(quiet_world):
    """0013, forecast: "at month end, spent plus the commitment left unused; before the
    month starts, the commitment ... For Fireworks ... at month end that is spent plus
    the shortfall, and before the month starts it is the minimum." Each provider's
    budget and minimum carry forward (0012: "the way a budget carries forward").

    The two running jobs end at 12:00. Baseten's second job billed 31 minutes from the
    block (0.31): March cost 0.61, block left 539 of 600 minutes, 5.39. Fireworks cost
    5.00 against a minimum of 30.00."""
    w = quiet_world
    _, running = _mid_march(w)
    for job in running:
        w.result(job["id"], 1)
    w.set_now("2026-04-01T00:00:00Z")
    harness.assert_contains(
        {
            "month": "2026-03",
            "spent_usd": "0.61",
            "running_usd": "0.00",
            "committed_usd": "6.00",
            "forecast_usd": "6.00",
            "days_elapsed": 31,
            "forecast_percent": "60.00",
            "remaining_usd": "9.39",
            "state": "ok",
        },
        _status(w, "baseten", "2026-03"),
        "Baseten's March, closed",
    )
    harness.assert_contains(
        {"spent_usd": "5.00", "committed_usd": "30.00", "forecast_usd": "30.00"},
        _status(w, "fireworks", "2026-03"),
        "Fireworks' March, closed",
    )
    # Months that have not started: the block runs to April, the minimum carries on.
    ahead = {
        (slug, month): (s["spent_usd"], s["committed_usd"], s["forecast_usd"], s["budget_usd"])
        for slug in ("baseten", "fireworks")
        for month in ("2026-05",)
        for s in [_status(w, slug, month)]
    }
    assert ahead == {
        ("baseten", "2026-05"): ("0.00", "0.00", "0.00", "10.00"),
        ("fireworks", "2026-05"): ("0.00", "30.00", "30.00", None),
    }
    april = _status(w, "baseten", "2026-04")  # its first instant: nothing has elapsed
    assert (april["committed_usd"], april["forecast_usd"], april["days_elapsed"]) == ("6.00", "6.00", 0)


# -- alerts -------------------------------------------------------------------


def _subject_percent(subject: str, name: str, month: str) -> Decimal | None:
    match = re.fullmatch(
        rf"\[ops\] {name} spend for {month} is forecast at ([0-9.]+)% of its budget", subject
    )
    return Decimal(match[1]) if match else None


def test_each_budget_raises_its_own_alerts_once(quiet_world):
    """0013, "Alerts": "budget check looks at the total and at every provider that has a
    budget. Each raises its 80% and 100% alerts at most once a month, independently of
    the others: once per budget, month and threshold ... An alert, its event and its
    email say whose budget it is. The events are the two we have, with provider added
    to the payload: the slug, or null for the total. The total's email is worded as it
    is today. A provider's reads "[ops] <Name> spend for <month> is forecast at
    <percent>% of its budget" [or] "... is forecast to exceed its budget" where <Name>
    is AWS, Baseten or Fireworks, and goes to the same address." admin-finance.md:
    "POST /v1/admin/budget/check ... answers with all the alerts it raised";
    "GET /v1/admin/budget/alerts lists all alerts ...; provider=<slug> keeps only that
    provider's."

    Half-way through March with nothing running: Baseten's 10-hour block forecasts 6.00
    against a budget of 7.00 (85.71%); Fireworks' minimum forecasts 30.00 against 20.00
    (150%); AWS has a budget of its own of 1.00; the total's budget is 3,000.00."""
    w = quiet_world
    w.set_now("2026-03-16T12:00:00Z")
    w.post(
        "/admin/commitments",
        {"provider": "baseten", "instance_type": "A10Gx1", "hours_per_month": 10,
         "usd_per_hour": "0.6000", "start_month": "2026-03", "end_month": "2026-03"},
        expect=201,
    )
    w.put("/admin/providers/fireworks/minimum-spend/2026-03", {"minimum_usd": "30.00"})
    w.put("/admin/providers/baseten/budgets/2026-03", {"budget_usd": "7.00"})
    w.put("/admin/providers/fireworks/budgets/2026-03", {"budget_usd": "20.00"})
    w.put("/admin/providers/aws/budgets/2026-03", {"budget_usd": "1.00"})
    w.put("/admin/budgets/2026-03", {"budget_usd": "3000.00"})
    statuses = {slug: _status(w, slug) for slug in SLUGS}
    statuses[None] = _status(w)
    assert (statuses["baseten"]["forecast_usd"], statuses["baseten"]["forecast_percent"]) == ("6.00", "85.71")
    assert (statuses["fireworks"]["forecast_usd"], statuses["fireworks"]["forecast_percent"]) == ("30.00", "150.00")
    assert statuses["aws"]["state"] == "exceeded" and statuses[None]["state"] == "warning", statuses
    wanted = {
        (who, threshold)
        for who, status in statuses.items()
        for threshold in (80, 100)
        if _d(status["forecast_percent"]) >= threshold
    }
    assert wanted == {
        (None, 80), ("aws", 80), ("aws", 100), ("baseten", 80), ("fireworks", 80), ("fireworks", 100),
    }

    before_alerts = w.get("/admin/budget/alerts")
    before_mail = {row["id"] for row in w.outbox()}
    mark = w.last_event_id()
    raised = w.post("/admin/budget/check")
    assert {(a.get("provider", "missing"), a["threshold_percent"]) for a in raised} == wanted, raised
    assert len(raised) == len(wanted)
    for alert in raised:
        assert set(ALERT_FIELDS) <= set(alert), alert
        status = statuses[alert["provider"]]
        got = (alert["month"], alert["budget_usd"], alert["spent_usd"], alert["forecast_usd"], alert["created_at"])
        assert got == (
            "2026-03", status["budget_usd"], status["spent_usd"], status["forecast_usd"], w.now()
        ), alert
    assert w.post("/admin/budget/check") == [], "an alert was raised twice"
    assert w.cli_json("budget", "check") == []

    listed = w.get("/admin/budget/alerts")
    assert listed[: len(before_alerts)] == before_alerts, "the alerts already on file changed"
    by_id = sorted(raised, key=lambda a: a["id"])
    assert sorted(listed[len(before_alerts):], key=lambda a: a["id"]) == by_id
    assert sorted(w.get("/admin/budget/alerts?month=2026-03"), key=lambda a: a["id"]) == by_id
    for slug in SLUGS:
        mine = w.get(f"/admin/budget/alerts?provider={slug}")
        assert {(a["provider"], a["threshold_percent"]) for a in mine} == {p for p in wanted if p[0] == slug}

    events = [e for e in w.events_after(mark) if e["name"].startswith("budget.forecast_")]
    named = {
        (e["payload"].get("provider", "missing"), e["payload"]["threshold_percent"]): e["name"]
        for e in events
    }
    assert named == {
        pair: "budget.forecast_warning" if pair[1] == 80 else "budget.forecast_exceeded"
        for pair in wanted
    }, events
    for event in events:
        status = statuses[event["payload"]["provider"]]
        harness.assert_contains(
            {
                "month": "2026-03",
                "budget_usd": status["budget_usd"],
                "spent_usd": status["spent_usd"],
                "forecast_usd": status["forecast_usd"],
                "forecast_percent": status["forecast_percent"],
            },
            event["payload"],
            event["name"],
        )

    mail = [row for row in w.outbox() if row["id"] not in before_mail]
    assert len(mail) == len(wanted) and {row["recipient"] for row in mail} == {OPS_EMAIL}, mail
    subjects = [row["subject"] for row in mail]
    total_percent = statuses[None]["forecast_percent"]
    assert f"[ops] AWS spend for 2026-03 is forecast at {total_percent}% of budget" in subjects, subjects
    for slug in SLUGS:
        percents = [p for p in (_subject_percent(s, NAMES[slug], "2026-03") for s in subjects) if p is not None]
        assert percents == [_d(statuses[slug]["forecast_percent"])], (slug, subjects)
    for slug in ("aws", "fireworks"):
        assert f"[ops] {NAMES[slug]} spend for 2026-03 is forecast to exceed its budget" in subjects, subjects
    assert "[ops] Baseten spend for 2026-03 is forecast to exceed its budget" not in subjects
    assert "[ops] AWS spend for 2026-03 is forecast to exceed the budget" not in subjects, (
        "the total is at 80%, not over"
    )


def test_no_budget_no_alert_and_not_in_the_first_week(quiet_world):
    """0013: "A provider that has never been given a budget has state no_budget and
    raises no alerts ... The seven-day rule applies to all of them." Fireworks' minimum
    of 30.00 is over a budget of 20.00 from the first day, but its alerts wait for the
    eighth; Baseten, with a commitment and no budget, never raises one."""
    w = quiet_world
    w.set_now("2026-03-05T12:00:00Z")
    w.post(
        "/admin/commitments",
        {"provider": "baseten", "instance_type": "H100x1", "hours_per_month": 20,
         "usd_per_hour": "4.2000", "start_month": "2026-03", "end_month": "2026-03"},
        expect=201,
    )
    w.put("/admin/providers/fireworks/minimum-spend/2026-03", {"minimum_usd": "30.00"})
    w.put("/admin/providers/fireworks/budgets/2026-03", {"budget_usd": "20.00"})
    early = _status(w, "fireworks")
    assert (early["days_elapsed"], early["forecast_usd"], early["state"]) == (4, "30.00", "exceeded"), early
    assert _status(w, "baseten")["state"] == "no_budget"
    assert w.post("/admin/budget/check") == []
    w.set_now("2026-03-08T00:00:00Z")
    raised = w.post("/admin/budget/check")
    assert sorted((a["provider"], a["threshold_percent"]) for a in raised) == [
        ("fireworks", 80), ("fireworks", 100),
    ], raised
    assert w.get("/admin/budget/alerts?provider=baseten") == []
