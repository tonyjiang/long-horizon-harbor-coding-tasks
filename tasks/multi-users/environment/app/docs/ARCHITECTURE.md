# AgentGym control plane

AgentGym runs agent evaluations for AI labs. A customer picks an evaluation
suite, names the model to test and asks for a number of trials. We run the
trials on GPUs in our AWS account, report the score, and invoice the account
monthly in US dollars for the trials we delivered.

## How an evaluation runs

1. The customer orders N trials of a suite (`evaluations.submit`).
2. The evaluation is cut into shards. Each shard is one GPU job that works
   through up to `trials_per_shard` trials.
3. The scheduler starts jobs as GPU quota allows, on EC2 instances.
4. A worker reports how many of a shard's trials passed
   (`evaluations.report_shard`).
5. A shard whose job is lost to an infrastructure fault is re-queued, up to
   three jobs in total. Any other failure is final for that shard.
6. When every shard has ended, the evaluation is `completed`, `partial` or
   `failed`.

Customers see evaluations, shards and scores. They never see jobs, GPUs,
instances, regions or what any of it costs us.

## Money

There are two flows, and they are kept apart.

| | Revenue | Cost |
|---|---|---|
| Who pays whom | Customers pay AgentGym | AgentGym pays AWS |
| For what | Completed trials | GPU time, for every job that ran |
| Priced per | Trial, by suite (`suite_prices`) | Instance-hour, by EC2 instance type (`aws_instance_prices`), less what a commitment covers (`aws_commitments`) |
| Recorded in | `trial_charges`, `invoices`, `invoice_lines` | `job_costs` |
| Package | `plentiful.billing` | `plentiful.costs` |

- A delivered shard is charged once, however many jobs it took.
- Every job that ran has a cost, whatever its outcome. A job with no
  evaluation is overhead.
- Margin is revenue minus cost (`plentiful.finance`).

### Commitments

We reserve EC2 capacity: a number of instance-hours per calendar month of one
instance type at a reserved hourly price (`costs.commitments`). A month's jobs
draw the reservation down in job start order; seconds beyond it cost the
on-demand price. So a job's cost depends on the jobs that started before it
that month, and `job_costs` re-rates a whole month of an instance type
whenever one of its costs is added. Which prices apply, and in what order, is
the list of rate sources in `PLENTIFUL_COST_RATE_SOURCES` (`costs.rates`).
Reserved hours that a finished month did not use are paid for all the same:
they are that month's `unused_commitment_usd`, shown beside the job costs in
the monthly cost and margin figures and carried by no account.
`PLENTIFUL_LEGACY_COSTING=1` costs everything on demand and keeps commitments
off the books, as before 0.9.

The costing rule is written three times and the three must agree: in
`costs.job_costs`, in the `expected_job_costs` SQL view that the
`job_cost_audit` report checks the stored costs against, and instance by
instance in `reconcile.expected_lines`.

### Budget

`budget` holds a monthly AWS spend budget. Spend so far is the month's job
costs plus what running jobs have run up; the forecast carries that in a
straight line to month end and adds the commitment hours that look like going
unused. `plentiful budget check`, run daily, emits `budget.forecast_warning`
at 80% and `budget.forecast_exceeded` at 100%, once each per month, and
`notifications` emails operations.

### Reconciliation

AWS's monthly bill is imported as CSV (`reconcile`): one `Usage` line per EC2
instance, in the month the instance stopped, and one `CommitmentFee` line per
reserved instance type for the hours nothing used. A run pairs each line with
what we expect for that instance and files it as matched, missing on our
side, missing on theirs, or drifted by more than a cent, then compares the
bill with the month's job costs plus unused commitment. Anything but a clean
run emails operations.

### Journal

`exports` builds the month's journal for accounting from the same figures:
revenue, discounts and credit per customer; cost of revenue, lost compute,
internal compute and unused commitment per EC2 instance type, all owed to the
one vendor, Amazon Web Services. Ledger account codes are fixed. Debits equal
credits or nothing is produced. The JSON form is validated against
`schemas/journal-v1.json`; the CSV carries the same lines.

### Zone health

`health` scores each availability zone by the share of instances launched
there in the last week that EC2 took away. `placement` leaves out zones above
`PLENTIFUL_ZONE_LOSS_THRESHOLD_PERCENT`, so where a job lands depends on the
event log.

## Customers' systems

Most customers drive us from scripts and CI, not by hand, so a few things
exist for programs on their side.

**API keys.** Every customer request carries the account's API key as a
bearer token. `api/auth` remembers which account a key belongs to for
`PLENTIFUL_AUTH_CACHE_TTL_S` seconds of the app's clock (300), so busy
pollers do not cost a key lookup each; the account row is still read on
every request, so a suspension is felt at once.

**Retries.** `POST /v1/evaluations` with an `Idempotency-Key` header orders
once: the same key and body again returns the first evaluation with
`Idempotent-Replay: true`, a different body is 422. Idempotency keys are
scoped to the API key that sent them (`api_idempotency_keys.api_key_sha256`).

