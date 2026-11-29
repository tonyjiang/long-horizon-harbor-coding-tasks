# 0014: Receipts are not invoices

Date: 2026-03-01
Status: accepted. Amends 0012 and the payment portion of 0013.

## Why

Collections now receives instalments, transfers covering several invoices, and
bank reversals after a month has closed. A boolean `paid` cannot describe cash.
Keep the existing currency/history work. Add receipts and an append-only
allocation ledger, used by the API, CLI, receivables, FX and journals together.

## Receipts and allocations

An operator imports the annotated bank CSV of `docs/finance/collections/`.
The bank account is `usd-operating`, `eur-collection` or `gbp-collection` and
fixes the currency to USD, EUR or GBP. Each row explicitly identifies the
customer account: do not guess from a payer's name or payment reference.
The identity is `(bank_account, transaction_id)`, never the filename or row
position. Reimporting identical rows, in overlapping or reordered files, is
harmless. The same identity with different contents is a conflict. A file is
atomic, including duplicates within it. Dry run performs the same validation
and keeps no receipt, allocation, event or idempotency key.

Receipts are positive, two-decimal strings, with a non-future UTC `received_at`.
They initially remain unapplied. They are not credit grants, and billing runs
must not consume them as credit. An operator explicitly allocates positive
amounts to issued invoices of the same customer and the receipt's currency.
One receipt may pay several invoices, several receipts may pay one invoice,
and excess cash stays unapplied. No invoice or receipt may be overallocated.
The invoice currency controls matching even after the customer's currency has
changed. Draft, void and already-paid invoices cannot receive an allocation.

An allocation request is atomic and uses `Idempotency-Key`. An identical retry
returns the same allocation entries without changing anything, even after a
receipt reversal; a different body under the same key is a conflict. Keys are
scoped to a receipt. Entries follow request order; duplicate invoice ids in a
single request are invalid. New allocations are dated the pinned clock's now,
which must not precede either the receipt or invoice issue time. Responses
must serialize the allocation ids and lineage, not just update domain objects.

The invoice is `issued` until its outstanding amount reaches zero. Then its
`paid_at` is the allocation time, `payment_reference` is that receipt's reference,
and the existing `invoice.paid` event is emitted exactly once for this transition.
Invoice totals, lines, discounts and credit ledger entries never change on
payment. A partially paid invoice may not be voided until its cash is reversed.

## Reversals

An operator records a full reversal, identified by a new bank transaction id in
the same bank account, with a non-future `received_at` no earlier than any
allocation it reverses. It reverses the whole receipt, including unapplied
cash, and appends a negative entry for each original allocation. Every reverse
entry has `reverses` pointing to its positive allocation. No entries are deleted.
The operation is atomic and replay-safe by bank identity; a second, different
reversal of the same receipt is a conflict. A reversed receipt cannot be used.

An affected invoice reopens as `issued`; clear its `paid_at` and
`payment_reference` if it had been paid, and emit `invoice.payment_reopened`
once per reopened invoice. No email is sent for reopening. A subsequent payment
can settle it again and emits the ordinary paid event again. The invoice's
existing number, sent lines, issue/due dates and credit consumption stay intact.

## Dollars, cents and chronology

Store amounts in their original currency; USD figures remain derived and rate
edits recompute them. Round every USD amount half up to two places. Start an
invoice with its total converted at the booking rate of its issue month; start
a receipt with its amount converted at the booking rate of its receipt month.

Replay allocations by ledger id. For amount `a`, outstanding invoice amount
`O` and remaining invoice carrying value `B`, remove `round(B * a / O)` dollars;
if `a == O`, remove all of `B`. From the receipt's remaining amount `U` and
remaining carrying value `S`, take `round(S * a / U)` dollars, or all of `S`
when `a == U`. This remaining-balance rule applies to USD too. Never convert
each small allocation separately, and never leave the final cent stranded.
The realised difference is the receipt portion minus the invoice portion.

A reversal negates the original allocation's amount, booked dollars, settled
dollars and difference exactly. Do not value it at the reversal month's rate,
and do not remove the original month's gain or loss. It belongs to the month
of the reversal time. Ordinary allocations belong to their allocation month.

The realised-FX route still returns one row per invoice, ordered by number,
omitting zero differences and USD invoices. `total` stays the invoice total;
`booked_usd`, `settled_usd` and `difference_usd` are the signed sums of this
month's allocation entries. `journal-v2` still appends the balanced 1200/7200
pair per invoice, now for these sums, with `original_amount` equal to the
absolute net original-currency allocation amount of the month (possibly zero).
Everything else in v2 stays; v1 still has no cash/FX entries and is unchanged.
The new settlement statement supplies allocation-level detail and lineage.

## Upgrade and compatibility

After 0013 repairs production history, each nonzero historical paid invoice
becomes one synthetic receipt, fully allocated at its existing `paid_at`, using
its true currency and reference. Use `bank_account=legacy`,
`transaction_id=invoice:<invoice id>`. Emit no event/email, change no legacy
invoice field, and do not count bank evidence a second time. Zero-total paid
invoices have no receipt. Synthetic receipt details are visible like other
receipts but synthetic receipts cannot be reversed by the bank-reversal route.

The old pay route/command still requires an issued invoice and settles its
remaining balance at now, through a synthetic receipt with
`transaction_id=payment:<invoice id>:<next settlement number for that invoice>`.
Its existing response and event fields remain. This avoids a second accounting
path and permits paying an invoice again after a real receipt reversal.

Receivables subtract active allocations and retain their existing fields and
currency grouping. Existing invoice detail and list responses gain
`paid_usd` and `outstanding_usd`, both in invoice currency despite their names.
A draft or void invoice has both zero; a zero-total paid invoice also has both
zero. Every previously promised all-dollar downgrade remains supported:
legacy invoice states retain activity, and new settlement tables are removed.

Clean seeded and production data, original historical repairs, old API/CLI,
AWS costs, events and already-exported journal records otherwise stay as before.
