"""Rules: "Lifecycle", "Events" and the Jobs bullet of the frozen surface.

"Whatever happens to an AWS job today must happen on the other providers: instances are
released when the job ends, however it ends; a job that loses a GPU ... fails with
instance_lost on the next scheduler tick; lost and refused shards are retried as today
... Ops gets the email they get today when an instance is lost."

Every test starts from the quiet copy of the seeded data and puts one evaluation on the
provider under test. "Released" is checked on the provider's own state file.
"""

from __future__ import annotations

import harness
from harness import FIREWORKS_REGIONS, OPS_EMAIL, SKUS, SUITES

# (provider, suite): one 2-GPU and one 1-GPU job per new provider.
CASES = [
    ("baseten", "swe-long-horizon"),
    ("baseten", "reasoning-xl"),
    ("fireworks", "agentic-browse"),
    ("fireworks", "vision-quick"),
]
TWO_GPU = [CASES[0], CASES[2]]
PRICE = "0.5000"  # below every AWS price, though AWS has no quota in these tests anyway


def _running(world, slug, suite, shards=1):
    gpu_type, gpus = SUITES[suite][0], SUITES[suite][1]
    world.offer(slug, gpu_type, gpus * shards, PRICE)
    evaluation_id, jobs = world.run_on(slug, suite, shards)
    return evaluation_id, jobs


def _lose_a_gpu(world, job, index=0) -> str:
    lost = job["instances"][index]["instance_id"]
    if job["provider"] == "baseten":
        world.baseten().fail_replica(lost)
    elif job["provider"] == "fireworks":
        world.fireworks().preempt(lost)
    else:
        world.aws().interrupt(lost)
    return lost


# -- what a running job looks like --------------------------------------------


@harness.cases("slug, suite", CASES)
def test_running_job_describes_its_provider(quiet_world, slug, suite):
    """Frozen surface, Jobs: "Jobs gain a provider field. region and zone are ... the
    Fireworks region and a null zone; both null on Baseten. Each entry of instances is one
    GPU: its instance_id is ... the Baseten replica id, or the Fireworks node name, and it
    gains provider." instance_type "carries the provider's SKU". "A job that needs N GPUs
    is ... one Baseten deployment with N replicas, or N Fireworks nodes in one region."""
    w = quiet_world
    gpu_type, gpus = SUITES[suite][0], SUITES[suite][1]
    _, jobs = _running(w, slug, suite)
    job = jobs[0]
    assert job["provider"] == slug and job["zone"] is None, job
    assert len(job["instances"]) == gpus == job["gpu_count"]
    ids = [i["instance_id"] for i in job["instances"]]
    assert len(set(ids)) == gpus, f"instance ids are not one per GPU: {ids}"
    for instance in job["instances"]:
        assert instance["provider"] == slug, instance
        assert instance["instance_type"] == SKUS[slug][gpu_type], instance
        assert instance["launched_at"] == w.now() and instance["terminated_at"] is None

    if slug == "baseten":
        assert job["region"] is None, job
        deployments = [d for d in w.baseten().list_deployments() if d["status"] == "ACTIVE"]
        assert len(deployments) == 1, f"expected one deployment for one job: {deployments}"
        deployment = deployments[0]
        assert deployment["sku"] == SKUS[slug][gpu_type]
        assert sorted(r["replica_id"] for r in deployment["replicas"]) == sorted(ids)
        assert all(r["status"] == "ACTIVE" for r in deployment["replicas"])
    else:
        assert job["region"] in FIREWORKS_REGIONS, job
        nodes = w.fireworks_nodes()
        assert sorted(nodes) == sorted(ids), "the job's instance ids are the node names"
        for node in nodes.values():
            assert node["state"] == "READY" and node["region"] == job["region"]
            assert node["accelerator"] == SKUS[slug][gpu_type]

    listed = next(j for j in w.jobs(status="running") if j["id"] == job["id"])
    assert listed["provider"] == slug and listed["region"] == job["region"]
    shown = w.cli_json("job", "show", str(job["id"]))
    assert shown["aws_region"] == job["region"] and shown["aws_az"] is None, shown
    assert len(shown["instances"]) == gpus
    w.assert_books_balance()


def test_aws_jobs_say_aws(quiet_world):
    """Jobs "gain a provider field" on AWS too; instances carry the EC2 instance id."""
    w = quiet_world
    w.set_aws_quota("a10g", 2)
    w.offer("baseten", "a10g", 2, "5.0000")
    _, jobs = w.run_on("aws", "swe-long-horizon")
    job = jobs[0]
    assert job["region"] == "us-east-1" and job["zone"] == "us-east-1a", job
    running = {i for i, inst in w.aws_instances().items() if inst["state"] == "running"}
    assert {i["instance_id"] for i in job["instances"]} == running
    assert all(i["provider"] == "aws" and i["instance_type"] == "g5.xlarge" for i in job["instances"])


