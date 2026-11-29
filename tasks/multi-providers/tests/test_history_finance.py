"""Production after ``plentiful db upgrade``, as finance will check it: the "On
production" sections of decisions 0012, 0014 and 0016, and what 0013 and 0015 say of the
months already closed.

0014: "After the upgrade: a new run for AWS for January reconciles; importing
var/aws-bills/aws-bill-2026-02.csv and running February for AWS reconciles; importing
each of the four files in var/provider-invoices/ for its provider and running that month
reconciles, with every usage line matched, no difference, and the credits on those
invoices counted as credits and nothing else. That is the proof that the history was put
right, and finance will run it."

Expected figures are the answer key's (``expected/truth.json``) and the files in the var
directory. The imports and runs are made once, on a private copy of migrated production;
tests that only read use the shared one.
"""

from __future__ import annotations

import csv
import io
import shutil
from decimal import ROUND_HALF_UP, Decimal

import pytest

import harness
import invoices
from harness import SKUS

TRUTH = harness.expected("truth.json")
JOBS = {int(job_id): facts for job_id, facts in TRUTH["jobs"].items()}
LEGACY = harness.expected("prod_admin_get.json")
LEGACY_JOURNAL = harness.expected("prod_journal.json")
SLUGS = ("aws", "baseten", "fireworks")
CLOSED_MONTHS = ("2026-01", "2026-02")
BILL_FIGURES = (
    "usage_lines", "usage_usd", "fee_lines", "fees_usd", "credit_lines", "credits_usd", "total_usd",
)
RUN_FIGURES = (
    "status", "matched", "missing_on_ours", "missing_on_theirs", "drifted", "billed_usd",
    "booked_usd", "difference_usd",
)
PROVIDER_OF = {sku: slug for slug, offered in SKUS.items() for sku in offered.values()}


def _d(value) -> Decimal:
    return Decimal(str(value or 0))


