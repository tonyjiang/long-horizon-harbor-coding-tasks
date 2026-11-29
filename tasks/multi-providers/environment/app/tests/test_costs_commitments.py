"""AWS commitments: reserved hours, how jobs draw on them, and what is left unused."""

from decimal import Decimal as D

import pytest

from plentiful import clock, finance, jobs, money
from plentiful.costs import CostError, aws_prices, breakdown, commitments, job_costs, rates

from billing_helpers import at, close_march, create_suites, run_job, set_aws_prices

G5 = "g5.xlarge"  # a10g, 1.006 an hour on demand


@pytest.fixture
def priced(conn, fleet):
    set_aws_prices(conn)
    create_suites(conn)


def reserve(conn, hours, usd_per_hour="0.60", instance_type=G5, first="2026-03", last="2026-03"):
    return commitments.purchase(conn, instance_type, hours, usd_per_hour, first, last)


def cost(conn, job):
    job_costs.record_costs(conn)
    return job_costs.cost_for_job(conn, job.id)


def start_job(conn, aws, account, when, gpu_type="a10g", gpu_count=1):
    clock.freeze(at(when))
    job = jobs.submit(conn, account.id, "train", gpu_type, gpu_count)
    return jobs.start(conn, job.id, aws)


def end_job(conn, aws, job, when):
    clock.freeze(at(when))
    return jobs.complete(conn, job.id, aws)


# -- buying -------------------------------------------------------------------


def test_purchase_and_list(conn):
    bought = reserve(conn, 1200, "0.654", first="2026-03", last="2027-02")
    assert bought["usd_per_hour"] == D("0.6540")
    assert (bought["start_month"], bought["end_month"]) == ("2026-03", "2027-02")
    reserve(conn, 400, "4.472", "p5.4xlarge", "2026-04", "2026-06")
    assert [c["instance_type"] for c in commitments.list_commitments(conn)] == [
        G5, "p5.4xlarge"
    ]
    assert [c["id"] for c in commitments.list_commitments(conn, month="2026-03")] == [bought["id"]]
    assert commitments.list_commitments(conn, "g6.xlarge") == []
    assert commitments.covering(conn, "p5.4xlarge", 2026, 5)["hours_per_month"] == 400
    assert commitments.covering(conn, "p5.4xlarge", 2026, 7) is None
    stored = conn.execute("SELECT usd_per_hour, typeof(usd_per_hour) FROM aws_commitments").fetchone()
    assert tuple(stored) == ("0.6540", "text")


@pytest.mark.parametrize(
    "args, message",
    [
        (("m5.large", 10, "0.50", "2026-03", "2026-03"), "unknown EC2 instance type"),
        ((G5, 0, "0.50", "2026-03", "2026-03"), "at least 1"),
        ((G5, 10, "0", "2026-03", "2026-03"), "must be positive"),
        ((G5, 10, "0.50", "2026-04", "2026-03"), "cannot end"),
        ((G5, 10, "0.50", "2026-03", "2027-03"), "at most 12 months"),
        ((G5, 10, "0.50", "2026-3", "2026-04"), "not a month"),
    ],
)
def test_purchase_refuses_bad_input(conn, args, message):
    with pytest.raises(CostError, match=message):
        commitments.purchase(conn, *args)
    assert commitments.list_commitments(conn) == []


def test_one_commitment_per_instance_type_and_month(conn):
    first = reserve(conn, 100, first="2026-03", last="2026-05")
    with pytest.raises(CostError, match=f"commitment {first['id']} already covers"):
        reserve(conn, 50, first="2026-05", last="2026-08")
    reserve(conn, 50, first="2026-06", last="2026-08")
    reserve(conn, 50, instance_type="g6.xlarge", first="2026-03", last="2026-05")


def test_end_cuts_a_commitment_short(conn):
    bought = reserve(conn, 100, first="2026-03", last="2026-08")
    assert commitments.end(conn, bought["id"], "2026-04")["end_month"] == "2026-04"
    assert commitments.covering(conn, G5, 2026, 5) is None
    with pytest.raises(CostError, match="cannot end in 2026-06"):
        commitments.end(conn, bought["id"], "2026-06")
    with pytest.raises(commitments.CommitmentNotFound):
        commitments.end(conn, 99, "2026-04")


