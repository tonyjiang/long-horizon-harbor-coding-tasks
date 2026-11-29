"""Decision 0008 on totals.

- "The cost and margin routes and commands, and the cost and margin blocks on an
  evaluation, cover all providers ... Totals are totals across providers."
- "instance_type carries the SKU of the provider that ran the job ...
  costs/by-instance-type therefore has one row per SKU."
- "The quota and capacity routes, commands and reports keep one row per GPU type, and
  the numbers in a row are totals across providers ... /v1/admin/gpu-types and plentiful
  quota show keep showing the AWS instance type ... PUT /v1/admin/quota/<gpu_type>,
  plentiful quota set and plentiful import quota keep setting AWS's quota, and only
  AWS's."
- "Usage summary rows are per GPU type and SKU."
- "AWS-only by nature ... /v1/admin/fleet, plentiful fleet, and the aws_spend report."
  "job_outcomes, fleet_utilisation, capacity_headroom and queue_wait cover all
  providers, with the same columns."

In the seed AWS holds reserved hours for g5.xlarge (0.6540) and p5.4xlarge (4.4720), so
an AWS a10g or h100 job in these tests costs the reserved price, as it does today.
"""

from __future__ import annotations

import csv
import io
from decimal import Decimal

import pytest

import harness

CLI = harness.expected("cli.json")
REPORTS_CSV = harness.expected("reports_csv.json")

# What the eight jobs of conftest.MixedMonth cost: provider -> [(sku, billable s, cost)].
MIXED = {
    "baseten": [("A10Gx1", 240, "0.06"), ("H100x1", 120, "0.18"), ("A10Gx1", 120, "0.03")],
    "fireworks": [("NVIDIA_L4_24GB", 90, "0.01"), ("NVIDIA_H100_80GB", 90, "0.13")],
    # AWS's a10g and h100 jobs run on the EC2 reservations of the seed (0.6540, 4.4720).
    "aws": [("g5.xlarge", 180, "0.03"), ("g6.xlarge", 90, "0.02"), ("p5.4xlarge", 90, "0.11")],
}
OVERHEAD = "0.03"  # the internal job, on Baseten
ALL_COST = Decimal("0.57")
ALL_SECONDS = 1020


def _d(value) -> Decimal:
    return Decimal(value) if value is not None else Decimal(0)


def _rows(text: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(text)))


def _report(world, name, *params) -> list[dict]:
    args = [x for p in params for x in ("-p", p)]
    return _rows(world.cli("report", "run", name, *args, "--format", "csv").stdout)


# -- cost and margin totals ---------------------------------------------------


def test_costs_by_provider_splits_the_month(mixed_month):
    """GET /v1/admin/costs/by-provider: one row per provider that has costs, keyed
    provider, with the by-instance-type figures."""
    rows = {r["provider"]: r for r in mixed_month.world.get("/admin/costs/by-provider?month=2026-03")}
    assert sorted(rows) == ["aws", "baseten", "fireworks"]
    harness.assert_contains(
        {
            "jobs": 3,
            "wasted_jobs": 0,
            "aws_instance_seconds": 480,
            "aws_cost_usd": "0.27",
            "delivered_aws_cost_usd": "0.24",
            "wasted_aws_cost_usd": "0.00",
            "overhead_aws_cost_usd": "0.03",
        },
        rows["baseten"],
        "the baseten row",
    )
    harness.assert_contains(
        {
            "jobs": 2,
            "wasted_jobs": 0,
            "aws_instance_seconds": 180,
            "aws_cost_usd": "0.14",
            "delivered_aws_cost_usd": "0.14",
            "wasted_aws_cost_usd": "0.00",
            "overhead_aws_cost_usd": "0.00",
        },
        rows["fireworks"],
        "the fireworks row",
    )
    before = mixed_month.before["by_provider"]
    assert [r["provider"] for r in before] == ["aws"], before
    assert rows["aws"]["jobs"] == before[0]["jobs"] + 3
    assert rows["aws"]["aws_instance_seconds"] == before[0]["aws_instance_seconds"] + 360
    assert _d(rows["aws"]["aws_cost_usd"]) == _d(before[0]["aws_cost_usd"]) + Decimal("0.16")
    # 0012: "No job draws on another provider's commitment": AWS's two reserved jobs
    # drew 270 s of AWS's reservations; Baseten and Fireworks have none to draw on.
    assert rows["aws"]["aws_reserved_seconds"] == before[0]["aws_reserved_seconds"] + 270
    assert rows["baseten"]["aws_reserved_seconds"] == 0
    assert rows["fireworks"]["aws_reserved_seconds"] == 0


