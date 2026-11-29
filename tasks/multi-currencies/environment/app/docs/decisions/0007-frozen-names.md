# 0007: The existing API and CLI are frozen, and how to read `_usd`

Date: 2025-11-27
Status: accepted

## Context

Customers have integrations against `/v1`. Finance has spreadsheets against
`/v1/admin` and scripts around the `plentiful` command. Nearly every money
field in all of them is called `something_usd`. With three billing
currencies (0006) those names are no longer always true, and the tempting
thing is to rename them. We are not going to. A customer in Munich does not
care what the field is called as long as it keeps arriving and holds euro.

## Decision

Every existing route and command keeps working, with every field and column
it has today, under the same name. Fields and columns may be added. A name
that says `usd` is read in one of two ways, and which one depends only on
what kind of thing the field belongs to.

On a database where every account has always been a USD account, such as a
freshly seeded one, every existing route and command answers after the
upgrade exactly as it did before, apart from added fields and columns. That
covers the routes that change things as well as the ones that read: a
session of orders, prices, discounts, credit, invoices, payments, voids and
exports plays out as it does today.

Identifiers of rows already present remain unchanged. Identifiers allocated to
new rows are opaque: they may differ from the old allocator's next values, but
must identify the same row consistently wherever it appears.

### Customer documents: the document's currency

Prices, quotes, charges, invoices and credit are things a customer is shown.
Their `_usd` fields carry the amount in the currency of the document, and
each of them gains a field `currency` that says which (`"USD"`, `"EUR"` or
`"GBP"`). This is so whoever is asking. An operator looking at an invoice
through `/v1/admin` sees the same figures the customer sees, not dollars.

`GET /v1/account` gains `currency`, the account's billing currency now.

`GET /v1/prices` is the price list of the caller's billing currency:
`usd_per_trial` is the price in that currency and each item gains
`currency`. A suite with no price in that currency is left out, as an
unpriced suite is today. `POST /v1/evaluations/quote` quotes from the same
list and gains `currency`.

`GET /v1/charges/unbilled` has one row per suite and currency, each with
`currency`; an account whose currency has never changed sees what it sees
today plus that field. Beside `total_usd` the answer gains a top-level
`currency`, the account's billing currency now, and `total_usd` is the total
of the rows in that currency.

An invoice, wherever it appears (`/v1/invoices`, `/v1/admin/invoices` and
the routes that run, issue, pay and void), gains `currency`. `subtotal_usd`,
`discount_usd`, `credit_applied_usd` and `total_usd`, the `line_usd` of its
lines and the `charge_usd` of its evaluations are in that currency. So are
`usd_per_trial` and `charge_usd` in the `charges` of the admin invoice
detail, each of which gains `currency`.

Credit, on `/v1/credits` and on the admin credit routes: a grant gains
`currency`, and `credit_usd` and `remaining_usd` are in it; a ledger entry
gains `currency`, and `credit_usd` is in it. `balance_usd` is what the
account can spend in its billing currency now, and the answer gains a
top-level `currency` beside it. `POST /v1/admin/accounts/<id>/credits` and
`plentiful credit grant` take `amount_usd` as an amount in the account's
billing currency now. `GET /v1/admin/credits` gains `currency` on each row,
with the three balances in it.

`GET /v1/admin/receivables` is about collecting invoices, so it is in the
invoices' currency. It has one row per account and currency, with
`currency`, and an account that owes in two currencies has two rows. Rows
are ordered as today, and by currency code where that leaves a tie.

### Price and discount administration: the dollar list

`/v1/admin/prices`, `/v1/admin/suites/<slug>/price`,
`/v1/admin/suites/<slug>/prices`, the three `/v1/admin/discounts` routes,
`plentiful price` and `plentiful discount` keep reading and writing the US
dollar price list and the US dollar discount tiers, and only those. The
other currencies have routes of their own (`docs/api/`).

### Finance: dollars

Everything under `/v1/admin/margin`, `/v1/admin/costs`, the `margin` block
of an admin evaluation, the journal, the budget, the AWS bill and its
reconciliation, the reports, and the commands that print them, is in US
dollars, as the names say. Revenue from a customer billed in another
currency appears there converted (0008). `GET /v1/admin/margin/by-account`
gains `currency` on each row: the currency that account was billed in for
that month. Its money fields stay dollars.

### Accounts

`GET /v1/admin/accounts` and the answer of `POST /v1/admin/accounts` gain
`currency`. `POST /v1/admin/accounts` and `plentiful account create` accept
an optional currency for the new account (`docs/api/`).

### The CLI

A command that prints one of the things above prints the same figures the
route gives. Where a table gains a currency it is a column named `currency`,
added after the columns the table has today; this applies to the tables of
accounts, invoices (list and detail), credit grants, credit balances, ledger
entries and receivables. `--format json` carries it too. Existing commands
that already offer CSV retain that format; ordinary table commands are only
required to support their existing table and JSON formats.

### Events

`invoice.issued`, `invoice.paid`, `invoice.voided` and `credit.granted` gain
`currency` in their payload; the amounts beside it are in that currency.

### Customers

A customer on a dollar account notices nothing. A customer on a euro or
sterling account notices the currency and nothing else. No customer route
shows an exchange rate, a dollar equivalent of anything, or another
currency's prices, in a normal answer or in an error.

## Consequences

The codebase will carry names that are not literally true. Point people
here.
