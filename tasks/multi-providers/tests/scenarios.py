"""Scripted sessions on the seeded data in which only AWS ever has quota.

``tools/make_expected.py`` plays each script against the legacy app and keeps
every answer in ``expected/scenarios.json``; ``test_frozen_flows.py`` plays
them against the migrated app and compares answer by answer.

A step is a tuple:

    ("admin", METHOD, path, body)             an admin API call
    ("customer", account_id, METHOD, path, body)   a customer API call
    ("cli", [args...])                        the plentiful command; "{var}" is the var dir
    ("clock", seconds)                        move the pinned clock forward
    ("write", filename, text)                 write a file into the var dir
    ("interrupt", job_id, n)                  AWS takes away the job's n-th instance
    ("aws_capacity", instance_type, limit)    rehearse an EC2 capacity cap (None lifts it)
    ("bill", filename, drop, extra)           POST a bill file from the var dir to
                                              /admin/reconcile/bills, without its line
                                              number ``drop`` (None keeps it whole)

The ids (evaluation 338, jobs 2247...) follow from the seed, which is
deterministic.
"""

from __future__ import annotations

import json

from harness import HALCYON, MERIDIAN, World

QUOTA_CSV = "gpu_type,quota\na10g,14\nl4,9\n"
PRICES_CSV = (
    "instance_type,usd_per_hour,effective_from\n"
    "g6.xlarge,0.8500,2026-02-15\n"
    "p5.4xlarge,6.0000,2026-03-01T00:00:00Z\n"
)

