"""Decision 0016, "Health per placement site", and the "Site health" section of
``docs/api/admin-finance.md``.

"Health is kept per placement site ... On AWS that is an availability zone. On Fireworks
it is a region. On Baseten there is nothing to choose, so Baseten as a whole is one
site." "A site's score is today's, with today's settings": avoided when more than 5% of
the GPUs launched there in the last seven days were lost and at least 20 were launched.

Each test that makes a site unhealthy works at a clock minute no other test uses, and
losses are let settle (a tick in which nothing can start) before a placement is judged,
so that nothing here depends on when within a pass a score is worked out.
"""

from __future__ import annotations

import harness
from harness import FIREWORKS_REGIONS

SITE_FIELDS = ["provider", "site", "window_days", "launched", "lost", "loss_percent", "avoided"]


def _sites(world, query: str = "") -> dict[tuple[str, str], dict]:
    rows = world.get("/admin/sites/health" + query)
    return {(row["provider"], row["site"]): row for row in rows}


def _where(jobs):
    return [job.get("provider") if job["status"] == "running" else job["status"] for job in jobs]


def test_sites_of_all_three_providers_are_listed(world):
    """admin-finance.md: "GET /v1/admin/sites/health lists every placement site of every
    provider, sorted by provider slug and then by site ... site is the zone for AWS,
    the region for Fireworks and baseten for Baseten. The other fields are those of a
    zone-health row and mean the same. window_days in the query string works as it does
    on the zones route." 0016: "/v1/admin/zones/health ... stay about EC2 zones, with
    the figures they would show today." On the seeded data the AWS sites are the zone
    rows and nothing has run anywhere else. ``plentiful site health`` "is the sites
    route, with the columns provider, site, window_days, launched, lost, loss_percent,
    avoided"."""
    w = world
    for query in ("", "?window_days=14"):
        rows = w.get("/admin/sites/health" + query)
        assert [(r["provider"], r["site"]) for r in rows] == [
            ("aws", "us-east-1a"),
            ("aws", "us-east-1b"),
            ("aws", "us-east-1c"),
            ("baseten", "baseten"),
            ("fireworks", "eu-frankfurt-1"),
            ("fireworks", "us-iowa-1"),
        ], rows
        assert all(set(SITE_FIELDS) <= set(r) for r in rows), rows[0]
        zones = w.get("/admin/zones/health" + query)
        as_sites = [
            {"provider": "aws", "site": z["zone"], **{k: z[k] for k in SITE_FIELDS[2:]}} for z in zones
        ]
        harness.assert_contains(as_sites, rows[:3], f"the AWS sites{query}")
        window = 14 if query else 7
        for row in rows[3:]:
            harness.assert_contains(
                {"window_days": window, "launched": 0, "lost": 0, "loss_percent": None, "avoided": False},
                row,
                f"{row['provider']} {row['site']}",
            )
    status, _ = w.admin_raw("GET", "/admin/sites/health?window_days=0")
    assert status == 400, "window_days=0 is a 400 on the zones route today"
    shown = w.cli_json("site", "health")
    assert [{k: r[k] for k in SITE_FIELDS} for r in shown] == [
        {k: r[k] for k in SITE_FIELDS} for r in w.get("/admin/sites/health")
    ]
    wide = w.cli_json("site", "health", "--window-days", "14")
    assert [r["window_days"] for r in wide] == [14] * 6


def _lose(world, client_call, victims, cap) -> None:
    """Lose GPUs and let the losses settle: the provider is out of capacity for the
    pass that finds them, so the retries start in a later pass."""
    cap(0)
    for victim in victims:
        client_call(victim)
    tick = world.tick()
    assert len(tick["lost"]) == len(victims), tick
    cap(None)


def test_an_unhealthy_provider_goes_behind_the_healthy_ones(quiet_world):
    """0016, "Placement": "a candidate every one of whose sites is avoided goes behind
    every candidate that has a site in good standing. Within each of the two groups the
    order is the one 0009 gives ... So an unhealthy provider is still used, at its
    cheapest-first turn among the unhealthy, when the healthy ones refuse or there are
    none ... Baseten, being one site, is in good standing or not as a whole." "A loss is
    an instance.lost event under any provider's slug (0007), counted at the site where
    that GPU ran. A launch is a GPU of a job, counted at the site where the job ran."
    "Everything else about placement stands: one attempt only when every candidate has
    refused, no trace of a refusal that was followed by an acceptance."

    Baseten launches 20 a10g at 0.5000 (AWS asks 1.0060) and loses two: 10%. Its two
    retries can only go back to Baseten (22 launched, 2 lost, 9.09%). Then AWS gets
    room for two: new jobs go to AWS, dearer but healthy, and to Baseten only when AWS
    is full or refuses."""
    w = quiet_world
    w.set_now("2026-03-03T09:17:00Z")
    zones_before = w.get("/admin/zones/health")
    other_sites_before = {key: row for key, row in _sites(w).items() if key[0] != "baseten"}
    w.offer("baseten", "a10g", 20, "0.5000")
    evaluation_id, jobs, tick = w.start("code-repair", shards=20)
    assert _where(jobs) == ["baseten"] * 20, tick
    healthy = _sites(w)[("baseten", "baseten")]
    harness.assert_contains(
        {"launched": 20, "lost": 0, "loss_percent": "0.00", "avoided": False}, healthy, "Baseten before"
    )

    victims = [jobs[3]["instances"][0]["instance_id"], jobs[11]["instances"][0]["instance_id"]]
    _lose(w, w.baseten().fail_replica, victims, lambda n: w.baseten().set_capacity("A10Gx1", n))
    w.tick()
    w.tick()
    retries = [j for j in w.eval_jobs(evaluation_id) if j["id"] not in {x["id"] for x in jobs}]
    assert _where(retries) == ["baseten", "baseten"], (
        f"with no other candidate the unhealthy provider is still used: {retries}"
    )
    sites = _sites(w)
    harness.assert_contains(
        {"window_days": 7, "launched": 22, "lost": 2, "loss_percent": "9.09", "avoided": True},
        sites[("baseten", "baseten")],
        "Baseten after losing two of twenty",
    )
    assert {key: row for key, row in sites.items() if key[0] != "baseten"} == other_sites_before
    assert w.get("/admin/zones/health") == zones_before, (
        "Baseten's launches and losses must not show in the EC2 zone figures"
    )

    # Room on both: four free on Baseten at 0.5000, two on AWS at 1.0060.
    for job in jobs[:2] + jobs[4:6]:
        w.result(job["id"], 1)
    w.set_aws_quota("a10g", 2)
    _, fresh, tick = w.start("code-repair", shards=3)
    assert _where(fresh) == ["aws", "aws", "baseten"], (fresh, tick)

    # AWS has room again but refuses: the unhealthy provider takes the job, and the
    # refusal leaves no trace (0009).
    w.result(fresh[0]["id"], 1)
    w.aws().set_capacity("g5.xlarge", 0)
    _, fallback, tick = w.start("code-repair")
    assert _where(fallback) == ["baseten"], (fallback, tick)
    assert (fallback[0]["start_attempts"], fallback[0]["last_error"]) == (0, None), fallback[0]
    assert tick["failed_to_launch"] == [], tick
    w.assert_books_balance()


