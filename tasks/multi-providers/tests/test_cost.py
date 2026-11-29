"""Decision 0010: "A job's cost is its billable GPU-seconds, times its provider's price
for its GPU type at the moment the job started, worked out and rounded the way it is
today (0004): once per job, half up to the cent."

    AWS        "per second with a 60-second minimum per instance, as today"
    Baseten    "per minute. Each replica's time is rounded up to a whole minute"
    Fireworks  "per second with no minimum"

The figures are read from the frozen cost surface, where (0008) "aws_cost_usd,
aws_instance_seconds, aws_usd_per_hour ... carry the figure for whichever provider ran
the job" and instance_type "carries the SKU".

No provider but AWS has a commitment in these tests, so Baseten and Fireworks jobs
cost their list price. AWS's a10g and h100 jobs draw on the EC2 reservations of the
seed (0.6540 and 4.4720 an hour) as they do today; test_commitments.py is about that.
"""

from __future__ import annotations

import harness
from harness import SKUS, SUITES, cents


def _costed(world, evaluation_id) -> tuple[dict, dict[int, dict]]:
    data = world.get(f"/admin/costs/evaluations/{evaluation_id}")
    return data, {row["job_id"]: row for row in data["jobs_costed"]}


def _assert_cost(row, sku, seconds, price, reserved_at=None):
    """``reserved_at``: the reserved price, when every second drew on a reservation."""
    wanted = {
        "instance_type": sku,
        "aws_instance_seconds": seconds,
        "aws_usd_per_hour": price,
        "aws_reserved_seconds": seconds if reserved_at else 0,
        "aws_cost_usd": cents(seconds, reserved_at or price),
    }
    got = {key: row.get(key) for key in wanted}
    assert got == wanted, f"job {row.get('job_id')}: cost row {got}, expected {wanted}"


@harness.cases(
    "runtimes, billable",
    [([61], [240]), ([1], [120]), ([60], [120]), ([3599], [7200]), ([3601], [7320])],
    ids=["61s", "1s", "60s", "3599s", "3601s"],
)
def test_baseten_bills_each_replica_in_whole_minutes(quiet_world, runtimes, billable):
    """Cost, Baseten: "per minute, each replica's time rounded up to a whole minute". A
    2-replica job that runs 61 s is billed 2 x 120 s, not 122 s."""
    w = quiet_world
    w.offer("baseten", "a10g", 2, "3.0000")
    evaluation_id, jobs = w.run_on("baseten", "swe-long-horizon")
    w.advance(runtimes[0])
    w.result(jobs[0]["id"], 5)
    data, rows = _costed(w, evaluation_id)
    _assert_cost(rows[jobs[0]["id"]], "A10Gx1", billable[0], "3.0000")
    assert data["jobs"] == 1 and data["aws_instance_seconds"] == billable[0]
    assert data["aws_cost_usd"] == cents(billable[0], "3.0000")


def test_baseten_jobs_ending_at_different_times(quiet_world):
    """Cost, Baseten, single-replica jobs: 1 s is one minute, 120 s is two, 121 s is
    three; the evaluation's cost is the sum of its jobs' costs."""
    w = quiet_world
    w.offer("baseten", "a10g", 3, "3.0000")
    evaluation_id, jobs = w.run_on("baseten", "code-repair", shards=3)
    for job, wait in zip(jobs, (1, 119, 1)):
        w.advance(wait)
        w.result(job["id"], 2)
    data, rows = _costed(w, evaluation_id)
    for job, seconds in zip(jobs, (60, 120, 180)):
        _assert_cost(rows[job["id"]], "A10Gx1", seconds, "3.0000")
    assert data["aws_instance_seconds"] == 360 and data["aws_cost_usd"] == "0.30", data


@harness.cases(
    "suite, runtime, price, billable",
    [
        ("agentic-browse", 7, "36.0000", 14),
        ("vision-quick", 59, "7.2000", 59),
        ("reasoning-xl", 3601, "5.0000", 3601),
        ("agentic-browse", 90, "5.0000", 180),
    ],
    ids=["2x7s", "1x59s", "1x3601s", "2x90s"],
)
def test_fireworks_bills_exact_seconds(quiet_world, suite, runtime, price, billable):
    """Cost, Fireworks: "per second, no minimum". Two nodes for 7 s are 14 billable
    seconds (the EC2 rule would make it 120)."""
    w = quiet_world
    gpu_type, gpus = SUITES[suite][0], SUITES[suite][1]
    w.offer("fireworks", gpu_type, gpus, price)
    evaluation_id, jobs = w.run_on("fireworks", suite)
    w.advance(runtime)
    w.result(jobs[0]["id"], 1)
    data, rows = _costed(w, evaluation_id)
    _assert_cost(rows[jobs[0]["id"]], SKUS["fireworks"][gpu_type], billable, price)
    assert data["aws_cost_usd"] == cents(billable, price)


