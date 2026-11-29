"""How EC2 bills an instance. Deprecated.

This was the costing module before ``plentiful.costs`` existed. The rule now
lives in SQL in ``costs.job_costs``; what is left here are the two helpers
that code working one instance at a time still wants. Do not add to it.
"""

from __future__ import annotations

import warnings
from decimal import Decimal

from . import clock

warnings.warn(
    "plentiful.ec2_billing is deprecated; use plentiful.costs.job_costs",
    DeprecationWarning,
    stacklevel=2,
)

MINIMUM_SECONDS = 60

# Six places, as AWS states line amounts on its bill.
MICRO = Decimal("0.000001")


def billable_seconds(launched_at: str, terminated_at: str) -> int:
    """Seconds EC2 bills one instance for: per second, 60-second minimum."""
    return max(clock.seconds_between(launched_at, terminated_at), MINIMUM_SECONDS)


def unrounded(seconds: int, usd_per_hour) -> Decimal:
    """Seconds at an hourly price, not yet rounded to anything."""
    return Decimal(seconds) * Decimal(usd_per_hour) / 3600


def micro(value) -> Decimal:
    return Decimal(value).quantize(MICRO)
