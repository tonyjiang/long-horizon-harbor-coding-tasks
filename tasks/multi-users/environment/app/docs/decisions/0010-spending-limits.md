# 0010: Spending limits

Date: 2026-02-11
Status: accepted. Amended by 0012.

## Context

Clause 5 of the Customer Terms lets an owner cap what each member, and the
account as a whole, may order in a month. Several Order Forms state limits.
Nothing enforces them.

## Decision

A member may have a `monthly_limit_usd` and an account a `monthly_cap_usd`.
Each is a dollar amount or null, and null means no limit. The owner sets
them (`docs/api/team.md`), and so can an operator.

The check happens when a member places an order with `POST /v1/evaluations`,
after the request has been found valid and before anything is created. Three
amounts go into it, all at list price, before discount and credit.

The **order value** is what `POST /v1/evaluations/quote` would answer as
`charge_usd` for the same suite and number of trials at that moment.

A member's **delivered** amount is the sum of the charges for the shards
that were delivered and finished in the current calendar month (UTC), on
evaluations that member ordered, whenever those evaluations were ordered. A
shard's charge is what billing charges for it: the trials it completed times
the price per trial of its evaluation. The account's delivered amount is the
same sum over all of the account's evaluations, including those an operator
ordered.

The order is refused when the member's delivered amount plus the order value
is more than the member's limit, with 403 `member_limit_exceeded`. Otherwise
it is refused when the account's delivered amount plus the order value is
more than the account's cap, with 403 `account_cap_exceeded`. A total equal
to the limit passes. Evaluations still in progress count only through the
shards they have delivered.

A repeat of an order that is answered from its `Idempotency-Key` (0009) is
not a new order and is not checked. Orders an operator places, through the
CLI or otherwise, are never refused for a limit.

`GET /v1/spend` shows a member where they stand, and
`GET /v1/admin/accounts/<id>/spend` shows an operator the whole account
(`docs/api/team.md`, `docs/api/admin-multi-users.md`).

## Consequences

The month in which money counts is the month the shard finished, as on
invoices, not the month the evaluation was ordered. An evaluation ordered on
the last evening of February and delivered in March counts against March.
