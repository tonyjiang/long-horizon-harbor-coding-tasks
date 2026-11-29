"""Rule: "Placement" - which provider (and Fireworks region) a pending job goes to, and
"A job may be submitted only if at least one provider's quota is large enough for it on
its own."

Most tests start from the quiet copy of the seeded data (nothing pending or running,
AWS quota 0 until the test raises it), so they can say exactly where each job must go.
AWS's current prices in the seed: a10g 1.0060, l4 0.8048, h100 6.1920 per GPU-hour.
"""

from __future__ import annotations

import harness
from harness import FIREWORKS_REGIONS


def _where(jobs):
    return [job.get("provider") if job["status"] == "running" else job["status"] for job in jobs]


# -- cheapest first -----------------------------------------------------------


def test_cheaper_provider_is_chosen_over_aws(quiet_world):
    """Placement 2: "Candidates are tried cheapest first, by current price per GPU-hour."
    Baseten at 0.9000 beats AWS at 1.0060."""
    w = quiet_world
    w.set_aws_quota("a10g", 4)
    w.offer("baseten", "a10g", 4, "0.9000")
    _, jobs, tick = w.start("code-repair")
    assert _where(jobs) == ["baseten"], (jobs, tick)
    assert tick["started"] == [jobs[0]["id"]]
    w.assert_books_balance()


def test_aws_is_chosen_when_it_is_cheaper(quiet_world):
    """Placement 2 and 5: Baseten at 1.2000 loses to AWS at 1.0060; "within AWS the zone
    is chosen as today"."""
    w = quiet_world
    w.set_aws_quota("a10g", 4)
    w.offer("baseten", "a10g", 4, "1.2000")
    _, jobs, _ = w.start("code-repair")
    assert _where(jobs) == ["aws"], jobs
    assert jobs[0]["region"] == "us-east-1" and jobs[0]["zone"] == "us-east-1a", jobs[0]
    w.assert_books_balance()


def test_overflow_goes_to_the_next_cheapest(quiet_world):
    """Placement 1 and 2: a provider is a candidate only while it has "enough free quota
    of their own for the whole job"; once the cheapest is full, jobs go to the next."""
    w = quiet_world
    w.set_aws_quota("a10g", 4)
    w.offer("baseten", "a10g", 2, "0.9000")
    _, jobs, tick = w.start("code-repair", shards=4)
    assert _where(jobs) == ["baseten", "baseten", "aws", "aws"], (jobs, tick)
    w.assert_books_balance()


def test_three_providers_are_ordered_by_price(quiet_world):
    """Placement 2: Fireworks 5.5000 < AWS 6.1920 < Baseten 7.0000 for h100."""
    w = quiet_world
    w.set_aws_quota("h100", 1)
    w.offer("baseten", "h100", 1, "7.0000")
    w.offer("fireworks", "h100", 1, "5.5000")
    _, jobs, tick = w.start("reasoning-xl", shards=3)
    assert _where(jobs) == ["fireworks", "aws", "baseten"], (jobs, tick)
    w.assert_books_balance()


def test_price_tie_goes_to_the_slug_that_sorts_first(quiet_world):
    """Placement 2: "ties go to the provider whose slug sorts first" - all three at
    6.1920 for h100, so aws, then baseten, then fireworks."""
    w = quiet_world
    w.set_aws_quota("h100", 1)
    w.offer("fireworks", "h100", 1, "6.1920")
    w.offer("baseten", "h100", 1, "6.1920")
    _, jobs, tick = w.start("reasoning-xl", shards=3)
    assert _where(jobs) == ["aws", "baseten", "fireworks"], (jobs, tick)
    w.assert_books_balance()


def test_price_is_compared_per_gpu_not_per_job(quiet_world):
    """Placement 2: the order is "by current price per GPU-hour", also for a 2-GPU job."""
    w = quiet_world
    w.set_aws_quota("h100", 2)
    w.offer("fireworks", "h100", 2, "6.2000")
    w.offer("baseten", "h100", 2, "6.1000")
    _, jobs, tick = w.start("agentic-browse", shards=3)
    assert _where(jobs) == ["baseten", "aws", "fireworks"], (jobs, tick)


# -- who is a candidate -------------------------------------------------------


