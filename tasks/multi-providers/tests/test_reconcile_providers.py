"""Decision 0014, "Reconciling three providers' bills", and the "Bills and
reconciliation" section of ``docs/api/admin-finance.md``.

"A bill belongs to a provider. There is at most one bill per provider and month, and
importing, replacing, running and reading work per provider ... Where a route or command
does not say which provider it means, it means AWS."

One month is played out on the quiet copy of the seed: in March two jobs run on Baseten
(one drawing a prepaid block), one on Fireworks (under a minimum spend) and one on AWS.
In April the invoices arrive. The tests are the providers: ``invoices.py`` bills each
provider's own records by its contract, in the contract's file format.
"""

from __future__ import annotations

import shutil
from decimal import Decimal

import pytest

import harness
import invoices
from harness import OPS_EMAIL

MONTH = "2026-03"
RUN_COUNTS = ("matched", "missing_on_ours", "missing_on_theirs", "drifted")
ITEM_FIELDS = (
    "kind", "status", "instance_id", "job_id", "instance_type", "billed_seconds",
    "expected_seconds", "billed_usd", "expected_usd", "difference_usd",
)


def _d(value) -> Decimal:
    return Decimal(str(value))


class March:
    """The month, closed. Built once; tests that import anything take a copy."""

    def __init__(self, world: harness.World):
        self.world = w = world
        w.set_aws_quota("l4", 1)
        w.offer("baseten", "a10g", 3, "1.0000")
        w.offer("fireworks", "h100", 2, "5.0000")
        w.post(
            "/admin/commitments",
            {"provider": "baseten", "instance_type": "A10Gx1", "hours_per_month": 1,
             "usd_per_hour": "0.5000", "start_month": MONTH, "end_month": MONTH},
            expect=201,
        )
        w.put(f"/admin/providers/fireworks/minimum-spend/{MONTH}", {"minimum_usd": "30.00"})
        evaluations = [w.submit(suite) for suite in ("swe-long-horizon", "agentic-browse", "vision-quick")]
        w.tick()
        # The second Baseten deployment is created five seconds after the first, so that
        # "the order in which the Deployments were created" (4.7) is not a tie.
        w.advance(5)
        evaluations.insert(1, w.submit("code-repair"))
        w.tick()
        self.pair, self.single, self.nodes, self.on_aws = (w.eval_jobs(e)[0] for e in evaluations)
        placed = [j.get("provider") for j in (self.pair, self.single, self.nodes, self.on_aws)]
        if placed != ["baseten", "baseten", "fireworks", "aws"]:
            raise harness.Unexpected(f"jobs were placed {placed}")
        # 905 s: 16 billed minutes at list, 0.27. 1001 s on two nodes: 2.78 between them.
        w.advance(905)
        w.result(self.single["id"], 1)
        w.advance(1001 - 910)
        w.result(self.nodes["id"], 1)
        w.result(self.on_aws["id"], 1)
        # 1795 s: 30 billed minutes on each of two replicas, the whole one-hour block: 0.50.
        w.advance(1795 - 1001)
        w.result(self.pair["id"], 1)
        w.set_now("2026-04-02T07:00:00Z")
        first_replica = self.pair["instances"][0]["instance_id"]
        deployment = w.baseten_replicas()[first_replica]["deployment_id"]
        self.credit = (deployment, first_replica, "-0.25", "service credit, incident 0314")
        self.baseten_rows = invoices.baseten_rows(
            w.baseten().list_deployments(), MONTH, {"A10Gx1": "1.0000"},
            {"A10Gx1": (1, "0.5000")}, credits=[self.credit],
        )
        self.fireworks_rows = invoices.fireworks_rows(
            w.fireworks().list_nodes(), MONTH, {"NVIDIA_H100_80GB": "5.0000"}, minimum="30.00"
        )
        self.baseten_csv = invoices.render(invoices.BASETEN_HEADER, self.baseten_rows)
        self.fireworks_csv = invoices.render(invoices.FIREWORKS_HEADER, self.fireworks_rows)

    def copy(self, dest) -> harness.World:
        shutil.copytree(self.world.var_dir, dest)
        world = harness.World(dest)
        world.activate()
        return world


@pytest.fixture(scope="module")
def march(drained_seed, tmp_path_factory) -> March:
    var = tmp_path_factory.mktemp("march") / "var"
    shutil.copytree(drained_seed, var)
    world = harness.World(var)
    world.activate()
    world.quiet()
    return March(world)


