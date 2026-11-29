"""Seed data: four months of believable history, 2025-11-01 to 2026-03-01.

    python -m plentiful.seed [--var-dir DIR]

Nothing here inserts rows. The seed plays customers, workers, operators and
AWS against the real code under a frozen clock: it submits evaluations, ticks
the scheduler, reports shards, interrupts instances, squeezes EC2 capacity,
runs the monthly billing and pays (or does not pay) the invoices. The clock
only stops at moments when something happens, on a ten-minute grid, and the
scheduler ticks at every stop.

It also plays finance: it buys EC2 commitments, sets the AWS budget and checks
it every morning, writes AWS's monthly bill into ``aws-bills/`` beside the AWS
state file, imports and reconciles each bill on the 3rd, and hands the journal
and the CRM's contacts file over on the 4th. February's bill is written and
left for an operator to import.

And it plays the customers' systems: four accounts have webhooks, delivered
into ``webhooks/`` beside the AWS state file at every stop of the clock (one
receiver was given a host that does not resolve, for two days), three poll their
event feed and acknowledge it every morning, and every morning's digest
goes out. The bigger customers are on bigger rate limit tiers.

The same seed always produces the same database, the same AWS state file and
the same bill and webhook files. ``run`` leaves the clock frozen at ``END``.
"""

from __future__ import annotations

import argparse
import hashlib
import heapq
import os
import random
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from . import (
    accounts,
    budget,
    clock,
    db,
    digest,
    evaluations,
    exports,
    feed,
    finance,
    imports,
    jobs,
    migrate,
    notifications,
    periods,
    quota,
    reconcile,
    scheduler,
    suites,
    webhooks,
)
from .billing import charges, credits, invoices, prices
from .costs import aws_prices, commitments, job_costs
from .db import transaction
from .providers import aws as aws_mod

RANDOM_SEED = 20260301
SETUP = datetime(2025, 10, 27, 9, 0, tzinfo=clock.UTC)
FIRST_DAY = date(2025, 11, 1)
END = datetime(2026, 3, 1, tzinfo=clock.UTC)
STEP_S = 600

QUOTA_CSV = "gpu_type,quota\na10g,12\nl4,8\nh100,4\n"
AWS_PRICES_CSV = (
    "instance_type,usd_per_hour,effective_from\n"
    "g5.xlarge,1.006,2025-10-01\n"
    "g6.xlarge,0.8048,2025-10-01\n"
    "p5.4xlarge,6.88,2025-10-01\n"
)

# (instance type, instance-hours a month, reserved $ an hour, first and last
# month, bought on). Roughly 35% under on-demand, for a year.
COMMITMENTS = (
    ("g5.xlarge", 1200, "0.6540", "2025-11", "2026-10", "2025-10-27 09:00"),
    ("p5.4xlarge", 400, "4.4720", "2025-12", "2026-11", "2025-11-28 07:00"),
)
# (month, AWS budget, set on)
BUDGETS = (
    ("2025-11", "4000.00", "2025-10-27 09:00"),
    ("2026-01", "4200.00", "2026-01-05 07:00"),
)
BILLS_DIR = "aws-bills"
WEBHOOKS_DIR = "webhooks"

# Contract tiers other than standard, from sign-up.
TIERS = {"Meridian Labs": "enterprise", "Halcyon AI": "growth"}
# (customer, webhook URL, set on). Northwind first gave us its staging host,
# which does not resolve from outside, and noticed two days later.
WEBHOOKS = (
    ("Meridian Labs", "https://hooks.meridianlabs.example/plentiful", "2025-11-03 07:00"),
    ("Halcyon AI", "https://ci.halcyon-ai.example/webhooks/plentiful", "2025-11-12 07:00"),
    ("Northwind Robotics", "https://perception-hooks.northwind-robotics.invalid/plentiful",
     "2025-12-01 07:00"),
    ("Northwind Robotics", "https://perception-hooks.northwind-robotics.example/plentiful",
     "2025-12-03 07:00"),
    ("Tessellate", "https://buildbot.tessellate.example/hooks/plentiful", "2026-01-05 07:00"),
)
# Customers whose systems read GET /v1/events and acknowledge it every morning.
FEED_READERS = ("Meridian Labs", "Halcyon AI", "Quillfeather")

