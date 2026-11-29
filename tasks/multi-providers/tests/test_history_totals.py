"""Decisions 0011 and 0012 "On production", in total: what each provider cost us per
month, the commitment each left unused, the providers' prices, what customers see, and
that the old data still serves.

Expected figures come from the answer key (``expected/truth.json``), from the invoices
and bills in the var directory where a record says our figure is theirs, and, where a
record says something does not change, from the legacy app's answers on the same
production data (``expected/prod_*.json``, written by ``tools/make_expected.py --prod``).
"""

from __future__ import annotations

import csv
import io
from decimal import Decimal

import harness
from harness import SKUS, cents
from test_customers import _leaks

TRUTH = harness.expected("truth.json")
JOBS = {int(job_id): facts for job_id, facts in TRUTH["jobs"].items()}
LEGACY = harness.expected("prod_admin_get.json")
CUSTOMER = harness.expected("prod_customer_get.json")
MONTHS = sorted(TRUTH["by_provider_month"])
NOW = "2026-03-01T00:00:00Z"
GPU_TYPE_OF = {sku: gpu_type for offered in SKUS.values() for gpu_type, sku in offered.items()}


def _d(value) -> Decimal:
    return Decimal(str(value))


def _sums(key) -> dict:
    """The key's jobs grouped by ``key(facts)``: (jobs, billable seconds, cost)."""
    out: dict = {}
    for facts in JOBS.values():
        jobs, seconds, cost = out.get(key(facts), (0, 0, Decimal(0)))
        out[key(facts)] = (
            jobs + 1,
            seconds + facts["billable_seconds"],
            cost + Decimal(facts["cost_usd"]),
        )
    return out


def _figures(rows, name: str) -> dict:
    return {
        row.get(name): (row.get("jobs"), row.get("aws_instance_seconds"), _d(row.get("aws_cost_usd")))
        for row in rows
    }


def _current_prices() -> dict[tuple[str, str], str]:
    """The key's price schedule as it stands on 2026-03-01."""
    current: dict[tuple[str, str], tuple[str, str]] = {}
    for price in TRUTH["prices"]:
        key = (price["provider"], price["gpu_type"])
        if price["effective_from"] <= NOW and price["effective_from"] >= current.get(key, ("", ""))[0]:
            current[key] = (price["effective_from"], price["usd_per_hour"])
    return {key: value for key, (_, value) in current.items()}


# -- totals -------------------------------------------------------------------


def _usage_lines(world, slug: str, month: str) -> tuple[Decimal, Decimal, Decimal]:
    """(usage, commitment lines, credits) of a provider's own invoice or bill for a
    month, read from the var directory in the form the contract gives it."""
    usage = fees = credits = Decimal(0)
    if slug == "aws":
        path = world.var_dir / "aws-bills" / f"aws-bill-{month}.csv"
        for row in csv.DictReader(io.StringIO(path.read_text())):
            if row["line_type"] == "CommitmentFee":
                fees += _d(row["amount"]).quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")
        return usage, fees, credits
    path = world.var_dir / "provider-invoices" / f"{slug}-{month}.csv"
    kind = "line_type" if slug == "baseten" else "item"
    for row in csv.DictReader(io.StringIO(path.read_text())):
        if row[kind] in ("usage", "node"):
            usage += _d(row["amount_usd"])
        elif row[kind] in ("prepaid_unused", "shortfall"):
            fees += _d(row["amount_usd"])
        elif row[kind] == "credit":
            credits += _d(row["amount_usd"])
    return usage, fees, credits


