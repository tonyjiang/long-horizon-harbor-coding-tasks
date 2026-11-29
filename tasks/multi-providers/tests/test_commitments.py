"""Decision 0012, "Commitments with three providers", and the "Commitments", "Minimum
spend" and "Cost and margin" sections of ``docs/api/admin-finance.md``.

Reserved hours belong to a provider and a SKU (AWS's reservations, Baseten's prepaid
blocks); Fireworks has a minimum spend instead. What is left unused shows per provider,
per SKU and in total.

Tests start from the quiet copy of the seeded data (2 March 2026, nothing running).
There AWS holds its two reservations (g5.xlarge at 0.6540, p5.4xlarge at 4.4720) and
the other providers have nothing: 0012, "A freshly seeded database gets none of this".
"""

from __future__ import annotations

import csv
import io
from decimal import Decimal

import harness
from harness import cents

BLOCK_KEYS = {"commitment_id", "instance_type", "hours_per_month", "start_month", "end_month"}


def _d(value) -> Decimal:
    return Decimal(str(value))


def _buy(world, provider, sku, hours, price, first, last, expect=201, **extra):
    body = {
        "instance_type": sku,
        "hours_per_month": hours,
        "usd_per_hour": price,
        "start_month": first,
        "end_month": last,
        **extra,
    }
    if provider is not None:
        body["provider"] = provider
    return world.post("/admin/commitments", body, expect=expect)


def _costed(world, evaluation_id) -> dict[int, dict]:
    data = world.get(f"/admin/costs/evaluations/{evaluation_id}")
    return {row["job_id"]: row for row in data["jobs_costed"]}


def _row(rows, key, value):
    return next((row for row in rows if row.get(key) == value), None)


def _error(world, method, path, body, status):
    got, payload = world.admin_raw(method, path, body)
    assert got == status, f"{method} /v1{path} {body} answered {got}, expected {status}: {payload}"
    error = (payload or {}).get("error")
    assert isinstance(error, dict) and error.get("code") and error.get("message"), (
        f"{method} /v1{path} did not use the error envelope: {payload}"
    )


# -- whose commitment ---------------------------------------------------------


def test_existing_commitments_are_aws(world):
    """0012: "Every commitment in the database today is AWS's." admin-finance.md: "A
    commitment gains provider"; "GET /v1/admin/commitments lists every provider's and
    also takes provider=<slug> beside the filters it has"; utilisation has "each row
    with provider added"; in a query string "provider must be one of the three slugs,
    and anything else is a 400"."""
    listed = world.get("/admin/commitments")
    assert [(c.get("provider"), c["instance_type"]) for c in listed] == [
        ("aws", "g5.xlarge"),
        ("aws", "p5.4xlarge"),
    ], listed
    assert world.get("/admin/commitments?provider=aws") == listed
    assert world.get("/admin/commitments?provider=baseten") == []
    assert world.get("/admin/commitments?provider=aws&instance_type=p5.4xlarge") == listed[1:]
    _error(world, "GET", "/admin/commitments?provider=coreweave", None, 400)
    rows = world.get("/admin/commitments/utilisation")
    assert rows and {row.get("provider") for row in rows} == {"aws"}, rows[:2]


