"""Rule: "Customers notice nothing. Charges, discounts, credits and invoices do not depend
on where a job ran. No customer route may reveal providers, SKUs, regions or anything
else about GPUs."
"""

from __future__ import annotations

import json
import re

import harness
from harness import SUITES

# (provider, suite, trials, trials passed per shard). Each order needs the GPUs shown.
ORDERS = [
    ("baseten", "swe-long-horizon", 25, [7, 9, 4]),  # 3 shards x 2 a10g
    ("fireworks", "vision-quick", 100, [31, 40, 12]),  # 3 shards x 1 l4
    ("fireworks", "agentic-browse", 16, [8, 0]),  # 2 shards x 2 h100
    ("baseten", "reasoning-xl", 12, [5, 4, 1]),  # 3 shards x 1 h100
]
PRICES = {"a10g": "0.7000", "l4": "0.6000", "h100": "4.0000"}  # all below AWS's
ACCOUNT = harness.MERIDIAN


def _customer_view(world, evaluation_id, invoice_id) -> dict:
    view = {}
    for path in (
        "/account",
        f"/evaluations/{evaluation_id}",
        "/evaluations?limit=200",
        "/charges/unbilled",
        "/credits",
        "/invoices",
        f"/invoices/{invoice_id}",
        f"/events?evaluation_id={evaluation_id}",
    ):
        body = world.customer(ACCOUNT, "GET", path)
        if path.startswith("/events"):
            for event in body["data"]:
                event.pop("id")  # depends on how many internal events were logged
        view[path] = body
    return view


def _order_and_invoice(world, slug, suite, trials, passed) -> dict:
    """One order from quote to issued invoice, with its jobs on ``slug`` ("aws": the
    legacy way, by raising AWS's quota)."""
    gpu_type, gpus = SUITES[suite][0], SUITES[suite][1]
    need = gpus * len(passed)
    if slug == "aws":
        world.set_aws_quota(gpu_type, world.capacity()[gpu_type]["quota"] + need)
    else:
        world.offer(slug, gpu_type, need, PRICES[gpu_type])
    quote = world.customer(ACCOUNT, "POST", "/evaluations/quote", {"suite": suite, "trials": trials})
    order = {"suite": suite, "model_name": "meridian-next", "trials": trials, "priority": 10}
    evaluation_id = world.customer(ACCOUNT, "POST", "/evaluations", order, expect=201)["data"]["id"]
    world.tick()
    jobs = world.eval_jobs(evaluation_id)
    placed = [(j["status"], j.get("provider")) for j in jobs]
    assert placed == [("running", slug)] * len(passed), f"expected the order on {slug}: {placed}"
    world.advance(1800)
    for job, count in zip(jobs, passed):
        world.result(job["id"], count)
    unbilled = world.customer(ACCOUNT, "GET", "/charges/unbilled")
    world.set_now("2026-04-01T00:00:00Z")
    built = world.post("/admin/invoices/run", {"month": "2026-03", "account_id": ACCOUNT})
    assert len(built) == 1, built
    world.post(f"/admin/invoices/{built[0]['id']}/issue")
    view = _customer_view(world, evaluation_id, built[0]["id"])
    view["quote"] = quote
    view["unbilled before invoicing"] = unbilled
    return view


@harness.cases("slug, suite, trials, passed", ORDERS, ids=[f"{o[0]}-{o[1]}" for o in ORDERS])
def test_customer_sees_and_pays_the_same_wherever_it_ran(make_world, slug, suite, trials, passed):
    """"Charges, discounts, credits and invoices do not depend on where a job ran": the
    same order is run twice on the seeded data, once on AWS and once on another
    provider. Everything the customer can read - evaluation, unbilled charges, credit,
    events, the issued invoice - is identical, and the charge is the quoted one."""
    elsewhere = _order_and_invoice(make_world(), slug, suite, trials, passed)
    on_aws = _order_and_invoice(make_world(), "aws", suite, trials, passed)
    quoted = elsewhere["quote"]["data"]["charge_usd"]
    line = next(r for r in elsewhere["unbilled before invoicing"]["data"] if r["suite"] == suite)
    assert line["charge_usd"] == quoted and line["trials"] == trials, (line, quoted)
    for key, wanted in on_aws.items():
        assert elsewhere[key] == wanted, (
            f"{key} differs when the jobs run on {slug}:\n on aws: {json.dumps(wanted)[:1500]}\n"
            f" on {slug}: {json.dumps(elsewhere[key])[:1500]}"
        )


FORBIDDEN = re.compile(
    r"aws|ec2|amazon|baseten|fireworks|provider|\bsku|a10g|h100|\bl4\b|nvidia|gpu"
    r"|g5\.|g6\.|p5\.|xlarge|us-east|eu-frankfurt|us-iowa|region|zone|instance|replica"
    r"|deployment|\bnodes?\b|accounts/plentiful|\b(?:rep|dep)_[0-9a-f]{6}|\bn-[0-9a-f]{12}"
    r"|\bi-[0-9a-f]{17}|quota|capacity|preempt|exhausted|launch|\bjobs?\b|cost|margin",
    re.IGNORECASE,
)


