# 0010: What a job costs on each provider

Date: 2026-02-20
Status: accepted

## Context

Finance close the books per month from `job_costs`. Today a job's cost is
EC2's billing rule applied to the job's usage record at the EC2 price in
effect when the job started. Baseten and Fireworks bill differently from EC2
and from each other (their contracts are in `docs/providers/`), and they
price per GPU-hour, not per instance-hour.

Their invoices bill each replica or node on the provider's own clock. We do
not keep per-replica or per-node times and do not intend to start.

## Decision

### Prices

A price is what a provider charges us. AWS prices stay as they are: per
instance-hour, by EC2 instance type, on the AWS price sheet. Baseten and
Fireworks prices are per GPU-hour, by GPU type, to four decimal places.

A Baseten or Fireworks price has an `effective_from` that works exactly as it
does for an AWS price. A price applies from its `effective_from` until the
next price for the same provider and GPU type begins; one whose
`effective_from` is still in the future is not in effect yet; old prices are
kept. And as with AWS, when a price is recorded for a period that already has
jobs, those jobs are costed again at the price that now covers them. Recording
a price for one provider never changes what another provider's jobs cost.

### Cost

A job's cost is its billable GPU-seconds, times its provider's price for its
GPU type at the moment the job started, worked out and rounded the way it is
today (0004): once per job, half up to the cent. A price that takes effect
while a job is running does not change that job's cost.

Billable time is worked out with the job's own start and end as the clock.
Every GPU of the job is taken to have run from the moment the job started to
the moment it ended, including a GPU that was lost on the way. On that clock:

On AWS, billing is per second with a 60-second minimum per instance, as
today.

On Baseten, billing is per minute. Each replica's time is rounded up to a
whole minute, replica by replica, so two replicas that ran for 61 seconds are
billed 240 seconds between them, not 122 and not 180.

On Fireworks, billing is per second with no minimum. Two nodes that ran for
7 seconds are billed 14 seconds.

As everywhere in the app, a cost belongs to the month in which its job ended,
at the price in effect when the job started.

Every job that ran is costed, whatever became of it and whichever provider
ran it, as is the case today.

## Consequences

Our cost for a provider and a month should equal what that provider's invoice
charges for usage in that month, because the contracts bill by the same rules
and at the rate in effect when the capacity started. Credits on an invoice
are not usage and are not job costs; they are finance's to account for.

We give up exactness when a provider's clock and ours disagree by a second.
So far they have not.