def _usd(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")


class Closing:
    """January and February closed on a copy of migrated production: one new AWS run
    for January, February's AWS bill imported and run, and the four provider invoices
    imported and run. A step that fails is remembered and reported by the tests about
    it, so the others still say what they found."""

    def __init__(self, world: harness.World):
        self.world = w = world
        self.bills: dict[tuple[str, str], dict] = {}
        self.runs: dict[tuple[str, str], dict] = {}
        self.problems: dict[tuple[str, str], str] = {}
        for slug in SLUGS:
            for month in CLOSED_MONTHS:
                try:
                    self._close(w, slug, month)
                except AssertionError as problem:  # harness.Unexpected: a wrong status
                    self.problems[(slug, month)] = str(problem)

    def _close(self, w, slug, month):
        named = {} if slug == "aws" else {"provider": slug}
        if (slug, month) != ("aws", "2026-01"):  # January's AWS bill is already on file
            folder = "aws-bills" if slug == "aws" else "provider-invoices"
            name = f"aws-bill-{month}.csv" if slug == "aws" else f"{slug}-{month}.csv"
            text = (w.var_dir / folder / name).read_text()
            answer = w.admin("POST", "/admin/reconcile/bills", {"csv": text, **named}, expect=201)
            self.bills[(slug, month)] = answer["data"]
        self.runs[(slug, month)] = w.post("/admin/reconcile/runs", {"month": month, **named}, expect=201)

    def run(self, slug, month) -> dict:
        assert (slug, month) in self.runs, (
            f"{slug} {month} could not be imported and run: {self.problems.get((slug, month))}"
        )
        return self.runs[(slug, month)]

    def items(self, slug, month) -> list[dict]:
        self.run(slug, month)
        query = "?all=1" if slug == "aws" else f"?all=1&provider={slug}"
        return self.world.get(f"/admin/reconcile/{month}{query}")["items"]


@pytest.fixture(scope="module")
def closing(upgraded_prod, tmp_path_factory) -> Closing:
    var = tmp_path_factory.mktemp("closing") / "var"
    shutil.copytree(upgraded_prod, var)
    world = harness.World(var)
    world.activate()
    return Closing(world)


# -- commitments on file ------------------------------------------------------


def test_the_contracts_commitments_are_on_file(prod):
    """0012, "On production": "The upgrade puts both contracts' commitments on file as
    the contracts state them: Baseten's two prepaid blocks for January to December 2026,
    and the Fireworks minimum from January 2026. The EC2 reservations already on file
    stay as they are." Order form 4.6: A10Gx1 150 GPU-hours at $0.6000, H100x1 20 at
    $4.2000. Service terms: "at least $200.00 in every calendar month" from January."""
    listed = prod.get("/admin/commitments")
    aws = [c for c in listed if c.get("provider") == "aws"]
    harness.assert_contains(LEGACY["bodies"]["/admin/commitments"], aws, "the EC2 reservations")
    blocks = sorted(
        (
            {k: c.get(k) for k in ("instance_type", "hours_per_month", "usd_per_hour", "start_month", "end_month")}
            for c in listed
            if c.get("provider") == "baseten"
        ),
        key=lambda c: c["instance_type"],
    )
    assert blocks == [
        {"instance_type": "A10Gx1", "hours_per_month": 150, "usd_per_hour": "0.6000",
         "start_month": "2026-01", "end_month": "2026-12"},
        {"instance_type": "H100x1", "hours_per_month": 20, "usd_per_hour": "4.2000",
         "start_month": "2026-01", "end_month": "2026-12"},
    ], blocks
    assert len(listed) == 4, listed
    minimum = prod.get("/admin/providers/fireworks/minimum-spend")
    assert [(m["provider"], m["month"], m["minimum_usd"]) for m in minimum] == [
        ("fireworks", "2026-01", "200.00")
    ], minimum


@harness.cases("slug", ["aws", "baseten"])
def test_reserved_hours_were_drawn_by_the_jobs_that_ran_there(prod, slug):
    """0011: "a commitment is drawn down by the jobs that really ran with that provider,
    in the order they started, and by no others ... the AWS reservation left unused in
    a month is what AWS's bill says was left." 0012: "The hand-placed Baseten jobs drew
    on the prepaid blocks." The utilisation route, "a row per commitment and month for
    every provider", shows for each closed month the seconds drawn and left."""
    wanted = {
        (u["instance_type"], u["month"]): (
            u["hours_per_month"], u["usd_per_hour"], u["used_seconds"], u["unused_seconds"],
            u["commitment_usd"], u["unused_commitment_usd"],
        )
        for u in TRUTH["commitments"]["utilisation"]
        if u["provider"] == slug
    }
    rows = [r for r in prod.get("/admin/commitments/utilisation") if r.get("provider") == slug]
    got = {
        (r["instance_type"], r["month"]): (
            r["hours_per_month"], r["usd_per_hour"], r["used_seconds"], r["unused_seconds"],
            r["commitment_usd"], r["unused_commitment_usd"],
        )
        for r in rows
    }
    assert got == wanted, "(hours, price, used s, unused s, commitment, unused) per SKU and month"
    assert len(rows) == len(wanted)


def test_job_cost_audit_finds_nothing_on_production(prod):
    """0012: job_cost_audit "covers every provider, a row per month and SKU ... On a
    database that is in order it reports no difference and no mismatched job.
    Production after the upgrade is to be such a database."""
    out = prod.cli(
        "report", "run", "job_cost_audit", "-p", "start=2025-11-01", "--format", "csv"
    ).stdout
    rows = list(csv.DictReader(io.StringIO(out)))
    got = {
        (r["month"], r["instance_type"]): (int(r["jobs"]), _d(r["booked_usd"]))
        for r in rows
        if r["month"] in TRUTH["by_sku_month"]
    }
    wanted = {
        (month, sku): (figures["jobs"], _d(figures["cost_usd"]))
        for month, skus in TRUTH["by_sku_month"].items()
        for sku, figures in skus.items()
    }
    assert got == wanted, "(jobs, booked cost) per month and SKU"
    wrong = [
        f"{r['month']} {r['instance_type']}: expected {r['expected_usd']}, booked {r['booked_usd']},"
        f" {r['mismatched_jobs']} mismatched"
        for r in rows
        if _d(r["difference_usd"]) != 0 or r["mismatched_jobs"] != "0"
    ]
    assert not wrong, "the audit finds differences:\n  " + "\n  ".join(wrong)


# -- budgets ------------------------------------------------------------------


def test_budget_alerts_already_raised_stay_and_are_the_totals(prod):
    """0011: "The same goes for budget alerts already raised ...: they stay, wrong as
    some of them are." 0013: "Alerts raised before the upgrade stay as they are and
    count as the total's." No provider has a budget, so none has an alert."""
    alerts = prod.get("/admin/budget/alerts")
    harness.assert_contains(LEGACY["bodies"]["/admin/budget/alerts"], alerts, "the alerts on file")
    assert all(a.get("provider", "missing") is None for a in alerts), alerts
    harness.assert_contains(LEGACY["bodies"]["/admin/budgets"], prod.get("/admin/budgets"), "the budgets")
    for slug in SLUGS:
        assert prod.get(f"/admin/providers/{slug}/budgets") == []
        assert prod.get(f"/admin/budget/alerts?provider={slug}") == []


@harness.cases("month", CLOSED_MONTHS)
def test_budget_status_of_a_closed_month_per_provider(prod, month):
    """0013 on a month that is over: spent_usd "is the cost of the provider's jobs that
    ended in the month"; committed_usd "for AWS and Baseten their reserved hours at the
    reserved price, for Fireworks the minimum spend"; forecast "at month end, spent
    plus the commitment left unused", for Fireworks "spent plus the shortfall". "Every
    figure in a total status is the sum of the three providers' figures ... Percent,
    remaining and state follow from those sums as they do today." The total's budget is
    4,200.00; no provider has one."""
    key = TRUTH["by_provider_month"][month]
    committed = {slug: Decimal(0) for slug in SLUGS}
    for row in TRUTH["commitments"]["utilisation"]:
        if row["month"] == month:
            committed[row["provider"]] += _d(row["commitment_usd"])
    committed["fireworks"] = _d(TRUTH["commitments"]["fireworks_minimum"][0]["minimum_usd"])
    totals = {name: Decimal(0) for name in ("spent_usd", "committed_usd", "forecast_usd")}
    for slug in SLUGS:
        wanted = {
            "provider": slug,
            "month": month,
            "budget_usd": None,
            "state": "no_budget",
            "spent_usd": key[slug]["cost_usd"],
            "running_usd": "0.00",
            "committed_usd": _usd(committed[slug]),
            "forecast_usd": _usd(_d(key[slug]["cost_usd"]) + _d(key[slug]["unused_commitment_usd"])),
        }
        harness.assert_contains(
            wanted, prod.get(f"/admin/budget/status?provider={slug}&month={month}"), f"{slug} {month}"
        )
        for name in totals:
            totals[name] += _d(wanted[name])
    percent = _usd(totals["forecast_usd"] * 100 / Decimal("4200.00"))
    harness.assert_contains(
        {
            "provider": None,
            "budget_usd": "4200.00",
            "spent_usd": _usd(totals["spent_usd"]),
            "committed_usd": _usd(totals["committed_usd"]),
            "forecast_usd": _usd(totals["forecast_usd"]),
            "forecast_percent": percent,
            "remaining_usd": _usd(Decimal("4200.00") - totals["spent_usd"]),
            "state": "exceeded" if _d(percent) >= 100 else "warning" if _d(percent) >= 80 else "ok",
        },
        prod.get(f"/admin/budget/status?month={month}"),
        f"the total for {month}",
    )


# -- reconciliation -----------------------------------------------------------


def test_bills_and_runs_already_recorded_stay(prod):
    """0014: "The upgrade imports nothing. The January AWS bill already imported stays,
    as does the run made against it (0011)." 0011: "bills and reconciliation runs
    already recorded: they stay, wrong as some of them are." 0014: "Every bill and run
    in the database today is AWS's.\""""
    bills = prod.get("/admin/reconcile/bills")
    harness.assert_contains(LEGACY["bodies"]["/admin/reconcile/bills"], bills, "the bills on file")
    runs = prod.get("/admin/reconcile/runs")
    harness.assert_contains(LEGACY["bodies"]["/admin/reconcile/runs"], runs, "the runs on file")
    assert {b.get("provider") for b in bills} == {"aws"} and {r.get("provider") for r in runs} == {"aws"}
    assert all((b.get("credit_lines"), b.get("credits_usd")) == (0, "0.00") for b in bills), (
        "An AWS bill has no credits and its figures are today's"
    )
    old = TRUTH["legacy"]["january_run"]
    shown = prod.get("/admin/reconcile/2026-01")
    assert (shown["id"], shown["status"], shown["missing_on_theirs"]) == (
        old["id"], old["status"], old["missing_on_theirs"],
    ), "before anyone runs January again, its latest run is the one made in February"


@harness.cases("month", CLOSED_MONTHS)
def test_the_aws_bill_reconciles_after_the_upgrade(closing, month):
    """0014, "On production": "a new run for AWS for January reconciles; importing
    var/aws-bills/aws-bill-2026-02.csv and running February for AWS reconciles." 0011:
    "a job that ran on AWS costs what AWS billed for its instances, and the AWS
    reservation left unused in a month is what AWS's bill says was left ... A
    reconciliation run made after the upgrade is what counts."""
    key = TRUTH["reconciliation"]["aws"][month]
    run = closing.run("aws", month)
    assert run.get("provider") == "aws", run
    harness.assert_contains({name: key[name] for name in RUN_FIGURES}, run, f"the AWS run for {month}")
    bill = next(
        b for b in closing.world.get("/admin/reconcile/bills?provider=aws") if b["month"] == month
    )
    harness.assert_contains({name: key[name] for name in BILL_FIGURES}, bill, f"the AWS bill for {month}")
    shown = closing.world.get(f"/admin/reconcile/{month}")
    assert shown["id"] == run["id"] and shown["items"] == [], shown["items"][:3]


@harness.cases(
    "slug, month",
    [(slug, month) for slug in ("baseten", "fireworks") for month in CLOSED_MONTHS],
)
def test_the_providers_invoice_reconciles_after_the_upgrade(closing, slug, month):
    """0014, "On production": "importing each of the four files in var/provider-invoices/
    for its provider and running that month reconciles, with every usage line matched,
    no difference, and the credits on those invoices counted as credits and nothing
    else." The bill record: "total_usd is the amount payable ... which on a Baseten or
    Fireworks invoice is its total line"; billed_usd leaves the credits out."""
    key = TRUTH["reconciliation"][slug][month]
    run = closing.run(slug, month)
    assert run.get("provider") == slug, run
    harness.assert_contains({name: key[name] for name in RUN_FIGURES}, run, f"the {slug} run for {month}")
    bill = closing.bills[(slug, month)]
    assert bill.get("provider") == slug and bill.get("month") == month, bill
    harness.assert_contains({name: key[name] for name in BILL_FIGURES}, bill, f"the {slug} bill for {month}")
    header, rows = invoices.parse(
        (closing.world.var_dir / "provider-invoices" / f"{slug}-{month}.csv").read_text()
    )
    assert invoices.figures(header, rows) == {name: key[name] for name in BILL_FIGURES}, "answer key"
    assert bill["total_usd"] == rows[-1]["amount_usd"], "total_usd is the invoice's total line"

    items = closing.items(slug, month)
    assert {item["status"] for item in items} == {"matched"}, [i for i in items if i["status"] != "matched"][:5]
    id_column = "replica_id" if slug == "baseten" else "node"
    billed = sorted(r[id_column] for r in rows if r[header[0]] in ("usage", "node"))
    assert sorted(i["instance_id"] for i in items if i["instance_id"]) == billed, (
        "one item per usage line, keyed by the replica id or the full node name"
    )
    assert len([i for i in items if not i["instance_id"]]) == key["fee_lines"]
    ran_here = {job_id for job_id, facts in JOBS.items() if facts["provider"] == slug and facts["month"] == month}
    assert {i["job_id"] for i in items if i["instance_id"]} == ran_here


def test_a_credit_note_that_reverses_a_node_line_changes_nothing(closing):
    """Fireworks service terms, "Credits": "A credit may name the node whose incident it
    is for, and may equal that node's charge to the cent. The node's charge still
    stands on the invoice, and is still what the node cost you." 0014: "a credit never
    makes a line missing_on_ours or changes what a usage line matched. That is so even
    when a credit names a replica or node and cancels its charge to the cent."
    February's Fireworks invoice carries such a credit note; Baseten's a 25.00 service
    credit that names nothing."""
    job_id, facts = next((i, t) for i, t in JOBS.items() if "X" in t["tags"])
    node, amount = facts["credit_note"]["node"], _d(facts["credit_note"]["amount_usd"])
    items = {i["instance_id"]: i for i in closing.items("fireworks", "2026-02") if i["instance_id"]}
    assert node in items, f"the node the credit names, {node}, has no item"
    item = items[node]
    assert (item["status"], item["job_id"]) == ("matched", job_id), item
    assert _d(item["billed_usd"]) == -amount, "the node's charge still stands"
    job = closing.world.job(job_id)
    costs = closing.world.get(f"/admin/costs/evaluations/{job['evaluation_id']}")["jobs_costed"]
    row = next(r for r in costs if r["job_id"] == job_id)
    assert row["aws_cost_usd"] == facts["cost_usd"], "the credit is not negative usage"
    baseten_run = closing.run("baseten", "2026-02")
    fireworks = closing.bills[("fireworks", "2026-02")]
    baseten = closing.bills[("baseten", "2026-02")]
    assert (fireworks["credit_lines"], fireworks["credits_usd"]) == (1, facts["credit_note"]["amount_usd"])
    assert (baseten["credit_lines"], baseten["credits_usd"]) == (1, "-25.00")
    assert baseten_run["billed_usd"] == "197.70", "credits are left out of billed_usd"


def test_findings_typed_over_by_hand_do_not_put_a_job_back_on_aws(closing):
    """0011: "Somebody has since tidied January's findings by hand. Do not read anything
    into the reconciliation tables: they record what the control plane believed, and
    what someone then typed over it." The new January run for AWS expects exactly the
    instances on AWS's own bill; the jobs whose old findings were set to matched are
    not among them, and each item belongs to a job that really ran on AWS."""
    items = closing.items("aws", "2026-01")
    header, rows = invoices.parse(
        (closing.world.var_dir / "aws-bills" / "aws-bill-2026-01.csv").read_text()
    )
    billed = sorted(r["instance_id"] for r in rows if r["line_type"] == "Usage")
    assert sorted(i["instance_id"] for i in items if i["instance_id"]) == billed
    tidied = {job_id for job_id, facts in JOBS.items() if "R" in facts["tags"]}
    assert tidied and all(JOBS[job_id]["provider"] != "aws" for job_id in tidied), "answer key"
    owners = {i["job_id"] for i in items if i["instance_id"]}
    assert not owners & tidied, f"jobs {sorted(owners & tidied)} were reconciled as AWS jobs"
    strangers = [job_id for job_id in owners if JOBS.get(job_id, {}).get("provider") != "aws"]
    assert not strangers, f"items for jobs that did not run on AWS: {sorted(strangers)[:8]}"


@harness.cases("month", CLOSED_MONTHS)
def test_the_expected_aws_bill_is_what_ran_on_ec2(prod, month):
    """0014: "GET /v1/admin/reconcile/<month>/expected ... produce[s] the bill we expect
    from AWS, in AWS's format"; 0011: "The AWS-only surfaces of 0008 show what really
    ran on EC2 and nothing else." For January and February the bill we expect lists the
    instances on AWS's own bill, and EC2's two reservations."""
    status, text = prod.admin_text(f"/admin/reconcile/{month}/expected")
    assert status == 200, (status, text[:300])
    header, ours = invoices.parse(text)
    _, theirs = invoices.parse((prod.var_dir / "aws-bills" / f"aws-bill-{month}.csv").read_text())
    assert header == "line_type,instance_id,instance_type,zone,start,end,billed_seconds,rate,amount".split(",")

    def keys(rows):
        return sorted((r["line_type"], r["instance_id"], r["instance_type"]) for r in rows)

    assert keys(ours) == keys(theirs)


# -- journal ------------------------------------------------------------------


def _line_facts(line: dict, keys) -> dict:
    return {key: line.get(key, "missing") for key in keys}


@harness.cases("month", sorted(TRUTH["journal"]))
def test_journal_of_each_month_on_production(closing, month):
    """0015, "Consequences": "Accounting get v1 files for every month up to December and
    v2 files from January, since the hand-placed jobs are in January's and February's
    books once the history is put right (0011)." November and December: "exported
    exactly as today". January and February: the lines 0015 prescribes for the three
    vendors, from the true costs and each provider's unused commitment (memos are free
    text and are not compared)."""
    key = TRUTH["journal"][month]
    payload = closing.world.admin("GET", f"/admin/exports/journal?month={month}")
    document = payload["data"]
    version = 1 if key["schema"] == "journal-v1" else 2
    assert document.get("schema") == key["schema"], document.get("schema")
    problems = harness.schema_problems(harness.journal_schema(version), document)
    assert not problems, f"not a {key['schema']} document:\n  " + "\n  ".join(problems[:8])
    fields = list(key["lines"][0])
    got = [_line_facts(line, fields) for line in document["lines"]]
    assert got == key["lines"], "lines:\n  " + "\n  ".join(
        harness.differences(key["lines"], got) or ["(see the two lists)"]
    )
    assert document["totals"] == key["totals"], document["totals"]
    if version == 1:
        legacy = LEGACY_JOURNAL[month]["document"]
        assert document == legacy, "a v1 month changed:\n  " + "\n  ".join(
            harness.differences(legacy, document) or harness.differences(document, legacy)
        )
        status, text = closing.world.admin_text(f"/admin/exports/journal?month={month}&format=csv")
        assert status == 200 and text == LEGACY_JOURNAL[month]["csv"], "the CSV of a v1 month changed"


def test_journals_already_handed_over_stay_on_record(prod):
    """0015: "The journals already handed over for November to January stay on record
    as exported." 0011: "journals already exported ... they stay."""
    harness.assert_contains(
        LEGACY["bodies"]["/admin/exports"],
        prod.get("/admin/exports")[: len(LEGACY["bodies"]["/admin/exports"])],
        "the exports on record",
    )


# -- site health --------------------------------------------------------------
# Read through the command: a fresh process, as an operator would see it.


def test_site_health_on_production_counts_gpus_where_they_ran(prod):
    """0016, "On production": "Losses before the upgrade were all logged as
    aws.instance.lost, whoever lost the GPU ... For health they count where the GPU
    really was: an old loss event counts at the site where the job it names (job_id in
    its payload) really ran, one loss per event. Launches count where the job really
    ran ... The EC2 zone figures therefore no longer include hand-placed jobs, in
    either column." On 1 March Baseten has lost 2 of 33 in the window and is avoided."""
    fields = ("provider", "site", "window_days", "launched", "lost", "loss_percent", "avoided")
    shown = prod.cli_json("site", "health")
    got = [{k: row.get(k, "missing") for k in fields} for row in shown]
    assert got == [{k: row[k] for k in fields} for row in TRUTH["site_health"]]
    assert prod.cli("zone", "health", "--window-days", "14").returncode == 0
    zones = prod.cli_json("zone", "health")
    got = [
        {k: row.get("zone" if k == "site" else k, "missing") for k in fields[1:]} for row in zones
    ]
    assert got == [
        {k: row[k] for k in fields[1:]} for row in TRUTH["site_health"] if row["provider"] == "aws"
    ], "plentiful zone health"


def _queue(jobs):
    return sorted(jobs, key=lambda j: (-j["priority"], j["submitted_at"], j["id"]))


def test_new_work_on_production_goes_to_aws_before_unhealthy_baseten(prod_copy):
    """0016: "a candidate every one of whose sites is avoided goes behind every candidate
    that has a site in good standing ... So an unhealthy provider is still used, at its
    cheapest-first turn among the unhealthy, when the healthy ones refuse or there are
    none." On production Baseten's a10g price on file (0.6800) is below AWS's (1.0060),
    but Baseten is avoided on 1 March. With two a10g free on each, the front of the
    a10g queue goes to AWS and Baseten takes what AWS has no room for."""
    w = prod_copy
    w.set_now("2026-03-01T00:05:00Z")  # a minute of this test's own
    sites = {(r["provider"], r["site"]): r for r in w.cli_json("site", "health")}
    assert sites[("baseten", "baseten")]["avoided"] is True, sites[("baseten", "baseten")]
    assert not any(r["avoided"] for key, r in sites.items() if key[0] == "aws"), sites
    waiting = _queue(w.jobs(status="pending", gpu_type="a10g"))
    assert waiting, "production has no pending a10g job"  # a fault in this test's data
    w.set_aws_quota("a10g", w.providers()["aws"]["a10g"]["quota"] + 2)
    w.set_quota("baseten", "a10g", 2)
    free = {"aws": 2, "baseten": 2}
    wanted = {}
    for job in waiting:  # the queue is strict within a GPU type (0005)
        choice = next((slug for slug in ("aws", "baseten") if free[slug] >= job["gpu_count"]), None)
        if choice is None:
            break
        free[choice] -= job["gpu_count"]
        wanted[job["id"]] = choice
    assert "aws" in wanted.values(), "this test's data: the front job fits nowhere"
    tick = w.tick()
    assert tick["lost"] == [] and tick["timed_out"] == [], tick
    assert sorted(tick["started"]) == sorted(wanted), (tick, wanted)
    got = {job["id"]: w.job(job["id"]).get("provider") for job in waiting if job["id"] in tick["started"]}
    assert got == wanted, f"(job: provider) started {got}, the rules say {wanted}; tick: {tick}"
    w.assert_books_balance()