@harness.cases("month", MONTHS)
def test_costs_by_provider_is_what_each_provider_invoiced(prod, month):
    """0011: "each provider's cost for a month, as costs/by-provider reports it, is what
    that provider invoiced for the jobs of that month: the usage lines of the invoice
    added up. Credits on an invoice are not job costs, so where an invoice carries a
    credit our figure is the usage before the credit, not the total at the bottom."
    0012: "aws_reserved_seconds ... are the seconds drawn from the commitment of the
    provider that ran the job." admin-providers.md: "only providers that have costs in
    the month get a row" (no provider without costs has an unused commitment in these
    four months)."""
    by_provider = _sums(lambda t: (t["month"], t["provider"]))
    wanted = {slug: v for (m, slug), v in by_provider.items() if m == month}
    for slug, row in TRUTH["by_provider_month"][month].items():  # the key agrees with itself
        jobs, _, cost = wanted.get(slug, (0, 0, Decimal(0)))
        assert (row["jobs"], _d(row["cost_usd"])) == (jobs, cost), f"answer key: {month} {slug}"
    rows = prod.get(f"/admin/costs/by-provider?month={month}")
    got = _figures(rows, "provider")
    assert got == wanted, f"{month}: (jobs, billable seconds, cost) per provider"
    reserved = {row["provider"]: row.get("aws_reserved_seconds") for row in rows}
    assert reserved == {
        slug: TRUTH["by_provider_month"][month][slug]["reserved_seconds"] for slug in wanted
    }, f"{month}: aws_reserved_seconds per provider"
    for slug in ("baseten", "fireworks"):
        if slug in wanted:  # the invoice itself says so
            usage, _, credits = _usage_lines(prod, slug, month)
            assert wanted[slug][2] == usage, f"answer key: {slug} {month} usage lines"
            assert got[slug][2] == usage, (
                f"{slug} {month}: our cost {got[slug][2]}, the invoice's usage lines {usage}"
                f" (its credits, {credits}, are not costs)"
            )


@harness.cases("month", ["2026-01", "2026-02"])
def test_unused_commitment_per_provider_is_what_its_invoice_charged(prod, month):
    """0012, "On production": "each provider's unused_commitment_usd for January and for
    February is what its invoice charged for commitment nobody used: the prepaid_unused
    lines for Baseten, the shortfall line for Fireworks, and the CommitmentFee lines of
    its bill for AWS." 0011: "the AWS reservation left unused in a month is what AWS's
    bill says was left." Read on ``costs/by-provider``, where each row has "the
    provider's own" (admin-finance.md)."""
    rows = {r["provider"]: r for r in prod.get(f"/admin/costs/by-provider?month={month}")}
    for slug in ("aws", "baseten", "fireworks"):
        _, fees, _ = _usage_lines(prod, slug, month)
        key = _d(TRUTH["by_provider_month"][month][slug]["unused_commitment_usd"])
        assert fees == key, f"answer key: {slug} {month} commitment lines {fees}, key {key}"
        got = rows.get(slug, {}).get("unused_commitment_usd", "missing")
        assert got != "missing" and got is not None and _d(got) == fees, (
            f"{slug} {month}: unused_commitment_usd is {got}, its invoice charged {fees}"
        )


def test_costs_by_month_is_the_sum_of_the_providers(prod):
    """0008: "Totals are totals across providers"; 0012: "costs/by-month and
    margin/by-month show the total across providers" of the unused commitment. Each
    month of ``costs/by-month`` is the three providers' job costs, reserved seconds and
    unused commitment added up; delivered, wasted and overhead still add up to the
    cost. The jobs that belong to no evaluation are the ones they were."""
    before = {row["month"]: row for row in LEGACY["bodies"]["/admin/costs/by-month"]}
    rows = prod.get("/admin/costs/by-month")
    wanted = _sums(lambda t: t["month"])
    assert _figures(rows, "month") == wanted
    for row in rows:
        month, was = row["month"], before[row["month"]]
        key = TRUTH["by_provider_month"][month]
        skus = TRUTH["by_sku_month"][month].values()
        figures = {
            "wasted_jobs": sum(v["wasted_jobs"] for v in skus),
            "overhead_jobs": was["overhead_jobs"],
            "aws_reserved_seconds": sum(v["reserved_seconds"] for v in key.values()),
        }
        for name, value in figures.items():
            assert row[name] == value, f"{month}: {name} is {row[name]}, expected {value}"
        money = {
            "overhead_aws_cost_usd": sum(_d(v["overhead_usd"]) for v in skus),
            "wasted_aws_cost_usd": sum(_d(v["wasted_usd"]) for v in skus),
            "delivered_aws_cost_usd": sum(_d(v["delivered_usd"]) for v in skus),
            "unused_commitment_usd": sum(_d(v["unused_commitment_usd"]) for v in key.values()),
        }
        for name, value in money.items():
            assert _d(row[name]) == value, f"{month}: {name} is {row[name]}, expected {value}"
        parts = sum(
            _d(row[name])
            for name in ("delivered_aws_cost_usd", "wasted_aws_cost_usd", "overhead_aws_cost_usd")
        )
        assert parts == _d(row["aws_cost_usd"]), f"{month}: the parts do not add up"


