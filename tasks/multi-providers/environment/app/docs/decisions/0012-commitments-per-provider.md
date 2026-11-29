# 0012: Commitments with three providers

Date: 2026-03-02
Status: accepted. Amends 0010 and 0011.

## Context

0010 was written as if a GPU-hour had one price. It does not. We reserve EC2
capacity, and `costs.commitments` already draws that reservation down job by
job. Both new contracts carry a commitment too, and neither is like EC2's or
like the other's. Baseten sells us a prepaid block of GPU-hours a month per
hardware SKU at a prepaid rate (order form, 4.6 to 4.9). Fireworks holds us
to a minimum spend a month across the whole account (service terms, "Minimum
monthly spend"). Both have applied since January, so they bear on the
hand-placed history as much as on what comes next.

## Decision

### Reserved hours: AWS and Baseten

A commitment of the kind the control plane has today, so many hours a month
of one SKU at a reserved hourly price between a first and a last month, now
belongs to a provider. Every commitment in the database today is AWS's. A
Baseten prepaid block is the same thing with Baseten's facts: the SKU is the
hardware SKU, the hours are GPU-hours, the price is the prepaid rate.

The rules are today's, applied per provider and SKU. At most one commitment
covers a provider's SKU in a month, and it runs for twelve months at most. A
month's commitment is drawn down by that provider's jobs of that SKU whose
cost falls in the month, in the order the jobs started and by job id where
two started together, each job drawing its billable seconds as 0010 counts
them for its provider. For Baseten that means whole minutes per replica.
Seconds drawn cost the reserved price, the rest cost the provider's price at
the job's start, and the two parts are added before the job's cost is rounded
to the cent, once. No job draws on another provider's commitment or on
another SKU's. Buying or ending a commitment costs the jobs it touches again,
as it does today, and touches nobody else's.

This amends 0010: a Baseten job's cost is its billable seconds at Baseten's
price only for the seconds no prepaid block covered.

Wherever the cost figures show reserved seconds (`aws_reserved_seconds`),
they are the seconds drawn from the commitment of the provider that ran the
job. `aws_usd_per_hour` stays the provider's list price at the job's start,
prepaid or not.

Fireworks sells no reserved hours. Recording such a commitment for Fireworks
is refused.

### Minimum spend: Fireworks

The Fireworks minimum is a dollar figure per month for the provider as a
whole. It is kept as a figure that applies from a named month until a later
one replaces it, the way a budget carries forward; 0.00 means no minimum from
that month on. It changes no job's cost: Fireworks jobs cost what 0010 says.
Only Fireworks has one. `docs/api/admin-finance.md` has the routes.

### Unused commitment

A commitment we did not use is paid for all the same, and for a month that is
over it shows as `unused_commitment_usd`, as today: never before the month has
ended, carried by no account, evaluation or job. Per provider it is

- for AWS and Baseten, each commitment's undrawn seconds at its reserved
  price, worked out per commitment as today and added up;
- for Fireworks, the month's minimum less the cost of the Fireworks jobs of
  that month, overhead jobs included, or nothing if they cost more.

`costs/by-month` and `margin/by-month` show the total across providers, and
margin is after it. `costs/by-provider` shows each provider's own. In
`costs/by-instance-type` a SKU's row shows the unused part of that SKU's
reserved hours; the Fireworks shortfall belongs to no SKU and is not in that
breakdown at all, so its rows no longer add up to the month when Fireworks
fell short.

The `commitment_utilisation` report and the utilisation route cover the
reserved hours of every provider, one row per commitment and month as today,
with the SKU in `instance_type`. The minimum spend is not in them.

The `job_cost_audit` report checks stored job costs against the costing rule
written out a second time. It covers every provider, a row per month and SKU,
and the second copy has to know each provider's billing rule and commitments.
On a database that is in order it reports no difference and no mismatched
job. Production after the upgrade is to be such a database.

### The switches

`PLENTIFUL_LEGACY_COSTING=1` means for every provider what it means for AWS:
list prices only, nothing drawn, no unused commitment anywhere, the Fireworks
shortfall included. `PLENTIFUL_COST_RATE_SOURCES` keeps its two names;
`reserved` is each provider's own reserved hours.

### Events

Buying and ending an AWS commitment keep emitting `aws.commitment.purchased`
and `aws.commitment.ended`. A Baseten one emits the same two under its slug,
with the same payload keys.

## On production

This amends 0011, which said a hand-placed job's cost follows 0010 and left it
there.

The upgrade puts both contracts' commitments on file as the contracts state
them: Baseten's two prepaid blocks for January to December 2026, and the
Fireworks minimum from January 2026. The EC2 reservations already on file
stay as they are. A freshly seeded database gets none of this; there the
other providers start with no commitments, as they start with no prices and
no quota.

The hand-placed Baseten jobs drew on the prepaid blocks, in the order they
started, among Baseten jobs only. So their costs are not simply minutes times
the price sheet; they are what Baseten's invoices charged, deployment by
deployment. 0011's test still holds and is now sharper: each provider's job
costs for a month are the usage lines of its invoice added up, and each
provider's `unused_commitment_usd` for January and for February is what its
invoice charged for commitment nobody used: the `prepaid_unused` lines for
Baseten, the `shortfall` line for Fireworks, and the `CommitmentFee` lines of
its bill for AWS.

## Consequences

Moving one job from AWS to Baseten changes the cost of other jobs on both,
because each drew on a reservation the moved job no longer touches or now
does. Anything that costs one job in isolation is wrong.

The SQL copy of the costing rule and the per-instance copy in `reconcile`
each need the same treatment as `costs.job_costs`, or they stop agreeing with
it.
