# 0009: Recording who did it

Date: 2026-02-09
Status: accepted. Amended by 0017.

## Context

Until now the most the control plane could say about an order was which
account it came from. Limits (0010), notices (0008) and the Terms' roles all
need to know which person.

## Decision

**The acting member.** A customer request is made with a key, the key belongs
to a member (0007), and that member is who acted. Things done through
`/v1/admin` or the `plentiful` command are done by an operator, which is not
a member of anything.

**Evaluations.** Every evaluation records who ordered it and, once cancelled,
who cancelled it. Both appear on every evaluation the API returns, on
customer and admin routes alike, and in the JSON that `plentiful evaluation
show` and `plentiful evaluation list` print, as `ordered_by` and
`cancelled_by`. Each is
`{"kind": "member", "member_id": <id>, "email": "<canonical address>"}` or
`{"kind": "operator"}`; `cancelled_by` is null on an evaluation that has not
been cancelled.

**Credit.** A credit grant may record the member at whose request it was
made, as `requested_by` on every credit grant the API returns, to customers
and to operators: the member's canonical address, or null. `POST /v1/admin/accounts/<id>/credits` accepts an
optional `requested_by`, and `plentiful credit grant` an optional
`--requested-by`, each taking an address that is read as 0007 reads
addresses and must belong to a member of that account with a role in force
(400 `invalid_member` otherwise).

**Idempotency keys** belong to the member, not to the account. A member who
repeats a `POST /v1/evaluations` with an `Idempotency-Key` they have used
gets their evaluation back, whichever of their keys they call with. Two
members of one account who happen to use the same `Idempotency-Key` have
placed two orders, and neither sees the other's. The rest is as today: the
same key with a different body is a 422.

**The request log.** Each request-log row records the member who made the
request and the id of the key they used. Rows for requests that were not
made with a member's key have neither.

**What an engineer sees.** Clause 3.3 of the Terms confines an engineer to
the evaluations they ordered. So for a member whose role is `engineer`,
`GET /v1/evaluations` lists only evaluations with that member in
`ordered_by`, an evaluation ordered by anyone else does not exist (404, as
for another account's), and `GET /v1/events` carries only the events of the
engineer's own evaluations. Members in the other three roles see the whole
account, as a key always has.

## Consequences

Evaluations ordered through the CLI or by an operator have no member, so no
engineer sees them and their notices go to the owner (0008).

History has to be given its actors too. That is 0014.