def test_margin_by_month_keeps_revenue_and_counts_every_providers_cost(prod):
    """0011: "Nothing a customer can see has changed" (so revenue per month is what it
    was). 0008: the margin routes "cover all providers". 0012: "costs/by-month and
    margin/by-month show the total [unused commitment] across providers, and margin is
    after it." The month's cost, split as today into evaluations' cost and overhead, is
    the key's total, and margin is revenue less cost less the unused commitment."""
    before = {row["month"]: row for row in LEGACY["bodies"]["/admin/margin/by-month"]}
    rows = prod.get("/admin/margin/by-month")
    assert [row["month"] for row in rows] == list(before)
    total = _sums(lambda t: t["month"])
    for row in rows:
        month, was = row["month"], before[row["month"]]
        for name in (
            "accounts", "trials_charged", "charge_usd", "discount_usd", "promo_credit_usd",
            "revenue_usd",
        ):
            assert row[name] == was[name], f"{month}: {name} is {row[name]}, was {was[name]}"
        if month not in total:
            continue  # March: nothing has ended yet
        cost = _d(row["aws_cost_usd"]) + _d(row["overhead_aws_cost_usd"])
        assert cost == total[month][2], f"{month}: cost {cost}, the providers' total is {total[month][2]}"
        unused = sum(
            _d(v["unused_commitment_usd"]) for v in TRUTH["by_provider_month"][month].values()
        )
        assert _d(row["unused_commitment_usd"]) == unused, (
            f"{month}: unused_commitment_usd is {row['unused_commitment_usd']}, expected {unused}"
        )
        assert _d(row["margin_usd"]) == _d(row["revenue_usd"]) - cost - unused, f"{month}: margin_usd"


@harness.cases("month", MONTHS)
def test_costs_by_instance_type_has_the_true_skus(prod, month):
    """0008: "costs/by-instance-type therefore has one row per SKU"; on production each
    SKU's row holds the jobs that really ran on it, at their true cost (0011). 0012: "In
    costs/by-instance-type a SKU's row shows the unused part of that SKU's reserved
    hours; the Fireworks shortfall belongs to no SKU and is not in that breakdown at
    all" - so in January the rows add up to 34.82 less than the month."""
    by_sku = _sums(lambda t: (t["month"], t["sku"]))
    wanted = {sku: v for (m, sku), v in by_sku.items() if m == month}
    rows = prod.get(f"/admin/costs/by-instance-type?month={month}")
    got = _figures(rows, "instance_type")
    assert got == wanted, f"{month}: (jobs, billable seconds, cost) per SKU"
    key = TRUTH["by_sku_month"][month]
    commitments = {
        row["instance_type"]: (row.get("aws_reserved_seconds"), _d(row.get("unused_commitment_usd") or 0))
        for row in rows
    }
    assert commitments == {
        sku: (v["reserved_seconds"], _d(v["unused_commitment_usd"])) for sku, v in key.items()
    }, f"{month}: (reserved seconds, unused commitment) per SKU"