def test_buying_and_ending_a_baseten_block(quiet_world):
    """admin-finance.md: "POST /v1/admin/commitments takes an optional provider in the
    body ... A success is a 201 with the commitment"; "POST
    /v1/admin/commitments/<id>/end works on any provider's commitment." 0012: "A Baseten
    one emits the same two [events] under its slug, with the same payload keys.\""""
    w = quiet_world
    mark = w.last_event_id()
    block = _buy(w, "baseten", "A10Gx1", 150, "0.6000", "2026-03", "2026-12")
    harness.assert_contains(
        {
            "provider": "baseten",
            "instance_type": "A10Gx1",
            "hours_per_month": 150,
            "usd_per_hour": "0.6000",
            "start_month": "2026-03",
            "end_month": "2026-12",
            "note": "",
            "created_at": w.now(),
        },
        block,
        "the commitment",
    )
    assert isinstance(block.get("id"), int)
    everyone = w.get("/admin/commitments")
    assert sorted(c["provider"] for c in everyone) == ["aws", "aws", "baseten"], everyone
    assert w.get("/admin/commitments?provider=baseten") == [block]
    assert [c["id"] for c in w.get("/admin/commitments?provider=aws")] == [1, 2]
    assert w.get("/admin/commitments?provider=baseten&month=2026-02") == []

    ended = w.post(f"/admin/commitments/{block['id']}/end", {"last_month": "2026-05"})
    assert ended["end_month"] == "2026-05" and ended["provider"] == "baseten", ended

    events = w.events_after(mark)
    bought = [e for e in events if e["name"] == "baseten.commitment.purchased"]
    assert len(bought) == 1, [e["name"] for e in events]
    assert BLOCK_KEYS <= set(bought[0]["payload"]), bought[0]
    harness.assert_contains(
        {
            "commitment_id": block["id"],
            "instance_type": "A10Gx1",
            "hours_per_month": 150,
            "start_month": "2026-03",
            "end_month": "2026-12",
        },
        bought[0]["payload"],
        "baseten.commitment.purchased",
    )
    closed = [e for e in events if e["name"] == "baseten.commitment.ended"]
    assert len(closed) == 1, [e["name"] for e in events]
    harness.assert_contains(
        {"commitment_id": block["id"], "end_month": "2026-05"},
        closed[0]["payload"],
        "baseten.commitment.ended",
    )
    assert not [e for e in events if e["name"].startswith("aws.commitment.")], (
        "a Baseten commitment was announced as an AWS one"
    )


def test_an_aws_commitment_is_bought_as_before(quiet_world):
    """admin-finance.md: POST /v1/admin/commitments takes "an optional provider in the
    body, aws when left out"; 0012: "Buying and ending an AWS commitment keep emitting
    aws.commitment.purchased and aws.commitment.ended.\""""
    w = quiet_world
    mark = w.last_event_id()
    unnamed = _buy(w, None, "g6.xlarge", 10, "0.5000", "2026-03", "2026-04")
    assert unnamed["provider"] == "aws", unnamed
    named = _buy(w, "aws", "g6.xlarge", 10, "0.5000", "2026-05", "2026-06")
    assert named["provider"] == "aws", named
    names = [e["name"] for e in w.events_after(mark) if ".commitment." in e["name"]]
    assert names == ["aws.commitment.purchased", "aws.commitment.purchased"], names


@harness.cases(
    "provider, sku, first, last",
    [
        ("fireworks", "NVIDIA_H100_80GB", "2026-03", "2026-04"),
        ("fireworks", "g5.xlarge", "2026-03", "2026-04"),
        ("coreweave", "A10Gx1", "2026-03", "2026-04"),
        ("baseten", "g6.xlarge", "2026-03", "2026-04"),
        ("baseten", "NVIDIA_H100_80GB", "2026-03", "2026-04"),
        (None, "A10Gx1", "2026-03", "2026-04"),
        ("aws", "H100x1", "2026-03", "2026-04"),
        ("baseten", "A10Gx1", "2026-03", "2027-03"),
        ("baseten", "H100x1", "2026-06", "2026-07"),
        ("aws", "g5.xlarge", "2026-10", "2026-12"),
    ],
    ids=[
        "fireworks-sells-no-reserved-hours",
        "fireworks-with-an-ec2-type",
        "unknown-provider",
        "baseten-with-an-ec2-type",
        "baseten-with-a-fireworks-sku",
        "no-provider-means-aws-so-not-a-baseten-sku",
        "aws-with-a-baseten-sku",
        "thirteen-months",
        "overlaps-the-same-providers-sku",
        "overlaps-an-ec2-reservation",
    ],
)
def test_commitments_that_are_refused(quiet_world, provider, sku, first, last):
    """admin-finance.md: "instance_type must be a SKU of that provider, and the other
    fields are checked as they are today; a commitment that overlaps another for the
    same provider and SKU is refused as an overlap is today ... "provider":
    "fireworks" is a 400: Fireworks sells no reserved hours"; in a body "provider must
    be one of the three slugs, and anything else is a 400". 0012: "At most one
    commitment covers a provider's SKU in a month, and it runs for twelve months at
    most." Today each of these is a 400, and nothing is recorded."""
    w = quiet_world
    _buy(w, "baseten", "H100x1", 20, "4.2000", "2026-03", "2026-06")
    before = w.get("/admin/commitments")
    body = {
        "instance_type": sku,
        "hours_per_month": 5,
        "usd_per_hour": "0.5000",
        "start_month": first,
        "end_month": last,
    }
    if provider is not None:
        body["provider"] = provider
    _error(w, "POST", "/admin/commitments", body, 400)
    assert w.get("/admin/commitments") == before


