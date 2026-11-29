"""Helpers shared by the tests/test_reports_*.py files."""

from decimal import Decimal

from plentiful import clock, jobs

from billing_helpers import at

D = Decimal


def submit_at(conn, account, when, gpu_type="a10g", gpu_count=1, priority=0):
    clock.freeze(at(when))
    return jobs.submit(conn, account.id, "train", gpu_type, gpu_count, priority)


def values(result, *names):
    """The named columns of every row, totals row last."""
    return [tuple(row[name] for name in names) for row in result.all_rows()]
