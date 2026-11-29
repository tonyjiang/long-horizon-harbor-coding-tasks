# 0015: Correct a remittance without reversing its cash

Date: 2026-03-01
Status: accepted. Extends 0014.

## Context

A transfer can be genuine while the operator applied it to the wrong invoice.
Reversing the bank receipt would claim money left the bank when it did not.
Collections needs to undo individual allocations, preserve their audit trail,
and apply the same cash again, sometimes in a later month.

## Decision

An operator may unapply a nonempty ordered list of distinct allocation ids
from one real, unreversed bank receipt. Each must be a positive original
entry, not a negative inverse, and must not already have been undone. Synthetic
`legacy` receipts cannot be corrected through this route. Unknown allocation
ids are 404; a wrong receipt, inactive allocation or forbidden receipt is 409;
malformed ids and duplicate ids are 400. The entire request succeeds or none
of it does. The pinned clock's now cannot precede an allocation it undoes.

For each selected allocation, append its exact inverse, dated now, using
`reverses` to identify its positive original. Restore its original-currency
amount and both carrying portions to the receipt and invoice balances. No
entry is edited or deleted. The original receipt stays unreversed and its
bank identity, amount, reference and received date stay as they were; returned
cash is unapplied, not a credit grant. A paid invoice reopens as 0014 describes,
with one `invoice.payment_reopened` event and no email. Partial invoices remain
issued. A batch undoing two allocations of one paid invoice reopens it once.

The request uses `Idempotency-Key`, shared with allocation keys on this receipt.
An identical retry returns the same negative entries, even after subsequent
reallocation or bank reversal. Different ids, a different order, or using the
same key for allocate and unapply is a conflict. A rejected request reserves
neither the key nor any allocation id.

Unapplied cash can be allocated again in the ordinary way, against invoices in
the receipt's currency even if the customer's current currency has changed.
Its carrying value still comes from the original receipt month, not the
correction or reallocation month. At every step use 0014's remaining-balance
formula; do not restart a receipt's entire original carrying value, and do not
discard the carrying value restored by an unapply.

A later full bank reversal undoes only positive allocations that are still
active. An original already unapplied stays undone; its inverse is not undone
again. Any later reallocation is a separate positive entry and is reversed if
still active. The bank reversal cancels the receipt's remaining unapplied cash
too. Its date must not precede any entry in this receipt's history.

Statements and journal-v2 include corrections in their own month, preserving
every earlier close. Sum signed entries, including when the month's net
original-currency amount is zero but a remaining-cent difference produces FX.
In that case journal-v2 still has the balanced 1200/7200 pair and its
`original_amount` is `0.00`. A zero total difference has no FX pair as before.
Rate-sheet corrections still recompute the whole history and exact inverses.

## HTTP success status

The new receipt import, allocate, unapply and reverse endpoints may return
either 200 or 201 with their documented data body, including on a replay.
GET endpoints return 200. Existing API status codes remain frozen. This makes
the new success contract explicit without prescribing a creation convention.
