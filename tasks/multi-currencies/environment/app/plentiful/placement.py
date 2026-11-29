"""Decides where in the region a job's instances go.

We spread load across availability zones: a job lands in the zone that
currently runs the fewest instances of its type. All of a job's instances go
to one zone, so its nodes can talk to each other cheaply.

Zones that have been losing instances lately are left out (``health``), unless
that would leave no zone at all.
"""

from __future__ import annotations

from . import gpu, health
from .providers.aws import AwsClient


def zone_load(conn, instance_type: str) -> dict[str, int]:
    rows = conn.execute(
        "SELECT az, COUNT(*) AS n FROM job_instances"
        " WHERE instance_type = ? AND terminated_at IS NULL GROUP BY az",
        (instance_type,),
    ).fetchall()
    return {r["az"]: r["n"] for r in rows}


def choose_az(conn, gpu_type: str, aws: AwsClient) -> str:
    instance_type = gpu.instance_type_for(gpu_type)
    load = zone_load(conn, instance_type)
    zones = health.usable_zones(conn, aws)
    return min(zones, key=lambda az: (load.get(az, 0), az))
