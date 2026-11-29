# Fireworks: Service Terms for Reserved GPU Nodes

*Filed copy for engineering. The signed original is with finance. Our copy of
the Rate Schedule referred to below is `price-sheets/fireworks.csv`.*

These Service Terms are agreed between Fireworks ("Fireworks", "we") and
AgentGym ("you"), for the account `plentiful`, and take effect on
1 January 2026. They run month to month. Either of us may end them on thirty
days' written notice; nodes you hold on the last day are released at midnight
UTC.

## What you are buying

You reserve nodes. A node is one GPU of a named accelerator, in a region you
choose when you reserve it. Each node has a resource name of the form
`accounts/<account>/nodes/<id>`, and the whole of that name, not only its last
part, is the node's identifier in our records, on our invoices and in any
correspondence about it.

We offer you two accelerators:

| Accelerator | GPU | Your reference |
|---|---|---|
| `NVIDIA_L4_24GB` | NVIDIA L4, 24 GB | `l4` |
| `NVIDIA_H100_80GB` | NVIDIA H100, 80 GB | `h100` |

and two regions, `eu-frankfurt-1` and `us-iowa-1`. Our regions are not divided
into availability zones, so a node has a region and nothing finer. We may add
accelerators or regions later; they become part of these terms only when we
both agree in writing.

## Reserving and releasing

A reservation names one accelerator, one region and a number of nodes. We
fill it completely or decline it; we never hand over part of a reservation,
and the nodes of one reservation are always in the one region you named.

How many nodes of each accelerator you may hold at once is the limit we last
confirmed to you. Ask us if you need it changed.

If we cannot fill a reservation we decline it. That is a capacity refusal. It
is an ordinary event and not a failure of the service: no node is created, no
charge arises, no credit is due, and you may try again or go elsewhere.

You may release a node whenever you like. We may also take a node back
(preemption) if the hardware under it fails or has to be withdrawn. A
preempted node stops at that moment. The other nodes
you hold are not affected and stay yours until you release them.

## What it costs

Each node is charged at the rate per GPU-hour in the Rate Schedule for its
accelerator. We bill by the second, for exactly the seconds a node is held.
There is no minimum charge and no rounding of time.

We may revise the Rate Schedule, and each revision carries the date it takes
effect. A node is charged for its whole life at the rate that was in effect
when it was reserved.

We invoice each calendar month in US dollars, for the nodes that stopped in
that month. The invoice has one line per node, with the billed seconds, the
rate and the amount. Payment is due thirty days after the invoice date.
Amounts exclude taxes.

The charge for a reservation is worked out for its nodes together and rounded
once to the nearest cent, a half cent rounding up; the node lines of the
reservation add up to it.

## Minimum monthly spend

From January 2026 you commit to node charges of at least $200.00 in every
calendar month. If the node charges on a month's invoice come to less than
that, the invoice carries the difference as a shortfall line, and you pay it.
Credits do not count either way: the comparison is between the minimum and
the node charges before any credit.

The minimum is one figure for the account. It is not tied to an accelerator
or a region, it does not change the rate or the charge of any node, and
spending above it in one month earns nothing in another. We may agree a
different minimum with you in writing, from a month we both name.

## Our records

Our records of your nodes, meaning their names, accelerator, region, state,
and the times they were created and released, are the authoritative account
of where and when capacity ran for you. If your own records say otherwise,
ours govern. If you think an invoice is wrong, tell us within forty-five days
and we will check it against those records.

## Credits

If we confirm an incident that affected your nodes we may give you a credit.
A credit is a separate line on an invoice. It lowers what you pay on that
invoice, but it is not a usage charge, it is not negative usage, and it does
not change what any node was charged. Credits cannot be exchanged for cash.
A credit may name the node whose incident it is for, and may equal that
node's charge to the cent. The node's charge still stands on the invoice,
and is still what the node cost you.

## The invoice file

We send each invoice as a CSV file with this header:

`item,node,accelerator,region,start_time,end_time,billed_seconds,usd_per_gpu_hour,amount_usd,memo`

Times are UTC and amounts are US dollars and cents. `item` says what a line
is.

A `node` line is the charge for one node that stopped in the month: its full
resource name, accelerator and region, when it was created and released, the
seconds billed, the rate that applies to it, and its part of the charge.

A `shortfall` line appears on the invoice of every month in which a minimum
monthly spend is in force, and reads 0.00 when the minimum was met.
`start_time` and `end_time` are the first instant of the month and of the
month after; `amount_usd` is the shortfall; the cells between are empty.

A `credit` line has a negative `amount_usd` and says what it is for in
`memo`. `node` holds the node it names, if it names one. Its other cells are
empty.

The `total` line comes last. Its `amount_usd` is what you owe, the sum of
every line above it.

## The rest

You are responsible for what you run on the nodes and for keeping your API
keys safe. We do not look at your workloads, and we delete node disks on
release.

Neither of us will disclose the other's confidential information, which
includes the Rate Schedule.

We answer support requests around the clock for incidents and on business
days for everything else.

These terms are governed by the laws named in our Master Agreement with you,
which also covers liability, data protection and anything else these terms
do not mention.
