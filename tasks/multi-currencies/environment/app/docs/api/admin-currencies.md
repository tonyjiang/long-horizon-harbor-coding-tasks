# Admin API and CLI: currencies, price lists, rates

Routes for operators, added with the move to three billing currencies. They
sit under `/v1/admin` with the rest of the admin API and behave like it: the
admin bearer token is required (anything else is a 401), a successful answer
is `{"data": ...}`, and an error is `{"error": {"code": ..., "message": ...}}`
with the status codes given below. Money and rates are strings.

The existing routes are not described here. Decision 0007 says how they are
to be read now. In particular `/v1/admin/prices`, `/v1/admin/suites/<slug>/price`
and `/v1/admin/discounts` still exist and still mean the dollar list and the
dollar tiers.

A currency is identified by its code, upper case: `USD`, `EUR`, `GBP`.
Wherever a route below has `<code>` in its path, a code that is not one of
the three is a 404.

## Currencies

### GET /v1/admin/currencies

The three billing currencies, sorted by code:

```json
[
  {"code": "EUR", "name": "Euro", "rounding": "half_even"},
  {"code": "GBP", "name": "Pound sterling", "rounding": "down"},
  {"code": "USD", "name": "US dollar", "rounding": "half_up"}
]
```

## Price lists

These three routes are the existing suite price routes with a currency in
front. Field names are the existing ones (0007): `usd_per_trial` is the
price in the currency of the list. Every item answered carries `currency`.

### GET /v1/admin/currencies/<code>/prices

The price in effect now for every suite that has one in this currency, with
the fields and order of `GET /v1/admin/prices`, plus `currency`. For `USD`
it is that route's answer plus the field.

### PUT /v1/admin/currencies/<code>/prices/<slug>

Body: `{"usd_per_trial": "3.50", "effective_from": "2026-03-01T00:00:00Z"}`,
read and checked exactly as `PUT /v1/admin/suites/<slug>/price` reads and
checks its own, and with the same meaning: the price of that suite in this
currency's list from `effective_from` on, now if it is left out. Answers as
that route does, plus `currency`. An unknown suite is a 404. For `USD` it
does what the existing route does.

### GET /v1/admin/currencies/<code>/prices/<slug>

Every price the suite has had in this currency, as
`GET /v1/admin/suites/<slug>/prices` gives them for dollars, plus `currency`.

## Discount tiers

The existing discount routes with a currency in front, in the same way.
`min_subtotal_usd` and `below_subtotal_usd` are amounts in the currency of
the table. Every item answered carries `currency`.

### GET /v1/admin/currencies/<code>/discounts

The currency's tiers, as `GET /v1/admin/discounts` gives the dollar ones.

### PUT /v1/admin/currencies/<code>/discounts

Body `{"min_subtotal_usd": "8000.00", "percent": "5.00"}`: creates the tier
at that threshold in this currency's table or changes its percentage, with
the checks and the answer of `PUT /v1/admin/discounts`.

### DELETE /v1/admin/currencies/<code>/discounts/<min_subtotal_usd>

Removes that tier from this currency's table, as
`DELETE /v1/admin/discounts/<min_subtotal_usd>` does for dollars, with the
same answers.

## Exchange rates

A rate entry is one row of the Treasury sheet (`docs/finance/README.md`),
kept as quoted:

```json
{
  "month": "2026-02",
  "currency": "GBP",
  "base": "USD",
  "quote": "GBP",
  "booking_rate": "0.7300",
  "average_rate": "0.7350"
}
```

`currency` is whichever of `base` and `quote` is not `USD`. Rates are
strings with four decimal places. `average_rate` is null until it has been
published.

### GET /v1/admin/fx-rates

Every entry, ordered by month and then currency. `?month=YYYY-MM` gives that
month's entries only; a `month` that is not a month is a 400.

### PUT /v1/admin/fx-rates/<month>/<code>

Body: `{"base": "USD", "quote": "GBP", "booking_rate": "0.7400",
"average_rate": "0.7380"}`. `average_rate` is optional.

Sets the month's entry for that currency, replacing the one it has,
direction included; leaving `average_rate` out leaves the entry without an
average. One of `base` and `quote` must be `USD` and the other the currency
in the path, each rate must be a string holding a number greater than zero
with at most four decimal places, and `<month>` must be a month: anything
else is a 400. `USD` in the path is a 400. Answers with the entry.

Changing a rate changes every dollar figure that is worked out from it from
then on. Nothing is stored converted.

### GET /v1/admin/fx/realised?month=YYYY-MM

The realised exchange differences of the month (decision 0012), one per
invoice, in order of invoice number:

