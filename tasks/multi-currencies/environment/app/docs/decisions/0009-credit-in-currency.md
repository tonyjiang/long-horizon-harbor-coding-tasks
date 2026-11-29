# 0009: Credit is held in a currency

Date: 2025-12-11
Status: accepted. Amended by 0011.

## Context

Credit is a dollar amount today. Customers billed in euro and sterling
prepay in euro and sterling and are promised goodwill in euro and sterling.

## Decision

**A grant has a currency**: the account's billing currency on the day it is
granted. The amount granted is an amount in that currency. Everything that
moves against the grant in the ledger is in the grant's currency.

Where we promise a customer credit in some other currency than the one the
account has that day, the grant is still made in the account's currency: the
promised amount is converted at the booking rate of the month in which it
is granted and rounded by the account currency's rule.

**How credit is spent does not change.** Soonest-expiring first, promotional
before prepaid among grants that expire together, then oldest first; an
expired grant is gone; a draft's consumption is provisional; a void gives
credit back to the grants it came from.

**When an account changes currency**, its grants stay in the currency they
were made in. An invoice in the new currency may draw on a grant in the old
one: the amount drawn is converted at the booking rate of the month the
invoice covers, and the ledger entry is written in the grant's currency.

**For the books**, promotional credit spent on an invoice comes off revenue
and prepaid credit drawn is posted against customer prepayments, both
converted as 0008 says.

## Consequences

A customer who has changed currency can see a balance made of two
currencies. We accept that for now.