def test_costs_by_month_is_the_total_across_providers(mixed_month):
    """Cost routes "cover all providers": costs/by-month for the month grows by all eight
    jobs, and equals the by-provider rows added up."""
    w = mixed_month.world
    before = mixed_month.before["costs_by_month"]
    row = mixed_month._month(w.get("/admin/costs/by-month"))
    assert row["jobs"] == before["jobs"] + 8
    assert row["aws_instance_seconds"] == before["aws_instance_seconds"] + ALL_SECONDS
    assert _d(row["aws_cost_usd"]) == _d(before["aws_cost_usd"]) + ALL_COST
    assert row["overhead_jobs"] == before["overhead_jobs"] + 1
    assert _d(row["overhead_aws_cost_usd"]) == _d(before["overhead_aws_cost_usd"]) + _d(OVERHEAD)
    assert _d(row["delivered_aws_cost_usd"]) == _d(before["delivered_aws_cost_usd"]) + Decimal("0.54")
    providers = w.get("/admin/costs/by-provider?month=2026-03")
    assert sum(r["jobs"] for r in providers) == row["jobs"]
    assert sum(_d(r["aws_cost_usd"]) for r in providers) == _d(row["aws_cost_usd"])
    cli = mixed_month._month(w.cli_json("cost", "by-month"))
    assert cli["aws_cost_usd"] == row["aws_cost_usd"] and cli["jobs"] == row["jobs"]


def test_costs_by_instance_type_has_a_row_per_sku(mixed_month):
    """"costs/by-instance-type therefore has one row per SKU": Baseten's and Fireworks'
    SKUs get their own rows and AWS's rows hold AWS's jobs only."""
    w = mixed_month.world
    rows = {r["instance_type"]: r for r in w.get("/admin/costs/by-instance-type?month=2026-03")}
    before = {r["instance_type"]: r for r in mixed_month.before["by_instance_type"]}
    assert sorted(rows) == sorted(
        ["A10Gx1", "H100x1", "NVIDIA_H100_80GB", "NVIDIA_L4_24GB", "g5.xlarge", "g6.xlarge",
         "p5.4xlarge"]
    )
    wanted = {
        "A10Gx1": (2, 360, "0.09"),
        "H100x1": (1, 120, "0.18"),
        "NVIDIA_H100_80GB": (1, 90, "0.13"),
        "NVIDIA_L4_24GB": (1, 90, "0.01"),
    }
    for sku, (jobs, seconds, cost) in wanted.items():
        got = (rows[sku]["jobs"], rows[sku]["aws_instance_seconds"], rows[sku]["aws_cost_usd"])
        assert got == (jobs, seconds, cost), f"{sku}: {got}"
    assert rows["A10Gx1"]["overhead_aws_cost_usd"] == OVERHEAD
    for sku, seconds, cost in MIXED["aws"]:
        assert rows[sku]["jobs"] == before[sku]["jobs"] + 1, sku
        assert rows[sku]["aws_instance_seconds"] == before[sku]["aws_instance_seconds"] + seconds
        assert _d(rows[sku]["aws_cost_usd"]) == _d(before[sku]["aws_cost_usd"]) + _d(cost), sku
    cli = {r["instance_type"]: r for r in w.cli_json("cost", "by-instance-type", "2026-03")}
    assert {sku: r["aws_cost_usd"] for sku, r in cli.items()} == {
        sku: r["aws_cost_usd"] for sku, r in rows.items()
    }