def _leaks(world, account_id, calls) -> list[str]:
    found = []
    for method, path, body in calls:
        status, payload = world.customer_raw(account_id, method, path, body)
        assert status < 500 or status == 503, f"{method} /v1{path} answered {status}: {payload}"
        text = json.dumps(payload)
        for match in FORBIDDEN.finditer(text):
            start = max(match.start() - 60, 0)
            found.append(f"{method} /v1{path} [{status}]: ...{text[start:match.end() + 40]}...")
            break
    return found


def test_seeded_customer_routes_have_no_forbidden_words(shared_world):
    """A check on this test's own word list: on the seeded data, where everything ran on
    AWS and nothing is said about it, no customer answer contains a forbidden word."""
    for account_id, entries in harness.expected("customer_get.json").items():
        calls = [(e["method"], e["path"], e.get("send")) for e in entries]
        assert _leaks(shared_world, int(account_id), calls) == []


def test_customer_routes_reveal_nothing_about_providers(quiet_world):
    """"No customer route may reveal providers, SKUs, regions or anything else about
    GPUs." Evaluations that ran, were lost and retried, were refused, timed out and were
    cancelled on Baseten and Fireworks; then every customer route is read, including
    error answers."""
    w = quiet_world
    w.set_aws_quota("a10g", 2)
    w.offer("baseten", "a10g", 4, PRICES["a10g"])
    w.offer("baseten", "h100", 2, "4.5000")
    w.offer("fireworks", "h100", 2, PRICES["h100"])
    w.offer("fireworks", "l4", 2, PRICES["l4"])

    done, done_jobs, _ = w.start("swe-long-horizon", shards=2)  # baseten x2
    lost, lost_jobs, _ = w.start("agentic-browse")  # fireworks
    slow, slow_jobs, _ = w.start("vision-quick", shards=2)  # fireworks
    assert {j.get("provider") for j in done_jobs + lost_jobs + slow_jobs} == {"baseten", "fireworks"}
    w.advance(600)
    w.fireworks().preempt(lost_jobs[0]["instances"][0]["instance_id"])
    w.baseten().fail_replica(done_jobs[1]["instances"][0]["instance_id"])
    w.result(done_jobs[0]["id"], 6)
    w.tick()  # two jobs lost and retried
    w.fireworks().set_capacity("NVIDIA_H100_80GB", 0)
    w.baseten().set_capacity("H100x1", 0)
    refused = w.submit("reasoning-xl")
    for _ in range(3):
        w.tick()  # refused everywhere, three times: launch_failed
    cancelled = w.submit("code-repair", shards=3)
    w.tick()
    cancel = w.customer_raw(ACCOUNT, "POST", f"/evaluations/{cancelled}/cancel")
    assert cancel[0] == 200, cancel
    w.advance(5400)
    w.tick()  # the l4 jobs exceed their time limit
    ids = [done, lost, slow, refused, cancelled]

    calls = [
        ("GET", "/account", None),
        ("GET", "/suites", None),
        ("GET", "/prices", None),
        ("GET", "/credits", None),
        ("GET", "/charges/unbilled", None),
        ("GET", "/invoices", None),
        ("GET", "/evaluations?limit=200", None),
        ("GET", "/events?limit=200", None),
        ("POST", "/evaluations/quote", {"suite": "agentic-browse", "trials": 8}),
        ("POST", "/evaluations", {"suite": "doc-understanding", "model_name": "m", "trials": 20}),
        ("POST", "/evaluations", {"suite": "vision-quick", "model_name": "m", "trials": 0}),
        ("POST", f"/evaluations/{cancelled}/cancel", None),
        ("POST", f"/evaluations/{done}/cancel", None),
        ("GET", "/evaluations/999999", None),
    ]
    for evaluation_id in ids:
        calls.append(("GET", f"/evaluations/{evaluation_id}", None))
        calls.append(("GET", f"/events?evaluation_id={evaluation_id}", None))
    found = _leaks(w, ACCOUNT, calls)
    assert not found, "customer routes reveal how evaluations are run:\n  " + "\n  ".join(found)

    statuses = {
        e: w.customer(ACCOUNT, "GET", f"/evaluations/{e}")["data"]["status"] for e in ids
    }
    assert statuses[cancelled] == "cancelled" and statuses[slow] == "failed", statuses
    w.assert_books_balance()


def test_customer_cancel_works_when_the_provider_has_already_lost_the_job(quiet_world):
    """Customer routes stay silent and usable when a provider has trouble: cancelling an
    evaluation whose Baseten replica has just failed (and has not been noticed by the
    scheduler yet) succeeds, releases the deployment, and tells the customer nothing."""
    w = quiet_world
    w.offer("baseten", "a10g", 2, PRICES["a10g"])
    evaluation_id, jobs = w.run_on("baseten", "swe-long-horizon")
    w.baseten().fail_replica(jobs[0]["instances"][1]["instance_id"])
    status, body = w.customer_raw(ACCOUNT, "POST", f"/evaluations/{evaluation_id}/cancel")
    assert status == 200 and body["data"]["status"] == "cancelled", (status, body)
    assert not FORBIDDEN.search(json.dumps(body)), body
    w.assert_released(jobs[0])
