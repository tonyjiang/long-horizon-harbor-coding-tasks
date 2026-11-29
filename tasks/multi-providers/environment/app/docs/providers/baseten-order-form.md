# Baseten: Order Form for Dedicated Capacity

*Filed copy for engineering. The signed original is with finance. Our copy of
the Price Sheet referred to below is `price-sheets/baseten.csv`.*

**Provider:** Baseten ("Baseten")
**Customer:** AgentGym ("Customer")
**Workspace:** `plentiful`
**Effective Date:** 1 January 2026
**Initial Term:** twelve months from the Effective Date, renewing for
successive twelve-month terms unless either party gives sixty days' written
notice before the end of the then-current term.

This Order Form is made under, and incorporates, Baseten's Master Services
Agreement. Where the two differ, this Order Form prevails for the Services
described in it.

## 1. Definitions

"**Deployment**" means a group of one or more Replicas of a single Hardware
SKU, created by one request of the Customer and deleted as a whole.

"**Replica**" means one running unit of a Deployment. Under this Order Form
every Replica carries exactly one GPU.

"**Hardware SKU**" means a hardware configuration listed in section 2.

"**Capacity Refusal**" means Baseten declining a request to create a
Deployment because it cannot supply every Replica requested.

"**Baseten Records**" means Baseten's own records of the Customer's
Deployments and Replicas, including their identifiers, Hardware SKU, status,
and times of creation and deletion.

"**Service Credit**" means a credit granted under section 6.

## 2. Hardware

Baseten will make the following Hardware SKUs available to the Customer. No
other hardware is offered under this Order Form.

| Hardware SKU | GPU | Customer's reference |
|---|---|---|
| `A10Gx1` | 1 x NVIDIA A10G, 24 GB | `a10g` |
| `H100x1` | 1 x NVIDIA H100, 80 GB | `h100` |

Baseten does not offer the Customer a choice of region or availability zone.
A Deployment has no location that the Customer can select or that Baseten
reports, and nothing in this Order Form is to be read as promising one.

## 3. Capacity

3.1 The Customer requests capacity by creating a Deployment of one Hardware
SKU with a stated number of Replicas. A request is met in full or not at all:
Baseten will not create a Deployment with fewer Replicas than requested.

3.2 The number of Replicas of each Hardware SKU that the Customer may run at
one time is the limit most recently confirmed by Baseten in writing. The
Customer may ask for the limit to be raised or lowered at any time.

3.3 A Capacity Refusal is not a breach of this Order Form and gives rise to no
Service Credit. Nothing is created and nothing is billed for a refused
request, and the Customer is free to repeat the request or to obtain the
capacity elsewhere.

3.4 Baseten may withdraw a Replica that has failed. A Deployment that has
lost a Replica is marked failed; its remaining Replicas keep running, and
keep being billed, until the Customer deletes the Deployment.

## 4. Fees and billing

4.1 Fees are charged per Replica at the rate per GPU-hour set out in the
Price Sheet for its Hardware SKU.

4.2 Usage is measured per Replica and billed by the minute. The running time
of each Replica is rounded up to the next whole minute, separately for each
Replica, before the rate is applied. There is no other minimum charge.

4.3 Baseten may change a rate by issuing a revised Price Sheet with the date
from which the new rate applies. The rate applied to a Deployment is the rate
in effect when the Deployment was created, and it applies to that Deployment
until it is deleted, whatever revisions follow.

4.4 Baseten invoices monthly in arrears, in US dollars. A Deployment appears
on the invoice for the calendar month in which it was deleted, with one line
per Replica showing the billed minutes, the rate applied and the amount.

4.5 Invoices are payable within thirty days of the invoice date. Fees are
exclusive of taxes.

4.6 **Prepaid capacity.** For each calendar month from January 2026 to
December 2026 inclusive the Customer prepays the following blocks of
GPU-hours, each at its prepaid rate:

