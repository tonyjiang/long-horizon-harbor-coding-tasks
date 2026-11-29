"""Named Python steps for what a definition cannot say in SQL.

A definition marks columns with ``transform: <name>``. The transform runs
once over all rows, after the query, and must fill every column that names it.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from .. import budget, health
from ..providers import aws as aws_mod


def forecast_runout(conn, rows: list[dict], params: dict) -> None:
    """When average use reaches quota if it keeps growing as it did window on window.

    Reads ``quota``, ``recent_gpu_seconds`` and ``prior_gpu_seconds``. Growth is
    compounded per window. A GPU type that is flat or shrinking never runs out.
    """
    window = params["window_days"]
    as_of = date.fromisoformat(params["as_of"])
    for row in rows:
        recent, prior = row["recent_gpu_seconds"], row["prior_gpu_seconds"]
        capacity = row["quota"] * window * 86400
        row["growth_percent"] = Decimal(recent - prior) * 100 / prior if prior else None
        days = None
        if capacity and recent >= capacity:
            days = 0
        elif capacity and prior and recent > prior:
            windows = math.log(capacity / recent) / math.log(recent / prior)
            days = math.ceil(round(windows * window, 6))
        row["days_to_full"] = days
        row["runs_out_on"] = None if days is None else (as_of + timedelta(days=days)).isoformat()


def _nearest_rank(ordered: list[int], percentile: int) -> int | None:
    if not ordered:
        return None
    return ordered[max(math.ceil(percentile * len(ordered) / 100), 1) - 1]


def wait_percentiles(conn, rows: list[dict], params: dict) -> None:
    """Median and 95th percentile queue wait per ``gpu_type`` and ``priority``.

    Must select the same jobs as ``queue_wait.yml``.
    """
    waits: dict[tuple, list[int]] = defaultdict(list)
    for job in conn.execute(
        """
        SELECT gpu_type, priority,
               unixepoch(COALESCE(started_at, :now)) - unixepoch(submitted_at) AS wait_s
          FROM jobs
         WHERE submitted_at >= :start AND submitted_at < :end
           AND (started_at IS NOT NULL OR status = 'pending')
         ORDER BY wait_s
        """,
        params,
    ):
        waits[job["gpu_type"], job["priority"]].append(job["wait_s"])
    for row in rows:
        ordered = waits[row["gpu_type"], row["priority"]]
        row["median_wait_s"] = _nearest_rank(ordered, 50)
        row["p95_wait_s"] = _nearest_rank(ordered, 95)


def budget_position(conn, rows: list[dict], params: dict) -> None:
    """Spend, forecast and state for each ``month`` that has a budget row."""
    for row in rows:
        position = budget.status(conn, int(row["month"][:4]), int(row["month"][5:]))
        for name in ("spent_usd", "forecast_usd", "forecast_percent", "state"):
            row[name] = position[name]


def zone_avoidance(conn, rows: list[dict], params: dict) -> None:
    """``avoiding``: 'yes' for the zones placement leaves out as of now."""
    avoided = health.avoided_zones(conn, aws_mod.get_client())
    for row in rows:
        row["avoiding"] = "yes" if row["zone"] in avoided else "no"


TRANSFORMS = {
    "forecast_runout": forecast_runout,
    "wait_percentiles": wait_percentiles,
    "budget_position": budget_position,
    "zone_avoidance": zone_avoidance,
}