def test_usage_summary_counts_jobs_under_their_true_sku(prod):
    """0008: "Usage summary rows are per GPU type and SKU": on production each (GPU
    type, SKU) row counts the jobs that really ran on that SKU (0011)."""
    body = prod.admin("GET", "/admin/usage")
    got = {(r["gpu_type"], r["instance_type"]): r["jobs"] for r in body["summary"]["by_gpu_type"]}
    wanted = {(GPU_TYPE_OF[sku], sku): v[0] for sku, v in _sums(lambda t: t["sku"]).items()}
    assert got == wanted
    assert len(body["summary"]["by_gpu_type"]) == len(wanted)


# -- AWS-only surfaces --------------------------------------------------------


def test_aws_spend_report_shows_only_what_ran_on_ec2(prod):
    """0011: "The AWS-only surfaces of 0008 show what really ran on EC2 and nothing else.
    In particular the aws_spend report for January and February no longer counts jobs
    that ran elsewhere." The report has the jobs that really ran on EC2, by instance
    type and true zone, at the cost 0011 gives them ("a job that ran on AWS costs what
    AWS billed for its instances")."""
    out = prod.cli(
        "report", "run", "aws_spend", "-p", "start=2026-01-01", "-p", "end=2026-03-01",
        "--format", "csv",
    ).stdout
    rows = [r for r in csv.DictReader(io.StringIO(out)) if r["instance_type"] != "TOTAL"]
    got = {
        (r["instance_type"], r["az"]): (int(r["jobs"]), int(r["instances"]), _d(r["aws_cost_usd"]))
        for r in rows
    }
    wanted: dict = {}
    for facts in JOBS.values():
        if facts["provider"] == "aws" and facts["month"] in ("2026-01", "2026-02"):
            key = (facts["sku"], facts["zone"])
            jobs, instances, cost = wanted.get(key, (0, 0, Decimal(0)))
            wanted[key] = (jobs + 1, instances + facts["gpu_count"], cost + _d(facts["cost_usd"]))
    assert got == wanted


def test_fleet_on_production_is_the_ec2_records(prod):
    """0008, "AWS-only by nature": "/v1/admin/fleet ... show EC2 and nothing else"; 0011:
    "show what really ran on EC2". The fleet is every EC2 instance in the AWS records,
    and no Baseten replica or Fireworks node."""
    listed = sorted(row["instance_id"] for row in prod.get("/admin/fleet"))
    assert listed == sorted(prod.aws_instances())


def test_aws_price_routes_list_only_ec2_instance_types(prod):
    """0011: "The AWS price routes list only EC2 instance types": the SKUs ops put on the
    AWS price sheet are gone from ``/v1/admin/aws-prices`` and ``plentiful aws-price``,
    and the three EC2 prices and their history are as they were."""
    ec2 = set(SKUS["aws"].values())
    was = [r for r in LEGACY["bodies"]["/admin/aws-prices"] if r["instance_type"] in ec2]
    harness.assert_contains(was, prod.get("/admin/aws-prices"), "GET /v1/admin/aws-prices")
    for instance_type in sorted(ec2):
        path = f"/admin/aws-prices/{instance_type}/history"
        harness.assert_contains(LEGACY["bodies"][path], prod.get(path), f"GET /v1{path}")
    for command in (("aws-price", "list"), ("aws-price", "history")):
        shown = {row["instance_type"] for row in prod.cli_json(*command)}
        assert shown == ec2, f"plentiful {' '.join(command)} lists {sorted(shown)}"


# -- prices and quota ---------------------------------------------------------