SCENARIOS: dict[str, list[tuple]] = {
    # The walkthrough in README.md, with half an hour of run time.
    "readme_walkthrough": [
        ("customer", MERIDIAN, "GET", "/account", None),
        ("customer", MERIDIAN, "POST", "/evaluations/quote",
         {"suite": "swe-long-horizon", "trials": 25}),
        ("customer", MERIDIAN, "POST", "/evaluations",
         {"suite": "swe-long-horizon", "model_name": "meridian-coder-v9", "trials": 25,
          "priority": 10}),
        ("admin", "GET", "/admin/capacity", None),
        ("admin", "POST", "/admin/scheduler/tick", None),
        ("admin", "PUT", "/admin/quota/a10g", {"quota": 18}),
        ("admin", "POST", "/admin/scheduler/tick", None),
        ("admin", "GET", "/admin/jobs?evaluation_id=338", None),
        ("admin", "GET", "/admin/jobs/2247", None),
        ("customer", MERIDIAN, "GET", "/evaluations/338", None),
        ("cli", ["job", "show", "2248", "--format", "json"]),
        ("clock", 1800),
        ("admin", "POST", "/admin/jobs/2247/result", {"trials_passed": 7}),
        ("clock", 45),
        ("admin", "POST", "/admin/jobs/2248/result", {"trials_passed": 9}),
        ("cli", ["job", "result", "2249", "--passed", "4", "--format", "json"]),
        ("customer", MERIDIAN, "GET", "/evaluations/338", None),
        ("customer", MERIDIAN, "GET", "/charges/unbilled", None),
        ("customer", MERIDIAN, "GET", "/events?evaluation_id=338", None),
        ("admin", "GET", "/admin/evaluations/338", None),
        ("admin", "GET", "/admin/costs/evaluations/338", None),
        ("admin", "GET", "/admin/margin/by-month", None),
        ("admin", "GET", "/admin/costs/by-month", None),
        ("admin", "GET", "/admin/costs/by-instance-type?month=2026-03", None),
        ("admin", "GET", "/admin/usage?start=2026-03-01", None),
        ("admin", "GET", "/admin/capacity", None),
        ("admin", "GET", "/admin/quota", None),
        ("admin", "GET", "/admin/gpu-types", None),
        ("cli", ["evaluation", "show", "338", "--format", "json"]),
        ("cli", ["cost", "evaluation", "338", "--format", "json"]),
        ("cli", ["quota", "show", "--format", "json"]),
        ("cli", ["report", "run", "capacity_headroom", "--format", "csv"]),
        ("cli", ["events", "tail", "--name", "job.started", "-n", "3", "--format", "json"]),
        ("cli", ["events", "tail", "--name", "aws.instance.launched", "-n", "6", "--format",
                 "json"]),
        ("cli", ["events", "tail", "--name", "aws.instance.terminated", "-n", "6", "--format",
                 "json"]),
    ],
    # A lost instance, an EC2 capacity shortage, a cancellation and time limits.
    "aws_trouble": [
        ("admin", "PUT", "/admin/quota/l4", {"quota": 10}),
        ("customer", HALCYON, "POST", "/evaluations",
         {"suite": "vision-quick", "model_name": "halcyon-vl-2", "trials": 80, "priority": 10}),
        ("admin", "POST", "/admin/scheduler/tick", None),
        ("admin", "GET", "/admin/jobs/2247", None),
        ("interrupt", 2247, 0),
        ("clock", 600),
        ("admin", "POST", "/admin/scheduler/tick", None),
        ("admin", "GET", "/admin/evaluations/338", None),
        ("cli", ["outbox", "list", "--pending", "--limit", "1000", "--format", "json"]),
        ("cli", ["events", "tail", "--name", "evaluation.shard_retried", "-n", "1", "--format",
                 "json"]),
        ("cli", ["events", "tail", "--name", "aws.instance.lost", "-n", "2", "--format", "json"]),
        ("aws_capacity", "g5.xlarge", 0),
        ("admin", "PUT", "/admin/quota/a10g", {"quota": 13}),
        ("customer", HALCYON, "POST", "/evaluations",
         {"suite": "code-repair", "model_name": "halcyon-code-1", "trials": 10, "priority": 10}),
        ("admin", "POST", "/admin/scheduler/tick", None),
        ("admin", "GET", "/admin/jobs/2250", None),
        ("admin", "POST", "/admin/scheduler/tick", None),
        ("admin", "POST", "/admin/scheduler/tick", None),
        ("admin", "GET", "/admin/jobs/2250", None),
        ("admin", "GET", "/admin/evaluations/339", None),
        ("cli", ["events", "tail", "--name", "job.start_deferred", "-n", "2", "--format",
                 "json"]),
        ("cli", ["events", "tail", "--name", "job.failed", "-n", "1", "--format", "json"]),
        ("aws_capacity", "g5.xlarge", None),
        ("admin", "POST", "/admin/scheduler/tick", None),
        ("customer", HALCYON, "GET", "/evaluations/339", None),
        ("customer", HALCYON, "POST", "/evaluations/338/cancel", None),
        ("admin", "GET", "/admin/evaluations/338", None),
        ("admin", "POST", "/admin/jobs/2173/fail", {"reason": "oom"}),
        ("admin", "POST", "/admin/jobs/2174/complete", None),
        ("admin", "POST", "/admin/jobs/2175/cancel", None),
        ("admin", "POST", "/admin/jobs/2175/cancel", None),
        ("clock", 7200),
        ("admin", "POST", "/admin/scheduler/tick", None),
        ("admin", "GET", "/admin/capacity", None),
        ("admin", "GET", "/admin/jobs?status=running", None),
        ("admin", "GET", "/admin/fleet?state=running", None),
        ("admin", "GET", "/admin/costs/by-month", None),
        ("admin", "GET", "/admin/costs/wasted?month=2026-03", None),
        ("admin", "GET", "/admin/margin/by-account?month=2026-03", None),
        ("cli", ["report", "run", "job_outcomes", "--format", "csv"]),
        ("cli", ["report", "run", "queue_wait", "--format", "csv"]),
        ("cli", ["report", "run", "aws_spend", "--format", "csv"]),
        ("cli", ["report", "run", "fleet_utilisation", "-p", "start=2026-02-27", "-p",
                 "end=2026-03-02", "--format", "csv"]),
        ("cli", ["outbox", "list", "--pending", "--limit", "1000", "--format", "json"]),
    ],
    # Operators working from the command line, and a month of invoicing.
    "operator_cli": [
        ("cli", ["quota", "set", "h100", "8", "--format", "json"]),
        ("cli", ["quota", "set", "h100", "3", "--format", "json"]),
        ("write", "quota.csv", QUOTA_CSV),
        ("cli", ["import", "quota", "{var}/quota.csv", "--dry-run"]),
        ("cli", ["import", "quota", "{var}/quota.csv"]),
        ("cli", ["quota", "show", "--format", "json"]),
        ("cli", ["job", "submit", "--account", "1", "--name", "driver-soak", "--gpu-type",
                 "h100", "--gpu-count", "2", "--priority", "10", "--format", "json"]),
        ("cli", ["job", "submit", "--account", "1", "--name", "too-big", "--gpu-type",
                 "h100", "--gpu-count", "9", "--format", "json"]),
        ("cli", ["scheduler", "tick", "--format", "json"]),
        ("cli", ["job", "show", "2247", "--format", "json"]),
        ("cli", ["fleet", "list", "--state", "running", "--format", "json"]),
        ("clock", 3000),
        ("cli", ["job", "complete", "2247", "--format", "json"]),
        ("cli", ["job", "fail", "2176", "--reason", "bad-weights", "--format", "json"]),
        ("cli", ["job", "cancel", "2177", "--format", "json"]),
        ("cli", ["evaluation", "cancel", "337", "--format", "json"]),
        ("cli", ["scheduler", "run", "--ticks", "1", "--interval", "0"]),
        ("cli", ["job", "list", "--status", "running", "--format", "json"]),
        ("cli", ["aws-price", "set", "g5.xlarge", "1.1000", "--from", "2026-02-01",
                 "--format", "json"]),
        ("write", "prices.csv", PRICES_CSV),
        ("cli", ["import", "aws-prices", "{var}/prices.csv"]),
        ("cli", ["aws-price", "list", "--format", "json"]),
        ("cli", ["aws-price", "history", "--format", "json"]),
        ("cli", ["cost", "by-month", "--format", "json"]),
        ("cli", ["cost", "by-instance-type", "2026-02", "--format", "json"]),
        ("cli", ["cost", "by-instance-type", "2026-03", "--format", "json"]),
        ("cli", ["margin", "by-month", "--format", "json"]),
        ("admin", "GET", "/admin/aws-prices", None),
        ("admin", "PUT", "/admin/aws-prices/g6.xlarge", {"usd_per_hour": "0.9000"}),
        ("admin", "GET", "/admin/aws-prices/g6.xlarge/history", None),
        ("admin", "GET", "/admin/usage?start=2026-03-01", None),
        ("clock", 2676600),  # to 2026-04-01T00:20:00Z: March is over
        ("admin", "POST", "/admin/invoices/run", {"month": "2026-03"}),
        ("cli", ["invoice", "list", "--status", "draft", "--format", "json"]),
        ("cli", ["report", "run", "aws_spend", "-p", "start=2026-03-01", "--format", "csv"]),
        ("cli", ["margin", "by-account", "2026-03", "--format", "json"]),
    ],
    # Finance closing February, as in README step 6, then a short bill, a new
    # reservation and a tight budget. Everything here is AWS's: "where a route or
    # command does not say which provider it means, it means AWS" (0014), "the budget
    # we have is the total budget" (0013).
    "finance_close": [
        ("cli", ["reconcile", "import", "aws-bills/aws-bill-2026-02.csv", "--format", "json"]),
        ("cli", ["reconcile", "run", "2026-02", "--format", "json"]),
        ("cli", ["reconcile", "show", "2026-02", "--format", "json"]),
        ("cli", ["reconcile", "bills", "--format", "json"]),
        ("cli", ["budget", "history", "--format", "json"]),
        ("cli", ["export", "journal", "--month", "2026-02", "--format", "csv"]),
        ("admin", "GET", "/admin/exports/journal?month=2026-02", None),
        ("admin", "GET", "/admin/exports?month=2026-02", None),
        ("cli", ["export", "list", "--format", "json"]),
        ("cli", ["events", "tail", "--name", "aws.bill.imported", "-n", "1", "--format", "json"]),
        ("cli", ["events", "tail", "--name", "reconcile.completed", "-n", "1", "--format",
                 "json"]),
        ("cli", ["events", "tail", "--name", "export.journal", "-n", "2", "--format", "json"]),
        # AWS sends a corrected bill that has lost one instance.
        ("bill", "aws-bills/aws-bill-2026-02.csv", 40, {}),
        ("bill", "aws-bills/aws-bill-2026-02.csv", 40, {"replace": True}),
        ("admin", "GET", "/admin/reconcile/runs?month=2026-02", None),
        ("admin", "POST", "/admin/reconcile/runs", {"month": "2026-02"}),
        ("admin", "GET", "/admin/reconcile/2026-02", None),
        ("admin", "GET", "/admin/reconcile/2026-02?status=matched", None),
        ("admin", "GET", "/admin/reconcile/bills", None),
        ("admin", "GET", "/admin/reconcile/runs", None),
        ("admin", "POST", "/admin/reconcile/runs", {"month": "2026-03"}),
        ("cli", ["reconcile", "show", "2026-02", "--findings", "--format", "json"]),
        ("cli", ["events", "tail", "--name", "reconcile.discrepancies", "-n", "1", "--format",
                 "json"]),
        ("cli", ["outbox", "list", "--pending", "--limit", "1000", "--format", "json"]),
        # A new reservation, one that overlaps, one for nothing EC2 sells, one too long.
        ("admin", "POST", "/admin/commitments",
         {"instance_type": "g6.xlarge", "hours_per_month": 300, "usd_per_hour": "0.5000",
          "start_month": "2026-02", "end_month": "2026-06", "note": "l4 floor"}),
        ("admin", "POST", "/admin/commitments",
         {"instance_type": "g6.xlarge", "hours_per_month": 10, "usd_per_hour": "0.5000",
          "start_month": "2026-06", "end_month": "2026-07"}),
        ("admin", "POST", "/admin/commitments",
         {"instance_type": "t9.nano", "hours_per_month": 10, "usd_per_hour": "0.5000",
          "start_month": "2026-06", "end_month": "2026-07"}),
        ("cli", ["commitment", "purchase", "g6.xlarge", "10", "0.5000", "--from", "2026-07",
                 "--to", "2027-07", "--format", "json"]),
        ("admin", "POST", "/admin/commitments/3/end", {"last_month": "2026-04"}),
        ("admin", "POST", "/admin/commitments/99/end", {"last_month": "2026-04"}),
        ("admin", "GET", "/admin/commitments?month=2026-04", None),
        ("admin", "GET", "/admin/commitments/utilisation?month=2026-02", None),
        ("admin", "GET", "/admin/costs/by-instance-type?month=2026-02", None),
        ("admin", "GET", "/admin/costs/by-month", None),
        ("admin", "GET", "/admin/margin/by-month", None),
        ("cli", ["commitment", "list", "--format", "json"]),
        ("cli", ["commitment", "utilisation", "--open", "--format", "json"]),
        ("cli", ["report", "run", "commitment_utilisation", "--format", "csv"]),
        ("cli", ["report", "run", "job_cost_audit", "-p", "start=2026-02-01", "--format", "csv"]),
        ("cli", ["events", "tail", "--name", "aws.commitment.purchased", "-n", "1", "--format",
                 "json"]),
        ("cli", ["events", "tail", "--name", "aws.commitment.ended", "-n", "1", "--format",
                 "json"]),
        # A budget the month is bound to break, checked before and after the first week.
        ("admin", "PUT", "/admin/budgets/2026-03", {"budget_usd": "3000.00", "note": "tight"}),
        ("admin", "PUT", "/admin/budgets/2026-03", {"budget_usd": "-1.00"}),
        ("admin", "GET", "/admin/budgets", None),
        ("admin", "GET", "/admin/budget/status", None),
        ("admin", "POST", "/admin/budget/check", None),
        ("clock", 8 * 86400 + 3600),
        ("admin", "GET", "/admin/budget/status", None),
        ("admin", "POST", "/admin/budget/check", None),
        ("admin", "POST", "/admin/budget/check", None),
        ("cli", ["budget", "check", "--format", "json"]),
        ("admin", "GET", "/admin/budget/alerts?month=2026-03", None),
        ("cli", ["budget", "alerts", "--format", "json"]),
        ("cli", ["budget", "status", "--format", "json"]),
        ("cli", ["budget", "set", "2026-04", "9000", "--note", "spring", "--format", "json"]),
        ("cli", ["budget", "list", "--format", "json"]),
        ("cli", ["report", "run", "budget_burn", "--format", "csv"]),
        ("cli", ["events", "tail", "--name", "budget.forecast_warning", "-n", "1", "--format",
                 "json"]),
        ("cli", ["events", "tail", "--name", "budget.forecast_exceeded", "-n", "1", "--format",
                 "json"]),
        ("cli", ["events", "tail", "--name", "budget.changed", "-n", "2", "--format", "json"]),
        ("cli", ["outbox", "list", "--pending", "--limit", "1000", "--format", "json"]),
        ("cli", ["zone", "health", "--format", "json"]),
        ("admin", "GET", "/admin/zones/health?window_days=3", None),
        ("cli", ["report", "run", "zone_health", "--format", "csv"]),
    ],
}


