# 0009: Amendments to the placement rules

Date: 2026-02-18
Status: accepted. Amends 0007.

## Context

Reviewing 0007 with ops and finance turned up two rules we no longer agree
with and two that were not precise enough to build from.

The tie-break in 0007 depends on how much quota each provider happens to have
free at that instant. Two ticks a second apart could send the same job to
different providers, and nobody could replay a placement afterwards to see
why it went where it did.

0007 also lets AWS take a job when no AWS price is on file. That made sense
when AWS was the only choice. With three providers, placement is a price
comparison, and a provider without a price cannot be compared. Finance do not
want jobs that cannot be costed, and they do not want AWS winning or losing
a comparison by default.

Ops asked what a job should look like after one provider has refused it and
another has taken it. And when we rehearsed Fireworks placement, two of us
counted "live nodes" from two different places and got two different regions.

## Decision

This record supersedes the corresponding sentences of 0007. Everything else
in 0007 stands.

**Ties.** Candidates are tried cheapest first, by current price per GPU-hour,
and ties go to the provider whose slug sorts first. This replaces "ties go to
the provider with the most free quota".

**The price check applies to AWS as well.** The candidates are the providers
that offer the job's GPU type, have a price in effect now for it, and have
enough free quota of their own for the whole job, and that is true of AWS
exactly as it is of Baseten and Fireworks. AWS with free quota but no price
in effect is not a candidate. If that leaves no candidates the job waits
without using an attempt, as 0007 says of any job with no candidates. This
replaces "AWS is always a candidate when it has the free quota; the price
check applies to the new providers". For AWS, the price that is checked and
compared is the instance-hour price of the instance type behind the GPU
type; one instance is one GPU, so it is a price per GPU-hour like the others.

**A refusal followed by an acceptance leaves no trace on the job.** When one
candidate refuses and a later one accepts, the job starts as if the first had
never been asked: no start attempt is counted, `last_error` is not set, and
nothing stays reserved with the provider that refused. Only a pass in which
every candidate refuses counts as an attempt.

**Fireworks regions.** "Live" means in state `READY`, and the count is taken
from Fireworks' own records, not from ours. A job goes to the region where
Fireworks shows the fewest of our nodes of that accelerator in state `READY`;
ties go to the region whose name sorts first. A node that has been released
or preempted does not count, and each placement sees the nodes the one before
it took, including within a single scheduler pass.

## Consequences

AWS jobs no longer start without a price. On production every AWS instance
type has a price on file, so nothing changes there. Anyone
building a test fleet has to give it prices as well as quota.

A tie now always resolves the same way, whatever the providers' load: between
Baseten and Fireworks at the same price, Baseten gets the job even when
Fireworks has more room.
