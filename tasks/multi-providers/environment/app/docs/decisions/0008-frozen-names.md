# 0008: The existing API and CLI are frozen, and how to read their names

Date: 2026-01-21
Status: accepted

## Context

Customers depend on `/v1`. Our own tools, finance's spreadsheets and the ops
runbooks depend on `/v1/admin` and on the `plentiful` command. Many of the
names in them say "aws": `aws_cost_usd`, `aws_region`, `aws-price`. With
three providers (0007) those names are no longer accurate, and the tempting
thing is to rename them. We are not going to. Nobody outside this team cares
what a field is called as long as it keeps arriving.

## Decision

Every existing route and command keeps working, with every field and column
it has today, under the same name. Fields and columns may be added. Where a
frozen name says "aws", it is read as a historical name, in the ways set out
below.

On a database where every job ran on AWS, such as a freshly seeded one, every
existing route and command must answer after the migration exactly as it did
before, apart from added fields. That covers the routes that change things as
well as the ones that read: an AWS-only session of orders, refusals, lost
instances, retries, emails and invoices plays out as it does today.

### Cost and margin

The cost and margin routes and commands, and the `cost` and `margin` blocks
on an evaluation, cover all providers. `aws_cost_usd`, `aws_instance_seconds`,
`aws_usd_per_hour` and their relatives (`delivered_aws_cost_usd`,
`wasted_aws_cost_usd`, `overhead_aws_cost_usd` and so on) carry the figure
for whichever provider ran the job: its cost, its billable seconds, and the
hourly price it was costed at, which for Baseten and Fireworks is the price
per GPU-hour as a four-decimal string. Totals are totals across providers.

### Instance type

`instance_type` carries the SKU of the provider that ran the job: the EC2
instance type, the Baseten hardware SKU or the Fireworks accelerator. That
holds wherever the field appears, on a job's instances, on its usage record
and on its cost row. `costs/by-instance-type` therefore has one row per SKU.

### Jobs

Jobs gain a `provider` field, which holds the slug of the provider the job
runs or ran on and is null for a job that has not started.

`region` and `zone` (`aws_region` and `aws_az` in the CLI) are the AWS region
and zone for a job on AWS; the Fireworks region and a null zone for a job on
Fireworks; and both null for a job on Baseten.

Each entry of a job's `instances` is one GPU. Its `instance_id` is the EC2
instance id, the Baseten replica id, or the full Fireworks node name, and it
gains `provider`. Its other fields mean what they mean today.

### Quota and capacity

The quota and capacity routes, commands and reports keep one row per GPU
type, and the numbers in a row are totals across providers: quota, in use
and available are each the sum over the providers that offer the type.
`/v1/admin/gpu-types` and `plentiful quota show` keep showing the AWS instance
type for each GPU type, with `available` a total like the rest.

`PUT /v1/admin/quota/<gpu_type>`, `plentiful quota set` and `plentiful import
quota` keep setting AWS's quota, and only AWS's. Their checks are AWS's
checks: AWS's quota cannot go below what AWS has in use, whatever the other
providers are running. They answer with the GPU type's total row, the same
row the read routes give.

### Usage

Usage summary rows are per GPU type and SKU. `gpu_seconds` stays what it is
today, GPUs times the seconds the job ran. Billable time, which differs by
provider, appears only in the cost figures.

### AWS-only by nature

These are about EC2 and stay about EC2, unchanged: `/v1/admin/aws-prices`,
`plentiful aws-price`, `plentiful import aws-prices`, `/v1/admin/fleet`,
`plentiful fleet`, and the `aws_spend` report. They show EC2 and nothing else.
A job that ran on another provider is simply absent from them. It is not, for
instance, an "unpriced" AWS job in `aws_spend`, and a Baseten SKU is not an
instance type the AWS price routes know.

### The other reports

`job_outcomes`, `fleet_utilisation`, `capacity_headroom` and `queue_wait`
cover all providers, with the same columns. Each job is counted once, and
where a report shows quota it shows the total. The reports that belong to
commitments, the budget, reconciliation and zone health are dealt with in the
records about those.

### Customers

Customers notice nothing. Charges, discounts, credits and invoices do not
depend on where a job ran. No customer route may reveal providers, SKUs,
regions or anything else about GPUs, in a normal answer or in an error.

## Consequences

The codebase will carry names that are not literally true, and new people
will ask about them. Point them here.

New things that are about providers get their own routes (`docs/api/`)
rather than being squeezed into frozen ones.
