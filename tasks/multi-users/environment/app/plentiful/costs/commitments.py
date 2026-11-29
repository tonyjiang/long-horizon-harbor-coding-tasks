"""AWS commitments: EC2 capacity we have reserved and pay for whether we use it or not.

A commitment is a number of instance-hours per calendar month of one EC2
instance type, at a reserved hourly price below on-demand, from a first month
to a last month (both included). At most one commitment covers an instance
type in any month.

- A month's jobs draw the reservation down in job start order (``costs.rates``).
  Reserved seconds cost the reserved price; the rest is on-demand.
- Hours nothing drew are still paid for. Once the month is over they are its
  ``unused_commitment_usd``: overhead, carried by no account or evaluation.
- Buying, changing or ending a commitment drops the job costs of the months it
  touches, so the next ``job_costs.record_costs`` works them out again.

Under ``PLENTIFUL_LEGACY_COSTING`` commitments stay on file but nothing draws
on them and no month shows an unused figure.
"""

from __future__ import annotations

import re

from .. import clock, config, events, money, periods
from ..db import transaction
from ..providers.aws import KNOWN_INSTANCE_TYPES
from .errors import CostError

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

# TODO(dk): one commitment per instance type per month. A second reservation
# on top of the first needs a draw-down order before it can be allowed.

# A reservation runs for a year at most; AWS sells one- and three-year terms
# and we only ever bought the first.
MAX_MONTHS = 12


class CommitmentNotFound(CostError):
    pass


def month_label(value) -> str:
    """'2026-03' from '2026-03' or from ``(2026, 3)``."""
    if isinstance(value, (tuple, list)):
        value = f"{value[0]:04d}-{value[1]:02d}"
    if not isinstance(value, str) or not _MONTH_RE.match(value):
        raise CostError(f"not a month such as 2026-03: {value!r}")
    return value


def _months_between(start_month: str, end_month: str) -> list[str]:
    year, month = int(start_month[:4]), int(start_month[5:])
    months = []
    while f"{year:04d}-{month:02d}" <= end_month:
        months.append(f"{year:04d}-{month:02d}")
        year, month = year + month // 12, month % 12 + 1
    return months


def _drop_job_costs(conn, instance_type: str, start_month: str, end_month: str) -> None:
    conn.execute(
        """
        DELETE FROM job_costs
         WHERE usage_record_id IN (SELECT id FROM usage_records
                                    WHERE instance_type = ?
                                      AND substr(ended_at, 1, 7) BETWEEN ? AND ?)
        """,
        (instance_type, start_month, end_month),
    )


def get(conn, commitment_id: int) -> dict:
    row = conn.execute(
        "SELECT * FROM aws_commitments WHERE id = ?", (commitment_id,)
    ).fetchone()
    if row is None:
        raise CommitmentNotFound(f"no commitment with id {commitment_id}")
    return money.record(row)


def list_commitments(conn, instance_type: str | None = None, month=None) -> list[dict]:
    """Commitments, oldest first; optionally those covering one month."""
    month = month and month_label(month)
    rows = conn.execute(
        """
        SELECT * FROM aws_commitments
         WHERE (?1 IS NULL OR instance_type = ?1)
           AND (?2 IS NULL OR ?2 BETWEEN start_month AND end_month)
         ORDER BY start_month, instance_type, id
        """,
        (instance_type, month),
    ).fetchall()
    return money.records(rows)


def covering(conn, instance_type: str, year: int, month: int) -> dict | None:
    """The commitment that covers an instance type in a month, if there is one."""
    found = list_commitments(conn, instance_type, (year, month))
    return found[0] if found else None