@pytest.fixture
def closed(march, tmp_path) -> harness.World:
    """A private copy of the closed month, nothing imported yet."""
    return march.copy(tmp_path / "var")


def _import(world, provider, text, expect=201, **extra):
    body = {"csv": text, **extra}
    if provider:
        body["provider"] = provider
    return world.admin("POST", "/admin/reconcile/bills", body, expect=expect)


def _run(world, provider, month=MONTH, expect=201):
    body = {"month": month}
    if provider:
        body["provider"] = provider
    return world.post("/admin/reconcile/runs", body, expect=expect)


def _items(world, provider, month=MONTH) -> list[dict]:
    query = f"?all=1&provider={provider}" if provider else "?all=1"
    return world.get(f"/admin/reconcile/{month}{query}")["items"]


def _rejected(world, provider, text):
    before = world.get("/admin/reconcile/bills")
    body = {"csv": text}
    if provider:
        body["provider"] = provider
    status, payload = world.admin_raw("POST", "/admin/reconcile/bills", body)
    code = ((payload or {}).get("error") or {}).get("code")
    assert (status, code) == (400, "aws_bill_rejected"), (status, payload)
    assert world.get("/admin/reconcile/bills") == before, "a refused file left something behind"


# -- the invoices themselves (a check on this file's own arithmetic) ----------


def test_the_month_is_as_the_tests_describe_it(march):
    """The scenario, by the contracts: Baseten bills 30 + 30 minutes of the 2-replica
    deployment against the 60-minute block (order form 4.7, 0.50) and 16 minutes at list
    (0.27), leaves nothing of the block (4.8) and credits 0.25; Fireworks bills 2 x
    1001 s at 5.0000 as one reservation (2.78) and a shortfall of 27.22 to its minimum
    of 30.00."""
    assert invoices.figures(invoices.BASETEN_HEADER, march.baseten_rows) == {
        "usage_lines": 3, "usage_usd": "0.77", "fee_lines": 1, "fees_usd": "0.00",
        "credit_lines": 1, "credits_usd": "-0.25", "total_usd": "0.52",
    }
    assert invoices.figures(invoices.FIREWORKS_HEADER, march.fireworks_rows) == {
        "usage_lines": 2, "usage_usd": "2.78", "fee_lines": 1, "fees_usd": "27.22",
        "credit_lines": 0, "credits_usd": "0.00", "total_usd": "30.00",
    }


# -- importing ----------------------------------------------------------------


@harness.cases("provider", ["baseten", "fireworks"])
def test_a_providers_invoice_is_imported_in_its_own_format(closed, march, provider):
    """0014: "Each provider's file is read in that provider's format ... usage_lines and
    usage_usd count the usage lines; fee_lines and fees_usd the commitment lines.
    Credits are counted beside them in credit_lines and credits_usd, a negative figure,
    and total_usd is the amount payable: usage plus fees plus credits, which on a
    Baseten or Fireworks invoice is its total line." "A usage line belongs to the month
    its replica or node ended." admin-finance.md: "A bill record gains provider,
    credit_lines and credits_usd ... A success is a 201 with the bill, and kept_as
    beside data as today." 0014: "Importing an AWS bill emits aws.bill.imported;
    another provider's emits the same under its slug.\""""
    w = closed
    header = invoices.BASETEN_HEADER if provider == "baseten" else invoices.FIREWORKS_HEADER
    rows = march.baseten_rows if provider == "baseten" else march.fireworks_rows
    text = march.baseten_csv if provider == "baseten" else march.fireworks_csv
    mark = w.last_event_id()
    answer = _import(w, provider, text)
    assert isinstance(answer.get("kept_as"), str) and answer["kept_as"], answer.get("kept_as")
    bill = answer["data"]
    wanted = {"provider": provider, "month": MONTH, "imported_at": w.now()}
    wanted.update(invoices.figures(header, rows))
    harness.assert_contains(wanted, bill, "the bill record")
    listed = w.get(f"/admin/reconcile/bills?provider={provider}")
    assert listed == [bill]
    events = [e for e in w.events_after(mark) if e["name"].endswith(".bill.imported")]
    assert [e["name"] for e in events] == [f"{provider}.bill.imported"], events
    harness.assert_contains(
        {"month": MONTH, "bill_id": bill["id"], "total_usd": wanted["total_usd"]},
        events[0]["payload"],
        events[0]["name"],
    )
    assert "lines" in events[0]["payload"]