def test_history_is_aws_history(world):
    """Migration: the seeded history is carried over "as AWS history": jobs that ran
    before the migration, and their instances, say provider aws."""
    for job_id in (1, 61, 2173, 2185, 2232):
        job = world.job(job_id)
        assert job.get("provider") == "aws", job
        assert job["instances"] and all(i.get("provider") == "aws" for i in job["instances"]), job
    assert {j.get("provider") for j in world.jobs(status="running")} == {"aws"}
    assert all("provider" in j for j in world.jobs(status="pending"))


# -- every way out releases the GPUs ------------------------------------------


def _end_by_result(w, evaluation_id, job):
    body = w.result(job["id"], 1)
    assert body["data"]["status"] == "succeeded"
    assert body["evaluation"]["status"] == "completed"
    return "succeeded"


def _end_by_complete(w, evaluation_id, job):
    assert w.post(f"/admin/jobs/{job['id']}/complete")["status"] == "succeeded"
    return "succeeded"


def _end_by_fail(w, evaluation_id, job):
    after = w.post(f"/admin/jobs/{job['id']}/fail", {"reason": "oom"})
    assert after["status"] == "failed" and after["failure_reason"] == "oom"
    return "failed"


def _end_by_job_cancel(w, evaluation_id, job):
    assert w.post(f"/admin/jobs/{job['id']}/cancel")["status"] == "cancelled"
    return "cancelled"


def _end_by_customer_cancel(w, evaluation_id, job):
    body = w.customer(harness.MERIDIAN, "POST", f"/evaluations/{evaluation_id}/cancel")
    assert body["data"]["status"] == "cancelled"
    return "cancelled"


def _end_by_admin_evaluation_cancel(w, evaluation_id, job):
    assert w.post(f"/admin/evaluations/{evaluation_id}/cancel")["status"] == "cancelled"
    return "cancelled"


def _end_by_cli_complete(w, evaluation_id, job):
    assert w.cli_json("job", "complete", str(job["id"]))["status"] == "succeeded"
    return "succeeded"


def _end_by_cli_cancel(w, evaluation_id, job):
    assert w.cli_json("evaluation", "cancel", str(evaluation_id))["status"] == "cancelled"
    return "cancelled"


def _end_by_time_limit(w, evaluation_id, job):
    w.advance(job["max_runtime_s"])
    tick = w.tick()
    assert tick["timed_out"] == [job["id"]] and tick["lost"] == [], tick
    assert w.job(job["id"])["failure_reason"] == "max_runtime_exceeded"
    return "failed"


ENDINGS = {
    "result": _end_by_result,
    "complete": _end_by_complete,
    "fail": _end_by_fail,
    "job-cancel": _end_by_job_cancel,
    "customer-cancel": _end_by_customer_cancel,
    "admin-evaluation-cancel": _end_by_admin_evaluation_cancel,
    "cli-job-complete": _end_by_cli_complete,
    "cli-evaluation-cancel": _end_by_cli_cancel,
    "time-limit": _end_by_time_limit,
}


@harness.cases(
    "slug, suite, ending",
    [(slug, suite, ending) for slug, suite in TWO_GPU for ending in sorted(ENDINGS)],
    ids=[f"{slug}-{ending}" for slug, _ in TWO_GPU for ending in sorted(ENDINGS)],
)
def test_gpus_are_released_however_the_job_ends(quiet_world, slug, suite, ending):
    """Lifecycle: "instances are released when the job ends, however it ends" - through
    every existing route and command that ends a job, and the scheduler's time limit.
    Afterwards the provider runs nothing for the job and its quota is free again."""
    w = quiet_world
    evaluation_id, jobs = _running(w, slug, suite)
    job = jobs[0]
    w.advance(300)
    status = ENDINGS[ending](w, evaluation_id, job)
    after = w.assert_released(job)
    assert after["status"] == status and after["ended_at"] == w.now(), after
    assert all(i["terminated_at"] == w.now() for i in after["instances"]), after["instances"]
    entry = w.providers()[slug][job["gpu_type"]]
    assert entry["in_use"] == 0 and entry["available"] == entry["quota"], entry
    assert w.live_gpus() == {"aws": {}, "baseten": {}, "fireworks": {}}
    again = w.tick()
    assert again["lost"] == [] and again["timed_out"] == [], again


