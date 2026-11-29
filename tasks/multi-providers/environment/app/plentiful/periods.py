"""Accounting periods are calendar months in UTC, as half-open [start, end)."""

from __future__ import annotations

from datetime import datetime

from . import clock


def month_bounds(year: int, month: int) -> tuple[str, str]:
    if not 1 <= month <= 12 or not 2000 <= year <= 9999:
        raise ValueError(f"not a calendar month: {year}-{month}")
    start = datetime(year, month, 1, tzinfo=clock.UTC)
    end = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=clock.UTC)
    return clock.iso(start), clock.iso(end)


def label(period_start: str) -> str:
    """'2026-03' for a period starting 2026-03-01T00:00:00Z."""
    return period_start[:7]


def timestamp(value: str | datetime | None) -> str:
    """Normalise an optional moment to stored form. ``None`` means now."""
    if value is None:
        return clock.now_iso()
    if isinstance(value, datetime):
        return clock.iso(value)
    try:
        return clock.iso(clock.parse(value))
    except (TypeError, ValueError):
        raise ValueError(f"not a UTC timestamp: {value!r}") from None