# -- costing ------------------------------------------------------------------


def test_reserved_hours_cost_the_reserved_price(conn, account, aws, priced):
    bought = reserve(conn, 10)
    row = cost(conn, run_job(conn, aws, account, "2026-03-05 10:00:00", 3600))
    assert row["aws_reserved_seconds"] == 3600
    assert row["aws_cost_usd"] == D("0.60")
    assert row["aws_usd_per_hour"] == D("1.0060")
    assert row["aws_reserved_usd_per_hour"] == D("0.6000")
    assert row["aws_effective_usd_per_hour"] == D("0.6000")
    assert row["aws_commitment_id"] == bought["id"]


def test_what_the_reservation_does_not_cover_is_on_demand(conn, account, aws, priced):
    reserve(conn, 2)
    row = cost(conn, run_job(conn, aws, account, "2026-03-05 10:00:00", 3 * 3600))
    assert (row["aws_instance_seconds"], row["aws_reserved_seconds"]) == (10800, 7200)
    assert row["aws_cost_usd"] == D("2.21")  # 2 x 0.60 + 1.006, rounded once
    assert row["aws_effective_usd_per_hour"] == D("0.7353")
    later = cost(conn, run_job(conn, aws, account, "2026-03-06 10:00:00", 3600))
    assert (later["aws_reserved_seconds"], later["aws_cost_usd"]) == (0, D("1.01"))
    assert later["aws_commitment_id"] is None and later["aws_reserved_usd_per_hour"] is None


def test_every_instance_of_a_job_draws_on_the_reservation(conn, account, aws, priced):
    reserve(conn, 3)
    row = cost(conn, run_job(conn, aws, account, "2026-03-05 10:00:00", 7200, gpu_count=2))
    assert (row["aws_instance_seconds"], row["aws_reserved_seconds"]) == (14400, 10800)
    assert row["aws_cost_usd"] == D("2.81")  # 3 x 0.60 + 1.006


@pytest.mark.parametrize("hours", [1, 2, 3, 4, 5])
def test_a_job_bigger_than_the_reservation_pays_on_demand_for_the_rest(
    conn, account, aws, priced, hours
):
    """Charge uncovered job time at the on-demand rate for each partial reservation."""
    reserve(conn, hours, "0.50")
    row = cost(conn, run_job(conn, aws, account, "2026-03-05 10:00:00", 6 * 3600))
    assert row["aws_reserved_seconds"] == hours * 3600
    on_demand_seconds = row["aws_instance_seconds"] - row["aws_reserved_seconds"]
    assert on_demand_seconds > 0
    assert row["aws_cost_usd"] == money.blend(hours * 3600, "0.50", on_demand_seconds, "1.006")
    assert D("0.50") < row["aws_effective_usd_per_hour"] < D("1.006")


def test_the_reservation_goes_to_jobs_in_start_order(conn, account, aws, priced):
    reserve(conn, 3)
    long_job = start_job(conn, aws, account, "2026-03-05 10:00:00")
    short_job = start_job(conn, aws, account, "2026-03-05 11:00:00")
    end_job(conn, aws, short_job, "2026-03-05 12:00:00")
    # Costed while the earlier job is still running, the short one is all reserved.
    assert cost(conn, short_job)["aws_reserved_seconds"] == 3600
    end_job(conn, aws, long_job, "2026-03-05 13:00:00")
    assert cost(conn, long_job)["aws_reserved_seconds"] == 3 * 3600
    short = job_costs.cost_for_job(conn, short_job.id)
    assert (short["aws_reserved_seconds"], short["aws_cost_usd"]) == (0, D("1.01"))
    assert short["aws_commitment_id"] is None


def test_only_the_instance_type_and_months_reserved(conn, account, aws, priced):
    reserve(conn, 10)
    other_type = cost(conn, run_job(conn, aws, account, "2026-03-05 10:00:00", 3600, "l4"))
    assert (other_type["aws_reserved_seconds"], other_type["aws_cost_usd"]) == (0, D("0.80"))
    # A job costs in the month it ends, and draws on that month's reservation.
    over_midnight = cost(conn, run_job(conn, aws, account, "2026-03-31 23:00:00", 7200))
    assert over_midnight["month"] == "2026-04"
    assert over_midnight["aws_reserved_seconds"] == 0