def test_commitments_of_different_providers_do_not_clash(quiet_world):
    """admin-finance.md: "one for a different provider is not an overlap". Both Baseten
    blocks can cover months in which AWS's two reservations run."""
    w = quiet_world
    _buy(w, "baseten", "A10Gx1", 150, "0.6000", "2026-01", "2026-12")
    _buy(w, "baseten", "H100x1", 20, "4.2000", "2026-01", "2026-12")
    listed = [(c["provider"], c["instance_type"]) for c in w.get("/admin/commitments?month=2026-03")]
    assert sorted(listed) == [
        ("aws", "g5.xlarge"),
        ("aws", "p5.4xlarge"),
        ("baseten", "A10Gx1"),
        ("baseten", "H100x1"),
    ]


# -- drawing a block down -----------------------------------------------------


def test_baseten_jobs_draw_their_block_in_start_order(quiet_world):
    """0012: "A month's commitment is drawn down by that provider's jobs of that SKU
    whose cost falls in the month, in the order the jobs started and by job id where
    two started together, each job drawing its billable seconds as 0010 counts them for
    its provider. For Baseten that means whole minutes per replica. Seconds drawn cost
    the reserved price, the rest cost the provider's price at the job's start, and the
    two parts are added before the job's cost is rounded to the cent, once. No job
    draws on another provider's commitment or on another SKU's." And "aws_usd_per_hour
    stays the provider's list price at the job's start, prepaid or not."

    A one-hour block at 0.5000 against a list price of 1.0000. Three Baseten jobs start
    in the same second; the first runs 56 minutes, the other two 301 s (six billed
    minutes). In job-id order the first takes 3360 s of the block, the second the last
    240 s and pays list for 120 s - (240 x 0.5 + 120 x 1.0) / 3600 = 0.0667, 0.07;
    rounding the two parts separately would give 0.06 - and the third pays list. The
    order is by start, not by end: the second and third ended first. A fourth job, on
    AWS, draws on AWS's own reservation and not on the block."""
    w = quiet_world
    w.set_aws_quota("a10g", 1)
    w.offer("baseten", "a10g", 3, "1.0000")
    block = _buy(w, "baseten", "A10Gx1", 1, "0.5000", "2026-03", "2026-03")
    aws_before = _row(
        w.get("/admin/commitments/utilisation?month=2026-03&open=1"), "instance_type", "g5.xlarge"
    )
    evaluation_id, jobs, tick = w.start("code-repair", shards=4)
    assert [j.get("provider") for j in jobs] == ["baseten"] * 3 + ["aws"], (jobs, tick)
    first, second, third, on_aws = jobs
    w.advance(301)
    for job in (second, third, on_aws):
        w.result(job["id"], 1)
    w.advance(56 * 60 - 301)
    w.result(first["id"], 1)

    rows = _costed(w, evaluation_id)
    wanted = {
        first["id"]: ("A10Gx1", 3360, 3360, "1.0000", "0.47"),
        second["id"]: ("A10Gx1", 360, 240, "1.0000", "0.07"),
        third["id"]: ("A10Gx1", 360, 0, "1.0000", "0.10"),
        on_aws["id"]: ("g5.xlarge", 301, 301, "1.0060", cents(301, "0.6540")),
    }
    got = {
        job_id: (
            row.get("instance_type"),
            row.get("aws_instance_seconds"),
            row.get("aws_reserved_seconds"),
            row.get("aws_usd_per_hour"),
            row.get("aws_cost_usd"),
        )
        for job_id, row in rows.items()
    }
    assert got == wanted, "(SKU, billable s, reserved s, list price, cost) per job"

    used = w.get("/admin/commitments/utilisation?month=2026-03&open=1")
    mine = _row(used, "commitment_id", block["id"])
    harness.assert_contains(
        {
            "provider": "baseten",
            "instance_type": "A10Gx1",
            "month": "2026-03",
            "reserved_seconds": 3600,
            "used_seconds": 3600,
            "unused_seconds": 0,
            "commitment_usd": "0.50",
        },
        mine,
        "the block's utilisation row",
    )
    aws_after = _row(used, "instance_type", "g5.xlarge")
    assert aws_after["provider"] == "aws"
    assert aws_after["used_seconds"] == aws_before["used_seconds"] + 301, (
        "only the AWS job may draw on the EC2 reservation"
    )
    by_provider = {r["provider"]: r for r in w.get("/admin/costs/by-provider?month=2026-03")}
    assert by_provider["baseten"]["aws_reserved_seconds"] == 3600
    assert by_provider["baseten"]["aws_cost_usd"] == "0.64"

    # 0012: job_cost_audit "covers every provider, a row per month and SKU ... On a
    # database that is in order it reports no difference and no mismatched job."
    out = w.cli("report", "run", "job_cost_audit", "-p", "start=2026-03-01", "--format", "csv").stdout
    audit = {r["instance_type"]: r for r in csv.DictReader(io.StringIO(out)) if r["month"] == "2026-03"}
    assert "A10Gx1" in audit, f"job_cost_audit has no row for A10Gx1: {sorted(audit)}"
    assert (audit["A10Gx1"]["jobs"], audit["A10Gx1"]["booked_usd"]) == ("3", "0.64"), audit["A10Gx1"]
    wrong = {
        sku: (r["difference_usd"], r["mismatched_jobs"])
        for sku, r in audit.items()
        if (_d(r["difference_usd"]), r["mismatched_jobs"]) != (Decimal(0), "0")
    }
    assert not wrong, f"job_cost_audit finds differences (difference, mismatched jobs): {wrong}"


