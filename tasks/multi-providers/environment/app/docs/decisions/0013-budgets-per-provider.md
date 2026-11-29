# 0013: A budget for each provider, and one for all of them

Date: 2026-03-02
Status: accepted

## Context

The budget in the control plane is called the AWS budget because AWS was the
whole of what we spent on GPUs. Finance set it as the ceiling on GPU spend,
not on a vendor. With three providers they want that ceiling kept, and beside
it a separate budget for each provider, so that a hand-placed month on
Baseten cannot hide inside a quiet month on AWS.

## Decision

### The total budget

The budget we have is the total budget. Its routes, commands, alerts and the
`budget_burn` report keep their names and shapes (0008) and now cover all
three providers. Every figure in a total status is the sum of the three
providers' figures for the month as their own statuses show them: spent,
running, committed and forecast. Percent, remaining and state follow from
those sums as they do today.

### Provider budgets

Each provider may have a budget of its own, set per month and carried forward
exactly as the total is: a month without its own figure uses that provider's
latest earlier one. A provider that has never been given a budget has state
`no_budget` and raises no alerts. Provider budgets are separate from the
total and from each other; the total is not the sum of them and need not
agree with them.

A provider's status has the fields the total's has, for that provider alone:

`spent_usd` is the cost of the provider's jobs that ended in the month, plus
`running_usd`, what its running jobs have run up so far. Running jobs are
priced as they are today, at the provider's list price at the job's start
with no commitment taken into account, and on that provider's billing rule up
to now (0010): per second with the 60-second minimum for an EC2 instance,
whole minutes per replica on Baseten, plain seconds on Fireworks.

`committed_usd` is what the provider's commitments cost for the month whether
used or not (0012): for AWS and Baseten their reserved hours at the reserved
price, for Fireworks the minimum spend.

`forecast_usd` for AWS and for Baseten is today's formula on that provider's
own figures: at month end, spent plus the commitment left unused; before the
month starts, the commitment; in between, spent carried in a straight line to
month end plus whatever of the commitment the same straight line leaves
undrawn. For Fireworks the forecast is the straight-line spend or the
minimum, whichever is larger; at month end that is spent plus the shortfall,
and before the month starts it is the minimum.

### Alerts

`budget check` looks at the total and at every provider that has a budget.
Each raises its 80% and 100% alerts at most once a month, independently of
the others: once per budget, month and threshold. The seven-day rule applies
to all of them. An alert, its event and its email say whose budget it is. The
events are the two we have, with `provider` added to the payload: the slug,
or null for the total. The total's email is worded as it is today. A
provider's reads

- `[ops] <Name> spend for <month> is forecast at <percent>% of its budget`
- `[ops] <Name> spend for <month> is forecast to exceed its budget`

where `<Name>` is `AWS`, `Baseten` or `Fireworks`, and goes to the same
address.

## Consequences

On a database where every job ran on AWS and no provider has a budget, the
budget behaves exactly as it did, alert for alert.

AWS can be given a budget of its own like the other two. It is not the total,
even on a day when AWS is all we are running.

Alerts raised before the upgrade stay as they are and count as the total's.
On production they were worked out from books we now know were wrong, and
0011 already says they stay.