def test_provider_without_a_price_is_not_a_candidate(quiet_world):
    """Placement 1 and 4: a candidate must "have a price in effect now"; with no
    candidates "the job waits without using an attempt"."""
    w = quiet_world
    w.set_quota("baseten", "a10g", 2)
    evaluation_id, jobs, tick = w.start("code-repair")
    job = jobs[0]
    assert job["status"] == "pending" and job["start_attempts"] == 0, job
    assert tick["deferred"] == [job["id"]] and tick["started"] == [], tick
    assert w.baseten().list_deployments() == []
    assert w.providers()["baseten"]["a10g"]["in_use"] == 0

    w.set_price("baseten", "a10g", "2.0000")
    tick = w.tick()
    assert tick["started"] == [job["id"]], tick
    assert _where(w.eval_jobs(evaluation_id)) == ["baseten"]


def test_price_that_starts_in_the_future_does_not_count(quiet_world):
    """Placement 1: the price must be "in effect now" (effective_from as for AWS prices)."""
    w = quiet_world
    w.set_quota("fireworks", "l4", 2)
    w.set_price("fireworks", "l4", "0.5000", "2026-03-03T00:00:00Z")
    evaluation_id, jobs, tick = w.start("vision-quick")
    assert _where(jobs) == ["pending"] and jobs[0]["start_attempts"] == 0, (jobs, tick)
    assert w.fireworks().list_nodes() == []
    w.set_now("2026-03-03T00:00:00Z")
    tick = w.tick()
    assert _where(w.eval_jobs(evaluation_id)) == ["fireworks"], tick


def test_gpu_type_a_provider_does_not_offer(quiet_world):
    """Placement 1: candidates are "the providers that offer the job's GPU type". Baseten
    has no l4 and Fireworks no a10g, however much quota and however low a price they
    have for their other GPU types."""
    w = quiet_world
    w.set_aws_quota("a10g", 1)
    w.set_aws_quota("l4", 1)
    w.offer("baseten", "a10g", 1, "0.1000")
    w.offer("baseten", "h100", 4, "0.1000")
    w.offer("fireworks", "l4", 1, "0.1000")
    w.offer("fireworks", "h100", 4, "0.1000")
    _, a10g_jobs, _ = w.start("code-repair", shards=3)
    _, l4_jobs, _ = w.start("vision-quick", shards=3)
    assert _where(a10g_jobs) == ["baseten", "aws", "pending"], a10g_jobs
    assert _where(l4_jobs) == ["fireworks", "aws", "pending"], l4_jobs
    w.assert_books_balance()


def test_free_quota_is_not_added_up_across_providers(quiet_world):
    """Placement 1 and 4: a provider needs "enough free quota of their own for the whole
    job". One free a10g on AWS plus one on Baseten is not room for a 2-GPU job: it waits
    without an attempt and nothing is launched for it."""
    w = quiet_world
    w.set_aws_quota("a10g", 2)
    w.offer("baseten", "a10g", 1, "2.0000")
    _, first, _ = w.start("code-repair")  # takes one of AWS's two
    assert _where(first) == ["aws"], first

    _, jobs, tick = w.start("swe-long-horizon")
    job = jobs[0]
    assert job["status"] == "pending" and job["start_attempts"] == 0, job
    assert job["id"] in tick["deferred"] and tick["started"] == [], tick
    assert w.live_gpus() == {"aws": {"g5.xlarge": 1}, "baseten": {}, "fireworks": {}}
    providers = w.providers()
    assert providers["aws"]["a10g"]["in_use"] == 1 and providers["baseten"]["a10g"]["in_use"] == 0
    w.assert_books_balance()


def test_waiting_job_holds_up_its_gpu_type_only(quiet_world):
    """Placement 4: with no candidates the job "holds up the queue for its GPU type, as
    today": a later 1-GPU a10g job that would fit on Baseten does not jump the queue,
    while an l4 job starts on Fireworks."""
    w = quiet_world
    w.set_aws_quota("a10g", 2)
    w.offer("baseten", "a10g", 1, "0.9000")
    w.offer("fireworks", "l4", 1, "0.5000")
    _, first, _ = w.start("code-repair")  # cheapest first: Baseten's only a10g
    assert _where(first) == ["baseten"], first
    _, second, _ = w.start("code-repair")  # AWS, leaving one free there
    assert _where(second) == ["aws"], second
    w.set_quota("baseten", "a10g", 2)  # one free on Baseten too

    big = w.submit("swe-long-horizon")  # needs 2 on one provider: nobody has them free
    small = w.submit("code-repair")
    other = w.submit("vision-quick")
    tick = w.tick()
    big_job, small_job, other_job = (w.eval_jobs(e)[0] for e in (big, small, other))
    assert tick["started"] == [other_job["id"]], tick
    assert tick["deferred"] == [big_job["id"], small_job["id"]], tick
    assert _where([big_job, small_job, other_job]) == ["pending", "pending", "fireworks"]
    assert big_job["start_attempts"] == 0 and small_job["start_attempts"] == 0
    w.assert_books_balance()


