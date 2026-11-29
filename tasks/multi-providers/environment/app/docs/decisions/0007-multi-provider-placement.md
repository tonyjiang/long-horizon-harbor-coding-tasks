# 0007: Jobs run on three providers

Date: 2026-01-14
Status: accepted

## Context

AWS ran short of GPUs for us in the first week of January, and jobs sat in
the queue while customers waited. We have signed with Baseten and Fireworks
for dedicated capacity (the paperwork is in `docs/providers/`). Clients for
both are written and tested in `plentiful/providers/`, next to the EC2 client,
but nothing in the control plane calls them: every module from `quota` to
`reports` assumes that a GPU is an EC2 instance.

Until the control plane can place jobs itself, ops are placing them on the
new providers by hand. This record says how the control plane is to do it.

## Decision

### Providers

The database gets a `providers` table whose `slug` column holds `aws`,
`baseten` and `fireworks`. The rest of the schema is for whoever builds this
to design.

What each of the new providers offers, and under which SKU, is in its
contract. AWS offers what `plentiful.gpu` says it does. One SKU is always one
GPU, so a job that needs N GPUs is N EC2 instances, or one Baseten deployment
with N replicas, or N Fireworks nodes in one region. A job runs entirely on
one provider; we never split a job.

### Quota

Quota becomes a figure per provider and GPU type: how many GPUs of that type
we may run at once with that provider. Every GPU of quota in the database
today is AWS quota and stays AWS quota. Baseten and Fireworks start with none
and get theirs when ops enter it.

A job may be submitted only if at least one provider's quota is large enough
for it on its own. Two providers with one GPU each are no use to a job that
needs two. This is today's submission check, asked of each provider in turn,
and it looks at quota alone, not at prices or at what is free right now.

### Placement

When the scheduler considers a pending job:

The candidates are the providers that offer the job's GPU type, have a price
in effect now for it, and have enough free quota of their own for the whole
job. AWS is always a candidate when it has the free quota; the price check
applies to the new providers, because AWS jobs start today whether or not a
price is on file and we do not want to change that.

Candidates are tried cheapest first, by current price per GPU-hour. Ties go
to the provider with the most free quota for that GPU type.

If a provider refuses the launch (a capacity refusal, in the contracts'
words, or EC2 saying it has no capacity) the next candidate is tried. The job
starts on the first provider that accepts.

If every candidate refuses, that counts as one start attempt, exactly as an
EC2 refusal does today, and `last_error` carries the last provider's error
text, meaning the text of the error its client raised, recorded the way an
EC2 refusal is recorded today. If there are no candidates at all, the job
waits without using an attempt and holds up the queue for its GPU type, as a
job that finds no free quota does today (0005).

Within AWS the zone is chosen as it is today. Within Fireworks the job goes
to the region where we hold the fewest live nodes of that accelerator; ties
go to the region whose name sorts first. Baseten has no regions to choose
between.

### Lifecycle

Whatever happens to an AWS job today must happen on the other providers.

A job's GPUs are released when the job ends, however it ends: a result, an
operator completing, failing or cancelling it, a customer cancelling the
evaluation, the time limit. Released means released with the provider, not
only in our books.

A job that loses a GPU, whether a failed Baseten replica or a preempted
Fireworks node, fails with `instance_lost` on the next scheduler tick, just
as a job that loses an EC2 instance does. Only that job fails.

Lost and refused shards are retried as they are today, and the retry is
placed by the rules above like any other job. It may land on the provider
that just let us down, or on another.

Ops get the email they get today when an EC2 instance is lost, whichever
provider lost the GPU.

### Events

AWS keeps `aws.instance.launched`, `aws.instance.terminated` and
`aws.instance.lost`. The other providers emit the same three under their own
slug, for example `baseten.instance.lost`, with the same payload keys as the
AWS events have: one `launched` and one `terminated` for each GPU of the job,
and one `lost` for each GPU that was lost. Events already in the database may
stay as they are.

## Consequences

The schema changes, and so does the data in it. Both ship as new migration
files after the last one in `plentiful/migrations/` today, applied by
`plentiful db upgrade`.

`plentiful db downgrade` must work too. With `--steps` equal to the number of
migrations added, a database on which every job ran on AWS returns to its
previous schema with its data intact. The old schema has nowhere to keep the
other providers' quota and prices, so a downgrade loses them, and we accept
that.

`python -m plentiful.seed` must still build the same clean, all-AWS history,
invoice for invoice. The demo is how new people learn the system and how we
test it.

What a job costs on each provider, how the existing API and CLI are to be
read now that "AWS" is no longer the whole story, and what to do about the
jobs ops are placing by hand, are each big enough for a record of their own.
