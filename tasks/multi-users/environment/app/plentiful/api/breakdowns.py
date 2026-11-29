"""The cost and margin breakdowns, by name.

One table serves the admin API (``GET /v1/admin/costs/by-account`` ...) and
the CLI (``plentiful cost by-account`` ...). ``call`` names a function in the
module that ``SOURCES`` gives for the part of the name before the dot.

    args "month"        the function takes (conn, year, month)
    args "account_id"   the function takes (conn, account_id), which may be None
    args None           the function takes (conn)

These are for operators only. Nothing here may be reachable from a customer
route: AWS cost and margin are ours.
"""

from __future__ import annotations

from .. import finance
from ..costs import breakdown

SOURCES = {"costs": breakdown, "margin": finance}

BREAKDOWNS = {
    "costs.by_evaluation": {"call": "by_evaluation", "args": "account_id"},
    "costs.by_account": {"call": "by_account", "args": "month"},
    "costs.by_suite": {"call": "by_suite", "args": "month"},
    "costs.by_instance_type": {"call": "by_instance_type", "args": "month"},
    "costs.by_month": {"call": "by_month", "args": None},
    "costs.wasted": {"call": "wasted", "args": "month"},
    "margin.by_account": {"call": "by_account", "args": "month"},
    "margin.by_month": {"call": "by_month", "args": None},
    "margin.by_suite": {"call": "by_suite", "args": "month"},
    "margin.by_evaluation": {"call": "by_evaluation", "args": "account_id"},
}


def run(conn, name: str, month: tuple[int, int] | None = None, account_id: int | None = None):
    spec = BREAKDOWNS[name]
    function = getattr(SOURCES[name.split(".")[0]], spec["call"])
    if spec["args"] == "month":
        return function(conn, *month)
    if spec["args"] == "account_id":
        return function(conn, account_id)
    return function(conn)