```json
{
  "invoice_id": 13,
  "number": "INV-202512-000013",
  "account_id": 8,
  "currency": "GBP",
  "total": "533.75",
  "booked_usd": "718.37",
  "settled_usd": "731.16",
  "difference_usd": "12.79"
}
```

`total` is the invoice total in its own currency. Invoices with no
difference are left out, so most months answer with an empty list. `month`
is required; without it, or with something that is not a month, the answer
is a 400.

## An account's currency

### GET /v1/admin/accounts/<id>/currency

```json
{
  "account_id": 9,
  "currency": "EUR",
  "periods": [
    {"currency": "USD", "effective_from": null},
    {"currency": "EUR", "effective_from": "2026-02-01T00:00:00Z"}
  ]
}
```

`currency` is the billing currency now. `periods` is the history, oldest
first; the first period, the one the account began with, has a null
`effective_from`: it has no start, and every date counts as later than it.
An unknown account is a 404.

### PUT /v1/admin/accounts/<id>/currency

Body: `{"currency": "EUR", "effective_from": "2026-03-01"}`. Both are
required. `effective_from` is a date or a UTC timestamp, as elsewhere in the
API.

Records a change of billing currency and does everything decision 0011 says
a change does. An unknown account is a 404. These are a 400: a currency
that is not one of the three; the currency the account already has; an
`effective_from` that is not 00:00 UTC on the first day of a month, or is
later than now, or is not later than the start of the account's current
period. These are a 409, and change nothing: an `issued` or `paid` invoice
of the account for a month on or after `effective_from`; a draft invoice of
the account for a month before it.

Answers as the GET now would.

### POST /v1/admin/accounts

The existing route accepts an optional `"currency"`. The account is created
in that currency and has been in it from its first day; without it the
account is a `USD` account. A currency that is not one of the three is a
400.

## The journal

`GET /v1/admin/exports/journal` accepts `schema=journal-v1` or
`schema=journal-v2` beside `month` and `format`. Without it the journal is
`journal-v1`, as before. Anything else is a 400. `docs/finance/journal-v2.md`
describes the second format. Export records, here and in
`GET /v1/admin/exports`, gain `schema`.
`plentiful export list` includes that field too.

## CLI

Each command prints what the corresponding route answers, as a table by
default and with `--format json`, like the existing table commands.
Reports and journal exports retain their CSV formats. Errors that are a
4xx on a route are a non-zero exit here.

| Command | Route |
|---|---|
| `plentiful currency list` | `GET /v1/admin/currencies` |
| `plentiful currency prices CODE` | `GET /v1/admin/currencies/<code>/prices` |
| `plentiful currency price-history CODE SUITE` | `GET /v1/admin/currencies/<code>/prices/<slug>` |
| `plentiful currency set-price CODE SUITE PRICE [--from WHEN]` | `PUT /v1/admin/currencies/<code>/prices/<slug>` |
| `plentiful currency discounts CODE` | `GET /v1/admin/currencies/<code>/discounts` |
| `plentiful currency set-discount CODE MIN_SUBTOTAL PERCENT` | `PUT /v1/admin/currencies/<code>/discounts` |
| `plentiful currency remove-discount CODE MIN_SUBTOTAL` | `DELETE /v1/admin/currencies/<code>/discounts/<min_subtotal_usd>` |
| `plentiful fx list [--month MONTH]` | `GET /v1/admin/fx-rates` |
| `plentiful fx set MONTH CODE --base BASE --quote QUOTE BOOKING_RATE [--average AVERAGE_RATE]` | `PUT /v1/admin/fx-rates/<month>/<code>` |
| `plentiful fx realised MONTH` | `GET /v1/admin/fx/realised` |
| `plentiful account currency ACCOUNT_ID` | `GET /v1/admin/accounts/<id>/currency` (the periods, one per row) |
| `plentiful account set-currency ACCOUNT_ID CODE --from DATE` | `PUT /v1/admin/accounts/<id>/currency` |
| `plentiful account create NAME OWNER_EMAIL [--currency CODE]` | `POST /v1/admin/accounts` |
| `plentiful export journal --month M [--schema journal-v1\|journal-v2] ...` | `GET /v1/admin/exports/journal` |

`plentiful import fx-rates PATH [--dry-run]` imports a file in the format
of the Treasury sheet (`month,base,quote,booking_rate,average_rate`, the
last column empty where there is no average yet). It behaves as
`plentiful import aws-prices` does: every row is checked by the rules of
the PUT route above, the file is imported whole or not at all, `--dry-run`
checks and keeps nothing, and a file with a bad row is reported line by
line and exits non-zero. A row replaces the entry its month and currency
already have.

`plentiful report run revenue_by_currency` runs the report of decision
0008.
