# 0016: Health per placement site

Date: 2026-03-04
Status: accepted. Amends 0007 and 0009.

## Context

`health` scores each EC2 availability zone by the share of the instances
launched there in the trailing window that EC2 took back, and `placement`
keeps new jobs out of a zone whose rate is over the threshold. The other
providers lose GPUs too, and 0007 sends work to whoever is cheapest without
asking how they have been behaving.

## Decision

### Sites

Health is kept per placement site: the smallest place we can choose to put a
job. On AWS that is an availability zone. On Fireworks it is a region. On
Baseten there is nothing to choose, so Baseten as a whole is one site.

A site's score is today's, with today's settings: GPUs lost at the site over
GPUs launched there, both within the window, and the site is avoided when the
rate is above `PLENTIFUL_ZONE_LOSS_THRESHOLD_PERCENT` and at least
`PLENTIFUL_ZONE_HEALTH_MIN_INSTANCES` were launched there in the window. A
loss is an `instance.lost` event under any provider's slug (0007), counted at
the site where that GPU ran. A launch is a GPU of a job, counted at the site
where the job ran.

### Placement

Within AWS nothing changes: the zone is chosen among the zones not avoided,
and among all of them if every zone is avoided.

Within Fireworks the rule of 0009 is applied to the regions not avoided, and
to both regions if both are avoided.

Between providers, this amends 0007 and 0009. Candidates are still the
providers that offer the GPU type, have a price in effect and have the free
quota. But a candidate every one of whose sites is avoided goes behind every
candidate that has a site in good standing. Within each of the two groups the
order is the one 0009 gives: cheapest first, ties to the slug that sorts
first. So an unhealthy provider is still used, at its cheapest-first turn
among the unhealthy, when the healthy ones refuse or there are none; and when
it is used, it is used as AWS is today when all its zones are bad, with every
site open. Baseten, being one site, is in good standing or not as a whole.

Everything else about placement stands: one attempt only when every candidate
has refused, no trace of a refusal that was followed by an acceptance, and
the queue rules of 0005.

### Seeing it

`/v1/admin/zones/health`, `plentiful zone health` and the `zone_health`
report are about EC2 zones and stay about EC2 zones, with the figures they
would show today. The sites of all three providers are on a new route and
command, described in `docs/api/admin-finance.md`.

## On production

Losses before the upgrade were all logged as `aws.instance.lost`, whoever
lost the GPU, and 0011 leaves those events as they are. For health they count
where the GPU really was: an old loss event counts at the site where the job
it names (`job_id` in its payload) really ran, one loss per event. Launches
count where the job really ran, since after the upgrade every job shows that.
The EC2 zone figures therefore no longer include hand-placed jobs, in either
column.

## Consequences

With only AWS in play, placement is what it was: AWS is the only candidate,
healthy or not.

A cheap provider having a bad week now costs us money, because work goes to
the next cheapest. That is the point.
