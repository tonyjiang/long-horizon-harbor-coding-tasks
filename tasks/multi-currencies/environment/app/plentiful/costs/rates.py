"""Rate sources: where the price of a job's instance-seconds comes from.

A job's seconds are offered to each source named in
``settings.cost_rate_sources``, in that order. A source claims what it can
and says at what hourly price; the next source is offered the rest.

    reserved     seconds still left in the month's commitment for the
                 instance type, at the commitment's price
    on_demand    everything, at the EC2 on-demand price the job cost row
                 already carries

A chain is built once per instance type and month and then fed that month's
jobs in start order, because ``reserved`` runs dry as it goes.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .. import config
from . import commitments
from .errors import CostError


@dataclass(frozen=True)
class Claim:
    source: str
    seconds: int
    usd_per_hour: Decimal
    commitment_id: int | None = None


class OnDemand:
    name = "on_demand"

    def __init__(self, conn, instance_type: str, year: int, month: int):
        pass

    def claim(self, seconds: int, on_demand_usd_per_hour) -> Claim | None:
        return Claim(self.name, seconds, Decimal(on_demand_usd_per_hour))


class Reserved:
    name = "reserved"

    def __init__(self, conn, instance_type: str, year: int, month: int):
        self.commitment = commitments.covering(conn, instance_type, year, month)
        self.left = self.commitment["hours_per_month"] * 3600 if self.commitment else 0

    def claim(self, seconds: int, on_demand_usd_per_hour) -> Claim | None:
        taken = min(seconds, self.left)
        if taken <= 0:
            return None
        self.left -= taken
        return Claim(
            self.name, taken, self.commitment["usd_per_hour"], self.commitment["id"]
        )


SOURCES = {"on_demand": OnDemand, "reserved": Reserved}


def source_names() -> tuple[str, ...]:
    """The sources in force. Legacy costing knows only the on-demand price."""
    settings = config.load()
    if settings.legacy_costing:
        return ("on_demand",)
    for name in settings.cost_rate_sources:
        if name not in SOURCES:
            raise CostError(
                f"unknown rate source {name!r} in PLENTIFUL_COST_RATE_SOURCES;"
                f" use any of {', '.join(sorted(SOURCES))}"
            )
    return settings.cost_rate_sources


def chain(conn, instance_type: str, year: int, month: int) -> list:
    return [SOURCES[name](conn, instance_type, year, month) for name in source_names()]


def split(sources: list, seconds: int, on_demand_usd_per_hour) -> list[Claim]:
    """Offer ``seconds`` down the chain. Whatever nobody claims is on-demand."""
    claims, left = [], seconds
    for source in sources:
        if left <= 0:
            break
        claim = source.claim(left, on_demand_usd_per_hour)
        if claim is not None:
            claims.append(claim)
            left -= claim.seconds
    if left > 0:
        claims.append(Claim("on_demand", left, Decimal(on_demand_usd_per_hour)))
    return claims