def test_margin_counts_every_providers_cost(mixed_month):
    """Margin routes "cover all providers": the month's company margin and the account's
    margin are revenue less the cost of jobs on all three providers."""
    w = mixed_month.world
    before = mixed_month.before["margin_by_month"]
    row = mixed_month._month(w.get("/admin/margin/by-month"))
    # 20 x 13.50 + 80 x 4.00 + 15 x 18.00 of trials; seven evaluation jobs; one overhead job.
    assert _d(row["charge_usd"]) == _d(before["charge_usd"]) + Decimal("860.00")
    assert _d(row["revenue_usd"]) == _d(before["revenue_usd"]) + Decimal("860.00")
    assert _d(row["aws_cost_usd"]) == _d(before["aws_cost_usd"]) + Decimal("0.54")
    assert _d(row["overhead_aws_cost_usd"]) == _d(before["overhead_aws_cost_usd"]) + _d(OVERHEAD)
    assert _d(row["margin_usd"]) == _d(before["margin_usd"]) + Decimal("859.43")

    def meridian(rows):
        return next(r for r in rows if r["account_id"] == harness.MERIDIAN)

    account = meridian(w.get("/admin/margin/by-account?month=2026-03"))
    account_before = meridian(mixed_month.before["margin_by_account"])
    assert account["jobs"] == account_before["jobs"] + 7
    assert _d(account["aws_cost_usd"]) == _d(account_before["aws_cost_usd"]) + Decimal("0.54")
    assert _d(account["margin_usd"]) == _d(account_before["margin_usd"]) + Decimal("859.46")
    cost = meridian(w.get("/admin/costs/by-account?month=2026-03"))
    cost_before = meridian(mixed_month.before["costs_by_account"])
    assert _d(cost["aws_cost_usd"]) == _d(cost_before["aws_cost_usd"]) + Decimal("0.54")
    assert cost["aws_instance_seconds"] == cost_before["aws_instance_seconds"] + 900
    by_evaluation = {r["evaluation_id"]: r for r in w.get("/admin/costs/by-evaluation")}
    assert by_evaluation[mixed_month.swe]["aws_cost_usd"] == "0.09"
    assert by_evaluation[mixed_month.vision]["aws_cost_usd"] == "0.03"
    assert by_evaluation[mixed_month.reasoning]["aws_cost_usd"] == "0.42"
    assert w.get("/admin/costs/uncosted") == []


def test_usage_summary_is_per_gpu_type_and_sku(mixed_month):
    """"Usage summary rows are per GPU type and SKU"; each usage record's instance_type
    is the SKU of the provider that ran the job. GPU-seconds stay wall-clock GPU time."""
    w = mixed_month.world
    body = w.admin("GET", f"/admin/usage?start={mixed_month.START}")
    summary = {
        (r["gpu_type"], r["instance_type"]): (r["jobs"], r["gpu_seconds"])
        for r in body["summary"]["by_gpu_type"]
    }
    assert summary == {
        ("a10g", "A10Gx1"): (2, 270),
        ("a10g", "g5.xlarge"): (1, 180),
        ("h100", "H100x1"): (1, 90),
        ("h100", "NVIDIA_H100_80GB"): (1, 90),
        ("h100", "p5.4xlarge"): (1, 90),
        ("l4", "NVIDIA_L4_24GB"): (1, 90),
        ("l4", "g6.xlarge"): (1, 90),
    }
    assert len(body["summary"]["by_gpu_type"]) == 7
    assert body["summary"]["total_gpu_hours"] == 0.25
    by_job = {r["job_id"]: r["instance_type"] for r in body["data"]}
    assert len(by_job) == 8
    assert by_job[mixed_month.soak] == "A10Gx1"
    assert [by_job[j["id"]] for j in mixed_month.jobs["reasoning"]] == [
        "NVIDIA_H100_80GB",
        "H100x1",
        "p5.4xlarge",
    ]
    detail = w.evaluation(mixed_month.reasoning)
    assert detail["gpu_seconds"] == 270