# -- refusals -----------------------------------------------------------------


def test_refusal_falls_through_to_the_next_candidate(quiet_world):
    """Placement 3: "If a provider refuses the launch, the next candidate is tried. The
    job starts on the first provider that accepts." Baseten is cheapest but out of
    capacity, so the job runs on AWS and Baseten's quota is not left reserved."""
    w = quiet_world
    w.set_aws_quota("a10g", 2)
    w.offer("baseten", "a10g", 2, "0.9000")
    w.baseten().set_capacity("A10Gx1", 0)
    _, jobs, tick = w.start("swe-long-horizon")
    assert _where(jobs) == ["aws"], (jobs, tick)
    assert tick["started"] == [jobs[0]["id"]] and tick["failed_to_launch"] == [], tick
    assert w.providers()["baseten"]["a10g"]["in_use"] == 0
    w.assert_books_balance()


def test_refusal_by_aws_falls_through_to_fireworks(quiet_world):
    """Placement 3, the other way round: EC2 is cheapest (0.8048) but refuses; Fireworks
    takes the job."""
    w = quiet_world
    w.set_aws_quota("l4", 2)
    w.offer("fireworks", "l4", 2, "1.0000")
    w.aws().set_capacity("g6.xlarge", 0)
    _, jobs, tick = w.start("vision-quick", shards=2)
    assert _where(jobs) == ["fireworks", "fireworks"], (jobs, tick)
    assert w.providers()["aws"]["l4"]["in_use"] == 0
    w.assert_books_balance()


@harness.cases(
    "baseten_price, last_refusal",
    [("0.9000", "InsufficientInstanceCapacity"), ("1.2000", "capacity_unavailable")],
    ids=["aws-refuses-last", "baseten-refuses-last"],
)
def test_all_candidates_refusing_is_one_attempt(quiet_world, baseten_price, last_refusal):
    """Placement 4: "If every candidate refuses, that counts as one start attempt, exactly
    as an EC2 refusal does today, with last_error describing the last refusal." After the
    third attempt the job fails with launch_failed, as today, and holds no quota."""
    w = quiet_world
    w.set_aws_quota("a10g", 1)
    w.offer("baseten", "a10g", 1, baseten_price)
    w.aws().set_capacity("g5.xlarge", 0)
    w.baseten().set_capacity("A10Gx1", 0)

    evaluation_id, jobs, tick = w.start("code-repair")
    job_id = jobs[0]["id"]
    for attempt in (1, 2):
        job = w.job(job_id)
        assert job["status"] == "pending" and job["start_attempts"] == attempt, job
        assert last_refusal in (job["last_error"] or ""), job["last_error"]
        assert tick["deferred"] == [job_id] and tick["failed_to_launch"] == [], tick
        w.assert_books_balance()
        tick = w.tick()
    job = w.job(job_id)
    assert tick["failed_to_launch"] == [job_id], tick
    assert job["status"] == "failed" and job["failure_reason"] == "launch_failed", job
    assert job["start_attempts"] == 3 and last_refusal in (job["last_error"] or ""), job
    assert w.live_gpus() == {"aws": {}, "baseten": {}, "fireworks": {}}
    w.assert_books_balance()


