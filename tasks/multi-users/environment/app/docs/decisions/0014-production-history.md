# 0014: Putting production's teams right

Date: 2026-02-27
Status: accepted. Amended by 0017.
Written by ops, with finance and legal.

## Context

Customers have had teams since November. The control plane had one owner
address and one key per account, so we improvised, differently on different
days, and wrote little of it down. This is what we know we did.

We overwrote the owner address when a customer told us the owner had
changed, sometimes late, sometimes early, once for the wrong person, and
sometimes not at all. We typed two addresses into the field so that two
people would get the mail, with whatever separator came to hand. Many owner
addresses were team mailboxes from the start. We opened extra accounts by
hand so that a second team could have a key, and named them after the
customer more or less. We rotated keys by hand, so the logs are full of keys
the database no longer has. We edited the bill-to of invoices after issuing
them. People left and went on receiving mail.

What can be relied on, and where it is:

- The signed Order Forms, in `var/contracts/`, one file per customer. Each
  names the customer's account and its organisation in the identity
  directory, and carries Schedule A, as last revised: who is authorised, in
  which role, from which day to which day, with their monthly limit, and
  the account's monthly cap if it has one.
- An export of the identity directory customers sign in through, in
  `var/evidence/directory-export.csv`, described in
  `docs/identity/directory-export.md`.
- The gateway's access logs, in `var/evidence/gateway/`, described in
  `docs/ops/gateway-log.md`.
- The register ops kept of keys issued by hand, and the support tickets of
  the period, in `var/evidence/`, described in
  `docs/ops/key-register-and-tickets.md`.
- The database itself, in particular the outbox and the invoices.

The upgrade that brings in members finds these in the var directory it is
run against. A var directory without them, such as a freshly seeded one,
has nothing to put right, and the rules below then come down to their last
resorts.

## Decision

The Schedule decides who is who. The gateway log decides who acted. What was
sent stays as sent. In detail, and in this order:

**1. Customers and their accounts.** An account whose name an Order Form
gives as its service account is that customer's account. An account that
no Order Form names is one of two things. Its people are the persons signed
in on requests made with its keys, together with the persons whose
addresses are in its owner field. If those people belong, in the directory,
to an organisation that an Order Form gives as its directory organisation,
the account was opened by hand for that customer, is part of it, and is
merged into that customer's account (0013). If they do not, or there are no
Order Forms, the account stands alone and is taken at its word: it has one
member, whose address is its owner field, who has been its owner since the
moment the account was created and has no limit; and its key is that
member's. On production the accounts opened by hand each have people from
exactly one organisation, each organisation has one Order Form, and the only
account that stands alone is `Plentiful Internal`.

**2. Members.** The members of a customer's account are the people on
Schedule A of its Order Form, each with one role entry per line, running
from the line's first day to its last as 0007 reads days. A member's name is
the name on the Schedule. A member's monthly limit is the limit on their
line that has no last day; the account's cap is the cap the Order Form
states. People on the Schedule are members whether or not they ever made a
request, and a line that starts in the future is an entry that starts in the
future. Where the owner field, a ticket, the directory or the register
suggests a different owner, role or date, the Schedule is right (clause 7.1
of the Terms).

**3. Matching people.** A person in any other record is matched to a member
by address, read as 0011 reads addresses. The directory can hold more than
one entry for a person; they are one person. A directory entry whose
capacity is `service` is not a person.

**4. Who acted.** For a request in the gateway log: if its `user` is a
person in the directory, that person acted, whichever key was used and
whatever the Schedule says of them on that day. Otherwise, which includes a
`user` that is a service identity, the key decides. A key of a customer's
own account, meaning the key the account was created with or any key that
later replaced it, answers for whoever was the owner under Schedule A on the
UTC day of the request; the key of an account that stands alone answers for
its one member. A key of an account opened by hand answers for the
person the key register says that key was handed to, or, where the register
does not say, for the first person the gateway log shows signed in on any
request made with that key.

An evaluation was ordered by whoever acted on the request that created it:
the `POST /v1/evaluations` line answered 201 that carries its id. An
evaluation with no such line was ordered with its account's key and nobody
signed in.

An evaluation that ended cancelled was cancelled by an operator if the
outbox holds a cancellation email for it, since those are sent only when we
cancel. Otherwise a member cancelled it: whoever acted on the
`POST /v1/evaluations/<id>/cancel` line answered 200, or, with no such line,
whoever its account's key answers for on the day it ended.

**5. People the Schedule missed.** A person who acted under rule 4, by
ordering or cancelling an evaluation, on an account of a customer to whose
organisation the directory says they belong, and who is on no line of that
customer's Schedule A, is a member all the same: an engineer from 00:00 UTC
on the day of their first such request, until the end of their last day in
the directory if every directory entry for them has ended, and otherwise
still. Their name is the directory's display name. Looking is not acting:
somebody who only ever made `GET` requests is not made a member. On
production everyone signed in on a request to an account belongs to its
customer's organisation.

**6. Keys.** Every key that is in the accounts table at the upgrade goes on
existing. The key of a customer's own account, or of an account that stands
alone, becomes a key of the member who is the owner now, created when the
account was created. The key of an account opened by hand becomes a key of
the member that key answers for under rule 4, in the surviving account,
created at 00:00 UTC on the day the register says it was issued. If that
member has no role in force at the upgrade, the key is revoked as of the end
of their last role entry. Keys that were rotated away are nobody's keys;
they matter only for reading the log.

**7. Credit.** A credit grant was requested by the member whose address a
support ticket carrying that grant's id came from. A grant no ticket
carries was requested by nobody.

**8. Idempotency keys** belong to the member who ordered the evaluation they
point to.

**9. Limits.** Members' limits and accounts' caps are in force from the
upgrade, as rule 2 gives them.

**10. As sent.** No row of the outbox changes in recipient, subject, body or
times. No issued, paid or void invoice changes in anything a customer can
see, its bill-to included, however it came to read as it does. Draft
invoices have not been sent: those of merged accounts are rebuilt by the
upgrade (0013), and any other draft is left as it is, bill-to included,
until it is next built or issued, when 0008 applies to it. Events are not
rewritten. Request-log rows written before the upgrade record no member and
no key; we do not try to match them to the gateway log, and they follow
their account in a merge.

## Consequences

After the upgrade `owner_email` on production reads differently from before
for most accounts (0006): one person's canonical address.

The tickets explain a good deal of what happened and are worth reading, but
they are correspondence. Several of them state dates and roles that the
Schedules contradict, and under clause 7.1 the Schedules win.

A hand-issued key whose holder has since left stops working at the upgrade,
which is the one case in which a key that worked yesterday does not work
today. The holders were told.