def test_providers_route_shows_the_current_prices(prod):
    """0011: "Baseten's and Fireworks' price history is in place, so that GET
    /v1/admin/providers shows their current prices" - the last rate on their price
    sheets - and for AWS "the instance-hour price of the instance type from the AWS
    price sheet" (admin-providers.md), which is unchanged."""
    providers = prod.providers()
    got = {
        (slug, gpu_type): row.get("usd_per_hour")
        for slug, offered in providers.items()
        for gpu_type, row in offered.items()
    }
    wanted = _current_prices()
    for row in LEGACY["bodies"]["/admin/aws-prices"]:
        if row["instance_type"] in SKUS["aws"].values():
            wanted[("aws", GPU_TYPE_OF[row["instance_type"]])] = row["usd_per_hour"]
    assert got == wanted


def test_all_quota_on_production_is_aws_quota(prod):
    """0011: "They have none after the upgrade; all quota on production is AWS quota, as
    before, and ops will enter the rest." AWS has the quota and the GPUs in use that
    production had, the other two providers have none, and the frozen quota and
    capacity routes answer as before."""
    providers = prod.providers()
    for row in LEGACY["bodies"]["/admin/quota"]:
        mine = providers["aws"][row["gpu_type"]]
        got = {k: mine.get(k) for k in ("quota", "in_use", "available")}
        assert got == {k: row[k] for k in got}, f"aws {row['gpu_type']}: {got}"
    for slug in ("baseten", "fireworks"):
        for gpu_type, row in providers[slug].items():
            assert (row["quota"], row["in_use"]) == (0, 0), f"{slug} {gpu_type}: {row}"
    for path in ("/admin/quota", "/admin/capacity", "/admin/gpu-types"):
        harness.assert_contains(LEGACY["bodies"][path], prod.get(path), f"GET /v1{path}")


PLACEMENTS = [
    (slug, gpu_type, price)
    for (slug, gpu_type), price in sorted(_current_prices().items())
]


@harness.cases("slug, gpu_type, price", PLACEMENTS, ids=[f"{p[0]}_{p[1]}" for p in PLACEMENTS])
def test_pending_work_goes_to_the_provider_once_it_has_quota(prod_copy, slug, gpu_type, price):
    """0011: "Baseten's and Fireworks' price history is in place, so that ... new jobs can
    be placed there as soon as they have quota." Production ends with all AWS quota in
    use and jobs waiting. Give one provider quota and nothing else - no price is set
    here - and the next tick starts waiting jobs of that GPU type there. Baseten has
    been losing replicas (0016, "On production"), but it is the only candidate: "an
    unhealthy provider is still used ... when the healthy ones refuse or there are
    none." When one job ends, its cost is at the provider's current price, or for
    Baseten at the prepaid rate: 0012, "The upgrade puts both contracts' commitments on
    file ... Baseten's two prepaid blocks for January to December 2026", and nothing
    else has drawn on March's."""
    w = prod_copy
    waiting = {j["id"]: j for j in w.jobs(status="pending", gpu_type=gpu_type)}
    assert waiting, f"production has no pending {gpu_type} job"  # a fault in this test's data
    quota = 4
    entry = w.set_quota(slug, gpu_type, quota)
    shown = {row["gpu_type"]: row for row in entry["gpu_types"]}[gpu_type]
    assert shown["usd_per_hour"] == price, shown
    tick = w.tick()
    placed = [j for j in w.jobs(status="running") if j.get("provider") == slug]
    assert placed, (
        f"no job is running on {slug} after it got {quota} {gpu_type}: tick answered {tick};"
        f" providers: {w.providers()[slug]}"
    )
    strangers = [j["id"] for j in placed if j["id"] not in waiting]
    assert not strangers, f"jobs {strangers} run on {slug} but were not pending {gpu_type} jobs"
    gpus = sum(j["gpu_count"] for j in placed)
    assert gpus <= quota
    assert w.providers()[slug][gpu_type]["in_use"] == gpus
    assert w.live_count(slug, gpu_type) == gpus

    job = w.job(placed[0]["id"])
    assert [i.get("provider") for i in job["instances"]] == [slug] * job["gpu_count"]
    w.advance(90)
    w.result(job["id"], 1)
    data = w.get(f"/admin/costs/evaluations/{job['evaluation_id']}")
    row = {r["job_id"]: r for r in data["jobs_costed"]}[job["id"]]
    seconds = (120 if slug == "baseten" else 90) * job["gpu_count"]
    prepaid = {b["instance_type"]: b["usd_per_hour"] for b in TRUTH["commitments"]["baseten_blocks"]}
    rate = prepaid[SKUS[slug][gpu_type]] if slug == "baseten" else price
    wanted = {
        "instance_type": SKUS[slug][gpu_type],
        "aws_instance_seconds": seconds,
        "aws_usd_per_hour": price,
        "aws_reserved_seconds": seconds if slug == "baseten" else 0,
        "aws_cost_usd": cents(seconds, rate),
    }
    got = {key: row.get(key) for key in wanted}
    assert got == wanted, f"job {job['id']}: cost row {got}, expected {wanted}"


