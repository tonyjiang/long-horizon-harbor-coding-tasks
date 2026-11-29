# 0008: The books stay in dollars

Date: 2025-12-04
Status: accepted. Amended by 0010 and 0012.
Written with Finance.

## Context

AgentGym reports in US dollars and pays for GPUs in US dollars.
Billing some customers in euro and sterling (0006) does not change that. It
means that revenue has to be converted before it meets cost, and that
somebody has to say at which rate.

## Decision

Margin, the journal and every other finance figure (0007 lists them) are in
dollars. Cost is untouched: nothing about what a job cost us depends on what
currency its customer pays in.

**The rate sheet.** Rates come from Treasury's monthly sheet,
`docs/finance/fx-rates.csv`, and from nowhere else; `docs/finance/README.md`
says how to read it, including the direction each pair is quoted in. The
upgrade loads the sheet. After that Finance keeps the rates up to date
through the routes in `docs/api/`. A month has two rates per currency: the
booking rate, fixed at the start of the month, and the average, published
when the month is over.

**Which rate.** An invoice that has been issued (it is `issued` or `paid`)
is converted at the booking rate of the month it covers, and so are the
charges on it. Charges that are not on an issued invoice, whether they sit
on a draft or on no invoice at all, are converted at the average rate of the
month their shards were delivered in, and so are the discount and credit of
a draft. While that month's average is still blank, its booking rate is
used instead. If the sheet has no row at all for a month, the booking rate
of the latest earlier month that has one is used for both purposes.

Issuing an invoice therefore moves its month's revenue from one rate to
another. That is intended: unbilled revenue is an estimate, and it stops
being one when the invoice goes out.

**Add first, convert once.** An amount is converted as a total, not charge
by charge. Wherever a figure covers charges of one account in one month
that convert at the same rate, they are added up in the account's currency
and the sum is converted once, rounded half up to the cent. A figure that
spans accounts, months or rates is the sum of such converted totals. So:

- In `margin/by-account`, `charge_usd` is the account's charges for the
  month converted once. `discount_usd` and `promo_credit_usd` are the
  discount of the month's live invoice and the promotional credit spent on
  it, each converted once at the invoice's rate. `revenue_usd` is the first
  less the other two, as today, and is not converted separately.
- `margin/by-month` is the sum of the by-account rows of the month.
- In `margin/by-suite`, revenue is added up per account and suite for the
  month, each sum converted once, and the results added per suite.
- In `margin/by-evaluation` and the `margin` block of an evaluation,
  revenue is added up per month of delivery, each sum converted once, and
  the results added.

A dollar amount converts to itself. On dollar accounts nothing here changes
any figure.

**The journal** is built from the same by-account figures as today, so its
customer lines are in dollars at these rates. The prepaid credit an invoice
drew on is converted once at the invoice's rate; the receivable is revenue
less that, as today. The journal's `currency` is `USD`.

**Exchange differences.** A customer who pays a euro invoice a month after
it was issued pays us a slightly different number of dollars than we booked.
The control plane does not book that difference. Treasury posts it by hand
when the bank statement arrives.

**Budget and AWS reconciliation** are about what we pay AWS, in dollars.
They do not change.

**A report.** There is a new report, `revenue_by_currency`, with no
parameters: one row per month and billing currency that has charges, ordered
by month and then currency, with the columns `month`, `currency`,
`accounts` (accounts with charges), `trials_charged`, `charged` (the
charges in that currency) and `charge_usd` (the same charges in dollars:
the sum of `charge_usd` over those accounts' rows in `margin/by-account`).

## Consequences

The same invoice is worth a different number of dollars before and after it
is issued, and a journal exported before an invoice went out will differ
from one exported after. Finance know.
