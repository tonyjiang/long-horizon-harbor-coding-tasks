# 0011: Sub-addresses are the same person; who hears about a suspension

Date: 2026-02-20
Status: accepted. Amends 0007 and 0008.

## Context

Addendum 1 to the Customer Terms (`docs/contracts/customer-terms-addendum-1.md`)
was sent to customers yesterday. Two of its three changes land on records we
had already written. The third is 0012.

On addresses: customers' identity systems hand out sub-addresses freely, so
the same engineer turns up as `kofi.mensah@` in an Order Form and
`kofi.mensah+work@` in the directory. Under 0007 those are two people. Legal
agreed with the customers that they are one.

On suspension: the email says "Your API key no longer works". We were about
to send that to billing contacts, most of whom have never held a key, and
not to the engineers whose pipelines actually stop.

## Decision

This record supersedes the corresponding sentences of 0007 and 0008.
Everything else in them stands.

**Addresses.** Two addresses are the same person when they are equal after
both are put in lower case and any sub-address is removed, a sub-address
being a plus sign and everything after it up to the `@`. The canonical
address of a member is the address in that form: lower case, no sub-address.
Dots, hyphens and everything else still count: `m.bell@example.com` and
`marcus.bell@example.com` are two people. This replaces "equal ignoring
case, and different otherwise" in 0007, and it is how every address is read,
whether it arrives in a request, sits in an Order Form, the directory, the
key register or a ticket, or was typed into a field years ago.

Adding a member whose address, read this way, is that of an existing member
of the account is adding the same person.

**Suspension.** The suspension email goes to the owner and to every other
member who holds at least one key that was working until the suspension
stopped it: the owner first, then the others in order of member id, one
email each. The owner is sent it whether or not they hold a key. A billing
contact with no such key is not sent it. This replaces
"to the owner and to each billing contact in force" in 0008.

## Consequences

Whether an engineer hears about a suspension depends on whether they have a
key, so it depends on every revocation and expiry up to that moment.