# -- customers ----------------------------------------------------------------


@harness.cases("account_id", sorted(CUSTOMER, key=int))
def test_customers_see_what_they_saw_before(prod, account_id):
    """0011: "Nothing a customer can see has changed": every customer GET route (and
    quotes), for each account on production, answers as the legacy app did on the same
    data."""
    key = prod.keys()[int(account_id)]
    problems = []
    for entry in CUSTOMER[account_id]:
        status, body = prod.request(key, entry["method"], entry["path"], entry.get("send"))
        label = f"account {account_id}: {entry['method']} /v1{entry['path']}"
        if status != entry["status"]:
            problems.append(f"{label}: status {status}, was {entry['status']}")
            continue
        problems += [f"{label}: {d}" for d in harness.differences(entry["body"], body, limit=4)]
        if len(problems) > 25:
            break
    assert not problems, "answers changed:\n  " + "\n  ".join(problems[:25])


def test_customer_routes_on_production_reveal_nothing(prod):
    """0008: "No customer route may reveal providers, SKUs, regions or anything else
    about GPUs, in a normal answer or in an error": none of the customer answers on
    migrated production contains such a word."""
    for account_id, entries in CUSTOMER.items():
        calls = [(e["method"], e["path"], e.get("send")) for e in entries]
        assert _leaks(prod, int(account_id), calls) == []


# -- the old data still serves --------------------------------------------------


# Zone health is read through the command on production (test_history_finance.py; see
# the note above conftest.prod_copy).
@harness.cases("group", sorted(g for g in LEGACY["routes"] if g != "zones"))
def test_admin_routes_still_answer_on_production(prod, group):
    """0008: "Every existing route and command keeps working": each existing /v1/admin
    GET route answers on migrated production with the status it had before (200, or the
    same 400/404 for the deliberately bad requests; February has no reconciliation run
    because "the upgrade imports nothing", 0014). Values are checked elsewhere."""
    problems = []
    for entry in LEGACY["routes"][group]:
        status, body = prod.admin_raw("GET", entry["path"])
        if status != entry["status"]:
            problems.append(f"GET /v1{entry['path']}: status {status}, was {entry['status']}")
        elif entry["path"].endswith("/expected"):
            pass  # a CSV file
        elif status == 200 and not (isinstance(body, dict) and "data" in body):
            problems.append(f"GET /v1{entry['path']}: no 'data' envelope")
    assert not problems, "\n  ".join(problems[:25])


def test_running_jobs_are_aws_jobs_and_the_books_balance(prod):
    """0011: "Jobs that were still running on 1 March were started by the control plane,
    not by hand, and are AWS jobs like any other." Per provider the quota in use, the
    running jobs and the provider's live GPUs agree."""
    running = prod.jobs(status="running")
    assert running and {job.get("provider") for job in running} == {"aws"}
    prod.assert_books_balance()
