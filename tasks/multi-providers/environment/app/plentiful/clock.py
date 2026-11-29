"""The one place that knows what time it is.

All timestamps are UTC and stored as ISO-8601 text with a trailing ``Z``.
Tests freeze the clock; nothing else should call ``datetime.now`` directly.

A data directory can pin the time: if ``<var_dir>/now`` exists and holds a
timestamp, that is the current time for every process using that directory.
The demo seed writes one, so its history does not age: without it, the first
scheduler pass would fail every running job for exceeding its time limit.
Delete the file to return to the real clock.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import config

UTC = timezone.utc
_frozen: datetime | None = None


PIN_FILE = "now"


def now() -> datetime:
    if _frozen is not None:
        return _frozen
    pinned = pinned_at()
    if pinned is not None:
        return pinned
    return datetime.now(UTC).replace(microsecond=0)


def pinned_at() -> datetime | None:
    """The time pinned by the data directory, if any."""
    try:
        text = (config.load().var_dir / PIN_FILE).read_text().strip()
    except OSError:
        return None
    return parse(text) if text else None


def pin(moment: datetime | None) -> None:
    """Pin the data directory's time, or unpin it with ``None``."""
    path = config.load().var_dir / PIN_FILE
    if moment is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(iso(moment) + "\n")


def now_iso() -> str:
    return iso(now())


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def seconds_between(start: str, end: str) -> int:
    return int((parse(end) - parse(start)).total_seconds())


def freeze(moment: datetime) -> None:
    global _frozen
    _frozen = moment.astimezone(UTC).replace(microsecond=0)


def advance(seconds: float = 0, *, hours: float = 0) -> None:
    global _frozen
    if _frozen is None:
        raise RuntimeError("clock is not frozen")
    _frozen = _frozen + timedelta(seconds=seconds, hours=hours)


def unfreeze() -> None:
    global _frozen
    _frozen = None
