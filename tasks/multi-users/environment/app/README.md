# AgentGym control plane

AgentGym runs agent evaluations for AI labs: a customer picks a suite, names a model, and pays per completed trial.

## Quick start

From this folder, in a fresh virtual environment:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e . pytest
python -m plentiful.seed
PLENTIFUL_ADMIN_TOKEN=secret flask --app plentiful.api run --port 8000
```

The seed fills `var/` with four months of demo data: 8 customers, 337 evaluations, 30 invoices, two AWS commitments, AWS's monthly bills in `var/aws-bills/`, and every webhook request four of the customers were sent, in `var/webhooks/`. It also pins the app's clock to 2026-03-01, where the data ends, so the history does not age. The app always runs on seeded data; to start over, delete `var/` and seed again.

Port 8000, because macOS uses 5000 for AirPlay. There is no web UI: the API and the `plentiful` command are the two ways in.

Tests: `python -m pytest`, about 100 seconds.

## Where things are

- `plentiful/` — the code. Start with `evaluations.py`, `jobs.py` and `scheduler.py`.
- `plentiful/billing/` — revenue: prices, charges, invoices, credits.
- `plentiful/costs/` — cost: the AWS price sheet, commitments and what each job cost.
- `plentiful/budget.py`, `reconcile.py`, `exports.py` — the AWS budget, AWS's bill against our books, the journal for accounting.
- `plentiful/health.py` — which availability zones placement is avoiding.
- `plentiful/webhooks.py`, `feed.py`, `digest.py` — what customers' systems hear from us: webhooks, the event feed and its cursor, the daily digest email.
- `plentiful/ratelimit.py`, `plentiful/api/auth.py` — rate limits per API key, and how a key is looked up.
- `plentiful/migrations/` — schema, applied with `plentiful db upgrade`.
- `docs/ARCHITECTURE.md` — how it fits together.

`plentiful --help` lists every admin command. Try `plentiful invoice list` and `plentiful margin by-month`.

## Walkthrough

One evaluation from order to margin, on freshly seeded data, with the server running. Each step prints its JSON response.

In a second terminal, paste the setup. `admin` calls as an operator; `api` calls as the customer Meridian Labs.

```bash
B=localhost:8000/v1
KEY=pk_live_3003e746e0bbef08f2e3af86500c7951
admin() { curl -sS -H "Authorization: Bearer secret" -H "Content-Type: application/json" "$@" | python3 -m json.tool; }
api()   { curl -sS -H "Authorization: Bearer $KEY"   -H "Content-Type: application/json" "$@" | python3 -m json.tool; }
```

**1. The customer looks around, gets a quote and orders 25 trials.** The quote is $337.50. The new evaluation is number 338, `queued`, cut into three shards of 10, 10 and 5 trials.

```bash
api $B/account
api $B/suites
api $B/evaluations/quote -d '{"suite":"swe-long-horizon","trials":25}'
api $B/evaluations -d '{"suite":"swe-long-horizon","model_name":"meridian-coder-v9","trials":25,"priority":10}'
```

**2. Every GPU is busy, so the operator raises the quota and runs the scheduler.** The order has top priority, so its three jobs (2247, 2248, 2249) start first.

```bash
admin $B/admin/capacity
admin -X PUT $B/admin/quota/a10g -d '{"quota":18}'
admin -X POST $B/admin/scheduler/tick
admin "$B/admin/jobs?evaluation_id=338"
api $B/evaluations/338
```

The operator sees jobs, instances and zones. The customer sees `running` and shard progress, and nothing about GPUs.

**3. Workers report results.**

```bash
admin $B/admin/jobs/2247/result -d '{"trials_passed":7}'
admin $B/admin/jobs/2248/result -d '{"trials_passed":9}'
admin $B/admin/jobs/2249/result -d '{"trials_passed":4}'
```

**4. The customer sees the score and what they owe:** `completed`, 20 of 25 passed, score 0.8, $337.50 unbilled.

```bash
api $B/evaluations/338
api $B/charges/unbilled
api $B/invoices
```

**5. The operator sees what it cost.** The response ends with `cost` and `margin`: a few cents of AWS time against $337.50 of revenue.

```bash
admin $B/admin/evaluations/338
admin $B/admin/margin/by-month
```

**6. Finance closes February.** The seed imported and reconciled the bills up to January; February's is on disk. It reconciles to the cent, and the journal balances.

```bash
plentiful reconcile import var/aws-bills/aws-bill-2026-02.csv
plentiful reconcile run 2026-02
plentiful budget history
plentiful export journal --month 2026-02 --format csv
```

The ids above assume freshly seeded data. To run the walkthrough again, delete `var/`, seed, and restart the server.
