# 0008: Who is told what

Date: 2026-02-06
Status: accepted. Amended by 0011.

## Context

Every email to a customer goes to `owner_email`, and every invoice is
addressed to it. With members (0007) there is no such address. Clause 6 of
the Customer Terms says who should hear what; this record applies it.

## Decision

All customer email goes to members' canonical addresses, one email per
recipient. Subjects and bodies stay as they are today, including the
greeting by account name, except where this record says otherwise.

**About an evaluation.** The emails sent when an evaluation ends (completed,
partial, failed) and when we cancel one go to the member who ordered it
(0009), provided that member has a role in force at the moment the email is
queued. If they have none, or the evaluation was ordered by an operator, the
email goes to the owner instead. It is one email either way.

A customer who cancels their own evaluation is still not emailed about it.
When one member cancels an evaluation another member ordered, the member who
would be told about that evaluation under the paragraph above gets the
cancellation email, with its second line reading `Your evaluation of
'<model>' was cancelled by <canonical address of the member who cancelled>.`
in place of the line that says we cancelled it. If the member who would be
told is the member who cancelled, nothing is sent.

**Invoices.** When an invoice is issued, its `bill_to_email` is the address
of the billing contact in force at that moment. If several are in force it is
the one whose current role entry began earliest, and the one whose address
sorts first if they began together. If none is in force it is the owner.
`bill_to_name` stays the account's name. A draft carries the same two fields
worked out the same way at the moment it is built, and they are worked out
again at issue.

Issuing an invoice also queues an email, which is new. It goes to every
billing contact in force at that moment, or to the owner if there is none.
Its event name is `invoice.issued`, it carries the account's id, its subject
is `Invoice <number> from Plentiful.ai`, and its body is the greeting, a
blank line, `Invoice <number> for <YYYY-MM> comes to $<total_usd> and is due
on <YYYY-MM-DD>.`, a blank line and `Plentiful.ai`, like our other customer
emails. It is sent for every invoice issued, including one that credit
covered in full.

**Suspension.** The suspension email goes to the owner and to each billing
contact in force, the owner first and the rest in order of member id.

**Receivables.** `owner_email` in the receivables listing is the address an
invoice issued now would be addressed to (0006).

**Operations.** Emails to operations, about instances, quota, budget and
reconciliation, are unchanged.

## Consequences

An address that is not a member's canonical address never receives new mail:
not a shared mailbox, not a second address someone typed into the owner
field, not a person who has left.

Emails already in the outbox are a record of what was sent and are never
edited (0014).
