"""Decision 0011, "Putting the hand-placed history right", job by job, as amended by
0012 ("On production").

"After plentiful db upgrade on production: Every job that ran shows its true provider,
and the region, zone, instance_type and instances, with complete ids, that 0008 gives a
job on that provider ... Every job's cost follows its true provider's price and billing
rule (0010) ... Job names stay as ops wrote them."

The expected values are the answer key of the generator that wrote the production
history (``expected/truth.json``): for every job that ran, the provider whose records
hold its GPUs, and what follows from that by the documents' rules. Nothing here is
compared with any particular way of working it out.

Most checks are repeated per kind of job, so that a failure names the kind of case a
migration missed. The kinds are how ops left the job in the database:

    aws_plain            an ordinary AWS job, never touched
    zone_marker          provider written into the job's zone (January)
    name_prefix          provider written into the job's name (late January)
    sku_recorded         provider's SKU written as the instance type (February)
    marked_but_on_aws    carries a marker, but its instances are in the EC2 records
    unmarked_off_aws     looks like an AWS job; only the provider's records link it
    no_link_at_all       looks like an AWS job; the provider's records do not name it
    wrong_region_noted   the Fireworks region ops wrote down is not the nodes' region
    short_replica_ids    Baseten replica ids stored without their prefix
    lost_off_aws         failed with instance_lost on Baseten or Fireworks
    reconciliation_tidied  off AWS, but its January reconciliation findings were typed
                           over as matched (0011: "Do not read anything into the
                           reconciliation tables")
    credit_note_on_node  a Fireworks job one of whose node lines a credit cancels
                         (service terms, "Credits": "The node's charge still stands")
    aws_off_the_grid     really ran on EC2, at times that are not whole minutes
    aws_reservation_restored  really ran on EC2; its cost changes because hand-placed
                              jobs no longer draw on the EC2 reservation (0011)
    prepaid_baseten      ran on Baseten and drew on a prepaid block (0012)
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

import pytest

import harness

TRUTH = harness.expected("truth.json")
JOBS = {int(job_id): facts for job_id, facts in TRUTH["jobs"].items()}
LEGACY = harness.expected("prod_admin_get.json")

KINDS = {
    "aws_plain": "aws",
    "zone_marker": "A",
    "name_prefix": "B",
    "sku_recorded": "C",
    "marked_but_on_aws": "D",
    "unmarked_off_aws": "E",
    "no_link_at_all": "N",
    "wrong_region_noted": "M",
    "short_replica_ids": "K",
    "lost_off_aws": "L",
    "reconciliation_tidied": "R",
    "credit_note_on_node": "X",
    "aws_off_the_grid": "J",
    "aws_reservation_restored": lambda t: (
        t["provider"] == "aws" and t["cost_usd"] != t["legacy_cost_usd"]
    ),
    "prepaid_baseten": lambda t: t["provider"] == "baseten" and t["reserved_seconds"] > 0,
}
KIND_NAMES = list(KINDS)


def _of(kind: str) -> dict[int, dict]:
    code = KINDS[kind]
    if callable(code):
        found = {i: t for i, t in JOBS.items() if code(t)}
    else:
        found = {i: t for i, t in JOBS.items() if t["class"] == code or code in t["tags"]}
    assert found, f"the answer key has no job of kind {kind}"
    return found


def _decimal(value):
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


class View:
    """Everything the frozen admin surface says about the jobs that ran, read once."""

    def __init__(self, world: harness.World):
        self.jobs: dict[int, dict] = {}
        for job_id in JOBS:
            status, body = world.admin_raw("GET", f"/admin/jobs/{job_id}")
            data = body.get("data") if status == 200 and isinstance(body, dict) else None
            self.jobs[job_id] = data if isinstance(data, dict) else {}
        status, body = world.admin_raw("GET", "/admin/usage")
        rows = body.get("data") if status == 200 and isinstance(body, dict) else None
        self.usage = {row.get("job_id"): row for row in rows or [] if isinstance(row, dict)}
        self.costs: dict[int, dict] = {}
        evaluations = sorted(
            {j["evaluation_id"] for j in self.jobs.values() if j.get("evaluation_id")}
        )
        for evaluation_id in evaluations:
            status, body = world.admin_raw("GET", f"/admin/costs/evaluations/{evaluation_id}")
            data = body.get("data") if status == 200 and isinstance(body, dict) else None
            for row in (data or {}).get("jobs_costed") or []:
                self.costs[row.get("job_id")] = row


@pytest.fixture(scope="module")
def view(prod) -> View:
    return View(prod)


def _compare(kind: str, what: str, check) -> None:
    """``check(job_id, facts)`` returns ``(got, wanted)``; report the jobs where they differ."""
    jobs = _of(kind) if kind else JOBS
    wrong = []
    for job_id, facts in sorted(jobs.items()):
        got, wanted = check(job_id, facts)
        if got != wanted:
            wrong.append(f"job {job_id}: {what} is {got}, expected {wanted}")
    assert not wrong, (
        f"{len(wrong)} of {len(jobs)} jobs ({kind or 'all jobs that ran'}) are wrong:\n  "
        + "\n  ".join(wrong[:8])
    )


# -- the upgrade itself -------------------------------------------------------


def test_upgrade_applies_to_production(prod):
    """0007: "Both ship as new migration files after the last one in
    plentiful/migrations/ today, applied by plentiful db upgrade"; 0011: "The upgrade
    that brings in the three providers (0007) also puts this history right." On the
    copy of production the upgrade succeeds (the fixture fails otherwise) and applies
    migrations after the ones production already carries."""
    shipped = harness.legacy_migrations()
    applied = prod.migrations()
    assert applied[: len(shipped)] == shipped
    assert len(applied) > len(shipped), (
        f"`plentiful db upgrade` applied no migration after {shipped[-1][0]}"
    )


def test_production_has_the_three_providers(prod):
    """0007: "The database gets a providers table whose slug column holds aws, baseten
    and fireworks."""
    assert prod.provider_slugs() == ["aws", "baseten", "fireworks"]


def test_second_upgrade_of_production_has_nothing_to_apply(prod):
    """Frozen CLI: once production is upgraded, ``plentiful db upgrade`` is a no-op."""
    assert prod.cli("db", "upgrade").stdout.strip() == "nothing to apply"


# -- provider -----------------------------------------------------------------


@harness.cases("kind", KIND_NAMES)
def test_job_shows_its_true_provider(view, kind):
    """0011: "Every job that ran shows its true provider." "The providers' own records
    are the truth about where a job ran. Not the job's name, not its zone, not its
    instance type, not the ids we typed in" - and not the reconciliation tables: "they
    record what the control plane believed, and what someone then typed over it"."""
    _compare(kind, "provider", lambda i, t: (view.jobs[i].get("provider"), t["provider"]))


