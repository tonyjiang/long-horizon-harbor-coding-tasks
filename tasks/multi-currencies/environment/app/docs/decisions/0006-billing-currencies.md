# 0006: Customers are billed in their contract currency

Date: 2025-11-20
Status: accepted. Amended by 0010.

## Context

We have signed labs in Germany and the United Kingdom and more are coming.
Their order forms (`docs/contracts/`) name a billing currency, euro or
sterling, and an effective date. The control plane knows one currency. Every
price, charge, discount, credit and invoice is a dollar amount in a column
called `something_usd`, and nothing anywhere says which currency an account
is billed in, because there has only ever been one answer.

## Decision

The control plane bills in three currencies: USD, EUR and GBP. The costs we
pay and our own books stay in dollars (0008).

**An account has a billing currency, with a history.** At any moment an
account has exactly one billing currency. A change takes effect at 00:00 UTC
on the first day of a calendar month and never at any other moment, so every
calendar month of an account's life has one currency. A new account is a USD
account unless it is created in another currency. The order forms decide
which accounts are in which currency and from when.

**Each currency has its own price list.** A price list is what suite prices
are today, once per currency: a price per completed trial for a suite, from
an effective moment until the next one. The lists are independent of one
another; no price is ever worked out from a price in another currency. The
dollar list is the one we have. The euro and sterling lists are in
`docs/pricing/`, and the upgrade puts them in place for every suite the
database has. A suite that has no price in a currency is, for accounts in
that currency, what a suite with no price at all is for everybody today.

**A charge is in the currency of the month its shard was delivered in.** One
charge per delivered shard, as now. Its currency is the account's billing
currency in the calendar month (UTC) in which the shard finished, which is
the month the charge belongs to. Its price is the price in that currency's
list that was in effect when the evaluation was submitted. So an evaluation
submitted before a currency change and delivered across it is charged in two
currencies, each part at the price its own list showed at the moment of
submission. A charge is trials times price and needs no rounding.

**An invoice is in one currency**, the account's billing currency for the
month it covers, and everything on it is in that currency: the trial lines,
the discount, the credit applied and the total. Invoice numbers, due dates
and statuses work as they do now.

Charges that are not yet on an invoice a customer has been sent are
provisional, as they are today: they are thrown away and redone whenever the
month is run, by the rules above as they stand at that moment.

**Volume discount.** The tiers stay as they are, one table, in dollars. An
invoice in another currency is tested against it by converting its subtotal
to dollars at the booking rate of the month it covers; the percentage of the
tier reached is then taken of the subtotal in the invoice's own currency.

**Rounding.** Every amount, in every currency, is rounded half up to two
decimal places, as 0004 says of dollars.

**Wording on invoices.** Trial lines read as they do today. The discount
line of a dollar invoice reads as it does today, for example
`Volume discount, 5.00% on $10000.00 or more`. On an invoice in another
currency the threshold is written with the currency code and a space in
place of the dollar sign: `Volume discount, 5.00% on EUR 8000.00 or more`.
The credit line reads `Account credit applied` in every currency.

**The seed.** `python -m plentiful.seed` builds the same all-dollar history
it builds today. It also sets the euro and sterling price lists and the
discount thresholds of `docs/pricing/` and loads the rate sheet, so that a
freshly seeded system is ready to bill in all three currencies.

## Consequences

Column and field names that say `usd` no longer always hold dollars. How
they are to be read is 0007.

A downgrade of the schema is required to work only on a database in which
every account has been a USD account throughout.