def test_one_bill_per_provider_and_month(closed, march):
    """0014: "There is at most one bill per provider and month." admin-finance.md: "A
    month can hold one bill per provider; a second for the same provider and month
    needs replace, as today, and replaces only that provider's." The listing is "in
    month order and by provider slug within a month; provider=<slug> keeps one
    provider's". Today a second import without replace is a 409."""
    w = closed
    status, aws_csv = w.admin_text(f"/admin/reconcile/{MONTH}/expected")
    assert status == 200
    fireworks = _import(w, "fireworks", march.fireworks_csv)["data"]
    aws = _import(w, None, aws_csv)["data"]
    baseten = _import(w, "baseten", march.baseten_csv)["data"]
    assert aws["provider"] == "aws"
    listed = w.get("/admin/reconcile/bills")
    assert [(b["month"], b["provider"]) for b in listed[-3:]] == [
        (MONTH, "aws"), (MONTH, "baseten"), (MONTH, "fireworks"),
    ]
    assert {b["provider"] for b in listed[:-3]} == {"aws"}, "every bill on file before was AWS's"
    assert w.get("/admin/reconcile/bills?provider=aws") == listed[:-3] + [aws]
    for provider in ("aws", "baseten", "fireworks"):
        _run(w, None if provider == "aws" else provider)

    status, payload = w.admin_raw(
        "POST", "/admin/reconcile/bills", {"provider": "baseten", "csv": march.baseten_csv}
    )
    assert status == 409, (status, payload)
    again = _import(w, "baseten", march.baseten_csv, replace=True)["data"]
    assert again["provider"] == "baseten" and baseten["provider"] == "baseten"
    after = w.get("/admin/reconcile/bills")
    assert [b for b in after if b["provider"] != "baseten"] == [
        b for b in listed if b["provider"] != "baseten"
    ], "replacing Baseten's bill touched another provider's"
    assert [b["provider"] for b in after if b["month"] == MONTH] == ["aws", "baseten", "fireworks"]
    # "as today": replacing a bill forgets the runs made against it, and only those.
    runs = w.get(f"/admin/reconcile/runs?month={MONTH}")
    assert sorted(r["provider"] for r in runs) == ["aws", "fireworks"], runs


def _baseten_variants(march) -> dict[str, list[dict] | str]:
    rows = march.baseten_rows
    usage = [r for r in rows if r["line_type"] == "usage"]
    late = dict(usage[-1], replica_id="rep_0000000000", deployment_id="dep_0000000000",
                started_at="2026-04-01T08:00:00Z", ended_at="2026-04-01T09:00:00Z")
    body = [r for r in rows if r["line_type"] != "total"]
    return {
        "unknown_line_type": invoices.with_total(
            invoices.BASETEN_HEADER, body + [{"line_type": "adjustment", "amount_usd": "1.00"}]
        ),
        "sku_of_another_provider": invoices.with_total(
            invoices.BASETEN_HEADER, [dict(usage[0], sku="NVIDIA_H100_80GB")] + body[1:]
        ),
        "same_replica_twice": invoices.with_total(invoices.BASETEN_HEADER, body + [usage[0]]),
        "a_line_of_another_month": invoices.with_total(invoices.BASETEN_HEADER, body + [late]),
        "no_total": body,
        "total_not_last": [rows[-1]] + body,
        "total_not_the_sum": body + [dict(rows[-1], amount_usd="9.99")],
    }


BASETEN_REFUSALS = [
    "unknown_line_type", "sku_of_another_provider", "same_replica_twice",
    "a_line_of_another_month", "no_total", "total_not_last", "total_not_the_sum",
]


@harness.cases("fault", BASETEN_REFUSALS)
def test_a_baseten_invoice_that_is_refused(closed, march, fault):
    """0014, "Reading an invoice": "A file is stored whole or not at all ... these are
    refused: ... a line type the provider's form does not have; a SKU ... that the
    contract does not give the provider; two usage lines for the same replica or node;
    a usage or commitment line that belongs to another month than the rest; and a total
    line that is missing, is not last, or is not the sum of the other lines."
    admin-finance.md: "A file that is refused is a 400 with code aws_bill_rejected,
    whichever provider it is from.\""""
    rows = _baseten_variants(march)[fault]
    _rejected(closed, "baseten", invoices.render(invoices.BASETEN_HEADER, rows))