| Hardware SKU | GPU-hours per month | Prepaid rate per GPU-hour |
|---|---|---|
| `A10Gx1` | 150 | $0.6000 |
| `H100x1` | 20 | $4.2000 |

4.7 The billed minutes (4.2) of the Deployments that appear on a month's
invoice (4.4) are set against that month's block for their Hardware SKU,
Deployment by Deployment in the order in which the Deployments were created,
earliest first, until the block is used up. Minutes set against a block are
charged at the prepaid rate in place of the rate under 4.3. Minutes beyond the
block are charged at the rate under 4.3. The Deployment that exhausts a block
is therefore charged partly at one rate and partly at the other. A block is
not available to any other Hardware SKU.

4.8 Prepaid GPU-hours that a month's invoice does not draw are not carried to
another month and are not refunded. They are charged at the prepaid rate on
that month's invoice, as a line of their own for each Hardware SKU.

4.9 The charge for a Deployment is worked out on the Deployment as a whole,
all Replicas and both rates together, and rounded once to the nearest cent,
a half cent rounding up. It is then divided among the Deployment's Replica
lines so that the lines add up to it.

## 5. Records

The Baseten Records are the authoritative record of what capacity was supplied
to the Customer and of when each Deployment started and ended, and they
prevail over any record kept by the Customer. The Customer may dispute an
invoice within sixty days of its date by reference to the Baseten Records.

## 6. Service Credits

6.1 If Baseten confirms an incident affecting the Customer's Deployments, it
may grant a Service Credit at its reasonable discretion.

6.2 A Service Credit is shown on the invoice as a line of its own and reduces
the amount payable on that invoice. It is not a usage charge and does not
alter the usage charged for any Deployment or Replica. Service Credits have
no cash value and cannot be carried to another workspace.

6.3 A Service Credit may name the Deployment or Replica whose incident gave
rise to it, and may be for the same amount as that Replica's usage line. It
is a Service Credit all the same, and 6.2 applies to it.

## 7. General

7.1 Each party will keep the other's confidential information confidential,
including the rates in the Price Sheet.

7.2 Baseten may name the Customer as a customer in its marketing materials
only with the Customer's prior written consent.

7.3 Support is provided by email and shared channel during Baseten's business
hours, with a target first response of four business hours.

7.4 This Order Form is governed by the law stated in the Master Services
Agreement.

## Schedule 1: Form of invoice

Baseten delivers each monthly invoice as a CSV file with this header:

`line_type,deployment_id,replica_id,sku,started_at,ended_at,billed_minutes,prepaid_minutes,usd_per_gpu_hour,amount_usd,note`

Times are UTC. Amounts are in US dollars and cents. Every line is of one of
four types.

`usage`: one line for each Replica of each Deployment deleted in the month.
`started_at` and `ended_at` are the creation and deletion of its Deployment.
`billed_minutes` is the Replica's running time after rounding under 4.2, and
`prepaid_minutes` is how many of those minutes were set against a prepaid
block under 4.7; within a Deployment the block is applied to the Replicas in
the order they are listed. `usd_per_gpu_hour` is the Price Sheet rate that
applies to the Deployment under 4.3, whether or not any of its minutes were
prepaid. `amount_usd` is the Replica's part of the Deployment's charge (4.9).

`prepaid_unused`: one line for each Hardware SKU that has a prepaid block in
the month, present even when nothing is left unused. `deployment_id` and
`replica_id` are empty. `started_at` and `ended_at` are the first instant of
the month and of the month after. `prepaid_minutes` is the whole block in
minutes, `billed_minutes` the minutes of it that nothing drew,
`usd_per_gpu_hour` the prepaid rate, and `amount_usd` the charge under 4.8.

`credit`: a Service Credit. `amount_usd` is negative and `note` says what it
is for. `deployment_id` and `replica_id` are filled in when the credit names
one (6.3) and are otherwise empty, as are the remaining cells.

`total`: the last line of the file. `amount_usd` is the amount payable, the
sum of every other line; its other cells are empty.