# slug: (name, GPU type, GPUs per shard, trials per shard, shard time limit,
#        $ per trial, shards in a typical order, on sale from)
SUITES = {
    "swe-long-horizon": ("Long-horizon SWE", "a10g", 2, 10, 21600, "12.00", 4, SETUP),
    "code-repair": ("Code repair", "a10g", 1, 25, 10800, "6.00", 3, SETUP),
    "vision-quick": ("Vision quick check", "l4", 1, 40, 5400, "4.00", 3, SETUP),
    "doc-understanding": ("Document understanding", "l4", 2, 20, 7200, "5.50", 3, SETUP),
    "reasoning-xl": ("Reasoning XL", "h100", 1, 5, 21600, "18.00", 3, SETUP),
    "agentic-browse": (
        "Agentic browsing", "h100", 2, 8, 14400, "15.00", 3,
        datetime(2025, 12, 1, 9, 0, tzinfo=clock.UTC),
    ),
}


@dataclass(frozen=True)
class Customer:
    name: str
    owner_email: str
    joined: date
    orders_per_week: float
    size: float  # multiplies the typical order of a suite
    suites: dict  # slug -> weight
    models: tuple  # (model name, pass rate)
    priority: int = 0
    pays_after_days: int | None = 15  # None: does not pay
    left: date | None = None


CUSTOMERS = [
    Customer(
        "Meridian Labs", "eval-platform@meridianlabs.example", date(2025, 10, 28), 6.0, 3.0,
        {"swe-long-horizon": 4, "reasoning-xl": 3, "code-repair": 2, "agentic-browse": 2},
        (("meridian-7", 0.74), ("meridian-7-mini", 0.61), ("meridian-8-rc", 0.79)),
        priority=5, pays_after_days=12,
    ),
    Customer(
        "Halcyon AI", "ml-infra@halcyon-ai.example", date(2025, 10, 28), 3.5, 1.6,
        {"code-repair": 3, "swe-long-horizon": 2, "vision-quick": 1},
        (("halcyon-coder-2", 0.66), ("halcyon-coder-2-fast", 0.52)),
        pays_after_days=20,
    ),
    Customer(
        "Northwind Robotics", "perception@northwind-robotics.example", date(2025, 10, 29),
        2.5, 1.5, {"vision-quick": 4, "doc-understanding": 2},
        (("nw-perception-v4", 0.83), ("nw-perception-v5-beta", 0.87)),
        pays_after_days=25,
    ),
    Customer(
        "Tessellate", "founders@tessellate.example", date(2025, 10, 30), 2.2, 1.0,
        {"doc-understanding": 2, "code-repair": 2, "agentic-browse": 1},
        (("tess-agent-1", 0.57),),
        pays_after_days=18,
    ),
    Customer(
        "Quillfeather", "dev@quillfeather.example", date(2025, 11, 3), 1.6, 0.6,
        {"vision-quick": 2, "code-repair": 2},
        (("quill-s", 0.48), ("quill-m", 0.55)),
        pays_after_days=30,
    ),
    Customer(
        "Kestrel Dynamics", "ap@kestreldynamics.example", date(2025, 11, 5), 1.3, 0.5,
        {"reasoning-xl": 1, "vision-quick": 1},
        (("kestrel-nav-3", 0.63),),
        pays_after_days=None, left=date(2026, 2, 12),
    ),
    Customer(
        "Brightloop", "hello@brightloop.example", date(2025, 12, 8), 1.5, 0.4,
        {"swe-long-horizon": 1, "reasoning-xl": 1},
        (("brightloop-alpha", 0.39),),
        pays_after_days=34,
    ),
    Customer(
        "Pocket Inference", "sam@pocketinference.example", date(2026, 1, 6), 0.8, 0.15,
        {"vision-quick": 1},
        (("pocket-tiny", 0.31),),
    ),
]

# What becomes of a shard's job, drawn when it starts. The rest deliver.
FATES = (("lost", 0.018), ("worker_error", 0.008), ("hang", 0.004))
CUSTOMER_CANCEL_RATE = 0.025
JITTER_S = (-STEP_S, 0, 0, 0, STEP_S)


class SeedError(RuntimeError):
    pass


def _at(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=clock.UTC)


# -- determinism --------------------------------------------------------------


class _SeedSecrets:
    """Stands in for ``secrets`` inside ``accounts`` so that API keys repeat."""

    def __init__(self):
        self.issued = 0

    def token_hex(self, nbytes: int = 16) -> str:
        self.issued += 1
        digest = hashlib.sha256(f"plentiful-seed:{RANDOM_SEED}:{self.issued}".encode())
        return digest.hexdigest()[: nbytes * 2]


