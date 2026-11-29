# 0011: Putting the hand-placed history right

Date: 2026-03-01
Status: accepted
Written by ops, with finance.

## Context

From 5 January, when AWS could not give us the GPUs, we placed jobs on
Baseten and Fireworks by hand. The control plane had no idea those providers
existed, so each job had to be squeezed into a database shaped for EC2,
however the person on shift could manage it. This went on until the end of
February. Nobody wrote down exactly what was done. This is what we know.

The jobs we placed by hand all finished before 1 March. We recorded them in
different ways at different times, not always correctly, and sometimes not at
all. Some jobs we meant to move never left AWS. We did not change when a job
started or ended: those times are as the control plane recorded them, and
they agree with the providers' own.

Our job costs for the hand-placed jobs are wrong. The control plane worked
them out as if each job had run on EC2.

What can be relied on is the providers' side. Under both contracts the
provider's records are authoritative for where and when capacity ran, and we
have them: `var/aws_state.json`, `var/baseten_state.json` and
`var/fireworks_state.json` hold every EC2 instance, Baseten deployment and
Fireworks node we ever had. Two things are true of them without exception.
Every deployment and every node ran exactly one of our jobs. And every job
that ran has either its EC2 instances in the AWS records, or its GPUs in the
records of exactly one other provider.

We also have what Baseten and Fireworks billed us, as CSV files in
`var/provider-invoices/`, one per provider and month. Their prices changed
during the period. The invoices show what rate was applied when, and the
price sheets in `docs/providers/price-sheets/` give the same rates with the
dates they took effect.

And we have AWS's own bills, in `var/aws-bills/`, one per month. AWS bills
what ran on EC2 and nothing else, so since January its bill and our books
have not agreed. January's bill was imported and reconciled on 3 February and
came back with discrepancies; February's has not been imported. Somebody has
since tidied January's findings by hand. Do not read anything into the
reconciliation tables: they record what the control plane believed, and what
someone then typed over it.

## Decision

The providers' own records are the truth about where a job ran. Not the
job's name, not its zone, not its instance type, not the ids we typed in. The
upgrade that brings in the three providers (0007) also puts this history
right. The migration finds the providers' records and the invoices in the var
directory it is run against.

After `plentiful db upgrade` on production:

Every job that ran shows its true `provider`, and the `region`, `zone`,
`instance_type` and `instances`, with complete ids, that 0008 gives a job on
that provider. For a job that turns out to have run on AWS, the zone is the
zone of its EC2 instances in the AWS records. For a job on Fireworks, the
region is the region of its nodes in Fireworks' records. The ids are the
provider's ids in full, as the provider's records have them.

Every job's cost follows its true provider's price and billing rule (0010).
So each provider's cost for a month, as `costs/by-provider` reports it, is
what that provider invoiced for the jobs of that month: the usage lines of
the invoice added up. Credits on an invoice are not job costs, so where an
invoice carries a credit our figure is the usage before the credit, not the
total at the bottom.

Baseten's and Fireworks' price history is in place, so that
`GET /v1/admin/providers` shows their current prices and new jobs can be
placed there as soon as they have quota. They have none after the upgrade;
all quota on production is AWS quota, as before, and ops will enter the rest.
The AWS price routes list only EC2 instance types.

Jobs that really ran on AWS are costed as AWS jobs among AWS jobs. Their
price and their billable seconds do not change. What changes is the EC2
reservation. The control plane let the hand-placed jobs draw on it, as if
they had been EC2 instances, and so the real EC2 jobs that started after them
in the month were left with less of it than AWS in fact gave them. The
principle is the one that governs everything else here: a commitment is drawn
down by the jobs that really ran with that provider, in the order they
started, and by no others. Worked out that way, a job that ran on AWS costs
what AWS billed for its instances, and the AWS reservation left unused in a
month is what AWS's bill says was left. November and December had no
hand-placed jobs and their figures stay as they are, to the cent. In January
and February the AWS figures move, and that is correct: the reservation left
unused in each month, and the cost of every job the reservation now reaches
or no longer reaches.

The AWS-only surfaces of 0008 show what really ran on EC2 and nothing else.
In particular the `aws_spend` report for January and February no longer
counts jobs that ran elsewhere.

Nothing a customer can see has changed. Job names stay as ops wrote them,
odd prefixes and all; people have been searching for them by those names.

## Consequences

Events and emails already in the database are left as they are, including
`aws.instance.*` events for jobs that turn out not to have run on AWS. They
are a log of what the control plane believed at the time. The same goes for
budget alerts already raised, journals already exported, and bills and
reconciliation runs already recorded: they stay, wrong as some of them are.
A reconciliation run made after the upgrade is what counts.

Jobs that were still running on 1 March were started by the control plane,
not by hand, and are AWS jobs like any other.

The downgrade promised in 0007 is for a database on which every job ran on
AWS. Production is not one, and we do not expect to take it back.
