# 0015: Seats

Date: 2026-02-27
Status: accepted. Amended by 0016 and 0019.

## Context

Addendum 2 to the Customer Terms (`docs/contracts/customer-terms-addendum-2.md`)
puts a monthly price on each Billing Contact and Engineer from 1 March. The
first invoices with seats on them are March's, built in April. This record
says how a seat becomes money: which days count, what a day costs, where the
charge goes on the invoice, and how it reaches the discount, credit, margin
and the journal.

Throughout, a role is held when its entry is in force as 0007 reads entries:
from its `from` up to, but not including, its `to`. A day is a calendar day
in UTC, from 00:00:00Z to the next 00:00:00Z.

## Decision

**Charged seats.** The seats that cost money are `engineer` at 39.00 and
`billing` at 12.00 a month. An `owner` or `read_only` seat costs nothing and
nothing below applies to it. An inactive member holds no seat. Days before
2026-03-01 are never charged.

**Seat-days.** A member has a seat-day in a role on every day on which they
held that role at any moment, including a day on which the role began or
ended partway through. A member who held two charged roles on one day has
one seat-day that day, in the role with the higher price. A day on which a
member held a charged role and also `owner` or `read_only` is a seat-day in
the charged role.

**Price of a seat-day.** One thirtieth of the role's monthly price, as in
the billing system finance used before ours. So that nobody pays more than
the monthly price for a seat, a member's seat-days in one role count at most
thirty in a month.

**The seat lines.** A month's invoice carries one line per charged role with
at least one seat-day in that month across the account's members: first
`engineer`, then `billing`, after the trial lines and before the discount and
credit lines, numbered on from the last trial line. Each has kind `seats`,
`suite` null, `evaluations` null and `trials` null, and the description
`Engineer seats, <n> seat-days` or `Billing contact seats, <n> seat-days`,
where `<n>` is the line's total seat-days (`1 seat-day` when it is one).
An invoice's `lines`, wherever they are shown (the customer and admin invoice
routes and `plentiful invoice show`), are in the order of their `position`.

The line's amount is worked out once for the whole line, not member by
member: the monthly price times the line's total seat-days, divided by
thirty, in `Decimal`, multiplying before dividing, and rounded half up to the
cent (0004). Amounts are never rounded member by member and then added up.

**The invoice.** `subtotal_usd` is the sum of the trial lines and the seat
lines. `trials` still counts the trials on the trial lines only. The volume
discount tier is the one that subtotal reaches, and its percentage is taken
of that whole subtotal, as today; so seats lift the tier and are discounted
with the trials. Credit is applied as it is today, prepaid and promotional
alike, to what the invoice comes to after its discount, seat lines
included.

Running billing for a month builds a draft for every account that has
delivered trials or at least one seat-day in that month, so an account with
seats and no trials gets an invoice of seat lines alone. Seat lines are
worked out when the draft is built, from the members' role history as it
stands then, and again every time the draft is rebuilt. An issued or paid
invoice keeps its lines.

Seat charges are not trial charges. They are not in `GET /v1/charges/unbilled`,
and they do not count towards members' limits or the account's cap (0010,
0012), `GET /v1/spend` or the `member_spend` report.

**Margin.** The rows of `GET /v1/admin/margin/by-account` and
`GET /v1/admin/margin/by-month` gain `seat_usd`: the seat lines of the
account's invoices for that month that are not void, or for the company the
sum of those. `charge_usd` stays trial charges. `revenue_usd` becomes
`charge_usd + seat_usd - discount_usd - promo_credit_usd`, and margin follows
from it. An account with seat lines and nothing else in a month has a row
for that month, with zero trials and zero cost. A month that has not been
invoiced has no seat revenue yet. The suite and evaluation breakdowns do not
change: a seat belongs to no suite and no evaluation. What `plentiful
margin` prints keeps its columns, in either format; only the API rows gain
`seat_usd`.

**The journal.** Seat revenue is credited, per customer, to a new ledger
account, `4010 Seat revenue`, for the amount of `seat_usd`. Each customer's
lines come in the order 4000, 4010, 4900, 4910, 2300, 1200, with zero
amounts left out as today. The receivable is `revenue_usd` less the prepaid
credit drawn, as today, so it includes seats, and the journal still balances.
The line's reference and counterparty are the customer's, as on the other
customer lines; its memo is free text.

`journal-v1.json` has a closed list of account codes. A month with no 4010
line is exported exactly as today, as `journal-v1`. A month with one is
exported as `"schema": "journal-v2"` and validated against a new
`plentiful/schemas/journal-v2.json`, which is `journal-v1.json` with two
differences: `schema` is the constant `journal-v2`, and the list of account
codes also holds `4010`. The CSV of a v2 month has the same columns as
today's.

## Consequences

An account with only an owner, which is every account on a freshly seeded
database, has no seat lines, and its invoices, margin and journal are what
they would have been.

A customer whose trials come to just under a discount threshold can cross
it with seats, and then pays less in all than without them.