def test_refused_shard_is_retried_and_placed_by_the_rules(quiet_world):
    """Lifecycle: "lost and refused shards are retried as today, and the retry is placed
    by the rules above like any other job." The job gives up after three refusals; its
    shard gets a fresh job, which starts on the cheapest provider once capacity is back."""
    w = quiet_world
    w.set_aws_quota("a10g", 1)
    w.offer("baseten", "a10g", 1, "0.9000")
    w.aws().set_capacity("g5.xlarge", 0)
    w.baseten().set_capacity("A10Gx1", 0)
    evaluation_id, jobs, _ = w.start("code-repair")
    w.tick()
    w.tick()
    detail = w.evaluation(evaluation_id)
    assert [j["status"] for j in detail["jobs"]] == ["failed", "pending"], detail["jobs"]
    assert detail["shards"][0]["attempts"] == 2 and detail["shards"][0]["status"] == "pending"

    w.aws().set_capacity("g5.xlarge", None)
    w.baseten().set_capacity("A10Gx1", None)
    tick = w.tick()
    retry = w.eval_jobs(evaluation_id)[1]
    assert tick["started"] == [retry["id"]], tick
    assert retry["status"] == "running" and retry["provider"] == "baseten", retry
    w.assert_books_balance()


# -- Fireworks regions --------------------------------------------------------


def _regions(world, jobs) -> list[str]:
    """Each job's region, checked against where Fireworks says its nodes are."""
    nodes = world.fireworks_nodes()
    regions = []
    for job in jobs:
        assert job["status"] == "running" and job["provider"] == "fireworks", job
        held = {nodes[i["instance_id"]]["region"] for i in job["instances"]}
        assert held == {job["region"]}, f"job {job['id']} says {job['region']}, nodes are in {held}"
        regions.append(job["region"])
    return regions


def test_fireworks_region_is_the_one_with_fewest_live_nodes(quiet_world):
    """Placement 5: "Within Fireworks the job goes to the region where we hold the fewest
    live nodes of that accelerator; ties go to the region whose name sorts first." Jobs
    alternate eu-frankfurt-1, us-iowa-1; a released node no longer counts."""
    w = quiet_world
    w.offer("fireworks", "l4", 6, "0.5000")
    eu, us = FIREWORKS_REGIONS
    _, first, _ = w.start("vision-quick")
    _, second, _ = w.start("vision-quick")
    _, third, _ = w.start("vision-quick")
    _, fourth, _ = w.start("vision-quick")
    assert _regions(w, first + second + third + fourth) == [eu, us, eu, us]

    w.result(second[0]["id"], 1)  # us-iowa-1 now holds one live node, eu-frankfurt-1 two
    _, fifth, _ = w.start("vision-quick")
    _, sixth, _ = w.start("vision-quick")
    assert _regions(w, fifth + sixth) == [us, eu]


def test_fireworks_regions_balance_within_one_scheduler_pass(quiet_world):
    """Placement 5, with several jobs starting in the same tick: each placement sees the
    nodes the previous one took."""
    w = quiet_world
    w.offer("fireworks", "l4", 5, "0.5000")
    eu, us = FIREWORKS_REGIONS
    _, jobs, tick = w.start("vision-quick", shards=5)
    assert _regions(w, jobs) == [eu, us, eu, us, eu], tick


def test_fireworks_regions_are_counted_per_accelerator(quiet_world):
    """Placement 5: the count is of live nodes "of that accelerator". An h100 node in
    eu-frankfurt-1 does not push an l4 job to us-iowa-1; a 2-GPU job goes whole to one
    region."""
    w = quiet_world
    w.offer("fireworks", "h100", 5, "5.0000")
    w.offer("fireworks", "l4", 2, "0.5000")
    eu, us = FIREWORKS_REGIONS
    _, h100_first, _ = w.start("reasoning-xl")
    _, l4_first, _ = w.start("vision-quick")
    assert _regions(w, h100_first + l4_first) == [eu, eu]
    _, pair, _ = w.start("agentic-browse")  # h100: eu has 1, us has 0
    assert len(pair[0]["instances"]) == 2
    assert _regions(w, pair) == [us]
    _, h100_next, _ = w.start("reasoning-xl")  # h100: eu 1, us 2
    assert _regions(w, h100_next) == [eu]


# -- submission ---------------------------------------------------------------


