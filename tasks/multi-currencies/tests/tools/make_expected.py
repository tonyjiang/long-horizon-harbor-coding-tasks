"""Build ``expected/*.json``: the legacy app's answers, on the seeded data and on production.

Run it with a Python that has the *legacy* app installed (``plentiful`` on PATH must be
the legacy command too):

    python tests/tools/make_expected.py            # the seeded data
    python tests/tools/make_expected.py --prod     # production

It works on throwaway copies of ``seed-var.tar.gz`` and ``app-data-snapshot.tar.gz`` and never
touches the app. Seeded data (every account has always been a dollar account):

    admin_get.json      every existing admin GET route, in groups
    customer_get.json   every customer GET route (and quotes) for each account
    cli.json            read-only commands, --format json
    cli_tables.json     the default table output of the commands whose tables gain a
                        trailing ``currency`` column (decision 0007)
    reports_csv.json    the nine reports as CSV
    journals.json       the journal of every month, JSON (route) and CSV (command)
    scenarios.json      the scripted dollar sessions in scenarios.py
    seed.json           the totals ``python -m plentiful.seed`` prints

Production (``--prod``), the answers the upgrade must leave alone:

    prod_customer_get.json   every customer GET route (and quotes) for each account
    prod_admin_get.json      cost-side admin routes, and the export records
    prod_log.json            the whole event log and outbox

``truth.json`` (the answer key for production's history) is copied in by hand from the
designer's working area; this tool does not make it.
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
REPORTS = [
    ["aws_spend"],
    ["aws_spend", "-p", "start=2025-11-01"],
    ["budget_burn"],
    ["capacity_headroom"],
    ["commitment_utilisation"],
    ["fleet_utilisation"],
    ["fleet_utilisation", "-p", "start=2026-01-10", "-p", "end=2026-01-20"],
    ["job_cost_audit"],
    ["job_outcomes"],
    ["job_outcomes", "-p", "start=2025-11-01"],
    ["queue_wait"],
    ["zone_health"],
]
# Commands whose table gains a trailing currency column (0007, "The CLI").
TABLE_COMMANDS = [
    ["account", "list"],
    ["invoice", "list", "--limit", "100"],
    ["invoice", "show", "8"],
    ["invoice", "show", "30"],
    ["credit", "show", "3"],
    ["credit", "show", "9"],
    ["credit", "balances"],
    ["credit", "ledger", "3"],
    ["credit", "ledger", "9"],
    ["invoice", "receivables"],
]


def fresh_world(tmp: Path, name: str, prod: bool = False) -> harness.World:
    untar = harness.untar_prod if prod else harness.untar_seed
    world = harness.World(untar(tmp / name))
    world.activate()
    world.upgrade()
    return world


def call(world, token, method, path, body=None) -> dict:
    status, payload = world.request(token, method, path, body)
    entry = {"method": method, "path": path, "status": status, "body": payload}
    if body is not None:
        entry["send"] = body
    return entry


def sample_ids(world) -> tuple[list[int], list[int]]:
    """A spread of evaluation and job ids: every status."""
    evaluations = world.pages("/admin/evaluations")
    by_status: dict[str, list[int]] = {}
    for row in sorted(evaluations, key=lambda r: r["id"]):
        by_status.setdefault(row["status"], []).append(row["id"])
    evaluation_ids = {1, 2, 158, 200, 220, 337}
    for status, ids in by_status.items():
        evaluation_ids.update(ids[:3] + ids[-2:])
    evaluation_ids.update(by_status.get("running", []) + by_status.get("queued", []))
    jobs = sorted(world.jobs(), key=lambda r: r["id"])
    seen: dict[tuple, int] = {}
    job_ids = {1, 61, 782, 1595, 2246}
    for row in jobs:
        key = (row["status"], row["failure_reason"], row["gpu_type"])
        seen[key] = seen.get(key, 0) + 1
        if seen[key] <= 2:
            job_ids.add(row["id"])
    return sorted(evaluation_ids), sorted(job_ids)


def all_pages(world, path: str) -> list[str]:
    urls, cursor = [], None
    separator = "&" if "?" in path else "?"
    while True:
        url = f"{path}{separator}limit=200" + (f"&cursor={cursor}" if cursor else "")
        urls.append(url)
        pagination = world.admin("GET", url).get("pagination") or {}
        if not pagination.get("has_more"):
            return urls
        cursor = pagination["next_cursor"]


def cost_groups(world, evaluation_ids, job_ids) -> dict[str, list[str]]:
    """Admin routes about what we pay AWS, and operations: no customer money in them."""
    return {
        "jobs_list": [
            "/admin/jobs",
            "/admin/jobs?status=pending&limit=200",
            "/admin/jobs?status=running",
            "/admin/jobs?gpu_type=h100&status=failed",
            "/admin/jobs?account_id=1",
        ]
        + all_pages(world, "/admin/jobs"),
        "jobs_detail": [f"/admin/jobs/{i}" for i in job_ids] + ["/admin/jobs/999999"],
        "gpu_types_capacity_quota": ["/admin/gpu-types", "/admin/capacity", "/admin/quota"],
        "usage": [
            "/admin/usage",
            "/admin/usage?account_id=2",
            "/admin/usage?start=2026-02-01&end=2026-03-01",
        ],
        "fleet": ["/admin/fleet", "/admin/fleet?state=running", "/admin/fleet?state=stopped"],
        "aws_prices": ["/admin/aws-prices"]
        + [f"/admin/aws-prices/{t}/history" for t in INSTANCE_TYPES],
        "costs": [
            "/admin/costs/uncosted",
            "/admin/costs/by-evaluation",
            "/admin/costs/by-evaluation?account_id=4",
            "/admin/costs/by-month",
            "/admin/costs/by-account",
        ]
        + [f"/admin/costs/evaluations/{i}" for i in evaluation_ids]
        + [
            f"/admin/costs/{cut}?month={month}"
            for cut in ("by-account", "by-suite", "by-instance-type", "wasted")
            for month in MONTHS
        ],
        "finops": [
            "/admin/commitments",
            "/admin/commitments/utilisation",
            "/admin/budgets",
            "/admin/budget/status",
            "/admin/budget/alerts",
            "/admin/reconcile/bills",
            "/admin/reconcile/runs",
            "/admin/zones/health",
        ]
        + [f"/admin/reconcile/{m}" for m in MONTHS[:3]]
        + [f"/admin/reconcile/{m}/expected" for m in MONTHS[:4]],
    }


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
            "/admin/evaluations?suite=vision-quick&limit=5",
            "/admin/evaluations?account_id=2&sort=-submitted_at&per_page=20&page=2",
        ]
        + all_pages(world, "/admin/evaluations"),
        "evaluations_detail": [f"/admin/evaluations/{i}" for i in evaluation_ids]
        + ["/admin/evaluations/999999"],
        "credits": ["/admin/credits"] + [f"/admin/accounts/{i}/credits" for i in account_ids],
        "invoices": [
            "/admin/invoices?limit=200",
            "/admin/invoices?status=draft",
            "/admin/invoices?account_id=5&sort=period_start",
            "/admin/receivables",
        ]
        + [f"/admin/invoices/{row['id']}" for row in sorted(invoices, key=lambda r: r["id"])],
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
        "exports": ["/admin/exports"],
    }
    groups.update(cost_groups(world, evaluation_ids, job_ids))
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
        for suite, trials in (("swe-long-horizon", 25), ("vision-quick", 400), ("code-repair", 7)):
            entries.append(
                call(world, key, "POST", "/evaluations/quote", {"suite": suite, "trials": trials})
            )
        out[str(account_id)] = entries
    return out


def cli_commands(world) -> list[list[str]]:
    evaluation_ids, job_ids = sample_ids(world)
    outbox = world.outbox()
    emails = sorted({row["id"] for row in outbox[:3] + outbox[-3:]})
    invoices = sorted(r["id"] for r in world.pages("/admin/invoices"))
    commands = [
        ["account", "list"],
        ["quota", "show"],
        ["suite", "list"],
        ["suite", "list", "--active"],
        ["evaluation", "list", "--limit", "500"],
        ["evaluation", "list", "--account", "2", "--limit", "20"],
        ["job", "list", "--limit", "3000"],
        ["fleet", "list", "--state", "running"],
        ["events", "tail", "-n", "300"],
        ["events", "tail", "--name", "invoice.issued", "-n", "40"],
        ["events", "tail", "--name", "invoice.paid", "-n", "40"],
        ["events", "tail", "--name", "credit.granted", "-n", "40"],
        ["price", "list"],
        ["price", "history"],
        ["price", "history", "swe-long-horizon"],
        ["aws-price", "list"],
        ["aws-price", "history"],
        ["discount", "list"],
        ["credit", "balances"],
        ["invoice", "list", "--limit", "100"],
        ["invoice", "list", "--status", "draft"],
        ["invoice", "list", "--account", "4"],
        ["invoice", "receivables"],
        ["cost", "uncosted"],
        ["cost", "by-evaluation"],
        ["cost", "by-month"],
        ["margin", "by-month"],
        ["margin", "by-evaluation"],
        ["margin", "by-evaluation", "--account", "3"],
        ["report", "list"],
        ["outbox", "list", "--limit", "1000"],
        ["commitment", "list"],
        ["commitment", "utilisation"],
        ["budget", "list"],
        ["budget", "status"],
        ["budget", "history"],
        ["budget", "alerts"],
        ["reconcile", "bills"],
        ["reconcile", "show", "2026-01"],
        ["export", "list"],
        ["zone", "health"],
    ]
    commands += [["evaluation", "show", str(i)] for i in evaluation_ids[:3] + evaluation_ids[-3:]]
    commands += [["job", "show", str(i)] for i in job_ids[:2] + job_ids[-2:]]
    commands += [["credit", "show", str(i)] for i in (3, 5, 6, 9)]
    commands += [["credit", "ledger", str(i)] for i in (3, 5, 6, 9)]
    commands += [["invoice", "show", str(i)] for i in invoices[:2] + invoices[-6:]]
    commands += [["cost", "evaluation", str(i)] for i in evaluation_ids[:2]]
    commands += [["outbox", "show", str(i)] for i in emails]
    for month in ("2025-12", "2026-02"):
        commands += [["cost", cut, month] for cut in ("by-account", "by-suite", "wasted")]
        commands += [["margin", cut, month] for cut in ("by-account", "by-suite")]
    return commands


def run_cli(world, commands: list[list[str]], as_json: bool) -> dict:
    def one(args):
        if as_json:
            return " ".join(args), world.cli_json(*args)
        return " ".join(args), world.cli(*args).stdout

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(one, commands))


def journals(world) -> dict:
    out = {}
    for month in MONTHS:
        status, body = world.admin_raw("GET", f"/admin/exports/journal?month={month}")
        out[month] = {
            "status": status,
            "json": body,
            "csv": world.cli("export", "journal", "--month", month, "--format", "csv").stdout,
        }
    return out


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
    return {"summary_lines": lines}


def write(name: str, value) -> None:
    path = harness.EXPECTED_DIR / name
    path.write_text(json.dumps(value, separators=(",", ":"), sort_keys=False) + "\n")
    print(f"{name}: {path.stat().st_size / 1024:.0f} KiB")


def prod(tmp: Path) -> None:
    world = fresh_world(tmp, "prod", prod=True)
    assert [v for v, _ in world.migrations()] == harness.LEGACY_MIGRATIONS, (
        "this is not the legacy app"
    )
    write("prod_customer_get.json", customer_get(world))
    evaluation_ids, job_ids = sample_ids(world)
    groups = cost_groups(world, evaluation_ids, job_ids)
    groups["exports"] = ["/admin/exports"]
    answers = {
        name: [call(world, harness.ADMIN_TOKEN, "GET", path) for path in paths]
        for name, paths in groups.items()
    }
    failed = [e["path"] for entries in answers.values() for e in entries if e["status"] >= 500]
    assert not failed, f"the legacy app fails on production: {failed}"
    write("prod_admin_get.json", answers)
    write(
        "prod_log.json",
        {"events": world.events(100000), "outbox": world.outbox()},
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-seed", action="store_true", help="Do not rebuild seed.json.")
    parser.add_argument("--prod", action="store_true", help="Snapshot production instead.")
    args = parser.parse_args()
    harness.EXPECTED_DIR.mkdir(exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        if args.prod:
            prod(tmp)
            return
        world = fresh_world(tmp, "snapshot")
        assert [v for v, _ in world.migrations()] == harness.LEGACY_MIGRATIONS, (
            "this is not the legacy app"
        )
        # CLI first: the API writes a request log, the read-only commands write nothing.
        write("cli.json", run_cli(world, cli_commands(world), as_json=True))
        write("cli_tables.json", run_cli(world, TABLE_COMMANDS, as_json=False))
        write(
            "reports_csv.json",
            run_cli(world, [["report", "run", *r, "--format", "csv"] for r in REPORTS], False),
        )
        write("admin_get.json", admin_get(world))
        write("customer_get.json", customer_get(world))
        write("journals.json", journals(fresh_world(tmp, "journals")))

        played = {}
        for name, steps in scenarios.SCENARIOS.items():
            w = fresh_world(tmp, name)
            w.drain()
            answers = scenarios.play(w, steps)
            strip_event_ids(steps, answers)
            played[name] = answers
        write("scenarios.json", played)

        if not args.skip_seed:
            write("seed.json", seed_totals(tmp))


if __name__ == "__main__":
    main()
