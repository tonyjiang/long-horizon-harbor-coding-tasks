"""Zone health: how often each availability zone loses our instances.

A zone's loss rate is the instances the scheduler found EC2 had taken away
(``aws.instance.lost`` events) as a percentage of the instances we launched
there, both over a trailing window. A zone whose rate is above
``settings.zone_loss_threshold_percent`` is avoided by ``placement`` until
it recovers, provided the window saw enough launches there to mean anything.

Placement asks on every job start, so the scores are kept for the clock
minute they were worked out in and dropped whenever an instance is launched
or lost.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from . import clock, config, events
from .providers.aws import AwsClient

# TODO(mara): the rate is per zone, not per instance type. One bad rack of
# g5 hosts keeps p5 jobs out of the zone as well.

# (clock minute, window in days) -> scores. One process, one fleet.
_scores: dict[tuple[str, int], list[dict]] = {}


def _forget(conn, name: str, payload: dict) -> None:
    _scores.clear()


events.subscribe("aws.instance.*", _forget)


def _percent(part: int, whole: int) -> Decimal | None:
    if not whole:
        return None
    return (Decimal(part) * 100 / whole).quantize(Decimal("0.01"))


def zone_scores(conn, aws: AwsClient, window_days: int | None = None) -> list[dict]:
    """One row per availability zone of the region, in zone order.

    ``launched`` and ``lost`` count instances over the window; ``avoided``
    says whether placement is steering clear of the zone right now.
    """
    settings = config.load()
    window_days = window_days or settings.zone_health_window_days
    key = (clock.now_iso()[:16], window_days)
    if key in _scores:
        return _scores[key]

    since = clock.iso(clock.now() - timedelta(days=window_days))
    launched = dict(
        conn.execute(
            "SELECT az, COUNT(*) FROM job_instances WHERE launched_at >= ? GROUP BY az",
            (since,),
        ).fetchall()
    )
    # Same join as the zone_instance_losses view, which a database that has
    # not been migrated that far does not have.
    lost = dict(
        conn.execute(
            """
            SELECT i.az, COUNT(*)
              FROM events e
              JOIN job_instances i
                ON i.aws_instance_id = json_extract(e.payload, '$.instance_id')
             WHERE e.name = 'aws.instance.lost' AND e.created_at >= ?
             GROUP BY i.az
            """,
            (since,),
        ).fetchall()
    )
    scores = []
    for zone in aws.availability_zones():
        rate = _percent(lost.get(zone, 0), launched.get(zone, 0))
        scores.append(
            {
                "zone": zone,
                "window_days": window_days,
                "launched": launched.get(zone, 0),
                "lost": lost.get(zone, 0),
                "loss_percent": rate,
                "avoided": bool(
                    rate is not None
                    and launched.get(zone, 0) >= settings.zone_health_min_instances
                    and rate > settings.zone_loss_threshold_percent
                ),
            }
        )
    _scores[key] = scores
    return scores


def avoided_zones(conn, aws: AwsClient) -> list[str]:
    return [score["zone"] for score in zone_scores(conn, aws) if score["avoided"]]


def usable_zones(conn, aws: AwsClient) -> list[str]:
    """The region's zones less the ones to avoid; all of them if every one is bad."""
    bad = avoided_zones(conn, aws)
    zones = [zone for zone in aws.availability_zones() if zone not in bad]
    return zones or aws.availability_zones()
