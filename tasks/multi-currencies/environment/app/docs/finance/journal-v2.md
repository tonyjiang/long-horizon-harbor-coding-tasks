# journal-v2

The second format of the monthly journal. Decision 0012 says why it exists.
`journal-v2.json` in this folder is its schema, written with the same
keywords as `plentiful/schemas/journal-v1.json`; it belongs beside that file.
A `journal-v2` document is validated against it before it leaves, as a
`journal-v1` document is against its own.

## What is the same as journal-v1

The top-level fields and their meaning: `schema`, `entity`, `month`,
`currency` (still `"USD"`: the journal is in dollars), `closed`,
`generated_at`, `lines`, `totals`. `schema` is `"journal-v2"`.

Every line `journal-v1` has for the month is in the `journal-v2` document
for the same month, in the same order, with the same account, side, dollar
amount, counterparty, reference and memo.

## What is added

**Two fields on every line.**

`currency` is the currency the amount arose in. For a customer line it is
the currency the customer was billed in for that month. For a vendor line it
is `"USD"`.

`original_amount` is the amount of that line in that currency, as a positive
string with two decimal places. For a revenue line it is the customer's
charges for the month in their currency; for a discount line, the invoice's
discount; for a promotional or prepaid credit line, the credit of that kind
the invoice drew; for the receivable line, the charges less those three. For
a vendor line it is the dollar amount of the line. Where an amount is
negative and the line has therefore changed sides, as in v1,
`original_amount` is its absolute value.

**Ledger account 7200, `Realised FX differences`**, and the lines that use
it. After all the lines `journal-v1` would have, the document carries two
lines for each invoice that has a realised difference in the month (0012),
invoices in order of invoice number:

1. a line on `1200`, `Accounts receivable`: a debit of the difference for a
   gain, a credit of its absolute value for a loss;
2. a line on `7200`, `Realised FX differences`: the opposite side, the same
   amount.

On both lines `counterparty` is the account's name, `counterparty_type` is
`customer`, `reference` is `invoice:` followed by the invoice number,
`currency` is the invoice's currency and `original_amount` is the invoice
total. `memo` is free text.

`line` numbers run on from the v1 lines. `totals` include these lines.

## CSV

The CSV form of `journal-v2` has the columns of the v1 CSV followed by
`currency` and `original_amount`, and one row per line of the document.

## Export records

Each export is recorded as today. The record gains a field `schema`,
`journal-v1` or `journal-v2`; records made before the upgrade are
`journal-v1`.