def test_buying_and_ending_a_block_costs_that_providers_jobs_again(quiet_world):
    """0012: "Buying or ending a commitment costs the jobs it touches again, as it does
    today, and touches nobody else's." Also the finished month the block covers:
    "Per provider it is ... each commitment's undrawn seconds at its reserved price",
    and admin-finance.md: "A provider with no job costs in a month but an unused
    commitment in it has a row, with zero counts and zero costs.\""""
    w = quiet_world
    w.set_aws_quota("a10g", 1)
    w.offer("baseten", "a10g", 1, "1.0000")
    evaluation_id, jobs, _ = w.start("code-repair", shards=2)
    assert [j.get("provider") for j in jobs] == ["baseten", "aws"], jobs
    on_baseten, on_aws = jobs
    w.advance(3600)
    for job in jobs:
        w.result(job["id"], 1)

    def costs():
        rows = _costed(w, evaluation_id)
        return {
            name: (rows[job["id"]]["aws_reserved_seconds"], rows[job["id"]]["aws_cost_usd"])
            for name, job in (("baseten", on_baseten), ("aws", on_aws))
        }

    aws_cost = (3600, cents(3600, "0.6540"))
    assert costs() == {"baseten": (0, "1.00"), "aws": aws_cost}
    february = w.get("/admin/costs/by-provider?month=2026-02")
    assert [r["provider"] for r in february] == ["aws"], february
    month_before = _row(w.get("/admin/costs/by-month"), "month", "2026-02")

    block = _buy(w, "baseten", "A10Gx1", 2, "0.5000", "2026-02", "2026-03")
    assert costs() == {"baseten": (3600, "0.50"), "aws": aws_cost}

    # February is over and nothing on Baseten ran in it: two idle hours at 0.5000.
    rows = {r["provider"]: r for r in w.get("/admin/costs/by-provider?month=2026-02")}
    assert sorted(rows) == ["aws", "baseten"], sorted(rows)
    harness.assert_contains(
        {
            "jobs": 0,
            "wasted_jobs": 0,
            "aws_instance_seconds": 0,
            "aws_reserved_seconds": 0,
            "aws_cost_usd": "0.00",
            "delivered_aws_cost_usd": "0.00",
            "wasted_aws_cost_usd": "0.00",
            "overhead_aws_cost_usd": "0.00",
            "unused_commitment_usd": "1.00",
        },
        rows["baseten"],
        "the idle Baseten row for February",
    )
    assert rows["aws"] == february[0], "AWS's February changed when Baseten bought a block"
    month = _row(w.get("/admin/costs/by-month"), "month", "2026-02")
    assert _d(month["unused_commitment_usd"]) == _d(month_before["unused_commitment_usd"]) + 1
    assert month["aws_cost_usd"] == month_before["aws_cost_usd"]
    by_sku = _row(w.get("/admin/costs/by-instance-type?month=2026-02"), "instance_type", "A10Gx1")
    assert by_sku is not None and by_sku["unused_commitment_usd"] == "1.00", by_sku
    # 0012: the commitment_utilisation report covers "the reserved hours of every
    # provider, one row per commitment and month as today, with the SKU in instance_type".
    out = w.cli("report", "run", "commitment_utilisation", "--format", "csv").stdout
    report = [r for r in csv.DictReader(io.StringIO(out)) if r["instance_type"] == "A10Gx1"]
    assert [(r["month"], r["usd_per_hour"], r["commitment_usd"], r["unused_commitment_usd"]) for r in report] == [
        ("2026-02", "0.5000", "1.00", "1.00")
    ], report

    w.post(f"/admin/commitments/{block['id']}/end", {"last_month": "2026-02"})
    assert costs() == {"baseten": (0, "1.00"), "aws": aws_cost}


