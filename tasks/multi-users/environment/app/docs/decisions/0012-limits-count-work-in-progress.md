# 0012: Limits count work in progress

Date: 2026-02-24
Status: accepted. Amends 0010.

## Context

Under 0010 only delivered trials count, as clause 5.3 of the Terms then
said. A member with a $1,000 limit can therefore place ten $900 orders
before the first of them delivers anything, and every one passes. Two
customers found this within a week of reading the draft. Addendum 1 replaces
clause 5.3, and this record follows it.

## Decision

This record supersedes the corresponding sentences of 0010. Everything else
in 0010 stands.

A member's **open** amount is the value of the trials not yet delivered on
that member's evaluations in progress: for every shard that is still pending
or running, on an evaluation the member ordered that has not ended, the
shard's trials times the price per trial of its evaluation, which is the
price that will be charged when the shard delivers. A shard that failed for
good or was cancelled has no open amount; a shard waiting to be retried is
pending and has. The account's open amount is the same sum over all of the
account's evaluations.

The order is refused with `member_limit_exceeded` when the member's
delivered amount plus the member's open amount plus the order value is more
than the member's limit, and otherwise with `account_cap_exceeded` when the
account's delivered amount plus the account's open amount plus the order
value is more than the cap. This replaces the two sums of 0010 and its
sentence that evaluations in progress count only through what they have
delivered.

## Consequences

As a shard delivers, its value moves from open to delivered, usually for
fewer trials than were asked for. As one fails for good or is cancelled, its
value is released.

Open amounts carry across the end of a month. On the first morning of a
month a member's delivered amount is zero and their open amount is whatever
they still have running.
