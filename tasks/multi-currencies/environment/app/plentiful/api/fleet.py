"""The EC2 fleet as operators see it: every instance, with the job it serves."""

from __future__ import annotations

from ..providers.aws import AwsClient

STATES = ("running", "terminated")


def owners(conn) -> dict[str, dict]:
    rows = conn.execute(
        "SELECT i.aws_instance_id, i.job_id, j.account_id FROM job_instances i"
        " JOIN jobs j ON j.id = i.job_id"
    ).fetchall()
    return {
        r["aws_instance_id"]: {"job_id": r["job_id"], "account_id": r["account_id"]}
        for r in rows
    }


def describe(conn, aws: AwsClient, state: str | None = None) -> list[dict]:
    """EC2 instances, oldest first, each with ``job_id`` and ``account_id``."""
    owned = owners(conn)
    nobody = {"job_id": None, "account_id": None}
    fleet = []
    for instance in aws.describe_instances():
        if state is not None and instance["state"] != state:
            continue
        fleet.append({**instance, **owned.get(instance["instance_id"], nobody)})
    return sorted(fleet, key=lambda i: (i["launched_at"], i["instance_id"]))