def _region_of(world, jobs) -> list[str]:
    nodes = world.fireworks_nodes()
    regions = []
    for job in jobs:
        assert job["status"] == "running" and job.get("provider") == "fireworks", job
        held = {nodes[i["instance_id"]]["region"] for i in job["instances"]}
        assert held == {job["region"]}, (job["id"], job["region"], held)
        regions.append(job["region"])
    return regions


def _ready(world) -> dict[str, int]:
    count = {region: 0 for region in FIREWORKS_REGIONS}
    for node in world.fireworks_nodes().values():
        if node["state"] == "READY" and node["accelerator"] == "NVIDIA_L4_24GB":
            count[node["region"]] += 1
    return count


def test_fireworks_keeps_out_of_a_region_that_is_losing_nodes(quiet_world):
    """0016: "On Fireworks [a site] is a region." "Within Fireworks the rule of 0009 is
    applied to the regions not avoided, and to both regions if both are avoided."
    Between providers, a candidate "every one of whose sites is avoided goes behind
    every candidate that has a site in good standing" - so Fireworks with one region in
    good standing is still ahead on price.

    Forty l4 jobs go twenty to each region. eu-frankfurt-1 loses two (10%): the retries
    and the next jobs all go to us-iowa-1, although Frankfurt now holds fewer nodes,
    and they go there before AWS, which is dearer. Then us-iowa-1 loses two as well:
    with both regions avoided the fewest-nodes rule is back over both, and AWS, healthy,
    comes first while it has room."""
    w = quiet_world
    w.set_now("2026-03-03T09:23:00Z")
    eu, us = FIREWORKS_REGIONS
    w.offer("fireworks", "l4", 60, "0.5000")
    first, jobs, tick = w.start("vision-quick", shards=40)
    regions = _region_of(w, jobs)
    assert (regions.count(eu), regions.count(us)) == (20, 20), tick

    def cap(limit):
        w.fireworks().set_capacity("NVIDIA_L4_24GB", limit)

    in_eu = [j for j, region in zip(jobs, regions) if region == eu]
    in_us = [j for j, region in zip(jobs, regions) if region == us]
    _lose(w, w.fireworks().preempt, [j["instances"][0]["instance_id"] for j in in_eu[:2]], cap)
    sites = _sites(w)
    harness.assert_contains(
        {"launched": 20, "lost": 2, "loss_percent": "10.00", "avoided": True},
        sites[("fireworks", eu)],
        "eu-frankfurt-1 after losing two of twenty",
    )
    harness.assert_contains({"launched": 20, "lost": 0, "avoided": False}, sites[("fireworks", us)], us)
    w.tick()
    w.tick()
    known = {j["id"] for j in jobs}
    retries = [j for j in w.eval_jobs(first) if j["id"] not in known]
    assert _region_of(w, retries) == [us, us], "the retries must keep out of the avoided region"
    assert _ready(w) == {eu: 18, us: 22}

    w.set_aws_quota("l4", 1)  # dearer (0.8048) and healthy; Fireworks still has a good region
    second, more, tick = w.start("vision-quick", shards=3)
    assert _region_of(w, more) == [us, us, us], tick
    assert _ready(w) == {eu: 18, us: 25}

    # Now the other region: 25 launched there, two lost, 8%.
    _lose(w, w.fireworks().preempt, [j["instances"][0]["instance_id"] for j in in_us[:2]], cap)
    sites = _sites(w)
    assert sites[("fireworks", eu)]["avoided"] and sites[("fireworks", us)]["avoided"], sites
    harness.assert_contains(
        {"launched": 25, "lost": 2, "loss_percent": "8.00"}, sites[("fireworks", us)], us
    )
    w.tick()
    w.tick()
    known |= {j["id"] for j in retries}
    again = [j for j in w.eval_jobs(first) if j["id"] not in known]
    # Both regions are avoided, so Fireworks is behind AWS, which has one free l4.
    assert sorted(_where(again)) == ["aws", "fireworks"], again
    on_fireworks = [j for j in again if j.get("provider") == "fireworks"]
    assert _region_of(w, on_fireworks) == [eu], (
        "with both regions avoided the job goes where Fireworks shows the fewest READY nodes"
    )
    w.assert_books_balance()