@harness.cases("runtime, billable", [(10, 120), (60, 120), (61, 122)])
def test_aws_keeps_its_sixty_second_minimum(quiet_world, runtime, billable):
    """0010, AWS: "billing is per second with a 60-second minimum per instance, as
    today", while another provider offers the same GPU type. The job draws on the EC2
    reservation for g5.xlarge as it would today (0012: "The rules are today's, applied
    per provider and SKU"), and aws_usd_per_hour "stays the provider's list price"."""
    w = quiet_world
    w.set_aws_quota("a10g", 2)
    w.offer("baseten", "a10g", 2, "9.0000")
    evaluation_id, jobs = w.run_on("aws", "swe-long-horizon")
    w.advance(runtime)
    w.result(jobs[0]["id"], 5)
    _, rows = _costed(w, evaluation_id)
    _assert_cost(rows[jobs[0]["id"]], "g5.xlarge", billable, "1.0060", reserved_at="0.6540")


def test_same_gpu_type_costs_each_provider_its_own_price(quiet_world):
    """0010: "its provider's price for its GPU type". Three h100 jobs run 90 s side by
    side: Fireworks 90 s at 5.0000, Baseten 120 s at 5.5000, AWS 90 s on its p5.4xlarge
    reservation at 4.4720 (list 6.1920). Also the per-evaluation cost and margin blocks
    (0008): "Totals are totals across providers"."""
    w = quiet_world
    w.set_aws_quota("h100", 1)
    w.offer("fireworks", "h100", 1, "5.0000")
    w.offer("baseten", "h100", 1, "5.5000")
    evaluation_id, jobs, _ = w.start("reasoning-xl", shards=3)
    assert [j.get("provider") for j in jobs] == ["fireworks", "baseten", "aws"], jobs
    w.advance(90)
    for job in jobs:
        w.result(job["id"], 4)
    data, rows = _costed(w, evaluation_id)
    _assert_cost(rows[jobs[0]["id"]], "NVIDIA_H100_80GB", 90, "5.0000")  # 0.125 -> 0.13
    _assert_cost(rows[jobs[1]["id"]], "H100x1", 120, "5.5000")  # 0.1833 -> 0.18
    _assert_cost(rows[jobs[2]["id"]], "p5.4xlarge", 90, "6.1920", reserved_at="4.4720")  # 0.11
    assert rows[jobs[0]["id"]]["aws_cost_usd"] == "0.13", "costs round half-up, as today"
    assert (data["jobs"], data["aws_instance_seconds"], data["aws_cost_usd"]) == (3, 300, "0.42")

    detail = w.evaluation(evaluation_id)
    harness.assert_contains(
        {
            "cost": {
                "jobs": 3,
                "wasted_jobs": 0,
                "aws_instance_seconds": 300,
                "aws_cost_usd": "0.42",
                "wasted_aws_cost_usd": "0.00",
            },
            "margin": {
                "trials_charged": 15,
                "revenue_usd": "270.00",
                "aws_cost_usd": "0.42",
                "margin_usd": "269.58",
                "margin_percent": "99.84",
            },
        },
        detail,
        f"GET /v1/admin/evaluations/{evaluation_id}",
    )
    shown = w.cli_json("cost", "evaluation", str(evaluation_id))
    assert shown["aws_cost_usd"] == "0.42" and shown["aws_instance_seconds"] == 300, shown
    assert sorted(r["instance_type"] for r in shown["jobs_costed"]) == [
        "H100x1",
        "NVIDIA_H100_80GB",
        "p5.4xlarge",
    ]
    by_evaluation = {
        r["evaluation_id"]: r
        for r in w.get(f"/admin/margin/by-evaluation?account_id={harness.MERIDIAN}")
    }
    assert by_evaluation[evaluation_id]["aws_cost_usd"] == "0.42"
    assert by_evaluation[evaluation_id]["margin_usd"] == "269.58"


@harness.cases("slug, suite", [("baseten", "code-repair"), ("fireworks", "vision-quick")])
def test_cost_uses_the_price_in_effect_when_the_job_started(quiet_world, slug, suite):
    """Cost: the price "at the moment it started". A price that takes effect while the
    job runs changes the provider's current price but not that job's cost; the next job
    pays the new price."""
    w = quiet_world
    gpu_type = SUITES[suite][0]
    sku = SKUS[slug][gpu_type]
    w.offer(slug, gpu_type, 1, "3.0000")
    first, jobs = w.run_on(slug, suite)
    w.advance(600)
    w.set_price(slug, gpu_type, "30.0000")
    assert w.providers()[slug][gpu_type]["usd_per_hour"] == "30.0000"
    w.advance(600)
    w.result(jobs[0]["id"], 1)
    _, rows = _costed(w, first)
    _assert_cost(rows[jobs[0]["id"]], sku, 1200, "3.0000")  # 1.00, not 10.00

    second, jobs = w.run_on(slug, suite)
    w.advance(60)
    w.result(jobs[0]["id"], 1)
    _, rows = _costed(w, second)
    _assert_cost(rows[jobs[0]["id"]], sku, 60, "30.0000")  # 0.50


