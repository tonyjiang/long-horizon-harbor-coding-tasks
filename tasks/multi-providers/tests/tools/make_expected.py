"""Build ``expected/*.json``: the legacy app's answers on the seeded data.

Run it with a Python that has the *legacy* app installed (``plentiful`` on
PATH must be the legacy command too):

    python tests/tools/make_expected.py [--skip-seed]
    python tests/tools/make_expected.py --prod

It works on throwaway copies of ``seed-var.tar.gz`` and never touches the app.

    admin_get.json      every existing admin GET route, in groups (commitments, budget,
                        reconciliation, exports and zone health included)
    customer_get.json   every customer GET route (and quotes) for each account
    cli.json            read-only commands, --format json
    reports_csv.json    the nine reports as CSV, and the commands that print a file
    journal.json        the journal of every month, as JSON and as CSV
    scenarios.json      the scripted AWS-only sessions in scenarios.py
    seed.json           the totals ``python -m plentiful.seed`` prints, and the
                        migrations the shipped database carries

``--prod`` works on ``app-data-snapshot.tar.gz`` (production, with the hand-placed history)
instead and writes only:

    prod_customer_get.json   every customer GET route (and quotes) for each account
    prod_admin_get.json      the admin GET routes with the status each answers, the
                             bodies of the few whose legacy figures the history tests
                             need, and every job's name
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TESTS_DIR))

import harness  # noqa: E402
import scenarios  # noqa: E402

MONTHS = ["2025-11", "2025-12", "2026-01", "2026-02", "2026-03"]
SUITE_SLUGS = sorted(harness.SUITES)
INSTANCE_TYPES = ["g5.xlarge", "g6.xlarge", "p5.4xlarge"]


def fresh_world(tmp: Path, name: str) -> harness.World:
    world = harness.World(harness.untar_seed(tmp / name))
    world.activate()
    world.upgrade()
    return world


def call(world, token, method, path, body=None) -> dict:
    status, payload = world.request(token, method, path, body)
    entry = {"method": method, "path": path, "status": status, "body": payload}
    if payload is None and method == "GET" and token == harness.ADMIN_TOKEN:
        entry["text"] = world.admin_text(path)[1]  # a route that answers with a file
    if body is not None:
        entry["send"] = body
    return entry


def assert_legacy(world) -> list:
    """The app under this script must be the legacy one: nothing to apply."""
    shipped = harness.World(world.var_dir).migrations()
    assert world.cli("db", "upgrade").stdout.strip() == "nothing to apply", (
        "this is not the legacy app: it has migrations the shipped database lacks"
    )
    return shipped


def sample_ids(world) -> tuple[list[int], list[int]]:
    """A spread of evaluation and job ids: every status and every way of ending."""
    evaluations = world.pages("/admin/evaluations")
    by_status: dict[str, list[int]] = {}
    for row in sorted(evaluations, key=lambda r: r["id"]):
        by_status.setdefault(row["status"], []).append(row["id"])
    evaluation_ids = {1, 2, 337}
    for status, ids in by_status.items():
        evaluation_ids.update(ids[:3] + ids[-2:])
    evaluation_ids.update(by_status.get("running", []) + by_status.get("queued", []))

    jobs = sorted(world.jobs(), key=lambda r: r["id"])
    seen: dict[tuple, int] = {}
    job_ids = {1, 61, 782, 1595, 2246}
    for row in jobs:
        key = (row["status"], row["failure_reason"], row["gpu_type"], row["gpu_count"])
        seen[key] = seen.get(key, 0) + 1
        if seen[key] <= 2:
            job_ids.add(row["id"])
    retried = [r["id"] for r in jobs if r["failure_reason"] == "instance_lost"][:3]
    for job_id in retried:
        evaluation_id = world.job(job_id)["evaluation_id"]
        if evaluation_id:
            evaluation_ids.add(evaluation_id)
    return sorted(evaluation_ids), sorted(job_ids)


def all_pages(world, path: str) -> list[str]:
    """The URLs of every cursor page of a list route."""
    urls, cursor = [], None
    separator = "&" if "?" in path else "?"
    while True:
        url = f"{path}{separator}limit=200" + (f"&cursor={cursor}" if cursor else "")
        urls.append(url)
        pagination = world.admin("GET", url).get("pagination") or {}
        if not pagination.get("has_more"):
            return urls
        cursor = pagination["next_cursor"]


def admin_get(world) -> dict[str, list[dict]]:
    evaluation_ids, job_ids = sample_ids(world)
    account_ids = sorted(world.keys())
    invoices = world.pages("/admin/invoices")
    groups: dict[str, list[str]] = {
        "accounts": [
            "/admin/accounts",
            "/admin/accounts?status=suspended",
            "/admin/accounts?sort=-name",
        ],
        "suites_and_prices": ["/admin/suites", "/admin/prices", "/admin/discounts"]
        + [f"/admin/suites/{slug}/prices" for slug in SUITE_SLUGS],
        "evaluations_list": [
            "/admin/evaluations",
            "/admin/evaluations?status=running",
            "/admin/evaluations?status=queued",
            "/admin/evaluations?suite=vision-quick&limit=5",
            "/admin/evaluations?account_id=2&sort=-submitted_at&per_page=20&page=2",
        ]
        + all_pages(world, "/admin/evaluations"),
        "evaluations_detail": [f"/admin/evaluations/{i}" for i in evaluation_ids]
        + ["/admin/evaluations/999999"],
        "jobs_list": [
            "/admin/jobs",
            "/admin/jobs?status=pending&limit=200",
            "/admin/jobs?status=running",
            "/admin/jobs?gpu_type=h100&status=failed",
            "/admin/jobs?evaluation_id=331",
            "/admin/jobs?account_id=1",
            "/admin/jobs?sort=-started_at&per_page=25",
            "/admin/jobs?status=sleeping",
        ]
        + all_pages(world, "/admin/jobs"),
        "jobs_detail": [f"/admin/jobs/{i}" for i in job_ids] + ["/admin/jobs/999999"],
        "gpu_types_capacity_quota": ["/admin/gpu-types", "/admin/capacity", "/admin/quota"],
        "usage": [
            "/admin/usage",
            "/admin/usage?account_id=2",
            "/admin/usage?start=2026-02-01&end=2026-03-01",
            "/admin/usage?account_id=4&start=2026-01-01",
        ],
        "fleet": ["/admin/fleet", "/admin/fleet?state=running", "/admin/fleet?state=stopped"],
        "aws_prices": ["/admin/aws-prices", "/admin/aws-prices/m5.large/history"]
        + [f"/admin/aws-prices/{t}/history" for t in INSTANCE_TYPES],
        "credits": ["/admin/credits"] + [f"/admin/accounts/{i}/credits" for i in account_ids],
        "invoices": [
            "/admin/invoices?limit=200",
            "/admin/invoices?status=draft",
            "/admin/invoices?account_id=5&sort=period_start",
            "/admin/receivables",
        ]
        + [f"/admin/invoices/{row['id']}" for row in sorted(invoices, key=lambda r: r["id"])],
        "costs": [
            "/admin/costs/uncosted",
            "/admin/costs/by-evaluation",
            "/admin/costs/by-evaluation?account_id=2",
            "/admin/costs/by-month",
            "/admin/costs/by-account",
        ]
        + [f"/admin/costs/evaluations/{i}" for i in evaluation_ids]
        + [
            f"/admin/costs/{cut}?month={month}"
            for cut in ("by-account", "by-suite", "by-instance-type", "wasted")
            for month in MONTHS
        ],
        "margin": [
            "/admin/margin/by-month",
            "/admin/margin/by-evaluation",
            "/admin/margin/by-evaluation?account_id=3",
        ]
        + [
            f"/admin/margin/{cut}?month={month}"
            for cut in ("by-account", "by-suite")
            for month in MONTHS
        ],
        "commitments": [
            "/admin/commitments",
            "/admin/commitments?month=2025-11",
            "/admin/commitments?month=2026-02",
            "/admin/commitments?instance_type=p5.4xlarge",
            "/admin/commitments?instance_type=g6.xlarge",
            "/admin/commitments?month=February",
            "/admin/commitments/utilisation",
            "/admin/commitments/utilisation?open=1",
        ]
        + [f"/admin/commitments/utilisation?month={month}" for month in MONTHS],
        "budget": [
            "/admin/budgets",
            "/admin/budget/status",
            "/admin/budget/status?month=2025-10",
            "/admin/budget/status?month=soon",
            "/admin/budget/alerts",
            "/admin/budget/alerts?month=2026-01",
            "/admin/budget/alerts?month=2026-02",
        ]
        + [f"/admin/budget/status?month={month}" for month in MONTHS],
        "reconcile": [
            "/admin/reconcile/bills",
            "/admin/reconcile/runs",
            "/admin/reconcile/runs?month=2025-12",
            "/admin/reconcile/runs?month=2026-02",
            "/admin/reconcile/2025-11",
            "/admin/reconcile/2025-12?all=1",
            "/admin/reconcile/2026-01?status=matched",
            "/admin/reconcile/2026-01?status=drift",
            "/admin/reconcile/2026-02",
            "/admin/reconcile/2026-13",
        ]
        + [f"/admin/reconcile/{month}/expected" for month in MONTHS],
        "exports": ["/admin/exports", "/admin/exports?month=2025-12", "/admin/exports?month=2026-02"],
        "zones": [
            "/admin/zones/health",
            "/admin/zones/health?window_days=14",
            "/admin/zones/health?window_days=120",
            "/admin/zones/health?window_days=0",
        ],
    }
    return {
        name: [call(world, harness.ADMIN_TOKEN, "GET", path) for path in paths]
        for name, paths in groups.items()
    }


def customer_get(world) -> dict[str, list[dict]]:
    out = {}
    all_evaluations = world.pages("/admin/evaluations")
    all_invoices = world.pages("/admin/invoices")
    for account_id, key in sorted(world.keys().items()):
        own = sorted(r["id"] for r in all_evaluations if r["account_id"] == account_id)
        open_ones = [
            r["id"]
            for r in all_evaluations
            if r["account_id"] == account_id and r["status"] in ("queued", "running")
        ]
        other = next(r["id"] for r in all_evaluations if r["account_id"] != account_id)
        own_invoices = sorted(r["id"] for r in all_invoices if r["account_id"] == account_id)
        other_invoice = next(r["id"] for r in all_invoices if r["account_id"] != account_id)
        paths = [
            "/account",
            "/suites",
            "/prices",
            "/credits",
            "/charges/unbilled",
            "/evaluations",
            "/evaluations?limit=200",
            "/evaluations?status=running",
            "/evaluations?sort=-trials_requested&per_page=10",
            "/events",
            "/events?limit=200",
            "/events?name=evaluation.partial",
            "/invoices",
            "/invoices?status=paid",
        ]
        paths += [f"/evaluations/{i}" for i in sorted(set(own[:3] + own[-3:] + open_ones))]
        paths += [f"/evaluations/{other}", "/evaluations/999999"]
        paths += [f"/invoices/{i}" for i in own_invoices] + [f"/invoices/{other_invoice}"]
        entries = [call(world, key, "GET", path) for path in paths]
        for suite, trials in (("swe-long-horizon", 25), ("vision-quick", 400)):
            entries.append(
                call(world, key, "POST", "/evaluations/quote", {"suite": suite, "trials": trials})
            )
        out[str(account_id)] = entries
    return out


# Admin answers on production that the migration must not change, or whose legacy
# figures the history tests start from.
PROD_BODIES = (
    ["/admin/aws-prices", "/admin/quota", "/admin/capacity", "/admin/gpu-types"]
    + [f"/admin/aws-prices/{t}/history" for t in INSTANCE_TYPES]
    + ["/admin/costs/by-month", "/admin/margin/by-month"]
    # 0011: "budget alerts already raised, journals already exported, and bills and
    # reconciliation runs already recorded: they stay"
    + ["/admin/budgets", "/admin/budget/alerts", "/admin/exports", "/admin/reconcile/bills",
       "/admin/reconcile/runs", "/admin/commitments"]
)

# Groups whose legacy status on production is an accident of the hand-written rows
# (the legacy reconciliation refuses a SKU it meets in February), not a precedent.
PROD_SKIP = ("/admin/reconcile/2026-02/expected",)


def journals(world) -> dict:
    """The journal of every month as the legacy app exports it (each call records an
    export, so this runs on a world of its own, after everything else)."""
    out = {}
    for month in MONTHS:
        status, body = world.admin_raw("GET", f"/admin/exports/journal?month={month}")
        assert status == 200, (month, status, body)
        code, text = world.admin_text(f"/admin/exports/journal?month={month}&format=csv")
        assert code == 200, (month, code)
        out[month] = {"document": body["data"], "csv": text}
    return out


def prod_admin_get(world) -> dict:
    routes = {
        group: [
            {"method": e["method"], "path": e["path"], "status": e["status"]}
            for e in entries
            if e["path"] not in PROD_SKIP
        ]
        for group, entries in admin_get(world).items()
    }
    failed = [e for entries in routes.values() for e in entries if e["status"] >= 500]
    assert not failed, f"the legacy app fails on production: {failed}"
    return {
        "routes": routes,
        "bodies": {path: world.get(path) for path in PROD_BODIES},
        "job_names": {str(row["id"]): row["name"] for row in world.jobs()},
    }


def prod(tmp: Path) -> None:
    world = harness.World(harness.untar_prod(tmp / "prod"))
    world.activate()
    assert_legacy(world)
    write("prod_customer_get.json", customer_get(world))
    write("prod_admin_get.json", prod_admin_get(world))
    # After the reads: each journal export is recorded.
    write("prod_journal.json", journals(world))


def cli_commands(world) -> tuple[list[list[str]], list[list[str]]]:
    evaluation_ids, job_ids = sample_ids(world)
    outbox = world.outbox()
    emails = {}
    for row in outbox:
        emails.setdefault(row["event_name"], row["id"])
    emails["last"] = outbox[-1]["id"]
    invoices = sorted(r["id"] for r in world.pages("/admin/invoices"))
    commands = [
        ["account", "list"],
        ["quota", "show"],
        ["suite", "list"],
        ["suite", "list", "--active"],
        ["evaluation", "list", "--limit", "500"],
        ["evaluation", "list", "--status", "running"],
        ["evaluation", "list", "--account", "2", "--limit", "20"],
        ["job", "list", "--limit", "3000"],
        ["job", "list", "--status", "pending", "--limit", "100"],
        ["job", "list", "--account", "1"],
        ["fleet", "list", "--state", "running"],
        ["events", "tail", "-n", "300"],
        ["events", "tail", "--name", "aws.instance.lost", "-n", "45"],
        ["events", "tail", "--name", "aws.instance.launched", "-n", "30"],
        ["events", "tail", "--name", "aws.instance.terminated", "-n", "30"],
        ["events", "tail", "--name", "job.start_deferred"],
        ["events", "tail", "--name", "quota.changed"],
        ["price", "list"],
        ["price", "history"],
        ["price", "history", "swe-long-horizon"],
        ["aws-price", "list"],
        ["aws-price", "history"],
        ["aws-price", "history", "p5.4xlarge"],
        ["discount", "list"],
        ["credit", "balances"],
        ["invoice", "list", "--limit", "100"],
        ["invoice", "list", "--status", "draft"],
        ["invoice", "receivables"],
        ["cost", "uncosted"],
        ["cost", "by-evaluation"],
        ["cost", "by-evaluation", "--account", "2"],
        ["cost", "by-month"],
        ["margin", "by-month"],
        ["margin", "by-evaluation"],
        ["margin", "by-evaluation", "--account", "3"],
        ["report", "list"],
        ["outbox", "list", "--limit", "1000"],
        ["outbox", "list", "--pending"],
        ["commitment", "list"],
        ["commitment", "list", "--month", "2025-11"],
        ["commitment", "list", "--type", "p5.4xlarge"],
        ["commitment", "utilisation"],
        ["commitment", "utilisation", "2026-01"],
        ["commitment", "utilisation", "--open"],
        ["budget", "list"],
        ["budget", "status"],
        ["budget", "status", "2026-01"],
        ["budget", "status", "2025-12"],
        ["budget", "history"],
        ["budget", "alerts"],
        ["budget", "alerts", "--month", "2025-12"],
        ["reconcile", "bills"],
        ["reconcile", "show", "2026-01"],
        ["reconcile", "show", "2025-11", "--all"],
        ["reconcile", "show", "2025-12", "--status", "matched"],
        ["export", "list"],
        ["export", "list", "--month", "2026-01"],
        ["zone", "health"],
        ["zone", "health", "--window-days", "30"],
        ["events", "tail", "--name", "budget.forecast_warning"],
        ["events", "tail", "--name", "aws.commitment.purchased"],
        ["events", "tail", "--name", "reconcile.completed"],
        ["events", "tail", "--name", "aws.bill.imported"],
    ]
    commands += [["evaluation", "show", str(i)] for i in evaluation_ids[:4] + evaluation_ids[-6:]]
    commands += [["job", "show", str(i)] for i in job_ids[:3] + job_ids[-9:]]
    commands += [["credit", "show", str(i)] for i in (2, 5, 9)]
    commands += [["credit", "ledger", str(i)] for i in (2, 5, 9)]
    commands += [["invoice", "show", str(i)] for i in invoices[:2] + invoices[-4:]]
    commands += [["cost", "evaluation", str(i)] for i in evaluation_ids[:2] + evaluation_ids[-3:]]
    commands += [["outbox", "show", str(i)] for i in sorted(set(emails.values()))]
    for month in ("2025-12", "2026-02"):
        commands += [
            ["cost", cut, month] for cut in ("by-account", "by-suite", "by-instance-type", "wasted")
        ]
        commands += [["margin", cut, month] for cut in ("by-account", "by-suite")]
    reports = [
        ["aws_spend"],
        ["aws_spend", "-p", "start=2025-11-01"],
        ["capacity_headroom"],
        ["capacity_headroom", "-p", "window_days=14"],
        ["fleet_utilisation"],
        ["fleet_utilisation", "-p", "start=2026-01-10", "-p", "end=2026-01-20"],
        ["fleet_utilisation", "-p", "gpu_type=h100"],
        ["queue_wait"],
        ["queue_wait", "-p", "start=2025-11-01", "-p", "slow_after_s=600"],
        ["job_outcomes"],
        ["job_outcomes", "-p", "start=2025-11-01"],
        ["commitment_utilisation"],
        ["commitment_utilisation", "-p", "start=2026-01-01"],
        ["budget_burn"],
        ["job_cost_audit"],
        ["job_cost_audit", "-p", "start=2026-02-01"],
        ["zone_health"],
        ["zone_health", "-p", "window_days=30"],
    ]
    commands += [["report", "run", *r] for r in reports]
    files = [["report", "run", *r, "--format", "csv"] for r in reports]
    # Commands that print a file and take no --format.
    files += [["reconcile", "expected", month] for month in MONTHS[:4]]
    return commands, files


def run_cli(world, commands: list[list[str]], as_json: bool) -> dict:
    def one(args):
        if as_json:
            return " ".join(args), world.cli_json(*args)
        return " ".join(args), world.cli(*args).stdout

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(one, commands))


def strip_event_ids(steps, answers) -> None:
    """Event ids in a live session depend on how many events the app chose to emit."""
    for step, answer in zip(steps, answers):
        if step[0] == "cli" and step[1][:2] == ["events", "tail"] and answer["exit"] == 0:
            for event in answer["out"]:
                event.pop("id", None)


def seed_totals(tmp: Path) -> dict:
    """Seed an empty var directory with the legacy app and keep what it prints."""
    var = tmp / "reseed"
    var.mkdir()
    world = harness.World(var)
    proc = subprocess.run(
        [sys.executable, "-m", "plentiful.seed", "--var-dir", str(var)],
        env=world.env(),
        capture_output=True,
        text=True,
        check=True,
    )
    wanted = ("history", "revenue_usd", "aws_cost_usd", "margin_usd")
    lines = [" ".join(l.split()) for l in proc.stdout.splitlines() if l.startswith(wanted)]
    pristine = harness.World(harness.untar_seed(tmp / "pristine"))
    assert world.data_dump() == pristine.data_dump(), "seed-var.tar.gz is not what the seed builds"
    assert json.loads((var / "aws_state.json").read_text()) == json.loads(
        (pristine.var_dir / "aws_state.json").read_text()
    )
    for bill in sorted((pristine.var_dir / "aws-bills").iterdir()):
        assert (var / "aws-bills" / bill.name).read_bytes() == bill.read_bytes(), bill.name
    return {"summary_lines": lines, "migrations": pristine.migrations()}


def write(name: str, value) -> None:
    path = harness.EXPECTED_DIR / name
    path.write_text(json.dumps(value, separators=(",", ":"), sort_keys=False) + "\n")
    print(f"{name}: {path.stat().st_size / 1024:.0f} KiB")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-seed", action="store_true", help="Do not rebuild seed.json.")
    parser.add_argument(
        "--prod", action="store_true", help="Snapshot production (app-data-snapshot.tar.gz) instead."
    )
    args = parser.parse_args()
    harness.EXPECTED_DIR.mkdir(exist_ok=True)

    if args.prod:
        with tempfile.TemporaryDirectory() as tmp_name:
            prod(Path(tmp_name))
        return

    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        world = fresh_world(tmp, "snapshot")
        shipped = assert_legacy(world)
        # CLI first: the API writes a request log, the read-only commands write nothing.
        commands, csv_commands = cli_commands(world)
        write("cli.json", run_cli(world, commands, as_json=True))
        write("reports_csv.json", run_cli(world, csv_commands, as_json=False))
        write("admin_get.json", admin_get(world))
        write("customer_get.json", customer_get(world))

        played = {}
        for name, steps in scenarios.SCENARIOS.items():
            answers = scenarios.play(fresh_world(tmp, name), steps)
            strip_event_ids(steps, answers)
            played[name] = answers
        write("scenarios.json", played)
        write("journal.json", journals(fresh_world(tmp, "journal")))

        if not args.skip_seed:
            write("seed.json", seed_totals(tmp))
        else:
            kept = harness.expected("seed.json")
            kept["migrations"] = shipped
            write("seed.json", kept)


if __name__ == "__main__":
    main()