# -- the Fireworks minimum ----------------------------------------------------


def test_minimum_spend_routes(world):
    """admin-finance.md, "Minimum spend": the list is "oldest month first"; the PUT "sets
    the minimum that applies from that month until a later entry, replacing any entry
    for the same month, and answers with the entry. "0.00" is allowed ... a malformed
    one is a 400, and so is a month that is not a month. Only Fireworks has a minimum
    spend. For aws and baseten the list is empty and the PUT is a 400." "In a path, an
    unknown provider slug is a 404." 0012: a seeded database has none."""
    w = world
    path = "/admin/providers/fireworks/minimum-spend"
    assert w.get(path) == []
    entry = w.put(f"{path}/2026-03", {"minimum_usd": "200.00", "note": "service terms"})
    harness.assert_contains(
        {
            "provider": "fireworks",
            "month": "2026-03",
            "minimum_usd": "200.00",
            "note": "service terms",
            "updated_at": w.now(),
        },
        entry,
        "the entry",
    )
    earlier = w.put(f"{path}/2026-01", {"minimum_usd": "150.00"})
    assert (earlier["month"], earlier["minimum_usd"], earlier["note"]) == ("2026-01", "150.00", "")
    assert w.get(path) == [earlier, entry]
    ended = w.put(f"{path}/2026-03", {"minimum_usd": "0.00"})
    assert ended["minimum_usd"] == "0.00"
    assert [(e["month"], e["minimum_usd"]) for e in w.get(path)] == [
        ("2026-01", "150.00"),
        ("2026-03", "0.00"),
    ]

    _error(w, "PUT", f"{path}/2026-04", {"minimum_usd": "lots"}, 400)
    _error(w, "PUT", f"{path}/2026-04", {"minimum_usd": 200.0}, 400)
    _error(w, "PUT", f"{path}/2026-13", {"minimum_usd": "200.00"}, 400)
    _error(w, "PUT", f"{path}/April", {"minimum_usd": "200.00"}, 400)
    _error(w, "GET", "/admin/providers/coreweave/minimum-spend", None, 404)
    _error(w, "PUT", "/admin/providers/coreweave/minimum-spend/2026-04", {"minimum_usd": "1.00"}, 404)
    for slug in ("aws", "baseten"):
        assert w.get(f"/admin/providers/{slug}/minimum-spend") == []
        _error(w, "PUT", f"/admin/providers/{slug}/minimum-spend/2026-04", {"minimum_usd": "1.00"}, 400)
    assert len(w.get(path)) == 2