# -- AWS-only surfaces --------------------------------------------------------


def test_aws_spend_report_stays_aws_only(mixed_month):
    """"AWS-only by nature, and unchanged: ... the aws_spend report": jobs that ran on
    Baseten and Fireworks are not AWS spend, and not "unpriced" AWS jobs either."""
    rows = _report(mixed_month.world, "aws_spend", "start=2026-03-02")
    got = {
        r["instance_type"]: (r["az"], r["jobs"], r["instances"], r["aws_cost_usd"], r["unpriced_jobs"])
        for r in rows
    }
    assert got == {
        "g5.xlarge": ("us-east-1a", "1", "2", "0.03", "0"),
        "g6.xlarge": ("us-east-1a", "1", "1", "0.02", "0"),
        "p5.4xlarge": ("us-east-1a", "1", "1", "0.11", "0"),
        "TOTAL": ("", "3", "4", "0.16", "0"),
    }, rows


def test_fleet_stays_ec2_only(mixed_month):
    """"AWS-only by nature, and unchanged: ... /v1/admin/fleet, plentiful fleet": the fleet
    is the EC2 instances, with no Baseten replica or Fireworks node in it."""
    w = mixed_month.world
    body = w.admin("GET", "/admin/fleet")
    instances = w.aws_instances()
    assert len(instances) == mixed_month.before["aws_instances"] + 4
    assert sorted(i["instance_id"] for i in body["data"]) == sorted(instances)
    assert body["region"] == "us-east-1" and body["aws_account_id"] == "481516234200"
    assert w.get("/admin/fleet?state=running") == []
    assert w.cli_json("fleet", "list", "--state", "running") == []


def test_job_outcomes_report_covers_all_providers(mixed_month):
    """"The other four reports cover all providers": job_outcomes counts the jobs that
    ran on Baseten and Fireworks."""
    rows = {r["account"]: r for r in _report(mixed_month.world, "job_outcomes", "start=2026-03-02")}
    assert (rows["Meridian Labs"]["jobs"], rows["Meridian Labs"]["succeeded"]) == ("7", "7")
    assert (rows["Plentiful Internal"]["jobs"], rows["Plentiful Internal"]["succeeded"]) == ("1", "1")
    assert (rows["TOTAL"]["jobs"], rows["TOTAL"]["failed"]) == ("8", "0")


def test_fleet_utilisation_report_covers_all_providers(mixed_month):
    """fleet_utilisation: one row per GPU type per day, jobs and GPU-hours from every
    provider counted once, quota the sum across providers."""
    rows = _report(
        mixed_month.world, "fleet_utilisation", "start=2026-03-02", "end=2026-03-03"
    )
    got = {r["gpu_type"]: (r["jobs"], r["quota"], r["quota_hours"]) for r in rows if r["gpu_type"]}
    assert len(rows) == 4, rows  # three GPU types and TOTAL
    assert got == {
        "a10g": ("3", "5", "120.00"),
        "h100": ("3", "3", "72.00"),
        "l4": ("2", "2", "48.00"),
    }, rows
    hours = {r["gpu_type"]: Decimal(r["gpu_hours"]) for r in rows if r["gpu_type"]}
    assert hours["h100"] == Decimal("0.08") and hours["l4"] == Decimal("0.05"), hours


# -- quota and capacity totals, on the seeded data ----------------------------


@pytest.fixture
def shared_out(world):
    """The seeded data plus quota (no prices, so nothing moves) on the new providers:
    a10g 12 + 5, h100 6 + 2 + 1, l4 8 + 3. All of AWS's quota is in use."""
    world.set_quota("baseten", "a10g", 5)
    world.set_quota("baseten", "h100", 2)
    world.set_quota("fireworks", "h100", 1)
    world.set_quota("fireworks", "l4", 3)
    return world


TOTAL_QUOTA = {"a10g": (17, 12, 5), "h100": (9, 6, 3), "l4": (11, 8, 3)}


