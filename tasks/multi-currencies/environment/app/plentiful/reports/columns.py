"""Column types and the operations a definition can compute a column with.

Both are looked up by the strings used in the YAML. Hours, money, percentages
and plain numbers are ``Decimal`` with two places, rounded half-up.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

TWO_PLACES = Decimal("0.01")


def decimal(value) -> Decimal:
    return Decimal(str(value)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


# "zero" is what a SQL NULL becomes; types without one keep None. Only the
# additive types may appear in a totals row.
TYPES = {
    "text": {"coerce": str},
    "int": {"coerce": int, "zero": 0, "additive": True},
    "seconds": {"coerce": int, "zero": 0, "additive": True},
    "hours": {"coerce": decimal, "zero": Decimal("0.00"), "additive": True},
    "usd": {"coerce": decimal, "zero": Decimal("0.00"), "additive": True},
    "percent": {"coerce": decimal},
    "number": {"coerce": decimal},
}

NUMERIC = tuple(name for name in TYPES if name != "text")
ADDITIVE = tuple(name for name, spec in TYPES.items() if spec.get("additive"))


def coerce(type_name: str, value, null_is_zero: bool = False):
    spec = TYPES[type_name]
    if value is None:
        return spec.get("zero") if null_is_zero else None
    return spec["coerce"](value)


def _percent(a, b):
    return Decimal(a) * 100 / Decimal(b) if b else None


# "share" is a percentage of the column's own total; the engine passes the
# total as the second argument.
OPS = {
    "hours": {"arity": 1, "fn": lambda seconds: Decimal(seconds) / 3600},
    "percent": {"arity": 2, "fn": _percent},
    "share": {"arity": 1, "fn": _percent, "of_total": True},
    "sub": {"arity": 2, "fn": lambda a, b: Decimal(a) - Decimal(b)},
}


def apply(op: str, values: list):
    """Run an op. Any missing input makes the result missing."""
    if any(value is None for value in values):
        return None
    return OPS[op]["fn"](*values)