def test_buying_a_commitment_recosts_the_months_it_covers(conn, account, aws, priced):
    march = run_job(conn, aws, account, "2026-03-05 10:00:00", 3600)
    april = run_job(conn, aws, account, "2026-04-05 10:00:00", 3600)
    assert cost(conn, march)["aws_cost_usd"] == D("1.01")
    reserve(conn, 10)
    assert job_costs.cost_for_job(conn, march.id) is None
    assert job_costs.cost_for_job(conn, april.id)["aws_cost_usd"] == D("1.01")
    assert cost(conn, march)["aws_cost_usd"] == D("0.60")


def test_ending_a_commitment_recosts_the_months_it_no_longer_covers(conn, account, aws, priced):
    bought = reserve(conn, 10, first="2026-03", last="2026-04")
    april = run_job(conn, aws, account, "2026-04-05 10:00:00", 3600)
    assert cost(conn, april)["aws_cost_usd"] == D("0.60")
    commitments.end(conn, bought["id"], "2026-03")
    assert cost(conn, april)["aws_cost_usd"] == D("1.01")


def test_an_on_demand_price_change_keeps_the_reservation(conn, account, aws, priced):
    reserve(conn, 1)
    job = run_job(conn, aws, account, "2026-03-05 10:00:00", 7200)
    assert cost(conn, job)["aws_cost_usd"] == D("1.61")  # 0.60 + 1.006
    aws_prices.set_on_demand_price(conn, G5, "2.00", "2026-03-01T00:00:00Z")
    row = cost(conn, job)
    assert (row["aws_reserved_seconds"], row["aws_cost_usd"]) == (3600, D("2.60"))


# -- the flag and the rate sources -------------------------------------------


def test_legacy_costing_ignores_commitments(conn, account, aws, priced, monkeypatch):
    reserve(conn, 10)
    monkeypatch.setenv("PLENTIFUL_LEGACY_COSTING", "1")
    job = run_job(conn, aws, account, "2026-03-05 10:00:00", 3600)
    row = cost(conn, job)
    assert (row["aws_reserved_seconds"], row["aws_cost_usd"]) == (0, D("1.01"))
    assert row["aws_effective_usd_per_hour"] == D("1.0060")
    close_march()
    assert commitments.unused_by_month(conn) == {}
    assert breakdown.by_month(conn)[0]["unused_commitment_usd"] == 0
    assert finance.by_month(conn)[0]["unused_commitment_usd"] == 0

    # With the flag off the same usage is drawn from the reservation once re-rated.
    monkeypatch.delenv("PLENTIFUL_LEGACY_COSTING")
    assert job_costs.apply_rate_sources(conn, G5, "2026-03") == 1
    assert job_costs.cost_for_job(conn, job.id)["aws_cost_usd"] == D("0.60")
    assert commitments.unused_by_month(conn) == {"2026-03": D("5.40")}


def test_rate_sources_come_from_the_setting(conn, account, aws, priced, monkeypatch):
    assert rates.source_names() == ("reserved", "on_demand")
    reserve(conn, 10)
    monkeypatch.setenv("PLENTIFUL_COST_RATE_SOURCES", "on_demand, reserved")
    job = run_job(conn, aws, account, "2026-03-05 10:00:00", 3600)
    assert cost(conn, job)["aws_reserved_seconds"] == 0
    monkeypatch.setenv("PLENTIFUL_COST_RATE_SOURCES", "reserved,spot")
    with pytest.raises(CostError, match="unknown rate source 'spot'"):
        job_costs.apply_rate_sources(conn, G5, "2026-03")
    monkeypatch.setenv("PLENTIFUL_LEGACY_COSTING", "yes")
    assert rates.source_names() == ("on_demand",)


# -- unused hours -------------------------------------------------------------


