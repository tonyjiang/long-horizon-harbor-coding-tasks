# 0016: Reconstruct the Collections handover before accepting new cash

Date: 2026-03-01
Status: accepted. Amends the historical-payment bootstrap in 0014.

The production directory now also holds `collections-history/`. These are
actual historical payments, unlike the illustrative files in
`docs/finance/collections/`. The old paid flags and `var/bank/` statements do
not describe instalments, remapping or later bank reversals. They remain the
0013 evidence for invoices outside this new handover's scope.

## Scope and inputs

During `plentiful db upgrade`, first repair currencies and sent invoices as
0013 requires. Then reconstruct cash from the optional directory below. A var
directory without it still follows 0014's synthetic bootstrap unchanged.

`collections-history/manifest.json` is an object with exactly
`schema="collections-history-v1"` and `invoice_numbers`, a distinct nonempty
list of sent, nonzero, nonvoid invoice numbers. These invoices are the complete
cash-replacement scope. Ignore their old paid flags, payment references and old
bank matches. Start their settlement histories empty and their balances fully
outstanding. Do not bootstrap a synthetic receipt for any of them, including
an invoice which the old database says is paid. Other paid invoices retain
their one synthetic receipt. Do not change invoice ids, sent totals, lines,
discounts, credit consumption, issue/due dates or evaluation breakdowns.

Every `bank-*.csv` is an annotated receipt file with the exact header and
validation of `admin-receipts.md`. Read all of them; identical bank identities
may overlap between or within files and still represent the same cash. Bank
reference text is not a remittance. A receipt may remain wholly unapplied,
including for a customer with no invoice in the replacement scope.

Every `remittance-*.csv` has this exact header:

`sequence,entry_id,action,bank_account,transaction_id,at,idempotency_key,payload`

`sequence` is a positive integer; `entry_id` is a nonblank external event id.
An identical repeated event row is ignored, even in another file. A repeated
entry id with different contents, or different entry ids sharing a sequence,
is an error. Gather all rows before sorting by sequence; filenames and row
positions do not prescribe order. Their UTC `at` values must be nondecreasing
in that order and cannot exceed the directory's pinned now. Normal receipt,
invoice-issue, correction and reversal date checks still apply.

`bank_account,transaction_id` identify the original receipt, including on a
reverse action. `payload` is a JSON object of one of these shapes:

- `allocate`: `{"allocations":[{"invoice_number":"INV-...","amount":"1.01"},...]}`.
  Each invoice must belong to the manifest scope. Resolve invoice numbers to
  the repaired invoices' existing ids; apply the ordered request at `at`.
- `unapply`: `{"allocation_refs":["EARLIER-EVENT:0",...]}`. A reference names a
  positive allocation created by an earlier allocate event; the suffix is its
  zero-based position within that request. Resolve it to the actual ledger
  id and apply 0015's ordered unapply. Unknown, inverse, inactive or wrong-
  receipt references are errors, not entries to skip.
- `reverse`: `{"transaction_id":"NEW-BANK-ID","received_at":"...Z"}` uses the
  existing full reversal contract; `received_at` must equal `at`. The row's
  `idempotency_key` is empty. Other actions use the ordinary nonblank key.

Persist allocate/unapply replay keys with the normalized ordinary API request
body (invoice ids or allocation ids, not external names). A future identical
API/CLI retry must return those original entries even after later corrections
or reversal. Preserve all positive and inverse entries; external event refs
are input lineage and do not prescribe database ids or add public DTO fields.

## Result and compatibility

Use the same remaining-balance USD carrying rule, exact inverses, original
receipt months and active-positive reversal rule as 0014/0015. After replay,
each covered invoice's status, paid_at and payment_reference reflect its last
transition: partial/zero paid means issued with null payment metadata; a fully
paid invoice has its final settling allocation's time and receipt reference.
Keep every invoice's old updated_at: this is a historical repair, not a new
operator action. Monthly statements, realised FX, receivables and journal-v2
must explain this reconstructed history and later operator corrections.
Rate-sheet corrections still recompute it. Journal-v1 and previously recorded
export files/rows remain frozen.

Emit no new event, notification or email during reconstruction, and do not
rewrite any evidence file or the clock file. Bad or conflicting evidence must
fail the cash-history migration atomically: no partial cash tables, replay
keys or invoice-state changes from that migration. Earlier completed currency
migrations may remain installed. An unchanged rerun of db upgrade is a no-op.
The supplied legacy production archive without this optional directory and
the clean seed keep their existing behavior. The all-dollar downgrade promise
still applies.
