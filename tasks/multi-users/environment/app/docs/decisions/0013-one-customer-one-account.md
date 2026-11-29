# 0013: One customer, one account: merging the accounts opened by hand

Date: 2026-02-25
Status: accepted

## Context

When a customer's second team wanted a key of its own, the only way to give
them one was to open another account. Ops did that, by hand, for months.
Each such account has its own evaluations, its own invoices and sometimes
its own credit, and each is billed as if it were a separate customer, which
under clause 2 of the Customer Terms it is not. Among other things, a
customer split over three accounts reaches no volume discount tier that it
would have reached as one.

Which accounts these are is a question about production and is answered in
0014. This record says what merging means.

## Decision

The upgrade that brings in members (0007) merges every account that 0014
finds to be part of a customer into that customer's account. The customer's
account survives with its id, name, status and creation time. Afterwards:

Everything that hung on the merged account hangs on the surviving one: its
evaluations, with their shards, jobs, usage, costs and charges; its
invoices; its credit grants and what is left of them; its idempotency keys
(0009); its request-log rows; and the account reference of its outbox rows,
so that `plentiful outbox list --account` finds them. Every id stays as it
was. Evaluation 212 is still evaluation 212, invoice 31 still invoice 31.

The merged account is gone. It is in no list, report, breakdown or journal,
and a route that takes its id answers as for an account that does not exist.
The surviving account's `merged_from` (`docs/api/admin-multi-users.md`) remembers
its id and name.

Its key, if one was in use, becomes a key of the member it belonged to (0014)
and keeps working for as long as that member has a role.

**Invoices that were issued stay as issued.** An issued, paid or void invoice
keeps its number, bill-to, lines, amounts and dates. Only the account it
belongs to changes. So a merged account can have several invoices for one
month, and customers who list their invoices see all of them. Running
billing for such a month again returns those invoices untouched, as it does
today for a month already invoiced.

**Drafts were never sent, so they are rebuilt.** After the upgrade a merged
account has at most one draft for a month, on the surviving account, built
from every charge of that month that is on no issued or paid invoice, with
the discount tier of that combined subtotal, credit applied from the merged
balance, and the bill-to of 0008. The surviving account's own draft is the
one that remains if it had one; the drafts of the merged accounts no longer
exist.

**The discount the customer should have had.** For each surviving account
and each month in which, after the merge, it has two or more invoices that
are issued or paid: add up their subtotals, take the discount tier that sum
reaches in the tiers as they stand at the upgrade, and work out that
percentage of the sum, rounded half up to the cent. If that is more than the
discounts on those invoices added together, the customer is owed the
difference, and the upgrade grants it as credit on the surviving account:
one grant per such month, oldest month first, kind `promotional`, no expiry,
granted at the time of the upgrade, with the note `Volume discount
adjustment YYYY-MM (accounts merged)` and no `requested_by`. Nothing is
taken back where the difference goes the other way. On production no account
has both a draft and an issued invoice for the same month after the merge.

**Figures by account.** Costs, margin, receivables, usage, reports and the
journal show the surviving account with everything that is now its own. In a
month with several invoices the account's discount is the sum of the
discounts on its invoices that are not void, and its promotional and prepaid
credit likewise. Each account has one row, and one set of journal lines, per
month. Company-wide figures for past months do not move: nothing was added
or removed, only gathered. The adjustment credits are spent like any other
promotional credit, by the invoices that come after.

**Suspension.** The surviving account's status is its own. Keys that came
with merged accounts obey it.

## Consequences

Events are a log of what happened and are not rewritten. An
`account.created` event for an account that no longer exists is not a
mistake.

EC2 instance tags naming a merged account's id are Amazon's records and
stay as they are.

Journals already handed to accounting are not restated. A journal produced
again for a past month has the same totals with fewer customers.
