# 0013: Putting three months of hand billing right

Date: 2026-03-01
Status: accepted
Written by ops, with Finance.

## Context

The first order forms in euro and sterling took effect on 1 December. The
control plane could not bill them, so from the December invoices on we
billed those customers by hand. Each month somebody worked the invoice out
in a spreadsheet from the customer's own price list, emailed it, and then
made the database say something that would let the month close. How we did
that changed more than once, nobody wrote the method down, and not all of
it was done correctly. This is what we know.

At first we typed the customer's figures over the ones the billing run had
produced. Later we stored dollar figures converted from the customer's
invoice at whatever rate was on the desk that day, rounded. From 19 January
there were suites with `-eur` and `-gbp` on the end of their names, priced
in those currencies, and the customers concerned were asked to order those
instead; most did, not all, and not always. A few evaluations were moved
onto those suites by hand afterwards. For a few days one of those suites
had the wrong price. At least one customer was told to use a `-eur` suite
who should not have been. At least one customer who should have been
handled in one of these ways never was, and their rows look like anybody
else's. Payments were recorded with whatever the bank's line said, or with
our usual reference, and at least once not recorded at all. Credit was
typed in as the customer's figure, or as dollars, with or without a note.
Marks that somebody added to say "this one is in euro" were not always put
on the right customer.

Some of the invoices we sent were themselves not what the rules would have
produced: a price or a discount was not what the price list and the terms
say. They were sent, and most have been paid.

What can be relied on is what left the building and what reached the bank:

- **The order forms**, `docs/contracts/`.
- **Every invoice we have ever sent**, in `var/issued-invoices/`, one file
  per invoice number, written out by the mail system at the moment of
  sending. A file has the header as `key,value` rows (`invoice`, `bill_to`,
  `currency`, `period`, `issued`, `due`, `trials`, `subtotal`,
  `discount_percent`, `discount`, `credit_applied`, `total`), then a block
  headed `lines` with the invoice lines, then a block headed `evaluations`
  with each evaluation on the invoice, the trials of it that the invoice
  bills, the price per trial and the amount.
- **The bank statements** of our three collection accounts up to the end of
  February, in `var/bank/`: date, amount, currency, payer and the reference
  the payer gave.
- **The credit notes**, `var/customer-documents/credit-notes.csv`: for
  every credit ever granted, the currency and amount the customer was told,
  with the id of the grant it belongs to.
- **Treasury's rate sheet**, `docs/finance/fx-rates.csv`.

The mail system only wrote a file when an invoice went out. A draft has
none. Nobody has been sent a draft.

## Decision

The upgrade that brings in the three currencies also puts this history
right. It finds the files above in the var directory it is run against.
When none of these production evidence files exists, as on the clean seeded
history, this historical repair does not run and all accounts remain in USD.
What is true is decided by these principles, in this order, and by nothing
written in the database where it disagrees with them.

**1. The order form is the truth of an account's currency.** An account is
in the currency its order form names from the form's effective date, and
in dollars before that. An account with no order form is a dollar account
throughout, whatever marks its rows carry. An account whose order form says
it has been in its currency from its first day has one currency period and
no dollar period before it.

**2. An invoice we sent is what its file says.** Its currency, its header
amounts and its lines are those of the file: for each line the position,
kind, suite, description, evaluations, trials and amount. Each charge on it
is for the price per trial that the file gives for its evaluation, and
amounts to its trials times that price. This holds where the invoice was
wrong. An invoice we sent with the wrong price or without a discount it had
earned stays as it was sent; putting that right is a credit note for
Finance to raise, not something a migration decides. Nothing a customer has
been sent changes: not its number, its dates, its lines or its total.

This includes invoices later voided: their displayed evaluation breakdown is
the one in the sent file, even when their charges now belong to a replacement
invoice. Preserve that historical display without moving live charges back
onto a voided invoice. This repair also applies to sent dollar invoices; it
takes precedence over the general dollar-compatibility rule in 0007.

**3. What was never sent follows the rules.** Charges that are not on a
sent invoice are redone under 0006 and 0010: the currency of the month of
delivery, the price list of that currency at the moment of submission.
Every draft invoice is rebuilt by the upgrade, keeping its id, exactly as
`plentiful invoice run` would build it at that moment on the corrected
data.

**4. The `-eur` and `-gbp` suites were never products.** Every evaluation
on one belongs to the suite without the ending, and is shown that way from
now on, including evaluations still queued or running. After the upgrade
those suites and their prices exist nowhere that suites or prices are
listed, for customers or for operators. The customers concerned were told
in January that the names were temporary. An evaluation is otherwise
untouched: its id, model, trials, results and times are as they were.
What a suite name on an evaluation or a line seems to say about currency
decides nothing; principle 1 does.

**5. The credit note is the truth of a credit.** A grant is for the amount
and in the currency the customer was told, placed in the account's
currency of the day it was granted as 0009 says, with a conversion at that
month's booking rate if the two differ. Credit applied on a sent invoice is
what the invoice says, drawn from the account's grants in the usual order,
and the ledger shows it in the invoice's currency at the time it was
originally recorded. Where an account changed currency, its credit was
converted as 0011 describes, as of the effective date in the order form
and at that month's booking rate, after the invoices for earlier months had
drawn on it; the `convert` entry and the new grant are dated the moment of
the upgrade. Notes on grants stay as they were typed.

**6. The bank statement is the truth of a payment.** An invoice that the
database shows as paid is paid, and keeps the `paid_at` and
`payment_reference` it has, however the reference was written. An invoice
that the database shows as issued, for which a statement has a receipt
quoting its number, for its total, in its currency, is paid: its `paid_at`
is the date of the receipt at `00:00:00Z` and its `payment_reference` is
the receipt's reference exactly as the statement gives it.

**7. The books follow.** Once the above is in place, margin and the
journal for every month, in dollars, are what 0008, 0010 and 0012 make of
it. Nothing further is adjusted by hand.

After `plentiful db upgrade` on production, therefore: every account shows
its true currency and currency history; every invoice, charge, grant and
ledger entry carries its true currency and amount; the euro and sterling
price lists, the three discount tables and the rate sheet are in place; and
every customer sees exactly the invoices they were sent.

## Consequences

Events and emails already in the database are left as they are, including
events that name an `-eur` suite or quote a dollar figure for an invoice
that was not in dollars. They are a log of what the control plane believed
at the time. The records of journals already exported are left too; a
journal exported now for one of those months will not match them.

The upgrade sends no email and emits no event about any of this. The
customers already know what currency they are billed in.

Costs do not change at all.

The downgrade promised in 0006 is for a database on which every account
has always been a dollar account. Production is not one, and we do not
expect to take it back.