def test_unused_hours_show_once_the_month_is_over(conn, account, aws, priced):
    reserve(conn, 10)
    reserve(conn, 5, "4.00", "p5.4xlarge")
    run_job(conn, aws, account, "2026-03-05 10:00:00", 4 * 3600)
    job_costs.record_costs(conn)
    assert commitments.unused_by_month(conn) == {}
    (open_row,) = [r for r in commitments.utilisation(conn, include_open=True) if r["used_seconds"]]
    assert (open_row["unused_seconds"], open_row["used_percent"]) == (6 * 3600, D("40.00"))

    close_march()
    assert commitments.unused_by_month(conn) == {"2026-03": D("23.60")}
    assert commitments.unused_by_instance_type(conn, 2026, 3) == {
        G5: D("3.60"), "p5.4xlarge": D("20.00"),
    }
    assert commitments.unused_for_month(conn, 2026, 3) == D("23.60")
    assert commitments.unused_for_month(conn, 2026, 4) == 0


def test_cost_breakdowns_carry_unused_commitment(conn, account, aws, priced):
    reserve(conn, 10)
    reserve(conn, 5, "4.00", "p5.4xlarge", "2026-02", "2026-03")
    run_job(conn, aws, account, "2026-03-05 10:00:00", 4 * 3600)
    close_march()
    february, march = breakdown.by_month(conn)
    # February ran nothing at all and still paid for the p5 reservation.
    assert (february["month"], february["jobs"], february["aws_cost_usd"]) == ("2026-02", 0, 0)
    assert february["unused_commitment_usd"] == D("20.00")
    assert (march["aws_cost_usd"], march["aws_reserved_seconds"]) == (D("2.40"), 4 * 3600)
    assert march["unused_commitment_usd"] == D("23.60")
    g5, p5 = breakdown.by_instance_type(conn, 2026, 3)
    assert (g5["instance_type"], g5["unused_commitment_usd"]) == (G5, D("3.60"))
    assert (p5["instance_type"], p5["jobs"], p5["unused_commitment_usd"]) == (
        "p5.4xlarge", 0, D("20.00"),
    )


def test_margin_by_month_is_after_unused_commitment(conn, account, aws, priced):
    reserve(conn, 10)
    run_job(conn, aws, account, "2026-03-05 10:00:00", 4 * 3600)
    close_march()
    (march,) = finance.by_month(conn)
    assert march["overhead_aws_cost_usd"] == D("2.40")
    assert march["unused_commitment_usd"] == D("3.60")
    assert march["margin_usd"] == D("-6.00")
    assert march["margin_percent"] is None


# -- the rule, twice ----------------------------------------------------------


def test_the_sql_view_agrees_with_the_stored_costs(conn, account, aws, priced):
    reserve(conn, 3)
    reserve(conn, 1, "4.00", "p5.4xlarge")
    long_job = start_job(conn, aws, account, "2026-03-05 10:00:00", gpu_count=2)
    short_job = start_job(conn, aws, account, "2026-03-05 10:00:00")
    end_job(conn, aws, short_job, "2026-03-05 10:00:20")
    end_job(conn, aws, long_job, "2026-03-05 12:00:00")
    run_job(conn, aws, account, "2026-03-06 10:00:00", 5400, "h100")
    run_job(conn, aws, account, "2026-03-07 10:00:00", 1800, "l4")
    job_costs.record_costs(conn)
    stored = conn.execute(
        "SELECT usage_record_id, aws_instance_seconds, aws_reserved_seconds, aws_commitment_id,"
        " aws_cost_usd FROM job_costs ORDER BY usage_record_id"
    ).fetchall()
    expected = conn.execute(
        "SELECT usage_record_id, aws_instance_seconds, aws_reserved_seconds, aws_commitment_id,"
        " usd_blend(aws_reserved_seconds, aws_reserved_usd_per_hour,"
        "           aws_instance_seconds - aws_reserved_seconds, aws_usd_per_hour)"
        " FROM expected_job_costs ORDER BY usage_record_id"
    ).fetchall()
    assert [tuple(row) for row in stored] == [tuple(row) for row in expected]
    assert len(stored) == 4
    assert sum(row["aws_reserved_seconds"] for row in stored) == 3 * 3600 + 3600
