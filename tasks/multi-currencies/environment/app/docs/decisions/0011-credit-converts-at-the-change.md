# 0011: Credit is converted when the currency changes, and how a change is recorded

Date: 2026-02-05
Status: accepted. Amends 0009.

## Context

0009 leaves a grant in the currency it was made in and converts each time an
invoice in another currency draws on it. Two things are wrong with that.
The terms the customers signed (clause 5.2) say their credit is converted
once, on the effective date. And a customer whose balance is partly in
dollars and partly in euro, worth a different amount each month, is exactly
the support ticket we do not want.

We also never wrote down what recording a currency change does.

## Decision

This record supersedes the paragraph of 0009 that begins "When an account
changes currency". Everything else in 0009 stands.

**An invoice draws only on credit in its own currency.** Nothing is
converted at the moment credit is spent.

**Recording a change.** An operator records a change of billing currency
with the route or command in `docs/api/`, giving the new currency and the
effective date. The effective date is the first of a month and is not in
the future: a change is recorded on or after the day it takes effect. It
must be later than the start of the account's current currency. Two things
make a change impossible until they are dealt with, and both are refused
with a conflict:

- the account has an invoice that is `issued` or `paid` for a month on or
  after the effective date (it has been sent in the old currency; void it
  first if it is wrong);
- the account has a draft invoice for a month before the effective date
  (issue it or void it first; see the consequences).

When a change is recorded, all of this happens together or not at all:

1. Every charge for a month on or after the effective date is redone in the
   new currency, and a draft invoice for such a month is rebuilt in the new
   currency, keeping its id. Before the rebuild, those drafts let go of any
   credit they hold.
2. The account's credit is converted. Each grant that has not expired and
   has something left is closed with a ledger entry of kind `convert` for
   minus what is left, in the grant's currency. A new grant is made in the
   new currency for the converted amount, with the same kind, the same
   expiry and the same note, and with `converted_from` set to the id of the
   grant it replaces; its first ledger entry is an ordinary `grant`. Both
   entries, and the new grant, are dated the moment the change is recorded.
3. The rebuilt drafts draw on the converted credit in the ordinary way.
4. An event `account.currency_changed` is emitted with the payload
   `account_id`, `currency`, `previous_currency` and `effective_from`, and
   the account owner is sent one email (event name
   `account.currency_changed`) with the subject
   `Your Plentiful billing currency is now EUR` (or `GBP`, or `USD`). Its
   body gives the effective date as `YYYY-MM-DD` and, for each grant
   converted, the old and the new amount written as `USD 688.00` and
   `EUR 580.59`.

**The conversion.** What is left of a grant is converted at the booking rate
of the month of the effective date, whenever the change is recorded, and
rounded by the rule of the new currency (0010). Between euro and sterling
the amount goes through dollars without being rounded on the way: into
dollars at the old currency's rate, out at the new currency's, rounded
once.

A grant with nothing left, or one that has expired, is not converted and
stays as it is, in its old currency. It no longer counts for anything: the
account's balance is what it can spend in its billing currency now.

`convert` joins `grant`, `consume` and `return` as a kind of ledger entry.
A grant that was not made by a conversion has a null `converted_from`.

## Consequences

Bill the old currency first. A month from before the change that is run
afterwards is invoiced in the old currency, as 0006 requires, and finds no
credit in that currency to draw on. That is why a draft from before the
effective date blocks the change.

The same amount of credit is worth what the booking rate of one particular
month says, for good. Customers were told so in clause 5.2.