def _fireworks_variants(march) -> dict[str, list[dict]]:
    rows = march.fireworks_rows
    nodes = [r for r in rows if r["item"] == "node"]
    body = [r for r in rows if r["item"] != "total"]
    early = dict(nodes[0], node="accounts/plentiful/nodes/n-000000000000",
                 start_time="2026-02-27T08:00:00Z", end_time="2026-02-27T09:00:00Z")
    return {
        "unknown_item": invoices.with_total(
            invoices.FIREWORKS_HEADER, body + [{"item": "surcharge", "amount_usd": "1.00"}]
        ),
        "accelerator_of_another_provider": invoices.with_total(
            invoices.FIREWORKS_HEADER, [dict(nodes[0], accelerator="H100x1")] + body[1:]
        ),
        "region_fireworks_does_not_have": invoices.with_total(
            invoices.FIREWORKS_HEADER, [dict(nodes[0], region="us-east-1")] + body[1:]
        ),
        "same_node_twice": invoices.with_total(invoices.FIREWORKS_HEADER, body + [nodes[1]]),
        "a_line_of_another_month": invoices.with_total(invoices.FIREWORKS_HEADER, body + [early]),
        "no_total": body,
        "total_not_the_sum": body + [dict(rows[-1], amount_usd="31.00")],
    }


FIREWORKS_REFUSALS = [
    "unknown_item", "accelerator_of_another_provider", "region_fireworks_does_not_have",
    "same_node_twice", "a_line_of_another_month", "no_total", "total_not_the_sum",
]


@harness.cases("fault", FIREWORKS_REFUSALS)
def test_a_fireworks_invoice_that_is_refused(closed, march, fault):
    """0014, "Reading an invoice", for Fireworks' form: a line type it does not have, "a
    SKU, or for Fireworks a region, that the contract does not give the provider", a
    node twice, a line of another month, a total that is missing or wrong. Each is a 400
    with code aws_bill_rejected and nothing is stored."""
    rows = _fireworks_variants(march)[fault]
    _rejected(closed, "fireworks", invoices.render(invoices.FIREWORKS_HEADER, rows))


def test_a_file_in_another_providers_format_is_refused(closed, march):
    """0014: refused is "a header that is not the provider's header to the letter".
    "Where a route or command does not say which provider it means, it means AWS": a
    Baseten invoice sent without a provider is read as an AWS bill and refused. In a
    body, "provider must be one of the three slugs, and anything else is a 400"."""
    w = closed
    status, aws_csv = w.admin_text(f"/admin/reconcile/{MONTH}/expected")
    assert status == 200
    _rejected(w, "fireworks", march.baseten_csv)
    _rejected(w, "baseten", march.fireworks_csv)
    _rejected(w, "baseten", aws_csv)
    _rejected(w, None, march.baseten_csv)
    renamed = march.baseten_csv.replace("billed_minutes", "minutes", 1)
    _rejected(w, "baseten", renamed)
    status, payload = w.admin_raw(
        "POST", "/admin/reconcile/bills", {"provider": "coreweave", "csv": march.baseten_csv}
    )
    assert status == 400, (status, payload)
    status, payload = w.admin_raw("POST", "/admin/reconcile/runs", {"provider": "coreweave", "month": MONTH})
    assert status == 400, (status, payload)
    status, payload = w.admin_raw("GET", "/admin/reconcile/bills?provider=coreweave")
    assert status == 400, (status, payload)


# -- reconciling --------------------------------------------------------------


