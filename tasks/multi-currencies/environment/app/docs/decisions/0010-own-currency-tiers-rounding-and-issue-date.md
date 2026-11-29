# 0010: Discounts in the customer's own currency, rounding by currency, and the rate of the issue month

Date: 2026-01-29
Status: accepted. Amends 0006 and 0008.

## Context

Legal read 0006 against the International Billing Terms the customers
actually signed (`docs/contracts/international-terms.md`) and found two
places where we had decided something the contract does not say. Finance
then asked for a change of their own to 0008 after the January close.

The terms give each currency its own discount thresholds, compared in that
currency (clause 3, Schedule B). 0006 keeps one dollar table and converts.
The two disagree whenever a subtotal is on one side of its own threshold
and on the other side of the dollar one once converted, and with the
thresholds Sales chose that happens.

The terms round each currency by its own rule (clause 4). 0006 rounds
everything half up.

And Finance found that converting an invoice at the booking rate of the
month it covers does not match their ledger, where an invoice is a
receivable from the day it is issued, at that day's rate.

## Decision

This record supersedes the corresponding sentences of 0006 and 0008.
Everything else in them stands.

**Discount tiers are per currency.** Each billing currency has its own tier
table. The tables are in `docs/pricing/discount-tiers.csv` and the upgrade
puts them in place; the dollar rows are the tiers we have. An invoice's
subtotal is compared with the thresholds of the invoice's own currency, in
that currency, and nothing is converted to decide a discount. This replaces
"one table, in dollars ... tested against it by converting its subtotal".
The existing discount routes and commands administer the dollar table
(0007); the others have routes in `docs/api/`.

**Rounding is per currency.** An amount in a customer's currency that has
to be worked out, rather than added up, is rounded to two places by that
currency's rule: USD half up; EUR half to even; GBP down, that is, anything
after the second decimal place is dropped. Two things are worked out this
way: the volume discount on an invoice, and credit converted into a currency
(0009, 0011). This replaces "every amount, in every currency, is rounded
half up". Dollar figures in the books are not customer amounts and are
still rounded half up, as 0008 says.

**An issued invoice converts at the booking rate of the month it was issued
in.** That is the month of its `issued_at`, not the month it covers.
Everything 0008 converts "at the invoice's rate" follows: the charges on the
invoice, its discount, the promotional credit spent on it and the prepaid
credit it drew. This replaces "converted at the booking rate of the month
it covers". An invoice keeps that rate when it is paid. What 0008 says
about charges that are not on an issued invoice is unchanged: the average of
the month of delivery, or its booking rate while the average is blank.

## Consequences

A euro invoice with a subtotal of 8,100.00 gets 5% under the euro table
although it is under 10,000 dollars at any rate we have seen, and 5% of an
amount ending in a half cent goes to the even cent.

January's invoices, issued on 2 February, are booked at February's rate.
An invoice issued late, or voided and issued again in a later month, takes
the rate of the month it finally went out in.
