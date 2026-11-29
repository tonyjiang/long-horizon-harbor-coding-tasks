from decimal import Decimal as D

import pytest

from plentiful import clock, evaluations, jobs, scheduler
from plentiful.billing import SuitePriceNotFound, charges, prices

from billing_helpers import (
    SINCE,
    create_suites,
    deliver,
    lose_instance,
    run_evaluation,
    run_job,
    running_jobs,
    start_evaluation,
)

SWE = "swe-long-horizon"
MARCH = ("2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z")


@pytest.fixture
def catalog(conn, fleet):
    create_suites(conn)


def charged(conn, **scope):
    charges.charge_trials(conn)
    return [(c["trials"], c["charge_usd"]) for c in charges.list_charges(conn, **scope)]


def test_one_charge_per_delivered_shard(conn, account, aws, catalog):
    evaluation = run_evaluation(conn, aws, account, SWE, 25, "2026-03-05 10:00:00")
    assert evaluation.status == "completed"
    assert charges.charge_trials(conn) == 3
    rows = charges.list_charges(conn, evaluation_id=evaluation.id)
    assert [(r["shard_index"], r["trials"], r["usd_per_trial"], r["charge_usd"]) for r in rows] == [
        (0, 10, D("12.00"), D("120.00")),
        (1, 10, D("12.00"), D("120.00")),
        (2, 5, D("12.00"), D("60.00")),
    ]
    assert {r["finished_at"] for r in rows} == {"2026-03-05T10:30:00Z"}
    stored = conn.execute("SELECT charge_usd, typeof(charge_usd) FROM trial_charges").fetchone()
    assert tuple(stored) == ("120.00", "text")


def test_gpu_time_is_never_charged(conn, account, aws, catalog):
    """Two evaluations of the same size are charged the same however long they ran."""
    quick = run_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00", seconds=300)
    slow = run_evaluation(conn, aws, account, SWE, 10, "2026-03-06 10:00:00", seconds=3500)
    run_job(conn, aws, account, "2026-03-07 10:00:00", 3600, gpu_count=4)
    assert charges.charge_trials(conn) == 2
    totals = {c["evaluation_id"]: c["charge_usd"] for c in charges.by_evaluation(conn)}
    assert totals == {quick.id: D("120.00"), slow.id: D("120.00")}
    assert evaluations.gpu_seconds(conn, slow.id) > evaluations.gpu_seconds(conn, quick.id)


def test_price_is_the_one_in_effect_when_the_evaluation_was_submitted(conn, account, aws, catalog):
    prices.set_price(conn, SWE, "15.00", "2026-03-10T00:00:00Z")
    before = start_evaluation(conn, aws, account, SWE, 10, "2026-03-09 23:30:00")
    deliver(conn, aws, before, 3000)  # delivered 10 March 00:20, after the change
    on_the_dot = run_evaluation(conn, aws, account, SWE, 10, "2026-03-10 00:30:00")
    charges.charge_trials(conn)
    totals = {c["evaluation_id"]: c["charge_usd"] for c in charges.by_evaluation(conn)}
    assert totals == {before.id: D("120.00"), on_the_dot.id: D("150.00")}


def test_failed_shard_is_not_charged(conn, account, aws, catalog):
    evaluation = start_evaluation(conn, aws, account, SWE, 20, "2026-03-05 10:00:00")
    evaluation = deliver(conn, aws, evaluation, 600, shards=1)
    (bad,) = running_jobs(conn, evaluation)
    jobs.fail(conn, bad.id, "worker_error", aws)
    scheduler.tick(conn, aws)
    assert evaluations.get(conn, evaluation.id).status == "partial"
    assert charged(conn) == [(10, D("120.00"))]


def test_timed_out_evaluation_is_not_charged(conn, account, aws, catalog):
    evaluation = start_evaluation(conn, aws, account, SWE, 5, "2026-03-05 10:00:00")
    clock.advance(3600)
    scheduler.tick(conn, aws)
    assert evaluations.get(conn, evaluation.id).status == "failed"
    assert charges.charge_trials(conn) == 0
    assert charges.list_charges(conn) == []


def test_retried_shard_is_charged_once(conn, account, aws, catalog):
    evaluation = start_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    lose_instance(conn, aws, running_jobs(conn, evaluation)[0], 600)
    evaluation = deliver(conn, aws, evaluation, 900)
    assert evaluation.status == "completed"
    assert len(evaluations.jobs_for(conn, evaluation.id)) == 2
    assert evaluations.shards(conn, evaluation.id)[0].attempts == 2
    assert charged(conn) == [(10, D("120.00"))]
    assert charges.charge_trials(conn) == 0