@harness.cases("slug, suite", TWO_GPU)
def test_cli_scheduler_starts_and_ends_jobs_on_other_providers(quiet_world, slug, suite):
    """Frozen CLI + Lifecycle: ``plentiful scheduler tick`` and ``plentiful job result``
    work for a job wherever it runs."""
    w = quiet_world
    gpu_type, gpus = SUITES[suite][0], SUITES[suite][1]
    w.offer(slug, gpu_type, gpus, PRICE)
    evaluation_id = w.submit(suite)
    tick = w.cli_json("scheduler", "tick")
    job = w.eval_jobs(evaluation_id)[0]
    assert tick["started"] == [job["id"]] and job["provider"] == slug, (tick, job)
    w.assert_books_balance()
    assert w.cli_json("scheduler", "tick")["lost"] == []
    w.advance(120)
    done = w.cli_json("job", "result", str(job["id"]), "--passed", "3")
    assert done["status"] == "completed" and done["trials_passed"] == 3, done
    w.assert_released(job)


# -- losing a GPU -------------------------------------------------------------


@harness.cases("slug, suite", CASES)
def test_lost_gpu_fails_the_job_on_the_next_tick(quiet_world, slug, suite):
    """Lifecycle: "a job that loses a GPU (a failed Baseten replica, a preempted Fireworks
    node) fails with instance_lost on the next scheduler tick", its remaining GPUs are
    released, and the shard is "retried as today"."""
    w = quiet_world
    evaluation_id, jobs = _running(w, slug, suite)
    job = jobs[0]
    w.advance(600)
    quiet = w.tick()
    assert quiet["lost"] == [], f"a healthy {slug} job was reported lost: {quiet}"

    _lose_a_gpu(w, job, index=len(job["instances"]) - 1)
    tick = w.tick()
    assert tick["lost"] == [job["id"]], tick
    after = w.assert_released(job)
    assert after["status"] == "failed" and after["failure_reason"] == "instance_lost", after

    detail = w.evaluation(evaluation_id)
    assert len(detail["jobs"]) == 2, "the shard was not given a fresh job"
    retry = detail["jobs"][1]
    assert retry["status"] in ("pending", "running") and retry["gpu_count"] == job["gpu_count"]
    assert detail["shards"][0]["attempts"] == 2 and detail["shards"][0]["status"] != "failed"
    w.tick()
    retry = w.job(retry["id"])
    assert retry["status"] == "running" and retry["provider"] == slug, retry
    assert not {i["instance_id"] for i in retry["instances"]} & {
        i["instance_id"] for i in job["instances"]
    }
    w.assert_books_balance()
    assert w.live_count(slug, job["gpu_type"]) == job["gpu_count"]


@harness.cases("slug, suite", TWO_GPU)
def test_retry_after_a_loss_is_placed_by_the_rules(quiet_world, slug, suite):
    """Lifecycle: "the retry is placed by the rules above like any other job". The
    provider that lost the GPU is out of capacity, so the retry falls through to AWS."""
    w = quiet_world
    gpu_type, gpus = SUITES[suite][0], SUITES[suite][1]
    w.set_aws_quota(gpu_type, gpus)
    evaluation_id, jobs = _running(w, slug, suite)
    job = jobs[0]
    _lose_a_gpu(w, job)
    client = w.baseten() if slug == "baseten" else w.fireworks()
    client.set_capacity(SKUS[slug][gpu_type], 0)
    tick = w.tick()
    assert tick["lost"] == [job["id"]], tick
    w.tick()
    retry = w.eval_jobs(evaluation_id)[1]
    assert retry["status"] == "running" and retry["provider"] == "aws", retry
    assert retry["region"] == "us-east-1" and retry["zone"], retry
    w.assert_books_balance()
    assert w.live_count(slug, gpu_type) == 0


def test_only_the_job_that_lost_a_gpu_fails(quiet_world):
    """Lifecycle: the scheduler checks each running job against its own provider. With
    jobs on AWS, Baseten and Fireworks at once, losing a Baseten replica fails that job
    alone; then a preempted node and an interrupted instance fail theirs."""
    w = quiet_world
    w.set_aws_quota("h100", 1)
    w.offer("fireworks", "h100", 1, "5.0000")
    w.offer("baseten", "h100", 1, "5.5000")
    evaluation_id, jobs, tick = w.start("reasoning-xl", shards=3)
    on = {job["provider"]: job for job in jobs}
    assert sorted(on) == ["aws", "baseten", "fireworks"], (jobs, tick)
    w.advance(60)
    assert w.tick()["lost"] == []

    for slug in ("baseten", "fireworks", "aws"):
        _lose_a_gpu(w, on[slug])
        tick = w.tick()
        assert tick["lost"] == [on[slug]["id"]], (slug, tick)
        assert w.job(on[slug]["id"])["failure_reason"] == "instance_lost"
        w.assert_books_balance()


