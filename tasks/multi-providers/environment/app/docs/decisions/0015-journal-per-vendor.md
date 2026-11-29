# 0015: The journal with three vendors

Date: 2026-03-03
Status: accepted

## Context

The monthly journal posts every cost to one vendor, Amazon Web Services, on
four ledger accounts, and credits one payable. Accounting keep a ledger
account per vendor for cost of revenue and for payables, and they have opened
the accounts for Baseten and Fireworks. Their import validates our JSON
against `journal-v1.json`, whose list of account codes is closed, so new
codes cannot simply appear in a v1 file.

## Decision

### Accounts

Customer lines are untouched. Vendor lines use the vendor's own accounts:

| | Amazon Web Services | Baseten | Fireworks |
|---|---|---|---|
| Cost of revenue: GPU compute | 5000 | 5100 | 5200 |
| Cost of revenue: lost compute | 5010 | 5110 | 5210 |
| Unused commitment | 5090 | 5190 | 5290 |
| Internal compute | 6100 | 6110 | 6120 |
| Accounts payable | 2000 | 2010 | 2020 |

The AWS accounts keep their names. The others are named after them with the
vendor added: `Cost of revenue: GPU compute, Baseten`, `Cost of revenue: lost
compute, Baseten`, `Unused Baseten commitments`, `Internal compute, Baseten`,
`Accounts payable, Baseten`, and the same with `Fireworks`. The counterparty
of a vendor line is the vendor's name as it heads the table.

### Lines

Customer lines come first, as today. Then each vendor that has anything to
post, in the order aws, baseten, fireworks. For a vendor: its cost lines SKU
by SKU in SKU order, and for each SKU the debits there are today, delivered
compute, lost compute, internal compute and unused commitment, to that
vendor's accounts; then for Fireworks one debit to 5290 for the month's
minimum-spend shortfall, if there is one; then one credit to the vendor's
payable for the total of its debits. Zero amounts are left out as today, and
a vendor with nothing to post has no lines at all.

The reference of a cost line is `ec2:<instance type>` for AWS, as today, and
`baseten:<sku>` or `fireworks:<sku>` for the others; the shortfall line's is
`fireworks:minimum-spend`. A payable line's reference is `<slug>:<month>`.
Memos are free text, as they have always been.

Invoice credits from a provider are not posted. They are not costs (0010),
and finance enter them by hand when the invoice is paid.

The amounts come from the same figures the cost routes report, so for each
vendor the debits add up to that provider's job costs for the month, overhead
included, plus its unused commitment (0012).

### Schema version

A month in which only AWS has anything to post is exported exactly as today:
`"schema": "journal-v1"`, the same lines, the same CSV. Accounting's import
of such a file must not notice that anything changed.

A month in which Baseten or Fireworks has a line is exported as
`"schema": "journal-v2"` and validated against a new
`plentiful/schemas/journal-v2.json`. Version 2 is version 1 with three
differences. Its `schema` is `journal-v2`. Its list of account codes also
holds the ten new codes in the table above. And every line has one more
required property, `provider`, which is the vendor's slug on a vendor line
and null on a customer line. The AWS lines of a v2 journal carry it too.
Nothing else differs, and `journal-v1.json` itself is not touched.

The CSV of a v2 month has `provider` as one more column at the end, empty on
customer lines.

The export route, the command and the export records keep their shapes. The
rule that a journal which does not balance or does not validate is not
produced applies to both versions.

## Consequences

Accounting get v1 files for every month up to December and v2 files from
January, since the hand-placed jobs are in January's and February's books
once the history is put right (0011). The journals already handed over for
November to January stay on record as exported. January's will be exported
again; finance know.