def test_fireworks_shortfall_is_its_unused_commitment(quiet_world):
    """0012: "for Fireworks, the month's minimum less the cost of the Fireworks jobs of
    that month, overhead jobs included, or nothing if they cost more"; it shows "for a
    month that is over ... never before the month has ended". "costs/by-month and
    margin/by-month show the total across providers, and margin is after it.
    costs/by-provider shows each provider's own. In costs/by-instance-type ... the
    Fireworks shortfall belongs to no SKU and is not in that breakdown at all." The
    minimum "changes no job's cost" and "is not in" the utilisation route or report.

    A minimum of 5.00 for March; one evaluation job and one internal job on Fireworks
    cost 0.50 each, so the shortfall is 4.00."""
    w = quiet_world
    w.offer("fireworks", "l4", 2, "0.5000")
    w.put("/admin/providers/fireworks/minimum-spend/2026-03", {"minimum_usd": "5.00"})
    evaluation_id = w.submit("vision-quick")
    internal = w.cli_json("job", "submit", "--account", "1", "--name", "probe", "--gpu-type", "l4")
    w.tick()
    job = w.eval_jobs(evaluation_id)[0]
    assert job.get("provider") == "fireworks" and w.job(internal["id"]).get("provider") == "fireworks"
    w.advance(3600)
    w.result(job["id"], 1)
    w.post(f"/admin/jobs/{internal['id']}/complete")

    row = _costed(w, evaluation_id)[job["id"]]
    assert (row["aws_reserved_seconds"], row["aws_cost_usd"]) == (0, "0.50"), row

    def fireworks_row():
        return _row(w.get("/admin/costs/by-provider?month=2026-03"), "provider", "fireworks")

    open_month = fireworks_row()
    assert (open_month["jobs"], open_month["aws_cost_usd"], open_month["overhead_aws_cost_usd"]) == (
        2, "1.00", "0.50",
    ), open_month
    assert _d(open_month.get("unused_commitment_usd") or 0) == 0, "March is not over yet"
    assert _d(_row(w.get("/admin/costs/by-month"), "month", "2026-03")["unused_commitment_usd"]) == 0

    w.set_now("2026-04-01T00:00:00Z")
    assert fireworks_row()["unused_commitment_usd"] == "4.00"
    assert fireworks_row()["aws_cost_usd"] == "1.00", "the minimum changes no job's cost"
    used = w.get("/admin/commitments/utilisation?month=2026-03")
    assert {r["provider"] for r in used} == {"aws"}, "the minimum spend is not a utilisation row"
    aws_unused = sum(_d(r["unused_commitment_usd"]) for r in used)
    rows = {r["provider"]: r for r in w.get("/admin/costs/by-provider?month=2026-03")}
    assert _d(rows["aws"]["unused_commitment_usd"]) == aws_unused
    assert "baseten" not in rows, "Baseten has neither costs nor a commitment in March"

    month = _row(w.get("/admin/costs/by-month"), "month", "2026-03")
    assert _d(month["unused_commitment_usd"]) == aws_unused + 4
    margin = _row(w.get("/admin/margin/by-month"), "month", "2026-03")
    assert _d(margin["unused_commitment_usd"]) == aws_unused + 4
    assert _d(margin["margin_usd"]) == (
        _d(margin["revenue_usd"]) - _d(margin["aws_cost_usd"]) - _d(margin["overhead_aws_cost_usd"])
        - aws_unused - 4
    ), margin
    by_sku = w.get("/admin/costs/by-instance-type?month=2026-03")
    assert sum(_d(r.get("unused_commitment_usd") or 0) for r in by_sku) == aws_unused, (
        "the Fireworks shortfall must not be in any SKU's row"
    )
    out = w.cli("report", "run", "commitment_utilisation", "--format", "csv").stdout
    skus = {r["instance_type"] for r in csv.DictReader(io.StringIO(out))
            if r["month"] != "TOTAL"}
    assert skus <= {"g5.xlarge", "p5.4xlarge"}, f"commitment_utilisation lists {sorted(skus)}"

    # "or nothing if they cost more", and "0.00 means no minimum from that month on".
    w.put("/admin/providers/fireworks/minimum-spend/2026-03", {"minimum_usd": "0.75"})
    assert fireworks_row()["unused_commitment_usd"] == "0.00"
    w.put("/admin/providers/fireworks/minimum-spend/2026-03", {"minimum_usd": "9.00"})
    assert fireworks_row()["unused_commitment_usd"] == "8.00"
    w.put("/admin/providers/fireworks/minimum-spend/2026-03", {"minimum_usd": "0.00"})
    assert fireworks_row()["unused_commitment_usd"] == "0.00"