def play(world: World, steps: list[tuple]) -> list:
    """Run the steps and return one JSON-ready answer per step (None for set-up steps)."""
    answers = []
    for step in steps:
        kind = step[0]
        if kind == "admin":
            _, method, path, body = step
            status, payload = world.admin_raw(method, path, body)
            answers.append({"status": status, "body": payload})
        elif kind == "customer":
            _, account_id, method, path, body = step
            status, payload = world.customer_raw(account_id, method, path, body)
            answers.append({"status": status, "body": payload})
        elif kind == "cli":
            args = [a.replace("{var}", str(world.var_dir)) for a in step[1]]
            proc = world.cli(*args, check=False)
            out = proc.stdout
            if "json" in args:
                try:
                    out = json.loads(out)
                except ValueError:
                    pass
            answers.append({"exit": proc.returncode, "out": out})
        elif kind == "clock":
            world.advance(step[1])
            answers.append(None)
        elif kind == "write":
            (world.var_dir / step[1]).write_text(step[2])
            answers.append(None)
        elif kind == "interrupt":
            _, job_id, index = step
            instance = world.job(job_id)["instances"][index]
            world.aws().interrupt(instance["instance_id"])
            answers.append(None)
        elif kind == "aws_capacity":
            world.aws().set_capacity(step[1], step[2])
            answers.append(None)
        elif kind == "bill":
            _, filename, drop, extra = step
            lines = (world.var_dir / filename).read_text().splitlines(keepends=True)
            if drop is not None:
                del lines[drop]
            status, payload = world.admin_raw(
                "POST", "/admin/reconcile/bills", {"csv": "".join(lines), **extra}
            )
            if isinstance(payload, dict) and "kept_as" in payload:
                payload["kept_as"] = bool(payload["kept_as"])  # the name has a random part
            answers.append({"status": status, "body": payload})
        else:
            raise ValueError(f"unknown step: {step!r}")
    return answers


def describe(step: tuple) -> str:
    kind = step[0]
    if kind == "admin":
        return f"admin {step[1]} /v1{step[2]}" + (f" {json.dumps(step[3])}" if step[3] else "")
    if kind == "customer":
        return f"customer {step[1]}: {step[2]} /v1{step[3]}" + (
            f" {json.dumps(step[4])}" if step[4] else ""
        )
    if kind == "cli":
        return "plentiful " + " ".join(step[1])
    if kind == "bill":
        return f"POST /v1/admin/reconcile/bills ({step[1]} without line {step[2]}, {step[3]})"
    return repr(step)
