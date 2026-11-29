# 0017: Durable, dependent month-end close packs

Date: 2026-03-01
Status: accepted. Adds a separate close workflow; existing reports and settlement
carrying rules remain unchanged. Treasury needs reproducible signed-off books,
not a saved URL whose contents change when somebody corrects a rate sheet.

## Workflow and interfaces

Add admin-only routes under `/v1/admin/closing`:

- `POST /preview`, body exactly `{"month":"YYYY-MM"}`, returns a candidate pack.
- `POST /commit`, body exactly `{"month":"YYYY-MM","expected_digest":"..."}`,
  commits that preview only if its digest still matches a fresh computation.
- `POST /reopen`, the same body, invalidates that active month and all later
  active months. Return `{"month":"YYYY-MM","invalidated":["digest",...]}`
  in chronological order. Never erase any saved pack or successful replay key.
- `GET /<month>` returns the active saved pack, never recomputed live.
  Optional `?revision=N` selects a saved historical revision, even if invalidated.

Use the normal data/error envelopes. Successful operations return 200 or 201;
GET returns 200. Unknown packs/revisions return 404, malformed inputs 400,
stale digests, chain/state conflicts and conflicting replay keys 409. Month
strings are exactly seven characters with a real month, not timestamps. A
revision is a positive decimal integer. Digests are lowercase 64-character
hex strings. Extra body fields are malformed. No customer access (401).

Commit and reopen require a nonblank `Idempotency-Key` of at most 255 characters.
Keys share one durable namespace across both actions and all months. Compare
action and the exact documented body: identical successful retries return the
original response, even after reopening/reclosing. Different reuse is 409.
Check a saved retry before current chain state. Rejected requests reserve no
key or revision. Serialize concurrent writers; validation and all changes must
commit or roll back together. Preview and GET write no domain state, including
events, outbox and export history. Close mutations write only their own durable
state. Existing HTTP access logging continues normally for all these routes.

Add `plentiful close preview MONTH`, `close show MONTH [--revision N]`,
`close commit MONTH --digest DIGEST --key KEY`, and
`close reopen MONTH --digest DIGEST --key KEY`. Each accepts `--format json`
and returns the same data as the API. The default may be JSON or a readable
table; existing commands do not change. Invalid CLI operations exit nonzero.

## Chain and immutability

The first committed month may be any completed month. Thereafter active closes
form a contiguous chain: only the next calendar month can be previewed or
committed. An already active month is a conflict. After reopen, fill the hole
before advancing. If the whole chain is reopened, restart at its original first
month. A month is completed when the pinned clock reaches the first instant of
the following month. Open/future months conflict. Revisions start at 1 separately
per month and increase only on successful commits; reopening consumes none.

Every candidate references the preceding active pack's digest, or null for the
first month. Before preview/commit, recompute the source of **every** active
predecessor. If any source digest differs, reject with 409 until that month (or
an earlier one) is reopened. A historical rate edit, backdated receipt, changed
allocation or invoice must not silently produce a chain mixing two versions of
history. A later-month change which does not affect an earlier source does not
invalidate it. GET and exact retries always return the stored snapshot unchanged.

Persist packs, revisions, the first-month anchor and replay results in the var
database; they must survive fresh API/CLI processes and copied var directories.
Add a migration after 0009. All-dollar downgrade removes this state along with
the other new schema; the legacy downgrade guarantees still apply.

## Pack and original-currency exposures

The exact shape is `docs/finance/close-pack-v1.schema.json`; ship the same schema
as `plentiful/schemas/close-pack-v1.json`. A pack contains `schema`, `month`,
`revision`, `previous_digest`, `source_digest`, `journal`, `statement`,
`exposures`, `postings`, `totals` and `digest`.

`journal` is that month's normal journal-v2, with `generated_at` normalized to
the first instant of the next month so clock-only changes do not change hashes.
`statement` is that month's settlement-v1. Compute both without recording an
export. All original public report behavior is unchanged.

At the month's exclusive upper bound, enumerate each nonzero **foreign**
invoice receivable and each nonzero **foreign** unapplied receipt separately.
Exclude invoices not yet issued or already voided at that bound, and receipts
not yet received or already bank-reversed at that bound. Later void/reversal
does not remove an earlier exposure. Subtract only allocation entries dated
before the bound, preserving the exact inverse and remaining-cent rules.

For an invoice, original amount is sent total minus net allocated amount;
historical carrying USD is issue-booked total minus net `booked_usd`. For a
receipt, original amount is bank amount minus net allocated amount; carrying
USD is receipt-booked amount minus net `settled_usd`. Compute allocation USD
portions as 0014/0015 require, including later Treasury corrections. Fully
settled items and USD items are omitted. Sort invoices by id, then receipts by
id. Each exposure records kind, id, account_id, currency, original_amount,
carrying_usd, closing_usd and adjustment_usd.

Closing USD converts the remaining original amount using that close month's
**booking** rate (normal quoted direction/fallbacks, USD half up), never average.
Adjustment is closing USD minus historical carrying USD. Do not mutate original
invoice/receipt carrying values or public realised FX to implement this memo.

## Revaluation and automatic next-month reversal

Postings are a balanced USD adjustment journal, separate from embedded journal.
First take only the previous pack's `kind="revalue"` postings, in stored order,
swap each debit and credit, set kind `reverse`, and source_digest to that
previous pack's digest. Never reverse its already reversing lines again.
Then append current revaluations in exposure order, skipping zero adjustment.
Each nonzero exposure yields exactly two lines: its balance-sheet line followed
by the opposite unrealised FX line. The exposure reference is `invoice:ID` or
`receipt:ID`. For a positive invoice adjustment debit 1100, credit 7201;
for a positive receipt adjustment credit 2200, debit 7201. Negative adjustments
swap those sides. Current lines have kind `revalue` and null source_digest.
Amounts are positive two-decimal strings on exactly one side, with `0.00` on
the other. `totals` sums these postings only, and debit equals credit.

## Digests

Canonical bytes mean UTF-8 JSON, sorted object keys, `ensure_ascii=False`, compact
separators `(',', ':')`, no trailing newline. Array order is significant.
`source_digest` is lowercase SHA-256 of the canonical object with exactly
`journal`, `statement`, `exposures`. `digest` is SHA-256 of the canonical full
pack with only its `digest` member omitted. A preview is deterministic until
its source, predecessor, or next revision changes. Commit must recheck it inside
the atomic write transaction. Never trust client-supplied pack contents.
