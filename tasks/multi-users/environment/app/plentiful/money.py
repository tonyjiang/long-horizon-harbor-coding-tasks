"""US dollar arithmetic, in Python and inside SQLite.

Shared by the revenue side (``billing``) and the cost side (``costs``).

SQLite has no decimal type, so money columns are TEXT ('12.50') and hourly
price columns are TEXT with four places ('1.0060'). ``register`` installs a
handful of SQL functions that do exact decimal arithmetic on those strings,
which lets queries add and multiply money without leaving SQL:

    usd_times(quantity, usd_each)       quantity at a unit price, to the cent
    usd_hourly(seconds, usd_per_hour)   seconds at an hourly price, to the cent
    usd_blend(s1, rate1, s2, rate2)     seconds at two hourly prices, to the cent
    usd_pct(usd, percent)               a percentage of a sum, to the cent
    usd_sub(a, b), usd_neg(a)           a - b, -a
    usd_cmp(a, b)                       -1, 0 or 1
    usd_share(part, whole)              part as a percentage of whole, or NULL
    usd_sum(usd)                        aggregate; NULL over zero rows

Every result is rounded half-up to the cent.
"""

from __future__ import annotations

import sqlite3
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
HOURLY_STEP = Decimal("0.0001")
ZERO = Decimal("0.00")


class MoneyError(ValueError):
    pass


def _decimal(value) -> Decimal:
    if isinstance(value, float):
        raise MoneyError(f"pass money as a string or Decimal, not a float: {value!r}")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise MoneyError(f"not a dollar amount: {value!r}") from None
    if not number.is_finite():
        raise MoneyError(f"not a dollar amount: {value!r}")
    return number


def usd(value) -> Decimal:
    """Round half-up to the cent."""
    rounded = _decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)
    return ZERO if rounded == 0 else rounded


def rate(value) -> Decimal:
    """An hourly price, four decimal places."""
    return _decimal(value).quantize(HOURLY_STEP, rounding=ROUND_HALF_UP)


def text(value) -> str:
    return format(usd(value), "f")


def rate_text(value) -> str:
    return format(rate(value), "f")


def record(row: sqlite3.Row | None) -> dict | None:
    """A row as a dict, with money, price and percent columns as Decimal."""
    if row is None:
        return None
    out = {}
    for key in row.keys():
        value = row[key]
        words = key.split("_")
        if value is not None and ("usd" in words or "percent" in words):
            value = Decimal(value)
        out[key] = value
    return out


def records(rows) -> list[dict]:
    return [record(row) for row in rows]


# -- SQL functions ------------------------------------------------------------


def _times(quantity, usd_each):
    if quantity is None or usd_each is None:
        return None
    return text(Decimal(quantity) * Decimal(usd_each))


def _hourly(seconds, usd_per_hour):
    if seconds is None or usd_per_hour is None:
        return None
    return text(Decimal(seconds) * Decimal(usd_per_hour) / 3600)


def blend(seconds_a, usd_per_hour_a, seconds_b, usd_per_hour_b) -> Decimal:
    """Seconds at one hourly price plus seconds at another, rounded once."""
    total = Decimal(seconds_a) * Decimal(usd_per_hour_a or 0)
    total += Decimal(seconds_b) * Decimal(usd_per_hour_b or 0)
    return usd(total / 3600)


def _blend(seconds_a, usd_per_hour_a, seconds_b, usd_per_hour_b):
    if seconds_a is None or seconds_b is None:
        return None
    if (seconds_a and usd_per_hour_a is None) or (seconds_b and usd_per_hour_b is None):
        return None
    return text(blend(seconds_a, usd_per_hour_a, seconds_b, usd_per_hour_b))


def _pct(value, percent):
    if value is None or percent is None:
        return None
    return text(Decimal(value) * Decimal(percent) / 100)


def _sub(a, b):
    if a is None or b is None:
        return None
    return text(Decimal(a) - Decimal(b))


def _neg(a):
    return None if a is None else text(-Decimal(a))


def _cmp(a, b):
    if a is None or b is None:
        return None
    return int(Decimal(a).compare(Decimal(b)))


def _share(part, whole):
    if part is None or whole is None or Decimal(whole) == 0:
        return None
    return text(Decimal(part) * 100 / Decimal(whole))


class _Sum:
    def __init__(self):
        self.total = Decimal(0)

    def step(self, value):
        if value is not None:
            self.total += Decimal(value)

    def finalize(self):
        return text(self.total)


def register(conn: sqlite3.Connection) -> None:
    """Install the usd_* SQL functions. Every query that uses them calls this first."""
    if getattr(conn, "usd_functions", False):
        return
    conn.create_function("usd_times", 2, _times, deterministic=True)
    conn.create_function("usd_hourly", 2, _hourly, deterministic=True)
    conn.create_function("usd_blend", 4, _blend, deterministic=True)
    conn.create_function("usd_pct", 2, _pct, deterministic=True)
    conn.create_function("usd_sub", 2, _sub, deterministic=True)
    conn.create_function("usd_neg", 1, _neg, deterministic=True)
    conn.create_function("usd_cmp", 2, _cmp, deterministic=True)
    conn.create_function("usd_share", 2, _share, deterministic=True)
    conn.create_aggregate("usd_sum", 1, _Sum)
    try:
        conn.usd_functions = True
    except AttributeError:
        pass
