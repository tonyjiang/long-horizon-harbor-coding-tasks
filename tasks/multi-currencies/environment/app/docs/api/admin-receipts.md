# Collections API and CLI

Decisions 0014 and 0015 are authoritative. New import/allocate/unapply/reverse endpoints return either 200 or 201 with their documented data, including on replay. GET endpoints return 200. Existing API status codes stay unchanged. All routes below are under `/v1/admin`, require
the admin token and use the existing `data`/`error` envelopes. Money is a string
with exactly two decimal places. Malformed data is 400, unknown ids 404, and
state, duplicate-content and balance conflicts 409. No route exposes another
account's receipts to customer tokens (401). Receipt and allocation ids are
opaque positive integers, not a prescribed sequence.

The receipt objects, allocation entries and import-result objects described below are closed shapes: return exactly their listed fields, with no additional fields. The settlement statement follows its own closed JSON schema.

## Import

`POST /receipts/import` accepts `{"rows": [...], "dry_run": false}`. Rows have
exactly the columns of the CSV below. Empty `rows` is allowed. The response is
`{"rows": N, "imported": N, "duplicates": N, "dry_run": false}`; `imported`
counts unique new receipts, including on a successful dry run. Errors name the
input row (1-based, excluding the CSV header). The first bad row may be reported.
An unknown customer inside an imported row is invalid input (400 with that row
number); unknown ids in route paths or allocation requests remain 404.

CSV header: `bank_account,transaction_id,account_id,currency,amount,received_at,reference`.
Use `plentiful receipt import PATH [--dry-run] [--format table|json]`.

## Read

`GET /receipts?account_id=ID&currency=CODE&limit=N&offset=N` lists receipts in
id order, with the existing pagination envelope. Filters are optional; limit
defaults to 100 and is 1..200, offset defaults to zero. Currency is USD/EUR/GBP.
`GET /receipts/<id>` gives one receipt. Both expose:

`id, bank_account, transaction_id, account_id, currency, amount, received_at,
reference, unapplied, reversed, reversed_at, reversal_transaction_id, allocations`.

`reversed_at` and `reversal_transaction_id` are null until reversal. Each allocation
has `id, receipt_id, invoice_id, amount, applied_at, reverses, booked_usd,
settled_usd, difference_usd`. `reverses` is null on a positive entry, otherwise
the id of its positive entry. Allocations are in id order; money may be negative
on reversal entries. A reversed receipt has zero unapplied cash.

CLI: `plentiful receipt list [--account ID] [--currency CODE] [--limit N]
[--offset N]`, `plentiful receipt show ID`, with `--format table|json`.

## Allocate

`POST /receipts/<id>/allocate`, header `Idempotency-Key` (1..255 nonblank
characters), body `{"allocations": [{"invoice_id": ID, "amount": "10.00"}, ...]}`.
The list is nonempty. Response: the created allocation entries, in request
order. Request order is meaningful; changing it under the same key conflicts.
CLI: `plentiful receipt allocate ID PATH --key KEY`, where PATH contains the
same JSON body. It supports `--format table|json`.

## Reverse

`POST /receipts/<id>/reverse`, body
`{"transaction_id": "REV-123", "received_at": "2026-05-03T09:00:00Z"}`.
Response: the now-reversed receipt. This identity reserves the reversal's bank
transaction id too; it cannot subsequently be imported as a receipt.
CLI: `plentiful receipt reverse ID TRANSACTION_ID --at TIMESTAMP`, with
`--format table|json`.

## Settlement statement

`GET /settlements?month=YYYY-MM` requires a valid month. Its document validates
against `docs/finance/settlement-v1.json`; the same schema belongs in
`plentiful/schemas/` and is checked before output. CLI:
`plentiful receipt statement MONTH [--format table|json]`.

The document has `schema="settlement-v1"`, `month`, `entries`, `balances`,
and `totals`. Entries are the month's allocation records above, plus `currency`
and `account_id`, sorted by allocation id. Totals are signed sums of
`booked_usd, settled_usd, difference_usd`. Balances are per account and invoice
currency for every issued/paid nonzero invoice issued before next month begins,
sorted by account id and currency: `account_id, currency, invoiced, paid,
outstanding, carrying_usd`. Subtract allocations with `applied_at` before next
month, including earlier months. `carrying_usd` is original invoice booking
value less their booked portions. Do not use current paid status to reconstruct
past month-end balances. Voided invoices are excluded from month-end balances
only when their void date is before next month. A draft contributes nothing.


## Correct an allocation

`POST /receipts/<id>/unapply`, header `Idempotency-Key`, body
`{"allocation_ids": [ID, ...]}`. The list is ordered, nonempty and distinct.
It returns the negative allocation entries, in request order, using exactly
the allocation shape above. Decision 0015 defines activity checks, atomicity,
replays across allocate/unapply, remaining carrying values and later reversals.
CLI: `plentiful receipt unapply ID PATH --key KEY [--format table|json]`,
where PATH contains that same JSON body.


## CLI JSON roots

With `--format json`, import/show/reverse/statement print their corresponding
API data object directly; list/allocate/unapply print the corresponding data
array. No command wraps a single object in a one-element array.