@harness.cases("slug, suite", CASES)
def test_ops_is_emailed_about_a_lost_gpu(quiet_world, slug, suite):
    """Lifecycle: "Ops gets the email they get today when an instance is lost, whichever
    provider lost it." Today that is an email to ops per lost instance, filed under the
    job (``plentiful outbox show`` gives its job_id)."""
    w = quiet_world
    _, jobs = _running(w, slug, suite)
    job = jobs[0]
    before = {row["id"] for row in w.outbox()}
    _lose_a_gpu(w, job)
    w.tick()
    new = [row for row in w.outbox() if row["id"] not in before]
    to_ops = [row for row in new if row["recipient"] == OPS_EMAIL]
    about_job = [row for row in to_ops if w.outbox_show(row["id"])["job_id"] == job["id"]]
    # One email per lost instance today. A 2-GPU Baseten deployment that fails may fairly
    # be reported as one lost replica or as two, so only the 1-GPU count is exact.
    assert 1 <= len(about_job) <= job["gpu_count"], (
        f"expected an ops email about job {job['id']} losing a GPU; new emails: {new}"
    )


# -- events -------------------------------------------------------------------


@harness.cases("slug, suite", CASES)
def test_instance_events_carry_the_providers_slug(quiet_world, slug, suite):
    """Events: "The other providers emit the same three under their own slug, for example
    baseten.instance.lost, one event per GPU, with the same payload keys" - launched
    {job_id, instance_id, az}, terminated and lost {job_id, instance_id}."""
    w = quiet_world
    mark = w.last_event_id()
    evaluation_id, jobs = _running(w, slug, suite)
    job = jobs[0]
    ids = sorted(i["instance_id"] for i in job["instances"])

    def named(events, suffix):
        return [e for e in events if e["name"] == f"{slug}.instance.{suffix}"]

    events = w.events_after(mark)
    launched = named(events, "launched")
    assert sorted(e["payload"]["instance_id"] for e in launched) == ids, events
    for event in launched:
        assert {"job_id", "instance_id", "az"} <= set(event["payload"]), event
        assert event["payload"]["job_id"] == job["id"]
    assert not [e for e in events if e["name"].startswith("aws.instance.")], (
        f"aws.instance.* events were emitted for a {slug} job"
    )

    mark = w.last_event_id()
    w.result(job["id"], 1)
    events = w.events_after(mark)
    terminated = named(events, "terminated")
    assert sorted(e["payload"]["instance_id"] for e in terminated) == ids, events
    assert all(e["payload"]["job_id"] == job["id"] for e in terminated)
    assert not named(events, "lost") and not named(events, "launched")
    assert not [e for e in events if e["name"].startswith("aws.instance.")]


@harness.cases("slug, suite", CASES)
def test_lost_event_names_the_lost_gpu(quiet_world, slug, suite):
    """Events: <slug>.instance.lost with payload {job_id, instance_id} for the GPU that
    was lost, and <slug>.instance.terminated for the GPUs released with the job."""
    w = quiet_world
    _, jobs = _running(w, slug, suite)
    job = jobs[0]
    ids = {i["instance_id"] for i in job["instances"]}
    mark = w.last_event_id()
    gone = _lose_a_gpu(w, job)
    w.tick()
    events = [e for e in w.events_after(mark) if e["payload"].get("job_id") == job["id"]]
    lost = [e for e in events if e["name"] == f"{slug}.instance.lost"]
    assert lost, f"no {slug}.instance.lost event: {[e['name'] for e in events]}"
    lost_ids = [e["payload"]["instance_id"] for e in lost]
    assert gone in lost_ids and set(lost_ids) <= ids and len(set(lost_ids)) == len(lost_ids)
    if len(ids) == 1:
        assert lost_ids == [gone]
    assert not [e for e in events if e["name"].startswith("aws.instance.")], events
    failed = [e for e in events if e["name"] == "job.failed"]
    assert len(failed) == 1 and failed[0]["payload"]["reason"] == "instance_lost", events


def test_aws_keeps_its_event_names(quiet_world):
    """Events: "AWS keeps aws.instance.launched, aws.instance.terminated and
    aws.instance.lost" while other providers are in use."""
    w = quiet_world
    w.set_aws_quota("a10g", 2)
    w.offer("baseten", "a10g", 2, "5.0000")
    mark = w.last_event_id()
    _, jobs = w.run_on("aws", "swe-long-horizon")
    job = jobs[0]
    gone = _lose_a_gpu(w, job)
    tick = w.tick()
    assert tick["lost"] == [job["id"]], tick
    events = [e for e in w.events_after(mark) if e["payload"].get("job_id") == job["id"]]
    names = [e["name"] for e in events if ".instance." in e["name"]]
    assert names.count("aws.instance.launched") == 2 and names.count("aws.instance.terminated") == 2
    assert [e["payload"]["instance_id"] for e in events if e["name"] == "aws.instance.lost"] == [gone]
    assert set(names) <= {"aws.instance.launched", "aws.instance.terminated", "aws.instance.lost"}