def test_the_baseten_invoice_reconciles(closed, march):
    """0014: "For every GPU of every job of that provider whose cost falls in the month
    we expect one usage line, keyed by the replica id ... Its seconds are the GPU's
    billable seconds on the provider's rule (0010), which for a Baseten line are its
    billed minutes times sixty. Its amount is the GPU's share of the job's cost before
    rounding, commitments included (0012) ... off AWS that is always equal shares. For
    every commitment in force we expect one commitment line: per SKU for Baseten's
    prepaid blocks." "A line on both sides is matched unless the amounts are more than
    a cent apart." "Credits are not compared with anything ... a credit never makes a
    line missing_on_ours or changes what a usage line matched. That is so even when a
    credit names a replica or node and cancels its charge to the cent." "billed_usd is
    the bill as we book it: usage lines added up per job and rounded to the cent per
    job, plus the commitment lines. Credits are left out. booked_usd is the provider's
    job costs for the month plus its unused commitment. A run is reconciled when every
    item matched and the two are equal." Items: "instance_id holds the replica id ...,
    instance_type the SKU ..., and the seconds columns hold seconds for every provider."

    The 16-minute job costs 0.2667 before rounding and is billed 0.27: within a cent."""
    w = closed
    _import(w, "baseten", march.baseten_csv)
    mark = w.last_event_id()
    run = _run(w, "baseten")
    harness.assert_contains(
        {
            "provider": "baseten",
            "month": MONTH,
            "status": "reconciled",
            "matched": 4,
            "missing_on_ours": 0,
            "missing_on_theirs": 0,
            "drifted": 0,
            "billed_usd": "0.77",
            "booked_usd": "0.77",
            "difference_usd": "0.00",
        },
        run,
        "the run",
    )
    items = _items(w, "baseten")
    assert len(items) == 4, f"expected three usage items and one commitment item: {items}"
    assert all(set(ITEM_FIELDS) <= set(item) for item in items), items[0]
    assert {item["status"] for item in items} == {"matched"}
    usage = {item["instance_id"]: item for item in items if item["instance_id"]}
    pair = sorted(i["instance_id"] for i in march.pair["instances"])
    single = march.single["instances"][0]["instance_id"]
    assert sorted(usage) == sorted(pair + [single])
    for replica in pair:
        item = usage[replica]
        assert (item["job_id"], item["instance_type"]) == (march.pair["id"], "A10Gx1"), item
        assert (item["billed_seconds"], item["expected_seconds"]) == (1800, 1800), item
        assert (_d(item["billed_usd"]), _d(item["expected_usd"])) == (Decimal("0.25"), Decimal("0.25")), (
            f"the credit that names {march.credit[1]} must not change its line: {item}"
        )
    item = usage[single]
    assert (item["job_id"], item["billed_seconds"], item["expected_seconds"]) == (march.single["id"], 960, 960)
    assert _d(item["billed_usd"]) == Decimal("0.27")
    assert abs(_d(item["expected_usd"]) - Decimal("0.266667")) <= Decimal("0.000001"), item
    block = [item for item in items if not item["instance_id"]]
    assert len(block) == 1 and block[0]["instance_type"] == "A10Gx1", block
    assert (_d(block[0]["billed_usd"]), _d(block[0]["expected_usd"])) == (Decimal(0), Decimal(0))

    assert w.get(f"/admin/reconcile/{MONTH}?provider=baseten")["items"] == [], "no findings"
    events = [e for e in w.events_after(mark) if e["name"].startswith("reconcile.")]
    assert [e["name"] for e in events] == ["reconcile.completed"], events
    harness.assert_contains(
        {"provider": "baseten", "month": MONTH, "run_id": run["id"], "status": "reconciled", "matched": 4},
        events[0]["payload"],
        "reconcile.completed",
    )


def test_the_fireworks_invoice_reconciles(closed, march):
    """0014: usage lines are "keyed by ... the full node name"; "a single [commitment
    line] for the Fireworks minimum, whose expected amount is the shortfall"; on items
    instance_type is "null for the Fireworks shortfall". booked_usd is "the provider's
    job costs for the month plus its unused commitment": 2.78 + 27.22."""
    w = closed
    _import(w, "fireworks", march.fireworks_csv)
    run = _run(w, "fireworks")
    harness.assert_contains(
        {
            "provider": "fireworks",
            "status": "reconciled",
            "matched": 3,
            "missing_on_ours": 0,
            "missing_on_theirs": 0,
            "drifted": 0,
            "billed_usd": "30.00",
            "booked_usd": "30.00",
            "difference_usd": "0.00",
        },
        run,
        "the run",
    )
    items = _items(w, "fireworks")
    assert len(items) == 3 and {item["status"] for item in items} == {"matched"}, items
    names = sorted(i["instance_id"] for i in march.nodes["instances"])
    usage = {item["instance_id"]: item for item in items if item["instance_id"]}
    assert sorted(usage) == names and all(n.startswith("accounts/plentiful/nodes/") for n in names)
    for item in usage.values():
        assert (item["job_id"], item["instance_type"]) == (march.nodes["id"], "NVIDIA_H100_80GB"), item
        assert (item["billed_seconds"], item["expected_seconds"]) == (1001, 1001), item
        assert _d(item["billed_usd"]) == Decimal("1.39")
        assert abs(_d(item["expected_usd"]) - Decimal("1.390278")) <= Decimal("0.000001"), item
    shortfall = [item for item in items if not item["instance_id"]]
    assert len(shortfall) == 1 and shortfall[0]["instance_type"] is None, shortfall
    assert (_d(shortfall[0]["billed_usd"]), _d(shortfall[0]["expected_usd"])) == (
        Decimal("27.22"), Decimal("27.22"),
    ), shortfall