def test_delivered_shards_of_a_cancelled_evaluation_are_charged(conn, account, aws, catalog):
    evaluation = start_evaluation(conn, aws, account, SWE, 50, "2026-03-05 10:00:00")
    evaluation = deliver(conn, aws, evaluation, 1200, shards=1)
    clock.advance(300)
    evaluation = evaluations.cancel(conn, evaluation.id, aws)
    assert (evaluation.status, evaluation.trials_completed) == ("cancelled", 10)
    assert charged(conn) == [(10, D("120.00"))]
    (row,) = charges.by_evaluation(conn)
    assert (row["status"], row["trials_requested"], row["trials_charged"]) == ("cancelled", 50, 10)


def test_a_charge_belongs_to_the_month_its_shard_finished(conn, account, aws, catalog):
    evaluation = start_evaluation(conn, aws, account, SWE, 60, "2026-03-31 23:00:00")
    evaluation = deliver(conn, aws, evaluation, 1800)  # four shards at 23:30
    evaluation = deliver(conn, aws, evaluation, 3000)  # two more at 00:20 on 1 April
    assert evaluation.status == "completed"
    assert charges.charge_trials(conn, account.id, *MARCH) == 4
    assert charged(conn, start=MARCH[0], end=MARCH[1]) == [(10, D("120.00"))] * 4
    assert charged(conn, start=MARCH[1]) == [(10, D("120.00"))] * 2


def test_charging_twice_charges_once(conn, account, aws, catalog):
    run_evaluation(conn, aws, account, SWE, 25, "2026-03-05 10:00:00")
    assert charges.charge_trials(conn) == 3
    assert charges.charge_trials(conn) == 0
    assert conn.execute("SELECT COUNT(*) FROM trial_charges").fetchone()[0] == 3
    with pytest.raises(Exception, match="UNIQUE"):
        conn.execute(
            "INSERT INTO trial_charges (shard_id, trials, suite_price_id, usd_per_trial,"
            " charge_usd, charged_at) SELECT shard_id, trials, suite_price_id, usd_per_trial,"
            " charge_usd, charged_at FROM trial_charges"
        )
    conn.rollback()


def test_charging_can_be_scoped_to_an_account_and_window(conn, account, aws, catalog):
    run_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    run_evaluation(conn, aws, account, SWE, 10, "2026-04-02 10:00:00")
    assert charges.charge_trials(conn, account.id + 1, *MARCH) == 0
    assert charges.charge_trials(conn, account.id, *MARCH) == 1
    assert [c["finished_at"] for c in charges.list_charges(conn, account.id)] == [
        "2026-03-05T10:30:00Z"
    ]


def test_missing_price_charges_nothing(conn, account, aws, fleet):
    create_suites(conn, priced=False)
    prices.set_price(conn, SWE, "12.00", SINCE)
    prices.set_price(conn, "vision-quick", "4.50", "2026-03-06T00:00:00Z")
    run_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    unpriced = run_evaluation(conn, aws, account, "vision-quick", 20, "2026-03-05 12:00:00")
    with pytest.raises(SuitePriceNotFound, match=f"evaluation {unpriced.id} cannot be charged"):
        charges.charge_trials(conn)
    assert conn.execute("SELECT COUNT(*) FROM trial_charges").fetchone()[0] == 0


def test_recharge_applies_a_corrected_price_to_open_charges(conn, account, aws, catalog):
    run_evaluation(conn, aws, account, SWE, 10, "2026-03-05 10:00:00")
    assert charged(conn) == [(10, D("120.00"))]
    prices.set_price(conn, SWE, "11.00", SINCE)
    assert charged(conn) == [(10, D("120.00"))]
    assert charges.recharge(conn, account.id, *MARCH) == 1
    assert charged(conn) == [(10, D("110.00"))]


def test_charges_by_suite(conn, account, aws, catalog):
    run_evaluation(conn, aws, account, SWE, 25, "2026-03-05 10:00:00")
    run_evaluation(conn, aws, account, SWE, 10, "2026-03-06 10:00:00")
    run_evaluation(conn, aws, account, "vision-quick", 30, "2026-03-12 10:00:00", seconds=900)
    charges.charge_trials(conn)
    swe, vision = charges.by_suite(conn, account.id)
    assert (swe["suite_slug"], swe["evaluations"], swe["trials_charged"]) == (SWE, 2, 35)
    assert swe["charge_usd"] == D("420.00")
    assert (vision["trials_charged"], vision["charge_usd"]) == (30, D("135.00"))
    assert charges.by_suite(conn, account.id, start="2026-03-06T00:00:00Z")[0]["charge_usd"] == D(
        "120.00"
    )