def test_capacity_and_quota_routes_show_totals(shared_out):
    """/v1/admin/capacity, /v1/admin/quota and /v1/admin/gpu-types: one row per GPU type,
    numbers are totals across providers, gpu-types keeps the AWS instance type."""
    w = shared_out
    for path in ("/admin/capacity", "/admin/quota"):
        rows = w.get(path)
        assert [r["gpu_type"] for r in rows] == ["a10g", "h100", "l4"], path
        got = {r["gpu_type"]: (r["quota"], r["in_use"], r["available"]) for r in rows}
        assert got == TOTAL_QUOTA, path
    assert all(r["updated_at"] for r in w.get("/admin/quota"))
    types = w.get("/admin/gpu-types")
    assert [(t["name"], t["instance_type"], t["available"]) for t in types] == [
        ("a10g", "g5.xlarge", 5),
        ("h100", "p5.4xlarge", 3),
        ("l4", "g6.xlarge", 3),
    ]


def test_quota_show_shows_totals_and_the_aws_instance_type(shared_out):
    """``plentiful quota show``: one row per GPU type with totals, and the AWS instance
    type."""
    rows = shared_out.cli_json("quota", "show")
    got = [(r["gpu_type"], r["instance_type"], r["quota"], r["in_use"], r["available"]) for r in rows]
    assert got == [
        ("a10g", "g5.xlarge", 17, 12, 5),
        ("h100", "p5.4xlarge", 9, 6, 3),
        ("l4", "g6.xlarge", 11, 8, 3),
    ]


def test_capacity_headroom_report_sums_quota_without_double_counting(shared_out):
    """capacity_headroom: quota, in_use and available are sums; the usage hours are what
    they were (each usage record counted once, however many providers hold quota)."""
    rows = _report(shared_out, "capacity_headroom")
    was = {r["gpu_type"]: r for r in _rows(REPORTS_CSV["report run capacity_headroom --format csv"])}
    assert [r["gpu_type"] for r in rows] == ["a10g", "h100", "l4"]
    for row in rows:
        quota, in_use, available = TOTAL_QUOTA[row["gpu_type"]]
        assert (row["quota"], row["in_use"], row["available"]) == (
            str(quota), str(in_use), str(available)
        ), row
        old = was[row["gpu_type"]]
        for column in ("prior_gpu_hours", "recent_gpu_hours", "growth_percent"):
            assert row[column] == old[column], (row["gpu_type"], column, row[column], old[column])
        assert Decimal(row["quota_hours"]) == quota * 24 * 28


def test_queue_wait_report_sums_quota_without_double_counting(shared_out):
    """queue_wait: every job counted once; quota is the sum across providers."""
    rows = _report(shared_out, "queue_wait")
    was = _rows(REPORTS_CSV["report run queue_wait --format csv"])
    assert len(rows) == len(was)
    for row, old in zip(rows, was):
        for column in old:
            if column != "quota":
                assert row[column] == old[column], (old["gpu_type"], old["priority"], column)
        assert row["quota"] == str(TOTAL_QUOTA[row["gpu_type"]][0]), row


def test_fleet_utilisation_report_sums_quota_without_double_counting(shared_out):
    """fleet_utilisation: jobs and GPU-hours as before; quota and quota_hours are the sum
    across providers (not the largest provider's, and not once per provider)."""
    rows = _report(shared_out, "fleet_utilisation")
    was = _rows(REPORTS_CSV["report run fleet_utilisation --format csv"])
    assert len(rows) == len(was)
    for row, old in zip(rows, was):
        assert (row["day"], row["gpu_type"]) == (old["day"], old["gpu_type"])
        assert (row["jobs"], row["gpu_hours"]) == (old["jobs"], old["gpu_hours"]), row
        if row["gpu_type"]:
            quota = TOTAL_QUOTA[row["gpu_type"]][0]
            assert row["quota"] == str(quota) and Decimal(row["quota_hours"]) == quota * 24, row
            idle = quota * 24 - Decimal(row["gpu_hours"])
            assert abs(Decimal(row["idle_hours"]) - idle) <= Decimal("0.01"), row
    total, old_total = rows[-1], was[-1]
    assert total["day"] == "TOTAL"
    assert Decimal(total["quota_hours"]) == Decimal(old_total["quota_hours"]) * 37 / 26