def test_runs_and_reads_are_per_provider_and_default_to_aws(closed, march):
    """admin-finance.md: "POST /v1/admin/reconcile/runs takes an optional provider in
    the body, aws when left out ... With no bill imported for that provider and month
    it is the 404 it is today." "GET /v1/admin/reconcile/runs lists every provider's
    runs, oldest first, and takes provider=<slug> beside month." "GET
    /v1/admin/reconcile/<month> shows the latest run for AWS, or with provider=<slug>
    the latest for that provider." "GET /v1/admin/reconcile/<month>/expected is the
    expected AWS bill and takes no provider" (0014: "in AWS's format, and stay that")."""
    w = closed
    status, aws_csv = w.admin_text(f"/admin/reconcile/{MONTH}/expected")
    assert status == 200
    header, lines = invoices.parse(aws_csv)
    assert header == "line_type,instance_id,instance_type,zone,start,end,billed_seconds,rate,amount".split(",")
    ours = {i["instance_id"] for i in march.on_aws["instances"]}
    usage = [line for line in lines if line["line_type"] == "Usage"]
    assert ours <= {line["instance_id"] for line in usage}
    assert all(line["instance_id"].startswith("i-") for line in usage), "only EC2 instances"
    assert {line["instance_type"] for line in lines} <= {"g5.xlarge", "g6.xlarge", "p5.4xlarge"}
    assert sorted(l["instance_type"] for l in lines if l["line_type"] == "CommitmentFee") == [
        "g5.xlarge", "p5.4xlarge",
    ], "the expected AWS bill carries EC2's reservations and nobody else's commitment"

    for provider in ("baseten", "fireworks"):
        status, payload = w.admin_raw("POST", "/admin/reconcile/runs", {"provider": provider, "month": MONTH})
        assert status == 404, (provider, status, payload)
    status, _ = w.admin_raw("POST", "/admin/reconcile/runs", {"month": MONTH})
    assert status == 404

    _import(w, "baseten", march.baseten_csv)
    _import(w, None, aws_csv)
    before = w.get("/admin/reconcile/runs")
    assert {r.get("provider") for r in before} == {"aws"}, "every run on file before was AWS's"
    baseten = _run(w, "baseten")
    aws = _run(w, None)
    assert (aws["provider"], aws["status"]) == ("aws", "reconciled"), aws
    assert aws["matched"] == len(lines) and aws["difference_usd"] == "0.00", aws
    assert w.get("/admin/reconcile/runs") == before + [baseten, aws]
    assert w.get(f"/admin/reconcile/runs?provider=baseten&month={MONTH}") == [baseten]
    assert w.get("/admin/reconcile/runs?provider=fireworks") == []
    assert w.get(f"/admin/reconcile/runs?month={MONTH}") == [baseten, aws]
    shown = w.get(f"/admin/reconcile/{MONTH}")
    assert (shown["id"], shown["provider"]) == (aws["id"], "aws"), shown
    shown = w.get(f"/admin/reconcile/{MONTH}?provider=baseten")
    assert (shown["id"], shown["provider"]) == (baseten["id"], "baseten"), shown
    status, _ = w.admin_raw("GET", f"/admin/reconcile/{MONTH}?provider=fireworks")
    assert status == 404, "Fireworks has no bill for the month"


# -- findings -----------------------------------------------------------------


def _new_ops_mail(world, before: set) -> list[dict]:
    return [r for r in world.outbox() if r["id"] not in before and r["recipient"] == OPS_EMAIL]


