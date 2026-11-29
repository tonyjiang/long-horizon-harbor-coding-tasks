# 0012: The control plane books realised exchange differences, in a second journal format

Date: 2026-02-12
Status: accepted. Amends 0008.

## Context

0008 leaves exchange differences to Treasury, by hand. After two months of
euro and sterling receipts Treasury asked us to stop: the control plane
knows when each invoice was issued and when it was paid, and the difference
is arithmetic.

The journal cannot carry it today. `journal-v1` has a closed list of ledger
accounts and none of them is for exchange differences, and Accounting's
importer rejects a document that does not validate.

## Decision

This record supersedes the paragraph of 0008 headed "Exchange differences".

**The realised difference of an invoice.** For an invoice in euro or
sterling that has been paid by the customer (it is `paid` and its total is
not zero), the booked value is its total converted at the booking rate of
the month it was issued in (0010), and the settled value is its total
converted at the booking rate of the month of its `paid_at`. Both are
conversions of the invoice total, rounded half up to the cent. The realised
difference is settled less booked: a gain when positive, a loss when
negative. It belongs to the month of `paid_at`. An invoice issued and paid
in the same month has none, and neither does a dollar invoice or one that
credit covered in full.

**journal-v2.** There is a second journal format, `journal-v2`, described
in `docs/finance/journal-v2.md` with its schema beside it. It is everything
`journal-v1` is, plus:

- ledger account `7200`, `Realised FX differences`;
- two lines for each invoice with a realised difference in the month: one
  on `1200` and one on `7200`, a debit to `1200` and a credit to `7200` for
  a gain, the other way round for a loss;
- on every line, the currency the amount arose in and the amount in that
  currency.

**journal-v1 stays, and stays the default.** Asked for a journal without
saying which, the route and the command produce `journal-v1` exactly as
today, valid against the `journal-v1` schema as it ships today. It has no
exchange-difference lines, in any month: Accounting's v1 importer never
took cash-side entries and will not start now. It balances without them,
because each difference is a pair. `journal-v2` is asked for by name
(`docs/api/`).

Both formats are in dollars and use the by-account figures of 0008 as
amended by 0010 for their customer lines, which are therefore identical in
the two apart from the added fields.

There is also a route and a command that list the realised differences of a
month directly (`docs/api/`).

## Consequences

Treasury stop posting exchange differences by hand from the March close.

What we do not book: the unrealised difference on invoices that are still
open at month end, and anything about the cash itself. The prepayment
arriving is still entered by hand, as it was.