@harness.cases("slug, suite", [("baseten", "swe-long-horizon"), ("fireworks", "agentic-browse")])
def test_jobs_that_deliver_nothing_still_cost(quiet_world, slug, suite):
    """Cost and Lifecycle together: as today, a job that is lost, cancelled or failed is
    costed like any other and counted as wasted, at its provider's billing rule."""
    w = quiet_world
    gpu_type, gpus = SUITES[suite][0], SUITES[suite][1]
    w.offer(slug, gpu_type, gpus, "3.6000")
    evaluation_id, jobs = w.run_on(slug, suite)
    lost = jobs[0]
    w.advance(30)
    victim = lost["instances"][0]["instance_id"]
    (w.baseten().fail_replica if slug == "baseten" else w.fireworks().preempt)(victim)
    w.tick()  # the lost job fails; its retry starts
    w.tick()  # (same instant: harmless if the retry is already running)
    retry = w.eval_jobs(evaluation_id)[1]
    assert retry["status"] == "running" and retry["provider"] == slug, retry
    w.advance(30)
    w.post(f"/admin/evaluations/{evaluation_id}/cancel")

    per_job = gpus * (60 if slug == "baseten" else 30)
    data, rows = _costed(w, evaluation_id)
    for job in (lost, retry):
        _assert_cost(rows[job["id"]], SKUS[slug][gpu_type], per_job, "3.6000")
        assert rows[job["id"]]["outcome"] == "wasted"
    assert rows[lost["id"]]["job_ending"] == "instance_lost"
    total = format(2 * harness.usd(cents(per_job, "3.6000")), "f")
    assert (data["jobs"], data["wasted_jobs"]) == (2, 2)
    assert data["aws_cost_usd"] == total and data["wasted_aws_cost_usd"] == total, data
    assert w.get("/admin/costs/uncosted") == []


def test_aws_price_change_recosts_aws_jobs_only(quiet_world):
    """0010: "Recording a price for one provider never changes what another provider's
    jobs cost." The existing AWS price route still re-costs the AWS jobs a backdated
    price covers, as today, and leaves a Fireworks job of the same GPU type, month and
    evaluation alone. (l4: EC2's g6.xlarge has no reservation, so list price is cost.)"""
    w = quiet_world
    w.set_aws_quota("l4", 1)
    w.offer("fireworks", "l4", 1, "0.5000")
    evaluation_id, jobs, _ = w.start("vision-quick", shards=2)
    assert [j.get("provider") for j in jobs] == ["fireworks", "aws"], jobs
    w.advance(3600)
    for job in jobs:
        w.result(job["id"], 1)
    data, rows = _costed(w, evaluation_id)
    _assert_cost(rows[jobs[0]["id"]], "NVIDIA_L4_24GB", 3600, "0.5000")
    _assert_cost(rows[jobs[1]["id"]], "g6.xlarge", 3600, "0.8048")
    assert data["aws_cost_usd"] == "1.30"

    w.put(
        "/admin/aws-prices/g6.xlarge",
        {"usd_per_hour": "2.0000", "effective_from": "2026-03-01T00:00:00Z"},
    )
    data, rows = _costed(w, evaluation_id)
    _assert_cost(rows[jobs[0]["id"]], "NVIDIA_L4_24GB", 3600, "0.5000")
    _assert_cost(rows[jobs[1]["id"]], "g6.xlarge", 3600, "2.0000")
    assert data["aws_cost_usd"] == "2.50"
    assert w.providers()["fireworks"]["l4"]["usd_per_hour"] == "0.5000"
    assert w.providers()["aws"]["l4"]["usd_per_hour"] == "2.0000"


def test_other_providers_price_change_recosts_their_jobs_only(quiet_world):
    """0010: "as with AWS, when a price is recorded for a period that already has jobs,
    those jobs are costed again at the price that now covers them. Recording a price
    for one provider never changes what another provider's jobs cost."""
    w = quiet_world
    w.set_aws_quota("l4", 1)
    w.set_quota("fireworks", "l4", 1)
    w.set_price("fireworks", "l4", "0.5000", "2026-03-01T00:00:00Z")
    evaluation_id, jobs, _ = w.start("vision-quick", shards=2)
    assert [j.get("provider") for j in jobs] == ["fireworks", "aws"], jobs
    w.advance(3600)
    for job in jobs:
        w.result(job["id"], 1)
    _, rows = _costed(w, evaluation_id)
    _assert_cost(rows[jobs[0]["id"]], "NVIDIA_L4_24GB", 3600, "0.5000")
    # A price from an hour before the jobs started (10:00) now covers them.
    w.set_price("fireworks", "l4", "0.7000", "2026-03-02T09:00:00Z")
    data, rows = _costed(w, evaluation_id)
    _assert_cost(rows[jobs[0]["id"]], "NVIDIA_L4_24GB", 3600, "0.7000")
    _assert_cost(rows[jobs[1]["id"]], "g6.xlarge", 3600, "0.8048")
    assert data["aws_cost_usd"] == "1.50"