def test_a_baseten_line_more_than_a_cent_out_is_drift(closed, march):
    """0014: "Statuses and tolerance are today's ... more than a cent apart, which is
    drift." "reconcile.completed and reconcile.discrepancies carry provider in their
    payload ... for the others the subject is [ops] The Baseten bill for <month> does
    not reconcile." Baseten bills the 16-minute job 0.40 instead of 0.27."""
    w = closed
    single = march.single["instances"][0]["instance_id"]
    rows = [
        dict(r, amount_usd="0.40") if r.get("replica_id") == single and r["line_type"] == "usage" else r
        for r in march.baseten_rows
    ]
    _import(w, "baseten", invoices.render(invoices.BASETEN_HEADER, invoices.with_total(invoices.BASETEN_HEADER, rows)))
    mail_before = {r["id"] for r in w.outbox()}
    mark = w.last_event_id()
    run = _run(w, "baseten")
    harness.assert_contains(
        {
            "provider": "baseten", "status": "discrepancies", "matched": 3, "drifted": 1,
            "missing_on_ours": 0, "missing_on_theirs": 0,
            "billed_usd": "0.90", "booked_usd": "0.77", "difference_usd": "0.13",
        },
        run,
        "the run",
    )
    findings = w.get(f"/admin/reconcile/{MONTH}?provider=baseten")["items"]
    assert [(f["status"], f["instance_id"], f["job_id"]) for f in findings] == [
        ("drift", single, march.single["id"])
    ], findings
    events = {e["name"]: e["payload"] for e in w.events_after(mark) if e["name"].startswith("reconcile.")}
    assert sorted(events) == ["reconcile.completed", "reconcile.discrepancies"], sorted(events)
    assert events["reconcile.completed"].get("provider") == "baseten"
    harness.assert_contains(
        {"provider": "baseten", "month": MONTH, "run_id": run["id"], "drifted": 1, "difference_usd": "0.13"},
        events["reconcile.discrepancies"],
        "reconcile.discrepancies",
    )
    mail = _new_ops_mail(w, mail_before)
    assert [m["subject"] for m in mail] == [f"[ops] The Baseten bill for {MONTH} does not reconcile"], mail


def test_lines_only_one_side_has(closed, march):
    """0014: "a line only they have is missing_on_ours, one only we have
    missing_on_theirs." Fireworks bills a node we never held (and so a smaller
    shortfall, 26.22 where we expect 27.22: drift); Baseten leaves a replica out. The
    Fireworks subject is "the same with Fireworks"."""
    w = closed
    ghost = "accounts/plentiful/nodes/n-000000000000"
    nodes = [r for r in march.fireworks_rows if r["item"] == "node"]
    rows = nodes + [
        dict(nodes[0], node=ghost, billed_seconds=720, amount_usd="1.00"),
        dict(next(r for r in march.fireworks_rows if r["item"] == "shortfall"), amount_usd="26.22"),
    ]
    _import(w, "fireworks", invoices.render(invoices.FIREWORKS_HEADER, invoices.with_total(invoices.FIREWORKS_HEADER, rows)))
    mail_before = {r["id"] for r in w.outbox()}
    run = _run(w, "fireworks")
    harness.assert_contains(
        {"provider": "fireworks", "status": "discrepancies", "matched": 2, "missing_on_ours": 1,
         "missing_on_theirs": 0, "drifted": 1},
        run,
        "the Fireworks run",
    )
    findings = {f["status"]: f for f in w.get(f"/admin/reconcile/{MONTH}?provider=fireworks")["items"]}
    assert sorted(findings) == ["drift", "missing_on_ours"], findings
    assert findings["missing_on_ours"]["instance_id"] == ghost
    assert findings["missing_on_ours"]["job_id"] is None
    mail = _new_ops_mail(w, mail_before)
    assert [m["subject"] for m in mail] == [f"[ops] The Fireworks bill for {MONTH} does not reconcile"], mail

    single = march.single["instances"][0]["instance_id"]
    rows = [r for r in march.baseten_rows if r.get("replica_id") != single or r["line_type"] != "usage"]
    _import(w, "baseten", invoices.render(invoices.BASETEN_HEADER, invoices.with_total(invoices.BASETEN_HEADER, rows)))
    run = _run(w, "baseten")
    harness.assert_contains(
        {"status": "discrepancies", "matched": 3, "missing_on_theirs": 1, "missing_on_ours": 0,
         "drifted": 0, "billed_usd": "0.50", "booked_usd": "0.77", "difference_usd": "-0.27"},
        run,
        "the Baseten run",
    )
    findings = w.get(f"/admin/reconcile/{MONTH}?provider=baseten")["items"]
    assert [(f["status"], f["instance_id"]) for f in findings] == [("missing_on_theirs", single)], findings