def test_job_outcomes_and_aws_spend_do_not_change_with_quota(shared_out):
    """job_outcomes and aws_spend read no quota: they are identical to before."""
    for command in ("report run job_outcomes --format csv", "report run aws_spend --format csv"):
        assert shared_out.cli(*command.split()).stdout == REPORTS_CSV[command], command


def test_legacy_quota_route_sets_aws_quota(shared_out):
    """"PUT /v1/admin/quota/<gpu_type> ... keep setting AWS's quota": only AWS's row
    changes; the check against GPUs in use is against AWS's own (12 a10g)."""
    w = shared_out
    w.put("/admin/quota/a10g", {"quota": 14})
    providers = w.providers()
    assert providers["aws"]["a10g"]["quota"] == 14 and providers["baseten"]["a10g"]["quota"] == 5
    harness.assert_contains(
        {"quota": 19, "in_use": 12, "available": 7}, w.capacity()["a10g"], "/admin/capacity a10g"
    )
    status, _ = w.admin_raw("PUT", "/admin/quota/a10g", {"quota": 11})
    assert status == 409, "AWS runs 12 a10g; its quota cannot drop to 11"
    w.put("/admin/quota/a10g", {"quota": 12})
    assert w.providers()["aws"]["a10g"]["quota"] == 12
    assert w.capacity()["a10g"]["quota"] == 17


def test_quota_set_command_sets_aws_quota(shared_out):
    """"plentiful quota set ... keep setting AWS's quota"."""
    w = shared_out
    w.cli("quota", "set", "h100", "7")
    providers = w.providers()
    assert [providers[s]["h100"]["quota"] for s in ("aws", "baseten", "fireworks")] == [7, 2, 1]
    assert w.capacity()["h100"]["quota"] == 10
    assert w.cli("quota", "set", "h100", "5", check=False).returncode != 0
    assert w.providers()["aws"]["h100"]["quota"] == 7


def test_import_quota_sets_aws_quota(shared_out):
    """"plentiful import quota keep[s] setting AWS's quota": a gpu_type,quota file means
    AWS."""
    w = shared_out
    path = w.var_dir / "quota.csv"
    path.write_text("gpu_type,quota\nl4,9\nh100,6\na10g,20\n")
    assert w.cli("import", "quota", str(path)).stdout.strip() == "imported 3 row(s)"
    providers = w.providers()
    assert {g: e["quota"] for g, e in providers["aws"].items()} == {"a10g": 20, "h100": 6, "l4": 9}
    assert providers["baseten"]["a10g"]["quota"] == 5 and providers["fireworks"]["l4"]["quota"] == 3
    assert {g: r["quota"] for g, r in w.capacity().items()} == {"a10g": 25, "h100": 9, "l4": 12}


def test_legacy_quota_floor_ignores_other_providers_use(world):
    """Quota checks as today, per provider: with Baseten running 4 a10g next to AWS's 12,
    AWS's quota can still be set to 12 through the legacy route, Baseten's cannot drop
    below 4, and in_use on /v1/admin/capacity is the sum."""
    w = world
    w.offer("baseten", "a10g", 4, "0.9000")
    tick = w.tick()
    assert len(tick["started"]) == 2, tick
    harness.assert_contains(
        {"quota": 16, "in_use": 16, "available": 0}, w.capacity()["a10g"], "/admin/capacity a10g"
    )
    w.put("/admin/quota/a10g", {"quota": 12})
    status, _ = w.admin_raw("PUT", "/admin/providers/baseten/quota/a10g", {"quota": 3})
    assert status == 409
    w.set_quota("baseten", "a10g", 4)
    w.assert_books_balance()