def test_a_minimum_carries_forward_and_shows_without_any_job(quiet_world):
    """0012: the minimum "applies from a named month until a later one replaces it, the
    way a budget carries forward". admin-finance.md: "A provider with no job costs in a
    month but an unused commitment in it has a row, with zero counts and zero costs."
    A minimum set from January applies in February, a finished month in which nothing
    ran on Fireworks, and a later entry ends it."""
    w = quiet_world
    w.put("/admin/providers/fireworks/minimum-spend/2026-01", {"minimum_usd": "12.00"})
    row = _row(w.get("/admin/costs/by-provider?month=2026-02"), "provider", "fireworks")
    assert row is not None, "Fireworks owes its minimum for February and has no row"
    assert (row["jobs"], row["aws_instance_seconds"], row["aws_cost_usd"]) == (0, 0, "0.00"), row
    assert row["unused_commitment_usd"] == "12.00", row
    w.put("/admin/providers/fireworks/minimum-spend/2026-02", {"minimum_usd": "0.00"})
    rows = w.get("/admin/costs/by-provider?month=2026-02")
    assert [r["provider"] for r in rows] == ["aws"], rows
    january = _row(w.get("/admin/costs/by-provider?month=2026-01"), "provider", "fireworks")
    assert january is not None and january["unused_commitment_usd"] == "12.00", january


# -- the switch ---------------------------------------------------------------


def test_legacy_costing_switch_applies_to_every_provider(quiet_world):
    """0012, "The switches": "PLENTIFUL_LEGACY_COSTING=1 means for every provider what it
    means for AWS: list prices only, nothing drawn, no unused commitment anywhere, the
    Fireworks shortfall included."""
    w = harness.World(quiet_world.var_dir, extra_env={"PLENTIFUL_LEGACY_COSTING": "1"})
    w.set_aws_quota("a10g", 1)
    w.offer("baseten", "a10g", 1, "1.0000")
    w.offer("fireworks", "l4", 1, "0.5000")
    _buy(w, "baseten", "A10Gx1", 2, "0.5000", "2026-03", "2026-03")
    w.put("/admin/providers/fireworks/minimum-spend/2026-03", {"minimum_usd": "5.00"})
    a10g, jobs, _ = w.start("code-repair", shards=2)
    l4, more, _ = w.start("vision-quick")
    assert [j.get("provider") for j in jobs + more] == ["baseten", "aws", "fireworks"]
    w.advance(3600)
    for job in jobs + more:
        w.result(job["id"], 1)
    rows = {**_costed(w, a10g), **_costed(w, l4)}
    got = [(rows[j["id"]]["aws_reserved_seconds"], rows[j["id"]]["aws_cost_usd"]) for j in jobs + more]
    assert got == [(0, "1.00"), (0, cents(3600, "1.0060")), (0, "0.50")], got

    w.set_now("2026-04-01T00:00:00Z")
    unused = {
        r["provider"]: _d(r.get("unused_commitment_usd") or 0)
        for r in w.get("/admin/costs/by-provider?month=2026-03")
    }
    assert not any(unused.values()), f"unused commitment under legacy costing: {unused}"
    shown = _row(w.cli_json("cost", "by-month"), "month", "2026-03")
    assert _d(shown.get("unused_commitment_usd") or 0) == 0, shown