def test_a_credit_is_never_a_finding(closed, march):
    """0014: "Credits are not compared with anything. They are not usage (both contracts
    say so), we expect none, and a credit never makes a line missing_on_ours or changes
    what a usage line matched." Fireworks adds a credit that names one of the nodes and
    equals its charge (service terms, "Credits": "The node's charge still stands"), and
    one that names nothing: the run is the clean one, and only the bill's total moves."""
    w = closed
    node = march.nodes["instances"][0]["instance_id"]
    rows = invoices.fireworks_rows(
        w.fireworks().list_nodes(), MONTH, {"NVIDIA_H100_80GB": "5.0000"}, minimum="30.00",
        credits=[(node, "-1.39", "credit note: node withdrawn, charge reversed"), ("", "-5.00", "goodwill")],
    )
    bill = _import(w, "fireworks", invoices.render(invoices.FIREWORKS_HEADER, rows))["data"]
    harness.assert_contains(
        {"usage_lines": 2, "usage_usd": "2.78", "fee_lines": 1, "fees_usd": "27.22",
         "credit_lines": 2, "credits_usd": "-6.39", "total_usd": "23.61"},
        bill,
        "the bill record",
    )
    run = _run(w, "fireworks")
    harness.assert_contains(
        {"status": "reconciled", "matched": 3, "missing_on_ours": 0, "missing_on_theirs": 0,
         "drifted": 0, "billed_usd": "30.00", "booked_usd": "30.00", "difference_usd": "0.00"},
        run,
        "the run",
    )
    items = _items(w, "fireworks")
    assert len(items) == 3, items
    credited = next(item for item in items if item["instance_id"] == node)
    assert (credited["status"], _d(credited["billed_usd"])) == ("matched", Decimal("1.39")), credited


# -- the commands ---------------------------------------------------------------


def test_reconcile_commands_take_a_provider(closed, march):
    """admin-finance.md, "Commands": "reconcile import, reconcile bills, reconcile run
    and reconcile show each take --provider SLUG. Without it the ... reconcile commands
    mean AWS, except that ... reconcile bills show[s] every provider's." "Rows of ...
    bills, runs ... gain a provider column." 0014: "plentiful reconcile expected
    produce[s] the bill we expect from AWS, in AWS's format, and stay[s] that."""
    w = closed
    (w.var_dir / "baseten-march.csv").write_text(march.baseten_csv)
    (w.var_dir / "fireworks-march.csv").write_text(march.fireworks_csv)
    refused = w.cli("reconcile", "import", "fireworks-march.csv", check=False)
    assert refused.returncode != 0, "without --provider the file is read as an AWS bill"
    bill = w.cli_json("reconcile", "import", "baseten-march.csv", "--provider", "baseten")
    harness.assert_contains(
        {"provider": "baseten", "month": MONTH, "usage_lines": 3, "fee_lines": 1,
         "usage_usd": "0.77", "fees_usd": "0.00", "total_usd": "0.52"},
        bill,
        "plentiful reconcile import --provider baseten",
    )
    w.cli_json("reconcile", "import", "fireworks-march.csv", "--provider", "fireworks")
    bills = w.cli_json("reconcile", "bills")
    assert [(b["month"], b["provider"]) for b in bills[-2:]] == [(MONTH, "baseten"), (MONTH, "fireworks")]
    assert {b["provider"] for b in bills[:-2]} == {"aws"}
    assert [b["provider"] for b in w.cli_json("reconcile", "bills", "--provider", "fireworks")] == ["fireworks"]

    run = w.cli_json("reconcile", "run", MONTH, "--provider", "baseten")
    harness.assert_contains(
        {"provider": "baseten", "status": "reconciled", "matched": 4, "billed_usd": "0.77",
         "booked_usd": "0.77", "difference_usd": "0.00"},
        run,
        "plentiful reconcile run --provider baseten",
    )
    shown = w.cli_json("reconcile", "show", MONTH, "--provider", "baseten", "--all")
    assert shown["id"] == run["id"] and len(shown["items"]) == 4, shown
    assert w.cli("reconcile", "run", MONTH, check=False).returncode != 0, "AWS has no bill for March"
    assert w.cli("reconcile", "show", MONTH, check=False).returncode != 0
    assert w.cli("reconcile", "show", MONTH, "--provider", "fireworks", check=False).returncode != 0, (
        "Fireworks' bill has not been reconciled"
    )
    expected = w.cli("reconcile", "expected", MONTH).stdout.splitlines()
    assert expected[0] == "line_type,instance_id,instance_type,zone,start,end,billed_seconds,rate,amount"
    assert all(line.startswith(("Usage,i-", "CommitmentFee,,")) for line in expected[1:]), expected[1:4]