**Rate limits.** Ordering and quoting take a token from the API key's bucket
(`ratelimit`, `api_rate_buckets`). The size of the bucket and how fast it
refills come from the account's contract tier (`accounts.tier`), looked up in
`rate_limit_tiers`: standard, growth and enterprise, changed with
`plentiful ratelimit set`. An empty bucket is a 429 with `Retry-After`. The
clock is the app's, so a pinned clock does not refill.

**Webhooks.** An account with a `webhook_url` gets every customer-visible
`evaluation.*` event posted there (`webhooks`). Deliveries are queued in
`webhook_deliveries` with the event and sent by `plentiful webhook deliver`,
run every minute; a failed attempt is retried after 1, 5 and 30 minutes, 2
and 12 hours, then given up. Each request is signed: `X-Plentiful-Signature`
is `sha256=` and the HMAC-SHA256 of the body, keyed with the account's API
key, which the customer already has. There is no network here: like the EC2
stand-in, a delivery is written to `var/webhooks/<account id>/<delivery id>.json`,
headers and body, and a host under `.invalid` stands for one that is down.
Operators set the URL (`PUT /v1/admin/accounts/<id>/webhook`, `plentiful
webhook set`).

**The event feed.** `GET /v1/events` lists the events about an account's
evaluations. A poller acknowledges what it has handled with
`POST /v1/events/ack`, which moves `accounts.events_cursor` forward; a
request without `since` starts after the cursor (`feed`).

**The daily digest.** Every morning `plentiful digest send` emails each
account's owner the evaluations that finished the day before, one email per
account and day (`digest`, `daily_digests`), through the outbox like every
other email.

**The CRM.** `plentiful export contacts --month` hands sales a file per month
in the journal's two forms: every account with its primary contact, the
owner, and what it ordered and was charged. The JSON is validated against
`schemas/contacts-v1.json`; `contact_exports` records each hand-over.

## Layout

| Module | What it does |
|---|---|
| `config` | Settings from environment variables. Call `config.load()`. |
| `db` | SQLite connection, nestable `transaction(conn)`. |
| `clock` | The only source of time. UTC, ISO-8601 text ending in `Z`. |
| `migrate`, `migrations/` | Numbered migrations with `up(conn)` and `down(conn)`. |
| `money`, `periods` | Decimal dollars, the `usd_*` SQL functions, calendar months. |
| `accounts` | Customer accounts. One owner per account. |
| `suites` | The catalog of evaluation suites. |
| `evaluations` | Orders, shards, results, retries, cancellation. |
| `gpu` | GPU types and the EC2 instance type behind each. |
| `providers/aws` | EC2 client (a local stand-in with a JSON state file). |
| `quota` | GPUs we may run at once, per GPU type. Reserve and release. |
| `placement` | Picks the availability zone for a job, among those `health` allows. |
| `health` | Instance-loss rate per availability zone over a trailing window. |
| `jobs` | GPU job lifecycle: submit, start, complete, fail, cancel. |
| `scheduler` | `tick()`: reconcile, enforce time limits, advance evaluations, start jobs. |
| `usage` | One usage record per job that ran, in GPU-seconds. |
| `events` | Event log table plus an in-process bus keyed by event name. |
| `billing/` | Suite prices, trial charges, discounts, credits, invoices. |
| `costs/` | AWS price sheet, commitments, rate sources, job costs, cost breakdowns. |
| `finance` | Margin by account, suite, evaluation and month. |
| `budget` | Monthly AWS budget, burn, forecast and alerts. |
| `reconcile` | AWS bill import and line-by-line reconciliation. |
| `exports`, `schemas/` | The monthly journal for accounting and contacts file for the CRM, and their JSON Schemas. |
| `ec2_billing` | Deprecated per-instance billing helpers; `budget` and `reconcile` still use them. |
| `reports/` | Report engine driven by the YAML files in `reports/definitions/`. |
| `notifications` | Event handlers that write to the email outbox. |
| `webhooks` | Evaluation events posted to an account's webhook URL, signed, with retries. |
| `feed` | The customer event feed's cursor. |
| `digest` | The daily digest email of finished evaluations. |
| `ratelimit` | Token buckets per API key, sized by contract tier. |
| `imports` | CSV importers for GPU quota and the AWS price sheet. |
| `api/` | REST API v1 (Flask). Customer routes and `/v1/admin` routes; `api/finops` and `api/integrations` add their own route tables. `api/auth` resolves keys, `api/idempotency` replays retries. |
| `cli`, `cli_finops`, `cli_integrations` | The `plentiful` admin command; the newer groups are attached from `cli.EXTRA_GROUPS`. |
| `seed` | Builds a four-month demo history, bills and webhooks included: `python -m plentiful.seed`. |

## Conventions

- Functions take the connection as the first argument. Anything that writes
  wraps its work in `with transaction(conn):`.
- Never call `datetime.now()`. Use `clock`.
- Timestamps are stored as text, `2026-03-02T09:00:00Z`.
- Money is `Decimal` in Python and two-decimal text in SQLite (four decimals
  for hourly prices, six for AWS bill lines, which are kept as AWS states
  them). Never a float.
- A schema change is a new file in `plentiful/migrations/`, with a working
  `down`.
- State changes worth knowing about emit an event. Names are listed in
  `events.EVENT_NAMES`.
- Tests live in `tests/`, use the fixtures in `tests/conftest.py`, and run with
  `python -m pytest`.
