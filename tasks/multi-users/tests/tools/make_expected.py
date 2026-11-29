"""Build ``expected/*.json``: the legacy app's answers, before any upgrade.

Run it with a Python that has the *legacy* app installed (``plentiful`` on PATH must
be the legacy command too):

    python tests/tools/make_expected.py            # seeded data
    python tests/tools/make_expected.py --prod     # the copy of production

It works on throwaway copies of ``seed-var.tar.gz`` / ``app-data-snapshot.tar.gz`` and never
touches the app. ``truth.json`` (the designer's answer key) is copied in by hand.

Seeded data:

    admin_get.json      every existing admin GET route, in groups
    customer_get.json   every customer GET route (and quotes) for each account
    cli.json            read-only commands, --format json
    reports_csv.json    every report as CSV
    scenarios.json      the scripted sessions in scenarios.py
    seed.json           the totals ``python -m plentiful.seed`` prints

Production (``--prod``):

    prod_legacy.json    what the legacy app says about production before the upgrade:
                        accounts, evaluations, jobs, usage, invoices, credit, the outbox,
                        events (as digests), company-wide figures, figures by account,
                        each evaluation's charge by month,
                        every customer GET answer per legacy key, and the request log
                        (read from the pristine database file, since no legacy route
                        shows it).
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TESTS_DIR))

import harness  # noqa: E402
import scenarios  # noqa: E402

MONTHS = ["2025-11", "2025-12", "2026-01", "2026-02", "2026-03"]
PAST_MONTHS = MONTHS[:4]
SUITE_SLUGS = ["agentic-browse", "code-repair", "doc-understanding", "reasoning-xl",
               "swe-long-horizon", "vision-quick"]
INSTANCE_TYPES = ["g5.xlarge", "g6.xlarge", "p5.4xlarge"]
EVENT_CHUNK = 500


def fresh_world(tmp: Path, name: str, prod: bool = False) -> harness.World:
    untar = harness.untar_prod if prod else harness.untar_seed
    world = harness.World(untar(tmp / name))
    world.activate()
    world.upgrade()
    applied = world.migrations_applied()
    assert len(applied) == harness.LEGACY_MIGRATIONS, (
        f"this is not the legacy app: it has {len(applied)} migrations"
    )
    return world


def call(world, token, method, path, body=None) -> dict:
    status, payload = world.request(token, method, path, body)
    entry = {"method": method, "path": path, "status": status, "body": payload}
    if body is not None:
        entry["send"] = body
    return entry


def sample_ids(world) -> tuple[list[int], list[int]]:
    """A spread of evaluation and job ids: every status and every way of ending."""
    evaluations = world.pages("/admin/evaluations")
    by_status: dict[str, list[int]] = {}
    for row in sorted(evaluations, key=lambda r: r["id"]):
        by_status.setdefault(row["status"], []).append(row["id"])
    evaluation_ids = {1, 2, 337}
    for ids in by_status.values():
        evaluation_ids.update(ids[:3] + ids[-2:])
    evaluation_ids.update(by_status.get("running", []) + by_status.get("queued", []))

    jobs = sorted(world.pages("/admin/jobs"), key=lambda r: r["id"])
    seen: dict[tuple, int] = {}
    job_ids = {1, jobs[-1]["id"]}
    for row in jobs:
        key = (row["status"], row["failure_reason"], row["gpu_type"], row["gpu_count"])
        seen[key] = seen.get(key, 0) + 1
        if seen[key] <= 2:
            job_ids.add(row["id"])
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
    account_ids = sorted(world.accounts())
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
        "credits": ["/admin/credits"] + [f"/admin/accounts/{i}/credits" for i in account_ids]
        + ["/admin/accounts/999/credits"],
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
        "commitments_budgets": [
            "/admin/commitments",
            "/admin/commitments?month=2026-01",
            "/admin/commitments/utilisation",
            "/admin/commitments/utilisation?month=2026-02",
            "/admin/budgets",
            "/admin/budget/status",
            "/admin/budget/alerts",
        ],
        # Not here: /admin/exports/journal, which records an export and an event each time
        # it is read. It is in the invoicing session of scenarios.py instead.
        "reconcile": [
            "/admin/reconcile/bills",
            "/admin/reconcile/runs",
        ]
        + [f"/admin/reconcile/{month}" for month in MONTHS],
        # Not here: /admin/exports/contacts, which records an export like the journal.
        # It is in the integrations session of scenarios.py.
        "integrations": [
            "/admin/webhooks/deliveries?limit=1000",
            "/admin/webhooks/deliveries?account_id=4&status=failed",
            "/admin/webhooks/deliveries?status=pending",
            "/admin/webhooks/deliveries?account_id=5&limit=7",
            "/admin/webhooks/deliveries?status=sleeping",
            "/admin/rate-limits",
            "/admin/digests?day=2026-02-27",
            "/admin/digests?account_id=2",
            "/admin/digests?day=2026-13-01",
        ],
    }
    return {
        name: [call(world, harness.ADMIN_TOKEN, "GET", path) for path in paths]
        for name, paths in groups.items()
    }


def customer_paths(world, account_id: int, all_evaluations, all_invoices,
                   every_evaluation: bool = False) -> list[str]:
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
        "/events?since=0&limit=200",
        "/events?since=14000",
        "/events?since=-1",
        "/invoices",
        "/invoices?status=paid",
    ]
    shown = own if every_evaluation else sorted(set(own[:3] + own[-3:] + open_ones))
    paths += [f"/evaluations/{i}" for i in shown]
    paths += [f"/evaluations/{other}", "/evaluations/999999"]
    paths += [f"/invoices/{i}" for i in own_invoices] + [f"/invoices/{other_invoice}"]
    return paths


def customer_get(world) -> dict[str, list[dict]]:
    out = {}
    all_evaluations = world.pages("/admin/evaluations")
    all_invoices = world.pages("/admin/invoices")
    for account_id, account in sorted(world.accounts().items()):
        key = account["api_key"]
        paths = customer_paths(world, account_id, all_evaluations, all_invoices)
        entries = [call(world, key, "GET", path) for path in paths]
        for suite, trials in (("swe-long-horizon", 25), ("vision-quick", 400)):
            entries.append(
                call(world, key, "POST", "/evaluations/quote", {"suite": suite, "trials": trials})
            )
        out[str(account_id)] = entries
    return out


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
        ["events", "tail", "--name", "account.created"],
        ["events", "tail", "--name", "invoice.issued", "-n", "40"],
        ["events", "tail", "--name", "credit.granted"],
        ["price", "list"],
        ["price", "history"],
        ["price", "history", "swe-long-horizon"],
        ["aws-price", "list"],
        ["aws-price", "history"],
        ["discount", "list"],
        ["credit", "balances"],
        ["invoice", "list", "--limit", "100"],
        ["invoice", "list", "--status", "draft"],
        ["invoice", "list", "--account", "3"],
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
        ["outbox", "list", "--account", "2", "--limit", "1000"],
        ["commitment", "list"],
        ["commitment", "utilisation"],
        ["budget", "list"],
        ["budget", "status"],
        ["budget", "history"],
        ["budget", "alerts"],
        ["reconcile", "bills"],
        ["reconcile", "show", "2026-01"],
        ["zone", "health"],
        ["db", "status"],
        ["webhook", "list", "--limit", "1000"],
        ["webhook", "list", "--account", "4", "--status", "failed"],
        ["ratelimit", "list"],
        ["digest", "list"],
        ["digest", "list", "--day", "2026-02-27"],
        ["digest", "list", "--account", "3"],
        ["export", "list", "--kind", "contacts"],
        ["export", "list"],
    ]
    commands += [["evaluation", "show", str(i)] for i in evaluation_ids[:4] + evaluation_ids[-6:]]
    commands += [["job", "show", str(i)] for i in job_ids[:3] + job_ids[-5:]]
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
    names = [row["name"] for row in world.cli_json("report", "list")]
    reports = [[name] for name in names]
    reports += [
        ["aws_spend", "-p", "start=2025-11-01"],
        ["fleet_utilisation", "-p", "start=2026-01-10", "-p", "end=2026-01-20"],
        ["queue_wait", "-p", "start=2025-11-01", "-p", "slow_after_s=600"],
        ["job_outcomes", "-p", "start=2025-11-01"],
        ["job_outcomes", "-p", "start=2026-01-01", "-p", "end=2026-02-01"],
    ]
    return commands, [["report", "run", *r, "--format", "csv"] for r in reports]


def run_cli(world, commands: list[list[str]], as_json: bool) -> dict:
    def one(args):
        if as_json:
            return " ".join(args), world.cli_json(*args)
        return " ".join(args), world.cli(*args).stdout

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(one, commands))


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
    lines = [" ".join(line.split()) for line in proc.stdout.splitlines() if line.strip()]
    pristine = harness.World(harness.untar_seed(tmp / "pristine"))
    assert world.data_dump() == pristine.data_dump(), "seed-var.tar.gz is not what the seed builds"
    assert json.loads((var / "aws_state.json").read_text()) == json.loads(
        (pristine.var_dir / "aws_state.json").read_text()
    )
    return {"summary_lines": lines}


def charges_by_month(world, evaluations, by_account) -> list[list]:
    """``[evaluation id, month, trials, charge]`` for every evaluation and month with a
    charge, worked out from the shards as billing does (a delivered shard is charged in
    the month it finished, at the suite's price when the evaluation was submitted), and
    checked against the legacy margin by account."""
    history = {slug: world.get(f"/admin/suites/{slug}/prices") for slug in SUITE_SLUGS}
    rows, per_account = [], {}
    for evaluation in evaluations:
        prices = [p for p in history[evaluation["suite"]]
                  if p["effective_from"] <= evaluation["submitted_at"]]
        price = Decimal(max(prices, key=lambda p: p["effective_from"])["usd_per_trial"])
        months: dict[str, int] = {}
        for shard in world.evaluation(evaluation["id"])["shards"]:
            if shard["status"] == "succeeded":
                month = shard["finished_at"][:7]
                months[month] = months.get(month, 0) + shard["trials_completed"]
        for month, trials in sorted(months.items()):
            charge = price * trials
            rows.append([evaluation["id"], month, trials, harness.money(charge)])
            key = (month, evaluation["account_id"])
            per_account[key] = per_account.get(key, 0) + charge
    for name, table in by_account.items():
        kind, month = name.split("/")
        if kind != "margin":
            continue
        for row in table:
            mine = per_account.get((month, row["account_id"]), 0)
            assert Decimal(row["charge_usd"]) == mine, (month, row["account_name"], mine)
    return rows


def prod(tmp: Path) -> None:
    world = fresh_world(tmp, "prod", prod=True)

    # The request log first, from the pristine file: every later call adds rows.
    conn = sqlite3.connect(world.var_dir / "plentiful.db")
    conn.row_factory = sqlite3.Row
    request_log = [dict(row) for row in conn.execute(
        "SELECT id, account_id, method, path, status, created_at FROM api_request_log ORDER BY id"
    )]
    conn.close()

    out: dict = {"request_log": request_log}
    # CLI before the API, for the same reason.
    outbox = world.outbox()
    out["outbox"] = outbox
    out["outbox_by_account"] = {
        str(i): [row["id"] for row in world.outbox(i)] for i in range(1, 17)
    }
    # Bodies of a sample (harness.outbox_sample); outbox_sha256 in the answer key covers all.
    sample = harness.outbox_sample(outbox, out["outbox_by_account"])
    with ThreadPoolExecutor(max_workers=4) as pool:
        out["outbox_bodies"] = {str(e["id"]): e for e in pool.map(world.outbox_show, sample)}
    events = world.events(1000000)
    out["events"] = {
        "count": len(events),
        "last_id": events[-1]["id"],
        "chunks": harness.event_digests(events, EVENT_CHUNK),
        "account_created": [e for e in events if e["name"] == "account.created"],
    }
    out["cli"] = run_cli(world, [
        ["report", "run", "job_outcomes", "-p", "start=2025-11-01", "--format", "json"],
        ["report", "run", "queue_wait", "-p", "start=2025-11-01", "--format", "json"],
        ["report", "run", "aws_spend", "-p", "start=2025-11-01", "--format", "json"],
        ["report", "run", "fleet_utilisation", "-p", "start=2026-02-01", "--format", "json"],
        ["report", "run", "capacity_headroom", "--format", "json"],
        ["report", "list", "--format", "json"],
    ], as_json=False)

    accounts = world.accounts()
    out["accounts"] = list(accounts.values())
    evaluations = world.pages("/admin/evaluations")
    invoices = world.pages("/admin/invoices")
    out["evaluations"] = sorted(evaluations, key=lambda r: r["id"])
    out["jobs"] = [
        {k: row[k] for k in ("id", "account_id", "evaluation_id", "name", "status", "gpu_type",
                             "gpu_count", "started_at", "ended_at", "failure_reason")}
        for row in sorted(world.pages("/admin/jobs"), key=lambda r: r["id"])
    ]
    out["usage"] = sorted(world.pages("/admin/usage"), key=lambda r: r["id"])
    out["invoices"] = {
        str(row["id"]): world.get(f"/admin/invoices/{row['id']}")
        for row in sorted(invoices, key=lambda r: r["id"])
    }
    out["credits"] = {
        str(i): world.get(f"/admin/accounts/{i}/credits") for i in sorted(accounts)
    }
    out["credit_balances"] = world.get("/admin/credits")
    out["receivables"] = world.get("/admin/receivables")

    company = (
        ["/admin/suites", "/admin/prices", "/admin/discounts", "/admin/gpu-types",
         "/admin/capacity", "/admin/quota", "/admin/aws-prices", "/admin/fleet",
         "/admin/costs/by-month", "/admin/margin/by-month", "/admin/costs/uncosted",
         "/admin/commitments", "/admin/commitments/utilisation", "/admin/budgets",
         "/admin/budget/status", "/admin/budget/alerts", "/admin/reconcile/bills",
         "/admin/reconcile/runs"]
        + [f"/admin/suites/{slug}/prices" for slug in SUITE_SLUGS]
        + [f"/admin/aws-prices/{t}/history" for t in INSTANCE_TYPES]
        + [f"/admin/costs/{cut}?month={m}" for cut in ("by-suite", "by-instance-type", "wasted")
           for m in MONTHS]
        + [f"/admin/margin/by-suite?month={m}" for m in MONTHS]
        + [f"/admin/reconcile/{m}" for m in PAST_MONTHS]
    )
    out["company"] = {path: call(world, harness.ADMIN_TOKEN, "GET", path) for path in company}
    out["by_account"] = {
        f"{kind}/{m}": world.get(f"/admin/{kind}/by-account?month={m}")
        for kind in ("costs", "margin") for m in MONTHS
    }
    out["by_evaluation"] = {
        kind: world.get(f"/admin/{kind}/by-evaluation") for kind in ("costs", "margin")
    }
    out["charges"] = charges_by_month(world, out["evaluations"], out["by_account"])
    # What customers' systems were sent: every webhook delivery record, every digest
    # item, the contacts files handed over, and each account's place in the feed.
    out["webhook_deliveries"] = world.get("/admin/webhooks/deliveries?limit=1000")
    out["digests"] = world.get("/admin/digests")
    out["rate_limits"] = world.get("/admin/rate-limits")
    out["contact_exports"] = world.cli_json("export", "list", "--kind", "contacts")
    # Last of the admin reads: reading a journal records an export and an event.
    out["journal"] = {m: world.get(f"/admin/exports/journal?month={m}") for m in PAST_MONTHS}

    customer = {}
    for account_id, account in sorted(accounts.items()):
        key = account["api_key"]
        paths = customer_paths(world, account_id, evaluations, invoices, every_evaluation=True)
        entries = [call(world, key, "GET", path) for path in paths]
        entries.append(call(world, key, "POST", "/evaluations/quote",
                            {"suite": "vision-quick", "trials": 400}))
        customer[str(account_id)] = entries
    out["customer"] = customer
    write("prod_legacy.json", out)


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

    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        if args.prod:
            prod(tmp)
            return
        world = fresh_world(tmp, "snapshot")
        # CLI first: the API writes a request log, the read-only commands write nothing.
        commands, csv_commands = cli_commands(world)
        write("cli.json", run_cli(world, commands, as_json=True))
        write("reports_csv.json", run_cli(world, csv_commands, as_json=False))
        # 0015: "What `plentiful margin` prints keeps its columns, in either format".
        write("cli_tables.json", run_cli(world, [
            ["margin", "by-account", "2026-02"], ["margin", "by-month"],
            ["margin", "by-suite", "2026-02"], ["margin", "by-evaluation", "--account", "3"],
        ], as_json=False))
        write("admin_get.json", admin_get(world))
        write("customer_get.json", customer_get(world))

        played = {}
        for name, steps in scenarios.SCENARIOS.items():
            played[name] = scenarios.play(fresh_world(tmp, name), steps)
        write("scenarios.json", played)

        if not args.skip_seed:
            write("seed.json", seed_totals(tmp))


if __name__ == "__main__":
    main()
