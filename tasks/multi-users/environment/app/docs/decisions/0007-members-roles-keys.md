# 0007: Accounts have members, members have roles and keys

Date: 2026-02-04
Status: accepted. Amended by 0011.

## Context

The Customer Terms (`docs/contracts/customer-terms.md`) have always talked
about Authorised Users with roles. The control plane never did: one address,
one key, shared by whoever needed it. This record says how the control plane
models what the Terms describe. Where this record and the Terms disagree
about what a role may do, the Terms govern; this record is about mechanics.

## Decision

**Members.** An account has members. A member is a person, identified by one
email address, and belongs to one account. A member has a history of roles:
each entry is a role, the moment it begins and the moment it ends, or no end
if it is still running. The roles are `owner`, `billing`, `engineer` and
`read_only`, for the Terms' Owner, Billing Contact, Engineer and Read-only
User. A member has at most one role at any moment. A member whose last role
has ended stays on record, with no role, and is called inactive; their
history is kept, and if they come back they are the same member with a new
entry.

Roles are dated, not switched. What a member may do at a moment is decided by
the entry in force at that moment according to the clock, so a role that
begins tomorrow gives nothing today and takes effect tomorrow without anyone
touching the account. Clause 4.1 of the Terms turns the days of a Schedule
into moments: a first day begins at 00:00 UTC, and a last day of 28 February
ends at `2026-03-01T00:00:00Z`, which is the moment the API shows as the
entry's `to`. An entry is in force from its `from` up to, but not including,
its `to`.

**One owner.** An account has exactly one owner at every moment. Nothing may
leave an account without one or with two: the owner cannot be removed or
given another role, and ownership moves only by transfer, which ends the old
owner's entry, starts the new owner's, and makes the old owner an engineer,
all at the same moment.

**Addresses.** A member's canonical address is the address in lower case.
Two addresses are the same person when they are equal ignoring case, and
different otherwise: `ana.li+evals@example.com` is not `ana.li@example.com`.
Everything the control plane shows or sends uses the canonical address.

**Keys.** A key belongs to one member. A member can have any number. A key
has a creation time, an optional expiry and, once revoked, the time it was
revoked. A key works when it is neither revoked nor past its expiry, its
member has a role in force and the account is not suspended. When a member
becomes inactive their keys are revoked at that moment, and stay revoked if
the member returns. The secret of a key is shown once, when it is created.
What identifies a key afterwards is its id and its fingerprint: the first 16
hexadecimal characters of the SHA-256 of the whole key string, as our
gateway has always logged it.

**What a key may do** is what its member's role in force allows at the time
of the request, as clause 3 of the Terms sets out and `docs/api/team.md`
tabulates. A request with a key that does not work is unauthenticated (401).
A request with a working key whose role does not allow the route is
forbidden (403).

**Created through the old door.** An account created by `POST
/v1/admin/accounts` or `plentiful account create` starts with one member,
the owner, and one key (0006).

## Consequences

"The account's email" and "the account's key" no longer exist as things the
code can ask for. Each place that asked has to be given a rule: 0008 for
email, 0009 for who did something.

The clock decides roles, so tests that move the clock move people in and out
of their roles.