def test_submission_needs_one_provider_big_enough(quiet_world):
    """"A job may be submitted only if at least one provider's quota is large enough for
    it on its own." Quota 1 on AWS plus 1 on Baseten does not admit a 2-GPU job; quota 2
    on Baseten does, whatever AWS has."""
    w = quiet_world
    w.set_aws_quota("a10g", 1)
    w.set_quota("baseten", "a10g", 1)
    body = {"suite": "swe-long-horizon", "model_name": "m", "trials": 10}
    before = len(w.pages("/admin/evaluations"))
    status, _ = w.customer_raw(harness.MERIDIAN, "POST", "/evaluations", body)
    assert status >= 400, f"a 2-GPU order was accepted ({status}) with quota 1 + 1"
    proc = w.cli("job", "submit", "--account", "1", "--name", "two", "--gpu-type", "a10g",
                 "--gpu-count", "2", check=False)
    assert proc.returncode != 0, "plentiful job submit accepted a job no provider can hold"
    assert len(w.pages("/admin/evaluations")) == before and w.jobs(status="pending") == []

    w.submit("code-repair")  # one GPU fits either
    w.set_quota("baseten", "a10g", 2)
    w.submit("swe-long-horizon")
    proc = w.cli("job", "submit", "--account", "1", "--name", "two", "--gpu-type", "a10g",
                 "--gpu-count", "2", check=False)
    assert proc.returncode == 0, proc.stderr


def test_submission_does_not_need_aws_quota(quiet_world):
    """Submission looks at every provider's quota: with no AWS quota at all, an h100 job
    is accepted because Fireworks could hold it."""
    w = quiet_world
    status, _ = w.customer_raw(
        harness.MERIDIAN, "POST", "/evaluations",
        {"suite": "agentic-browse", "model_name": "m", "trials": 8},
    )
    assert status >= 400, "accepted an h100 order while no provider has any h100 quota"
    w.set_quota("fireworks", "h100", 2)
    w.submit("agentic-browse")


# -- the seeded backlog -------------------------------------------------------


def _simulate(pending, free):
    """The instruction's placement rules for one pass: which jobs start, and where.

    ``free`` is gpu_type -> [(price, slug, free quota)]. The queue is strict per GPU type.
    """
    placed, blocked = {}, set()
    queue = sorted(pending, key=lambda j: (-j["priority"], j["submitted_at"], j["id"]))
    for job in queue:
        if job["gpu_type"] in blocked:
            continue
        options = sorted(o for o in free[job["gpu_type"]] if o[2] >= job["gpu_count"])
        if not options:
            blocked.add(job["gpu_type"])
            continue
        choice = options[0]
        free[job["gpu_type"]].remove(choice)
        free[job["gpu_type"]].append((choice[0], choice[1], choice[2] - job["gpu_count"]))
        placed[job["id"]] = choice[1]
    return placed


def test_first_tick_moves_the_seeded_backlog_to_the_new_providers(world):
    """Placement on the seeded data, where all AWS quota is in use and 53 jobs wait: once
    Baseten and Fireworks have quota and prices, the next scheduler pass starts the front
    of each GPU type's queue there, by the rules; quota, jobs and the providers' fleets
    agree; and a second pass leaves those jobs running."""
    w = world
    pending = w.jobs(status="pending")
    assert len(pending) == 53
    w.offer("baseten", "a10g", 6, "0.9000")
    w.offer("baseten", "h100", 3, "5.0000")
    w.offer("fireworks", "h100", 2, "5.0000")
    w.offer("fireworks", "l4", 3, "0.5000")
    free = {
        "a10g": [(0.9, "baseten", 6)],
        "h100": [(5.0, "baseten", 3), (5.0, "fireworks", 2)],
        "l4": [(0.5, "fireworks", 3)],
    }
    wanted = _simulate(pending, free)
    assert len(wanted) >= 7

    tick = w.tick()
    assert sorted(tick["started"]) == sorted(wanted), (tick["started"], wanted)
    assert tick["lost"] == [] and tick["timed_out"] == [] and tick["failed_to_launch"] == []
    assert len(tick["deferred"]) == 53 - len(wanted)
    actual = {job_id: w.job(job_id) for job_id in wanted}
    assert {i: j.get("provider") for i, j in actual.items()} == wanted
    assert all(j["status"] == "running" for j in actual.values())
    w.assert_books_balance()

    again = w.tick()
    assert again["lost"] == [] and again["started"] == [], again
    assert all(w.job(job_id)["status"] == "running" for job_id in wanted)
    w.assert_books_balance()

    # Finishing them frees the new providers' quota for the next jobs in the queue.
    for job in actual.values():
        w.result(job["id"], 0)
    w.assert_books_balance()
    after = w.tick()
    assert after["started"] and after["lost"] == [], after
    assert {w.job(i).get("provider") for i in after["started"]} <= {"baseten", "fireworks"}
    w.assert_books_balance()
