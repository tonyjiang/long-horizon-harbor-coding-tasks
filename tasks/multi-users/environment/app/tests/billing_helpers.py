"""Shared helpers for the billing, costs and finance tests."""

from datetime import datetime, timezone

from plentiful import clock, evaluations, jobs, scheduler, suites
from plentiful.billing import prices
from plentiful.costs import aws_prices

SINCE = "2026-01-01T00:00:00Z"
APRIL_1 = "2026-04-01 06:00:00"

# slug: (name, gpu type, GPUs per shard, trials per shard, shard time limit, $ per trial)
SUITES = {
    "swe-long-horizon": ("Long-horizon SWE", "a10g", 2, 10, 3600, "12.00"),
    "vision-quick": ("Vision quick check", "l4", 1, 20, 1800, "4.50"),
    "reasoning-xl": ("Reasoning XL", "h100", 1, 5, 7200, "18.00"),
    "bulk-regression": ("Bulk regression", "l4", 1, 500, 7200, "10.00"),
}


def at(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def set_aws_prices(conn):
    aws_prices.set_on_demand_price(conn, "g5.xlarge", "1.006", SINCE)
    aws_prices.set_on_demand_price(conn, "g6.xlarge", "0.8048", SINCE)
    aws_prices.set_on_demand_price(conn, "p5.4xlarge", "6.88", SINCE)


def create_suites(conn, priced=True):
    for slug, (name, gpu_type, gpus, trials, runtime, usd_per_trial) in SUITES.items():
        suites.create(conn, slug, name, gpu_type, gpus, trials, runtime)
        if priced:
            prices.set_price(conn, slug, usd_per_trial, SINCE)


def run_job(conn, aws, account, start, seconds, gpu_type="a10g", gpu_count=1, outcome="succeeded"):
    """Run a job that belongs to no evaluation. ``outcome`` may be a failure reason."""
    clock.freeze(at(start))
    job = jobs.submit(conn, account.id, "train", gpu_type, gpu_count)
    jobs.start(conn, job.id, aws)
    clock.advance(seconds)
    if outcome == "succeeded":
        return jobs.complete(conn, job.id, aws)
    if outcome == "cancelled":
        return jobs.cancel(conn, job.id, aws)
    return jobs.fail(conn, job.id, outcome, aws)


def running_jobs(conn, evaluation):
    return [j for j in evaluations.jobs_for(conn, evaluation.id) if j.status == "running"]


def start_evaluation(conn, aws, account, slug, trials, when):
    """Submit an evaluation at ``when`` and start as many shards as the fleet allows."""
    clock.freeze(at(when))
    evaluation = evaluations.submit(conn, account.id, slug, "acme-coder-v3", trials)
    scheduler.tick(conn, aws)
    return evaluations.get(conn, evaluation.id)


def deliver(conn, aws, evaluation, seconds, shards=None):
    """Let ``seconds`` pass, then have the first ``shards`` running jobs deliver."""
    clock.advance(seconds)
    for job in running_jobs(conn, evaluation)[:shards]:
        evaluations.report_shard(conn, job.id, 0, aws)
    scheduler.tick(conn, aws)
    return evaluations.get(conn, evaluation.id)


def run_evaluation(conn, aws, account, slug, trials, when, seconds=1800):
    """Run an evaluation to completion; every round of shards takes ``seconds``."""
    evaluation = start_evaluation(conn, aws, account, slug, trials, when)
    while not evaluation.is_terminal:
        evaluation = deliver(conn, aws, evaluation, seconds)
    return evaluation


def lose_instance(conn, aws, job, seconds):
    """Let ``seconds`` pass, then have AWS take away one of the job's instances."""
    clock.advance(seconds)
    aws.interrupt(jobs.instances(conn, job.id)[0]["aws_instance_id"])
    scheduler.tick(conn, aws)


def close_march():
    clock.freeze(at(APRIL_1))
