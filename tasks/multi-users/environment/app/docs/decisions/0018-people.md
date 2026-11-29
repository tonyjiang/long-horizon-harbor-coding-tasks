# 0018: People: the digest, the feed cursor and the CRM file

Date: 2026-02-28
Status: accepted

## Context

Three things the control plane hands to people were built for the one
person an account used to be. The daily digest goes to the owner field. The
event feed has one cursor per account, so when two engineers' pollers read
the feed, each acknowledgement moves the other's place and events are
skipped or read twice. And the CRM file names one contact per account, the
owner, and nobody else.

Customers asked for the digest to go to the people who pay, not to the
owner. Sales asked for every person on an account. Ops asked that a person
who looks after several accounts, such as an outside accountant who is a
billing contact for two of our customers, be sent one digest a day and not
one per account.

## Decision

**Who a person is.** Addresses are read as 0011 reads them, and nothing here
changes that: lower case, and a sub-address removed at every domain. No
domain is treated specially, and dots always count, at `gmail.com` as
anywhere else. A person may be a member of several accounts, with a member
record on each; adding an address that is already a member of another
account is allowed and is not a 409. Two member records on different
accounts with the same canonical address are the same person.

**The daily digest goes to billing contacts.** The digest of an account for
a day goes to every member of the account who holds `billing` at the moment
the digest is queued, or, if none does, to the member who is the owner at
that moment. Which evaluations it covers, and which accounts get one, is as
today: the account's evaluations that ended on that UTC day, in the order
they ended, and only accounts that have at least one.

A person gets one digest per day, however many accounts they would get one
for. A person who would receive the digest of a single account gets exactly
today's email: the same subject, the body greeting that account by name.
A person who would receive the digests of two or more accounts for the same
day gets one email instead, with today's subject,
`Your Plentiful evaluations on <day>`, and this body, its lines joined by
single newlines with none after the last, as today:

```
Hello,

<n> evaluations finished on <day> on your accounts:

<account name>:
<the evaluation lines of that account, as today>

<account name>:
<the evaluation lines of that account, as today>

You pay only for completed trials.

Plentiful.ai
```

`<n>` is the number of evaluations over all those accounts, which is at
least two. The accounts come in order of account id, each
preceded by a blank line and its name followed by a colon, and each
evaluation line is exactly the line today's digest has for it. `<day>` is
written as today, `2 March 2026`. The outbox row's account is the first of
those accounts.

An account's digest for a day is queued once: running `plentiful digest send`
again for that day sends nothing more for that account, to anyone, even if
its billing contacts have changed since. `GET /v1/admin/digests` and
`plentiful digest list` show one item per account, day and recipient, with
the fields they have today: `recipient` is the canonical address it went
to, `evaluations` the number of that account's evaluations, and `outbox_id`
the email that carried it, which the items of a combined email share. The
emails of one run may be queued in any order.

**Each member has a feed cursor.** The feed cursor, until now
`accounts.events_cursor`, belongs to the member, not the account. `GET /v1/events` without
`since` and without a page `cursor` starts after the calling member's cursor,
and `POST /v1/events/ack` moves only the calling member's cursor, forward
only, as today, answering with it (`docs/api/feed.md`). `events_cursor` on
`GET /v1/account` is the calling member's cursor; on the admin account
routes it is the cursor of the member who is the owner now. Every role may
acknowledge. An engineer's feed carries only their own evaluations' events
(0009), but an engineer may acknowledge any event id up to the newest event,
as a key always could.

At the upgrade each member's cursor starts at the account's cursor, so a
seeded account's one member carries on where the account was. A member of a
surviving account who was given a key that came from a merged account (0014
rule 6), whether or not that key still works, starts at that merged
account's cursor instead, since it is that key's poller whose place it
records; if they were given keys from several merged accounts, at the
highest of those cursors. A member added after the upgrade
starts at 0, as a new account always has. A member who becomes active again
keeps the cursor they had.

**The CRM file names everyone.** The contacts file of a month is
`contacts-v1`, exactly as today, if every account in it has had only one
member, active or not, when the file is made; its `primary_contact` is the
owner's canonical address with role `owner`. Otherwise the whole file is
`contacts-v2`, validated against a new `plentiful/schemas/contacts-v2.json`
before it leaves. Version 2 is version 1 with two differences: `schema` is
the constant `contacts-v2`, and each account has one more required property,
`contacts`, after `primary_contact`. `contacts` lists every member of the
account who has a role in force when the file is made, by member id, each as
`{"member_id": <integer>, "email": "<canonical address>", "name": <string or
null>, "role": "owner" | "billing" | "engineer" | "read_only"}`, with no
other properties. Every account in a v2 file has `contacts`, including those
with one member. Everything else is as in version 1: the same properties in
the same order, `primary_contact` still the owner, and `evaluations`,
`trials_charged` and `charge_usd` still the month's trials only.
`contacts-v1.json` itself is not touched. The full shape is in
`docs/api/contacts-export.md`.

The CSV of a v2 file has the same columns as today but one row per account
and contact instead of one per account: for each account, in account order,
a row for each of its `contacts` in member id order, with that member's
address and role in `contact_email` and `contact_role`, and the account's
other columns repeated on each. A v1 file's CSV is as today. The export
record counts accounts, as today.

## Consequences

On a database where every account has one person, which is what a seeded
database is, the digest, the feed and the CRM file are exactly what they
were.

The digest stops reaching team mailboxes and owners of accounts that have a
billing contact. Past digests in the outbox stay as sent (0014 rule 10).

On production every customer account has several members, so every
contacts file made after the upgrade, for any month, is version 2.