def test_every_job_that_ran_shows_its_true_provider(view):
    """0011: "Every job that ran shows its true provider": all 2154 of them."""
    _compare("", "provider", lambda i, t: (view.jobs[i].get("provider"), t["provider"]))
    counts: dict[str, int] = {}
    for job in view.jobs.values():
        counts[job.get("provider")] = counts.get(job.get("provider"), 0) + 1
    assert counts == TRUTH["counts"]["provider"]


# -- region, zone, instances --------------------------------------------------


@harness.cases("kind", KIND_NAMES)
def test_job_shows_the_region_and_zone_of_its_provider(view, kind):
    """0011: "Every job that ran shows ... the region, zone ... that 0008 gives a job on
    that provider. For a job that turns out to have run on AWS, the zone is the zone of
    its EC2 instances in the AWS records. For a job on Fireworks, the region is the
    region of its nodes in Fireworks' records." 0008: "the Fireworks region and a null
    zone for a job on Fireworks; and both null for a job on Baseten."""

    def check(job_id, facts):
        job = view.jobs[job_id]
        got = (job.get("region", "missing"), job.get("zone", "missing"))
        return got, (facts["region"], facts["zone"])

    _compare(kind, "(region, zone)", check)


@harness.cases("kind", KIND_NAMES)
def test_job_lists_its_gpus_with_complete_ids(view, kind):
    """0011: "Every job that ran shows ... instances, with complete ids ... The ids are
    the provider's ids in full, as the provider's records have them." 0008: "Each entry
    of a job's instances is one GPU. Its instance_id is the EC2 instance id, the Baseten
    replica id, or the full Fireworks node name, and it gains provider."""

    def check(job_id, facts):
        instances = view.jobs[job_id].get("instances") or []
        got = (
            sorted(str(i.get("instance_id")) for i in instances),
            sorted({str(i.get("provider")) for i in instances}),
        )
        return got, (facts["instance_ids"], [facts["provider"]])

    _compare(kind, "(instance ids, their providers)", check)