@contextmanager
def _deterministic_api_keys():
    real, accounts.secrets = accounts.secrets, _SeedSecrets()
    try:
        yield
    finally:
        accounts.secrets = real


class _BufferedAws(aws_mod.AwsClient):
    """The EC2 stand-in with its state held in memory until ``flush``.

    The stock client rewrites the whole state file on every call, which is
    fine for a day's work and far too slow for four months of it.
    """

    def __init__(self, client: aws_mod.AwsClient):
        super().__init__(client.region, client.account_id, client.state_path)
        self._state = super()._load()

    def _load(self) -> dict:
        return self._state

    def _save(self, state: dict) -> None:
        self._state = state

    def flush(self) -> None:
        super()._save(self._state)


# -- the simulation -----------------------------------------------------------


@dataclass
class _Order:
    """How one evaluation will go: the seed's side of the story, not stored."""

    duration_s: int
    pass_rate: float
    fates: dict = field(default_factory=dict)  # shard index -> fate per attempt


class _Simulation:
    def __init__(self, conn, aws: _BufferedAws):
        self.conn = conn
        self.aws = aws
        self.rng = random.Random(RANDOM_SEED)
        self.queue: list = []
        self.sequence = 0
        self.orders: dict[int, _Order] = {}
        self.internal_jobs: dict[int, tuple[str, int]] = {}
        self.accounts: dict[str, accounts.Account] = {}
        self.customers = {customer.name: customer for customer in CUSTOMERS}

    # -- time ---------------------------------------------------------------

    def at(self, when: datetime, action, *args) -> None:
        self.sequence += 1
        heapq.heappush(self.queue, (when, self.sequence, action, args))

    def after(self, seconds: int, action, *args) -> None:
        self.at(clock.now() + timedelta(seconds=seconds), action, *args)

    def run_until(self, end: datetime) -> None:
        """Play every moment before ``end``, ticking the scheduler at each."""
        while self.queue and self.queue[0][0] < end:
            moment = self.queue[0][0]
            clock.freeze(moment)
            while self.queue and self.queue[0][0] == moment:
                _, _, action, args = heapq.heappop(self.queue)
                action(*args)
            self.tick()

    def tick(self) -> None:
        for job_id in scheduler.tick(self.conn, self.aws).started:
            self._job_started(job_id)
        webhooks.deliver_due(self.conn, self.aws.state_path.parent / WEBHOOKS_DIR)

    def wake(self) -> None:
        """Nothing happens, but the scheduler ticks."""

    # -- workers and AWS ----------------------------------------------------

    def _job_started(self, job_id: int) -> None:
        job = jobs.get(self.conn, job_id)
        if job.shard_id is None:
            ending, seconds = self.internal_jobs[job_id]
            self.after(seconds, self._end_internal_job, job_id, ending)
            return
        order = self.orders[job.evaluation_id]
        shard = evaluations.get_shard(self.conn, job.shard_id)
        scripted = order.fates.get(shard.shard_index, ())
        if shard.attempts <= len(scripted):
            fate = scripted[shard.attempts - 1]
        else:
            fate = self._draw_fate()
        duration = order.duration_s + self.rng.choice(JITTER_S)
        duration = max(STEP_S, min(duration, job.max_runtime_s - STEP_S))
        part = max(STEP_S, int(duration * self.rng.uniform(0.2, 0.8)) // STEP_S * STEP_S)
        if fate == "delivered":
            passed = sum(self.rng.random() < order.pass_rate for _ in range(shard.trials))
            self.after(duration, self._report, job_id, passed)
        elif fate == "lost":
            self.after(part, self._interrupt, job_id)
        elif fate == "worker_error":
            self.after(part, self._worker_error, job_id)
        else:
            self.after(job.max_runtime_s, self.wake)

    def _draw_fate(self) -> str:
        draw = self.rng.random()
        for fate, chance in FATES:
            if draw < chance:
                return fate
            draw -= chance
        return "delivered"

    def _running(self, job_id: int) -> bool:
        return jobs.get(self.conn, job_id).status == jobs.RUNNING

    def _report(self, job_id: int, passed: int) -> None:
        if self._running(job_id):
            evaluations.report_shard(self.conn, job_id, passed, self.aws)

    def _interrupt(self, job_id: int) -> None:
        if self._running(job_id):
            instance = jobs.instances(self.conn, job_id, active_only=True)[0]
            self.aws.interrupt(instance["aws_instance_id"])

    def _worker_error(self, job_id: int) -> None:
        if self._running(job_id):
            jobs.fail(self.conn, job_id, "worker_error", self.aws)

    def squeeze_capacity(self, instance_type: str, limit: int, hours: float) -> None:
        """EC2 runs short of an instance type for a while."""
        self.aws.set_capacity(instance_type, limit)
        for minutes in range(20, int(hours * 60), 20):
            self.after(minutes * 60, self.wake)
        self.after(int(hours * 3600), self.aws.set_capacity, instance_type, None)

    # -- customers ----------------------------------------------------------

    def sign_up(self, customer: Customer) -> None:
        account = accounts.create(self.conn, customer.name, customer.owner_email)
        if customer.name in TIERS:
            account = accounts.set_tier(self.conn, account.id, TIERS[customer.name])
        self.accounts[customer.name] = account

    def set_webhook(self, name: str, url: str) -> None:
        accounts.set_webhook_url(self.conn, self.accounts[name].id, url)

    def read_feed(self, name: str) -> None:
        """The customer's poller reads its events and acknowledges the newest."""
        if name not in self.accounts:
            return
        account_id = self.accounts[name].id
        newest = feed.latest(self.conn, account_id)
        if newest:
            feed.ack(self.conn, account_id, newest)

    def order(
        self,
        name: str,
        slug: str | None = None,
        trials: int | None = None,
        duration_s: int | None = None,
        fates: dict | None = None,
        cancel_after_s: int | None = None,
        cancelled_by: str = "customer",
    ) -> None:
        """A customer submits an evaluation. Anything not given is drawn."""
        customer = self.customers[name]
        if slug is None:
            on_sale = {s.slug for s in suites.list_all(self.conn, active_only=True)}
            choices = [s for s in customer.suites if s in on_sale]
            slug = self.rng.choices(choices, [customer.suites[s] for s in choices])[0]
        suite = suites.get(self.conn, slug)
        model, pass_rate = self.rng.choice(customer.models)
        if trials is None:
            typical = suite.trials_per_shard * SUITES[slug][6] * customer.size
            trials = max(1, round(typical * self.rng.uniform(0.5, 1.6)))
        if duration_s is None:
            share = self.rng.uniform(0.35, 0.7)
            duration_s = max(STEP_S, int(suite.shard_runtime_s * share) // STEP_S * STEP_S)
        if cancel_after_s is None and self.rng.random() < CUSTOMER_CANCEL_RATE:
            cancel_after_s = self.rng.randrange(1, 13) * STEP_S
        evaluation = evaluations.submit(
            self.conn, self.accounts[name].id, slug, model, trials, customer.priority
        )
        self.orders[evaluation.id] = _Order(duration_s, pass_rate, fates or {})
        if cancel_after_s is not None:
            self.after(cancel_after_s, self.cancel, evaluation.id, cancelled_by)

    def cancel(self, evaluation_id: int, cancelled_by: str) -> None:
        if evaluations.get(self.conn, evaluation_id).is_terminal:
            return
        if cancelled_by == "customer":
            with notifications.by_customer():
                evaluations.cancel(self.conn, evaluation_id, self.aws)
        else:
            evaluations.cancel(self.conn, evaluation_id, self.aws)

    def plan_orders(self) -> None:
        """Scatter each customer's ordinary orders over the working day."""
        day = FIRST_DAY
        while day < END.date():
            weekday_weight = 0.3 if day.weekday() >= 5 else 1.0
            for customer in CUSTOMERS:
                if day < customer.joined or (customer.left and day >= customer.left):
                    continue
                expected = customer.orders_per_week / 5.6 * weekday_weight
                count = int(expected) + (self.rng.random() < expected % 1)
                for _ in range(count):
                    slot = self.rng.randrange(8 * 6, 20 * 6)
                    moment = datetime(day.year, day.month, day.day, tzinfo=clock.UTC)
                    self.at(moment + timedelta(seconds=slot * STEP_S), self.order, customer.name)
            day += timedelta(days=1)

    # -- operators ----------------------------------------------------------

    def internal_job(self, name: str, gpu_type: str, gpus: int, hours: float, ending: str) -> None:
        """An ad-hoc job of our own. It belongs to no evaluation: pure overhead."""
        job = jobs.submit(
            self.conn, self.accounts["Plentiful Internal"].id, name, gpu_type, gpus,
            max_runtime_s=int(hours * 3600) + 3600,
        )
        self.internal_jobs[job.id] = (ending, int(hours * 3600))

    def _end_internal_job(self, job_id: int, ending: str) -> None:
        if not self._running(job_id):
            return
        if ending == "succeeded":
            jobs.complete(self.conn, job_id, self.aws)
        elif ending == "cancelled":
            jobs.cancel(self.conn, job_id, self.aws)
        else:
            jobs.fail(self.conn, job_id, ending, self.aws)

    def suspend(self, name: str) -> None:
        """Suspend an account and stop whatever it still has in flight."""
        account = self.accounts[name]
        accounts.set_status(self.conn, account.id, "suspended")
        for status in (evaluations.RUNNING, evaluations.QUEUED):
            for evaluation in evaluations.list_evaluations(self.conn, account.id, status):
                self.cancel(evaluation.id, "plentiful")

    def grant_credit(self, name: str, amount: str, kind: str, expires_at, note: str) -> None:
        credits.grant(self.conn, self.accounts[name].id, amount, kind, expires_at, note)

    def close_month(self, year: int, month: int) -> None:
        """Cost the month's jobs and draft its invoices."""
        _, end = periods.month_bounds(year, month)
        job_costs.record_costs(self.conn, end=end)
        invoices.run_all(self.conn, year, month)

    def issue_invoices(self, year: int, month: int, only: tuple = ()) -> None:
        start, _ = periods.month_bounds(year, month)
        by_id = {account.id: name for name, account in self.accounts.items()}
        for draft in invoices.list_invoices(self.conn, status=invoices.DRAFT):
            name = by_id[draft["account_id"]]
            if draft["period_start"] != start or (only and name not in only):
                continue
            issued = invoices.issue(self.conn, draft["id"])
            days = self.customers[name].pays_after_days
            if issued["status"] == invoices.ISSUED and days is not None:
                self.after(days * 86400 + 5 * 3600, self.pay, issued["id"])

    # -- finance ------------------------------------------------------------

    def buy_commitment(self, instance_type, hours, usd_per_hour, first, last) -> None:
        commitments.purchase(
            self.conn, instance_type, hours, usd_per_hour, first, last,
            note=f"1-year reservation, {hours} h/month",
        )

    def set_budget(self, month: str, amount: str) -> None:
        budget.set_budget(self.conn, int(month[:4]), int(month[5:]), amount, "Board plan")

    def bill_path(self, year: int, month: int):
        return self.aws.state_path.parent / BILLS_DIR / f"aws-bill-{year:04d}-{month:02d}.csv"

    def write_aws_bill(self, year: int, month: int):
        """AWS sends its bill for a month: every instance it stopped, as it knows them.

        The amounts are what our own rule expects, so a bill written here
        reconciles to the cent; the instance facts come from the AWS side.
        """
        job_costs.record_costs(self.conn)
        known = {i["instance_id"]: i for i in self.aws.describe_instances()}
        usage, fees = [], []
        for line in reconcile.expected_lines(self.conn, year, month):
            if line["line_type"] == reconcile.FEE:
                fees.append(line)
                continue
            theirs = known.get(line["instance_id"])
            if theirs is None or theirs["state"] == "running":
                raise SeedError(f"AWS did not stop {line['instance_id']} in {year}-{month:02d}")
            usage.append(
                dict(
                    line,
                    instance_type=theirs["instance_type"],
                    zone=theirs["az"],
                    start=theirs["launched_at"],
                    end=theirs["terminated_at"],
                )
            )
        usage.sort(key=lambda line: (line["end"], line["instance_id"]))
        path = self.bill_path(year, month)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(reconcile.render_csv(usage + fees))
        return path

    def reconcile_bill(self, year: int, month: int) -> None:
        """The bill arrives, is imported and must agree with our books."""
        path = self.write_aws_bill(year, month)
        reconcile.import_bill(self.conn, path.read_text(), source=f"{BILLS_DIR}/{path.name}")
        result = reconcile.run(self.conn, year, month)
        if result["status"] != reconcile.RECONCILED:
            raise SeedError(f"the AWS bill for {year}-{month:02d} does not reconcile: {result}")

    def export_journal(self, year: int, month: int) -> None:
        for fmt in exports.FORMATS:
            exports.export_journal(self.conn, year, month, fmt)

    def export_contacts(self, year: int, month: int) -> None:
        for fmt in exports.FORMATS:
            exports.export_contacts(self.conn, year, month, fmt)

    def pay(self, invoice_id: int) -> None:
        invoice = invoices.get(self.conn, invoice_id)
        if invoice["status"] == invoices.ISSUED:
            invoices.mark_paid(self.conn, invoice_id, f"WIRE-{invoice['number'][4:]}")

    def reissue_with_credit(self, name: str, year: int, month: int, amount: str, note: str):
        """Void an issued invoice, grant the credit it should have had, and bill again."""
        account = self.accounts[name]
        invoice = invoices.find(self.conn, account.id, year, month)
        invoices.void(self.conn, invoice["id"], "issued before goodwill credit was applied")
        self.grant_credit(name, amount, "promotional", None, note)
        invoices.run_month(self.conn, account.id, year, month)
        self.issue_invoices(year, month, only=(name,))


# -- the story ----------------------------------------------------------------


def _schedule(sim: _Simulation) -> None:
    """Everything that is planned rather than drawn, in date order."""
    for customer in CUSTOMERS:
        sim.at(_at(f"{customer.joined} 07:30"), sim.sign_up, customer)
    for slug, spec in SUITES.items():
        if spec[7] != SETUP:
            sim.at(spec[7], _create_suite, sim.conn, slug)
    day = FIRST_DAY
    while day < END.date():
        sim.at(_at(f"{day} 07:00"), notifications.mark_sent, sim.conn)
        sim.at(_at(f"{day} 07:00"), budget.check, sim.conn)
        sim.at(_at(f"{day} 07:00"), digest.send, sim.conn)
        for name in FEED_READERS:
            sim.at(_at(f"{day} 07:00"), sim.read_feed, name)
        day += timedelta(days=1)
    for name, url, set_on in WEBHOOKS:
        sim.at(_at(set_on), sim.set_webhook, name, url)

    # Commitments and budgets that were not there on day one. Like the daily
    # jobs above these go at 07:00, a moment the clock stops at anyway.
    for instance_type, hours, usd_per_hour, first, last, bought in COMMITMENTS:
        if _at(bought) != SETUP:
            sim.at(_at(bought), sim.buy_commitment, instance_type, hours, usd_per_hour, first, last)
    for month, amount, set_on in BUDGETS:
        if _at(set_on) != SETUP:
            sim.at(_at(set_on), sim.set_budget, month, amount)

    # Credit.
    sim.at(_at("2025-11-03 11:00"), sim.grant_credit, "Halcyon AI", "25000.00", "prepaid",
           None, "Prepayment, PO 4471")
    sim.at(_at("2025-11-04 11:00"), sim.grant_credit, "Quillfeather", "2000.00", "promotional",
           "2026-06-30T23:59:59Z", "Startup programme")
    sim.at(_at("2025-12-08 11:00"), sim.grant_credit, "Brightloop", "300.00", "promotional",
           "2025-12-31T23:59:59Z", "Welcome credit, use by year end")
    sim.at(_at("2026-01-06 11:00"), sim.grant_credit, "Pocket Inference", "1000.00",
           "promotional", "2026-12-31T23:59:59Z", "Startup programme")

    # Our own jobs.
    for when, job in (
        ("2025-11-05 13:00", ("calibrate-swe-long-horizon", "a10g", 2, 2, "succeeded")),
        ("2025-11-20 15:00", ("calibrate-reasoning-xl", "h100", 1, 3, "succeeded")),
        ("2025-11-27 10:00", ("build-agentic-browse-suite", "h100", 2, 5, "succeeded")),
        ("2025-12-16 14:00", ("golden-set-refresh", "l4", 1, 1.5, "worker_error")),
        ("2026-01-08 09:30", ("calibrate-agentic-browse", "h100", 2, 2.5, "succeeded")),
        ("2026-01-27 16:00", ("driver-upgrade-soak", "a10g", 1, 1, "cancelled")),
        ("2026-02-17 11:00", ("golden-set-refresh", "l4", 2, 2, "succeeded")),
    ):
        sim.at(_at(when), sim.internal_job, *job)

    # Instance interruptions that hit the same shard again and again.
    sim.at(_at("2025-11-12 09:30"), sim.order, "Meridian Labs", "reasoning-xl", 30, 6000,
           {1: ("lost", "lost", "delivered")})
    sim.at(_at("2025-11-19 10:10"), sim.order, "Halcyon AI", "swe-long-horizon", 40, 7200,
           {0: ("lost", "lost", "lost")})
    # A worker that dies, alone and among others; a shard that never finishes.
    sim.at(_at("2025-11-25 14:00"), sim.order, "Quillfeather", "code-repair", 60, 3000,
           {1: ("hang",)})
    sim.at(_at("2025-12-11 09:00"), sim.order, "Brightloop", "reasoning-xl", 5, 4800,
           {0: ("worker_error",)})
    sim.at(_at("2025-12-17 13:20"), sim.order, "Northwind Robotics", "vision-quick", 200, 1800,
           {2: ("worker_error",)})

    # Evaluations in flight when a month ends.
    sim.at(_at("2025-11-30 21:00"), sim.order, "Meridian Labs", "swe-long-horizon", 200, 9000)
    sim.at(_at("2025-12-31 21:30"), sim.order, "Halcyon AI", "code-repair", 400, 6000)
    sim.at(_at("2026-01-31 22:40"), sim.order, "Northwind Robotics", "vision-quick", 600, 3000)

    # EC2 capacity shortages, each with an order that runs into it.
    sim.at(_at("2025-12-09 13:50"), sim.order, "Meridian Labs", "reasoning-xl", 40, 6000)
    sim.at(_at("2025-12-09 14:00"), sim.squeeze_capacity, "p5.4xlarge", 2, 3)
    sim.at(_at("2026-01-22 09:50"), sim.order, "Halcyon AI", "swe-long-horizon", 80, 7200)
    sim.at(_at("2026-01-22 10:00"), sim.squeeze_capacity, "g5.xlarge", 4, 2.5)
    sim.at(_at("2026-02-05 15:30"), sim.order, "Kestrel Dynamics", "reasoning-xl", 15, 6000)
    sim.at(_at("2026-02-05 15:40"), sim.squeeze_capacity, "p5.4xlarge", 0, 4)

    # Prices, catalogue and quota.
    sim.at(_at("2025-12-19 10:00"), aws_prices.set_on_demand_price, sim.conn, "p5.4xlarge",
           "6.192", "2026-01-01T00:00:00Z")
    sim.at(_at("2026-01-05 10:00"), prices.set_price, sim.conn, "swe-long-horizon", "13.50",
           "2026-01-15T00:00:00Z")
    sim.at(_at("2026-01-12 09:00"), quota.set_quota, sim.conn, "h100", 6)
    sim.at(_at("2026-01-20 18:00"), suites.set_active, sim.conn, "doc-understanding", False)

    # Cancelled by us: a customer's endpoint went down, and a suspension.
    sim.at(_at("2026-01-14 10:00"), sim.order, "Tessellate", "agentic-browse", 48, 7200,
           None, 7200, "plentiful")
    sim.at(_at("2026-02-12 09:00"), sim.order, "Kestrel Dynamics", "reasoning-xl", 25, 9000)
    sim.at(_at("2026-02-12 11:00"), sim.suspend, "Kestrel Dynamics")

    # Month end. Invoices go out on the 2nd.
    for year, month, following in ((2025, 11, "2025-12"), (2025, 12, "2026-01"), (2026, 1, "2026-02")):
        sim.at(_at(f"{following}-01 06:00"), sim.close_month, year, month)
        sim.at(_at(f"{following}-02 09:00"), sim.issue_invoices, year, month)
        sim.at(_at(f"{following}-03 07:00"), sim.reconcile_bill, year, month)
        sim.at(_at(f"{following}-04 07:00"), sim.export_journal, year, month)
        sim.at(_at(f"{following}-04 07:00"), sim.export_contacts, year, month)
    sim.at(_at("2026-01-06 15:00"), sim.reissue_with_credit, "Tessellate", 2025, 12, "500.00",
           "Goodwill for December queue delays")

    # The last evening: more work than the fleet can take, so it ends mid-flight.
    for when, order in (
        ("2026-02-28 20:00", ("Meridian Labs", "reasoning-xl", 60, 12000)),
        ("2026-02-28 20:30", ("Halcyon AI", "swe-long-horizon", 60, 13200)),
        ("2026-02-28 21:00", ("Meridian Labs", "swe-long-horizon", 300, 12600)),
        ("2026-02-28 21:10", ("Tessellate", "agentic-browse", 40, 7200)),
        ("2026-02-28 22:00", ("Halcyon AI", "code-repair", 200, 6000)),
        ("2026-02-28 22:10", ("Brightloop", "reasoning-xl", 20, 9000)),
        ("2026-02-28 23:20", ("Northwind Robotics", "vision-quick", 480, 3000)),
        ("2026-02-28 23:30", ("Quillfeather", "vision-quick", 60, 3000)),
        ("2026-02-28 23:40", ("Pocket Inference", "vision-quick", 12, 2400)),
    ):
        sim.at(_at(when), sim.order, *order)


def _create_suite(conn, slug: str) -> None:
    name, gpu_type, gpus, trials, limit_s, usd_per_trial, _, _ = SUITES[slug]
    suites.create(conn, slug, name, gpu_type, gpus, trials, limit_s)
    prices.set_price(conn, slug, usd_per_trial)


def _set_up(sim: _Simulation) -> None:
    """Day one: quota, the AWS price sheet, the catalogue and our own account."""
    for kind, text in (("quota", QUOTA_CSV), ("aws_prices", AWS_PRICES_CSV)):
        result = imports.run(sim.conn, kind, text, source="seed")
        if not result.ok:
            raise SeedError("; ".join(str(error) for error in result.errors))
    for slug, spec in SUITES.items():
        if spec[7] == SETUP:
            _create_suite(sim.conn, slug)
    sim.accounts["Plentiful Internal"] = accounts.create(
        sim.conn, "Plentiful Internal", "ops@plentiful.ai"
    )
    for instance_type, hours, usd_per_hour, first, last, bought in COMMITMENTS:
        if _at(bought) == SETUP:
            sim.buy_commitment(instance_type, hours, usd_per_hour, first, last)
    for month, amount, set_on in BUDGETS:
        if _at(set_on) == SETUP:
            sim.set_budget(month, amount)


def _close(sim: _Simulation) -> None:
    """The moment the seed ends: February is over and half-billed."""
    clock.freeze(END)
    with transaction(sim.conn):
        sim.tick()
        sim.close_month(2026, 2)
        sim.issue_invoices(2026, 2, only=("Meridian Labs", "Halcyon AI", "Pocket Inference"))
        charges.charge_trials(sim.conn)
        job_costs.record_costs(sim.conn, strict=True)
    sim.write_aws_bill(2026, 2)


def run(conn, aws: aws_mod.AwsClient) -> dict:
    """Seed an empty database and AWS account. Returns ``summary(conn)``."""
    clock.freeze(SETUP)
    migrate.upgrade(conn)
    if conn.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
        raise SeedError("the database already has accounts; seed an empty one")
    fleet = _BufferedAws(aws)
    if fleet.describe_instances():
        raise SeedError("the AWS state file already has instances; seed an empty one")

    notifications.register()
    sim = _Simulation(conn, fleet)
    with _deterministic_api_keys():
        _set_up(sim)
        _schedule(sim)
        sim.plan_orders()
        month_ends = [_at("2025-12-01 00:00"), _at("2026-01-01 00:00"), _at("2026-02-01 00:00"), END]
        for month_end in month_ends:
            # One commit a month; the seed is the only writer.
            with transaction(conn):
                sim.run_until(month_end)
        _close(sim)
    fleet.flush()
    return summary(conn)


def summary(conn) -> dict:
    """Rows per table, and revenue, AWS cost and margin over the whole history.

    AWS cost is job costs, overhead included, plus unused commitment.
    """
    tables = [
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    months = finance.by_month(conn)
    revenue = sum((m["revenue_usd"] for m in months), start=0)
    aws_cost = sum(
        (
            m["aws_cost_usd"] + m["overhead_aws_cost_usd"] + m["unused_commitment_usd"]
            for m in months
        ),
        start=0,
    )
    return {
        "rows": {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables},
        "revenue_usd": revenue,
        "aws_cost_usd": aws_cost,
        "margin_usd": revenue - aws_cost,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m plentiful.seed", description=__doc__)
    parser.add_argument("--var-dir", help="Where the database and AWS state file go.")
    args = parser.parse_args(argv)
    if args.var_dir:
        os.environ["PLENTIFUL_VAR_DIR"] = args.var_dir
    conn = db.connect()
    try:
        result = run(conn, aws_mod.get_client())
    except SeedError as exc:
        raise SystemExit(f"error: {exc}") from exc
    finally:
        conn.close()
        clock.unfreeze()
    clock.pin(END)
    width = max(len(name) for name in result["rows"])
    for name, count in result["rows"].items():
        print(f"{name.ljust(width)}  {count:>6}")
    print(f"\nhistory       {FIRST_DAY} to {END.date()}")
    print(f"revenue_usd   {result['revenue_usd']:>12,.2f}")
    print(f"aws_cost_usd  {result['aws_cost_usd']:>12,.2f}")
    print(f"margin_usd    {result['margin_usd']:>12,.2f}")


if __name__ == "__main__":
    main()
