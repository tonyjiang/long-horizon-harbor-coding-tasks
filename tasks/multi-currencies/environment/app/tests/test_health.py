"""Zone health: loss rates per availability zone, and placement steering clear of bad zones."""

import random
from collections import Counter
from decimal import Decimal as D

import pytest

from plentiful import clock, health, jobs, placement, quota, reports, scheduler

from billing_helpers import at

ZONES = ["us-east-1a", "us-east-1b", "us-east-1c"]


@pytest.fixture
def big_fleet(conn):
    quota.set_quota(conn, "l4", 60)


@pytest.fixture
def small_samples(monkeypatch):
    """Judge a zone on four launches, and call it bad above 40% lost."""
    monkeypatch.setenv("PLENTIFUL_ZONE_HEALTH_MIN_INSTANCES", "4")
    monkeypatch.setenv("PLENTIFUL_ZONE_LOSS_THRESHOLD_PERCENT", "40")


def launch(conn, aws, account, count=1):
    started = []
    for _ in range(count):
        job = jobs.submit(conn, account.id, "train", "l4", 1)
        started.append(jobs.start(conn, job.id, aws))
    return started


def lose(conn, aws, lost_jobs):
    for job in lost_jobs:
        aws.interrupt(jobs.instances(conn, job.id)[0]["aws_instance_id"])
    scheduler.tick(conn, aws)


def by_zone(conn, aws, **kwargs):
    return {score["zone"]: score for score in health.zone_scores(conn, aws, **kwargs)}


def in_zone(started, zone):
    return [job for job in started if job.aws_az == zone]


def test_scores_count_launches_and_losses_per_zone(conn, aws, account, big_fleet):
    started = launch(conn, aws, account, 9)
    assert Counter(job.aws_az for job in started) == {zone: 3 for zone in ZONES}
    lose(conn, aws, in_zone(started, "us-east-1a")[:1])
    scores = health.zone_scores(conn, aws)
    assert [score["zone"] for score in scores] == ZONES
    assert [(s["launched"], s["lost"], s["loss_percent"]) for s in scores] == [
        (3, 1, D("33.33")), (3, 0, D("0.00")), (3, 0, D("0.00")),
    ]
    assert {score["window_days"] for score in scores} == {7}
    # A third of three instances is no reason to give up on a zone.
    assert health.avoided_zones(conn, aws) == []


def test_loss_rate_is_lost_over_launched(conn, aws, account, big_fleet, small_samples):
    started = launch(conn, aws, account, 30)
    lost = random.randint(0, 5)
    lose(conn, aws, in_zone(started, "us-east-1b")[:lost])
    score = by_zone(conn, aws)["us-east-1b"]
    assert (score["launched"], score["lost"]) == (10, lost)
    assert score["loss_percent"] == D(lost * 10)
    assert score["avoided"] == (lost * 10 > 40)
    assert by_zone(conn, aws)["us-east-1a"]["loss_percent"] == 0


def test_a_quiet_region_uses_every_zone(conn, aws):
    assert health.avoided_zones(conn, aws) == []
    assert health.usable_zones(conn, aws) == ZONES
    assert placement.choose_az(conn, "l4", aws) == "us-east-1a"


def test_scores_are_kept_until_an_instance_is_launched_or_lost(conn, aws, account, big_fleet):
    (first,) = launch(conn, aws, account)
    kept = health.zone_scores(conn, aws)
    assert health.zone_scores(conn, aws) is kept
    launch(conn, aws, account)
    fresh = health.zone_scores(conn, aws)
    assert fresh is not kept
    assert sum(score["launched"] for score in fresh) == 2
    lose(conn, aws, [first])
    assert sum(score["lost"] for score in health.zone_scores(conn, aws)) == 1
    # A different window is a different question.
    assert health.zone_scores(conn, aws, window_days=1) is not health.zone_scores(conn, aws)


def test_placement_avoids_a_zone_that_keeps_losing_instances(
    conn, aws, account, big_fleet, small_samples
):
    started = launch(conn, aws, account, 12)
    lose(conn, aws, in_zone(started, "us-east-1c")[:2])
    assert by_zone(conn, aws)["us-east-1c"]["avoided"] is True
    assert health.avoided_zones(conn, aws) == ["us-east-1c"]
    # The emptiest zone is the bad one, and nothing goes there.
    assert placement.zone_load(conn, "g6.xlarge") == {
        "us-east-1a": 4, "us-east-1b": 4, "us-east-1c": 2,
    }
    after = launch(conn, aws, account, 4)
    assert Counter(job.aws_az for job in after) == {"us-east-1a": 2, "us-east-1b": 2}


def test_a_zone_with_few_launches_is_not_judged(conn, aws, account, big_fleet):
    started = launch(conn, aws, account, 6)
    lose(conn, aws, in_zone(started, "us-east-1b"))
    score = by_zone(conn, aws)["us-east-1b"]
    assert (score["loss_percent"], score["avoided"]) == (D("100.00"), False)
    assert placement.choose_az(conn, "l4", aws) == "us-east-1b"


def test_when_every_zone_is_bad_every_zone_is_used(conn, aws, account, big_fleet, small_samples):
    started = launch(conn, aws, account, 12)
    lose(conn, aws, [job for zone in ZONES for job in in_zone(started, zone)[:2]])
    assert health.avoided_zones(conn, aws) == ZONES
    assert health.usable_zones(conn, aws) == ZONES
    assert placement.choose_az(conn, "l4", aws) == "us-east-1a"


def test_losses_age_out_of_the_window(conn, aws, account, big_fleet, small_samples):
    started = launch(conn, aws, account, 12)
    lose(conn, aws, in_zone(started, "us-east-1a")[:3])
    assert health.avoided_zones(conn, aws) == ["us-east-1a"]
    clock.freeze(at("2026-03-08 09:00:00"))
    assert health.avoided_zones(conn, aws) == ["us-east-1a"]
    assert by_zone(conn, aws, window_days=3)["us-east-1a"]["launched"] == 0
    clock.freeze(at("2026-03-09 09:01:00"))
    score = by_zone(conn, aws)["us-east-1a"]
    assert (score["launched"], score["lost"], score["loss_percent"]) == (0, 0, None)
    assert health.avoided_zones(conn, aws) == []


def test_zone_health_report(conn, aws, account, big_fleet):
    started = launch(conn, aws, account, 9)
    lose(conn, aws, in_zone(started, "us-east-1c")[:2])
    result = reports.run(conn, "zone_health")
    assert [tuple(row.values()) for row in result.all_rows()] == [
        ("us-east-1a", 3, 0, D("0.00"), "no"),
        ("us-east-1b", 3, 0, D("0.00"), "no"),
        ("us-east-1c", 3, 2, D("66.67"), "no"),
        ("TOTAL", 9, 2, D("22.22"), None),
    ]
    earlier = reports.run(conn, "zone_health", {"as_of": "2026-03-02"})
    assert earlier.rows == []