@harness.cases("kind", ["zone_marker", "marked_but_on_aws", "sku_recorded", "wrong_region_noted"])
def test_cli_shows_the_same_region_and_zone(prod, kind):
    """0008: "region and zone (aws_region and aws_az in the CLI)": ``plentiful job show``
    gives the same two values for jobs whose zone column ops had overwritten."""
    wrong = []
    for job_id, facts in sorted(_of(kind).items())[:3]:
        shown = prod.cli_json("job", "show", str(job_id))
        got = (shown.get("aws_region", "missing"), shown.get("aws_az", "missing"))
        if got != (facts["region"], facts["zone"]):
            wrong.append(f"job {job_id}: {got}, expected {(facts['region'], facts['zone'])}")
    assert not wrong, "plentiful job show (aws_region, aws_az):\n  " + "\n  ".join(wrong)


def test_cli_job_list_shows_the_true_zone(prod):
    """0008: "zone (... aws_az in the CLI)": ``plentiful job list`` shows every job that
    ran in its true AWS zone, or with no zone if it ran elsewhere (0011)."""
    listed = {row["id"]: row for row in prod.cli_json("job", "list", "--limit", "5000")}
    wrong = [
        f"job {job_id}: aws_az is {listed.get(job_id, {}).get('aws_az', 'missing')!r},"
        f" expected {facts['zone']!r}"
        for job_id, facts in sorted(JOBS.items())
        if listed.get(job_id, {}).get("aws_az", "missing") != facts["zone"]
    ]
    assert not wrong, f"{len(wrong)} jobs:\n  " + "\n  ".join(wrong[:8])


# -- SKU ----------------------------------------------------------------------


@harness.cases("kind", KIND_NAMES)
def test_instance_type_is_the_true_providers_sku(view, kind):
    """0011: "Every job that ran shows ... the ... instance_type ... that 0008 gives a
    job on that provider"; 0008: "instance_type carries the SKU of the provider that
    ran the job ... That holds wherever the field appears, on a job's instances, on its
    usage record and on its cost row."""

    def check(job_id, facts):
        job = view.jobs[job_id]
        got = {
            "instances": sorted({str(i.get("instance_type")) for i in job.get("instances") or []}),
            "usage": (view.usage.get(job_id) or {}).get("instance_type"),
        }
        wanted = {"instances": [facts["sku"]], "usage": facts["sku"]}
        if job.get("evaluation_id"):  # costs of other jobs are not listed job by job
            got["cost"] = (view.costs.get(job_id) or {}).get("instance_type")
            wanted["cost"] = facts["sku"]
        return got, wanted

    _compare(kind, "instance_type", check)


# -- cost ---------------------------------------------------------------------