def purchase(
    conn,
    instance_type: str,
    hours_per_month: int,
    usd_per_hour,
    start_month,
    end_month,
    note: str = "",
) -> dict:
    """Record reserved capacity bought from AWS."""
    if instance_type not in KNOWN_INSTANCE_TYPES:
        raise CostError(f"unknown EC2 instance type: {instance_type!r}")
    if hours_per_month < 1:
        raise CostError("hours_per_month must be at least 1")
    price = money.rate(usd_per_hour)
    if price <= 0:
        raise CostError(f"price must be positive, got {price}")
    start_month, end_month = month_label(start_month), month_label(end_month)
    if end_month < start_month:
        raise CostError(f"a commitment cannot end ({end_month}) before it starts ({start_month})")
    if len(_months_between(start_month, end_month)) > MAX_MONTHS:
        raise CostError(f"a commitment runs for at most {MAX_MONTHS} months")
    with transaction(conn):
        clash = conn.execute(
            "SELECT id, start_month, end_month FROM aws_commitments"
            " WHERE instance_type = ? AND start_month <= ? AND end_month >= ?",
            (instance_type, end_month, start_month),
        ).fetchone()
        if clash:
            raise CostError(
                f"commitment {clash['id']} already covers {instance_type} from"
                f" {clash['start_month']} to {clash['end_month']}"
            )
        cursor = conn.execute(
            "INSERT INTO aws_commitments (instance_type, hours_per_month, usd_per_hour,"
            " start_month, end_month, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                instance_type,
                hours_per_month,
                money.rate_text(price),
                start_month,
                end_month,
                note,
                clock.now_iso(),
            ),
        )
        _drop_job_costs(conn, instance_type, start_month, end_month)
        events.emit(
            conn,
            "aws.commitment.purchased",
            {
                "commitment_id": cursor.lastrowid,
                "instance_type": instance_type,
                "hours_per_month": hours_per_month,
                "start_month": start_month,
                "end_month": end_month,
            },
        )
    return get(conn, cursor.lastrowid)


def end(conn, commitment_id: int, last_month) -> dict:
    """Cut a commitment short: ``last_month`` becomes its final month."""
    last_month = month_label(last_month)
    with transaction(conn):
        commitment = get(conn, commitment_id)
        if not commitment["start_month"] <= last_month <= commitment["end_month"]:
            raise CostError(
                f"commitment {commitment_id} runs from {commitment['start_month']} to"
                f" {commitment['end_month']}; it cannot end in {last_month}"
            )
        conn.execute(
            "UPDATE aws_commitments SET end_month = ? WHERE id = ?",
            (last_month, commitment_id),
        )
        _drop_job_costs(
            conn, commitment["instance_type"], last_month, commitment["end_month"]
        )
        events.emit(
            conn,
            "aws.commitment.ended",
            {"commitment_id": commitment_id, "end_month": last_month},
        )
    return get(conn, commitment_id)


# -- what a month drew, and what it left -------------------------------------


def _open_month() -> str:
    """The month we are in. Its unused hours are not known until it is over."""
    return clock.now_iso()[:7]


def utilisation(conn, month=None, include_open: bool = False) -> list[dict]:
    """Each commitment in each month it covers: reserved, used and unused.

    Only months that are over, unless ``include_open``. Call
    ``job_costs.record_costs`` first if the figures must be current.
    """
    money.register(conn)
    month = month and month_label(month)
    if config.load().legacy_costing:
        return []
    rows = conn.execute(
        """
        SELECT commitment_id, month, instance_type, hours_per_month, usd_per_hour,
               reserved_seconds, used_seconds,
               reserved_seconds - used_seconds AS unused_seconds,
               usd_hourly(reserved_seconds, usd_per_hour) AS commitment_usd,
               usd_hourly(reserved_seconds - used_seconds, usd_per_hour)
                   AS unused_commitment_usd,
               usd_share(used_seconds, reserved_seconds) AS used_percent
          FROM aws_commitment_months
         WHERE (:month IS NULL OR month = :month)
           AND (:include_open OR month < :open_month)
           AND month <= :open_month
         ORDER BY month, instance_type
        """,
        {"month": month, "include_open": int(include_open), "open_month": _open_month()},
    ).fetchall()
    return money.records(rows)


def unused_by_month(conn) -> dict:
    """``{'2026-02': Decimal}``: what each finished month paid for and did not use."""
    totals: dict = {}
    for row in utilisation(conn):
        totals[row["month"]] = totals.get(row["month"], money.ZERO) + row["unused_commitment_usd"]
    return totals


def unused_by_instance_type(conn, year: int, month: int) -> dict:
    return {
        row["instance_type"]: row["unused_commitment_usd"]
        for row in utilisation(conn, (year, month))
    }


def unused_for_month(conn, year: int, month: int):
    start, _ = periods.month_bounds(year, month)
    return unused_by_month(conn).get(periods.label(start), money.ZERO)
