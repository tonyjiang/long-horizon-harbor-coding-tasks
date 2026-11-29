# 0014: Reconciling three providers' bills

Date: 2026-03-03
Status: accepted

## Context

`reconcile` imports AWS's monthly bill and checks it against our books line
by line. Baseten and Fireworks invoice us monthly as well, each in a file of
its own design: the forms are Schedule 1 of the Baseten order form and "The
invoice file" in the Fireworks service terms. Finance want all three checked
by the same machine and reported in the same words.

## Decision

A bill belongs to a provider. There is at most one bill per provider and
month, and importing, replacing, running and reading work per provider. Every
bill and run in the database today is AWS's. Where a route or command does
not say which provider it means, it means AWS, so everything that exists
keeps working as it is (0008).

### Reading an invoice

Each provider's file is read in that provider's format. A file is stored
whole or not at all, as an AWS bill is. Besides whatever makes a file
unreadable, these are refused: a header that is not the provider's header to
the letter; a line type the provider's form does not have; a SKU, or for
Fireworks a region, that the contract does not give the provider; two usage
lines for the same replica or node; a usage or commitment line that belongs
to another month than the rest; and a `total` line that is missing, is not
last, or is not the sum of the other lines.

A usage line belongs to the month its replica or node ended; a commitment
line (`prepaid_unused`, `shortfall`) to the month it starts in. Credit lines
have no dates and go with the file they are in.

What a bill record shows keeps its fields. `usage_lines` and `usage_usd`
count the usage lines; `fee_lines` and `fees_usd` the commitment lines.
Credits are counted beside them in `credit_lines` and `credits_usd`, a
negative figure, and `total_usd` is the amount payable: usage plus fees plus
credits, which on a Baseten or Fireworks invoice is its `total` line. An AWS
bill has no credits and its figures are today's.

### What we expect

For every GPU of every job of that provider whose cost falls in the month we
expect one usage line, keyed by the replica id or the full node name. Its
seconds are the GPU's billable seconds on the provider's rule (0010), which
for a Baseten line are its billed minutes times sixty. Its amount is the
GPU's share of the job's cost before rounding, commitments included (0012); a
job's GPUs share its cost in proportion to their time, as EC2 instances do
today, and off AWS that is always equal shares.

For every commitment in force we expect one commitment line: per SKU for
Baseten's prepaid blocks as for EC2's reservations, and a single one for the
Fireworks minimum, whose expected amount is the shortfall.

### Comparing

Statuses and tolerance are today's. A line on both sides is `matched` unless
the amounts are more than a cent apart, which is `drift`; a line only they
have is `missing_on_ours`, one only we have `missing_on_theirs`. Items keep
their fields: `instance_id` holds the replica id or node name, `instance_type`
the SKU (null for the Fireworks shortfall), and the seconds columns hold
seconds for every provider.

Credits are not compared with anything. They are not usage (both contracts
say so), we expect none, and a credit never makes a line `missing_on_ours`
or changes what a usage line matched. That is so even when a credit names a
replica or node and cancels its charge to the cent.

`billed_usd` is the bill as we book it: usage lines added up per job and
rounded to the cent per job, plus the commitment lines. Credits are left out.
`booked_usd` is the provider's job costs for the month plus its unused
commitment. A run is `reconciled` when every item matched and the two are
equal.

### Telling people

Importing an AWS bill emits `aws.bill.imported`; another provider's emits the
same under its slug. `reconcile.completed` and `reconcile.discrepancies`
carry `provider` in their payload. The discrepancy email for AWS is today's;
for the others the subject is `[ops] The Baseten bill for <month> does not
reconcile`, or the same with `Fireworks`.

`GET /v1/admin/reconcile/<month>/expected` and `plentiful reconcile expected`
produce the bill we expect from AWS, in AWS's format, and stay that.

## On production

The upgrade imports nothing. The January AWS bill already imported stays, as
does the run made against it (0011). After the upgrade:

- a new run for AWS for January reconciles;
- importing `var/aws-bills/aws-bill-2026-02.csv` and running February for AWS
  reconciles;
- importing each of the four files in `var/provider-invoices/` for its
  provider and running that month reconciles, with every usage line matched,
  no difference, and the credits on those invoices counted as credits and
  nothing else.

That is the proof that the history was put right, and finance will run it.

## Consequences

Line amounts on a Baseten or Fireworks invoice are whole cents that add up to
the deployment's or reservation's charge, where ours are an even share before
rounding. For jobs of the sizes we run the two stay within the tolerance.