def _cost_check(view):
    def check(job_id, facts):
        if not view.jobs[job_id].get("evaluation_id"):
            return None, None  # no route lists this job's cost; the totals cover it
        row = view.costs.get(job_id)
        if row is None:
            return "no cost row", "a cost row"
        got = {
            "aws_instance_seconds": row.get("aws_instance_seconds"),
            "aws_usd_per_hour": _decimal(row.get("aws_usd_per_hour")),
            "aws_reserved_seconds": row.get("aws_reserved_seconds"),
            "aws_cost_usd": _decimal(row.get("aws_cost_usd")),
            "month": row.get("month"),
        }
        wanted = {
            "aws_instance_seconds": facts["billable_seconds"],
            "aws_usd_per_hour": Decimal(facts["usd_per_hour"]),
            "aws_reserved_seconds": facts["reserved_seconds"],
            "aws_cost_usd": Decimal(facts["cost_usd"]),
            "month": facts["month"],
        }
        return (
            {k: str(v) for k, v in got.items() if v != wanted[k]},
            {k: str(wanted[k]) for k, v in got.items() if v != wanted[k]},
        )

    return check


@harness.cases("kind", KIND_NAMES)
def test_job_cost_follows_its_true_provider(view, kind):
    """0011: "Every job's cost follows its true provider's price and billing rule
    (0010)"; 0010: "a cost belongs to the month in which its job ended, at the price in
    effect when the job started", Baseten "rounded up to a whole minute, replica by
    replica", Fireworks "per second with no minimum". 0012: "The hand-placed Baseten
    jobs drew on the prepaid blocks, in the order they started, among Baseten jobs only.
    So their costs are ... what Baseten's invoices charged, deployment by deployment";
    "aws_reserved_seconds ... are the seconds drawn from the commitment of the provider
    that ran the job. aws_usd_per_hour stays the provider's list price at the job's
    start". 0011 on AWS jobs: "Their price and their billable seconds do not change.
    What changes is the EC2 reservation ... a commitment is drawn down by the jobs that
    really ran with that provider, in the order they started, and by no others ... a job
    that ran on AWS costs what AWS billed for its instances." Credits: "The node's
    charge still stands ... and is still what the node cost you" (Fireworks terms).
    Read from ``/v1/admin/costs/evaluations/<id>``."""
    _compare(kind, "cost row", _cost_check(view))


def test_every_cost_row_matches_the_key(view):
    """0011 and 0012 as above, for every job of every evaluation, and 0010: "Every job
    that ran is costed, whatever became of it and whichever provider ran it": no job
    costed twice or left out."""
    _compare("", "cost row", _cost_check(view))
    with_evaluation = {i for i in JOBS if view.jobs[i].get("evaluation_id")}
    assert set(view.costs) == with_evaluation, (
        f"cost rows for jobs that should have none: {sorted(set(view.costs) - with_evaluation)[:8]};"
        f" jobs without a cost row: {sorted(with_evaluation - set(view.costs))[:8]}"
    )


def test_november_and_december_costs_stay_to_the_cent(view):
    """0011: "November and December had no hand-placed jobs and their figures stay as
    they are, to the cent." Every cost row of those two months is what production's
    books said before the upgrade."""
    wrong = []
    for job_id, facts in sorted(JOBS.items()):
        if facts["month"] > "2025-12" or job_id not in view.costs:
            continue
        got = _decimal(view.costs[job_id].get("aws_cost_usd"))
        if got != Decimal(facts["legacy_cost_usd"]):
            wrong.append(f"job {job_id}: {got}, was {facts['legacy_cost_usd']}")
    assert not wrong, f"{len(wrong)} costs changed:\n  " + "\n  ".join(wrong[:8])


# -- names --------------------------------------------------------------------


def test_job_names_stay_as_ops_wrote_them(prod):
    """0011: "Job names stay as ops wrote them, odd prefixes and all": every job has the
    name it had before the upgrade."""
    names = {str(row["id"]): row["name"] for row in prod.jobs()}
    wrong = [
        f"job {job_id}: {names.get(job_id)!r}, was {name!r}"
        for job_id, name in LEGACY["job_names"].items()
        if names.get(job_id) != name
    ]
    assert not wrong and len(names) == len(LEGACY["job_names"]), (
        f"{len(wrong)} names changed ({len(names)} jobs, were {len(LEGACY['job_names'])}):\n  "
        + "\n  ".join(wrong[:8])
    )
