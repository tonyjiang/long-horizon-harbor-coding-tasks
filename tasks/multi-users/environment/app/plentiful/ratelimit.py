"""Rate limits on ordering: a token bucket per API key.

Ordering an evaluation and asking for a quote each take a token from the
bucket of the API key that made the request. A bucket holds at most
``burst`` tokens and refills at ``requests_per_minute`` a minute, both set by
the account's contract tier in ``rate_limit_tiers``. A key that finds its
bucket empty is told how many seconds to wait (the API answers 429 with
``Retry-After``). Time is the app's clock, so a pinned clock does not refill.

A key's first request finds its bucket full. Buckets are keyed by the
SHA-256 of the API key and are not tied to the account row.
"""

from __future__ import annotations

import hashlib
import math

from . import clock
from .db import transaction


class RateLimitError(ValueError):
    pass


class TierNotFound(LookupError):
    pass


def key_hash(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def tiers(conn) -> list[dict]:
    rows = conn.execute("SELECT * FROM rate_limit_tiers ORDER BY requests_per_minute, tier")
    return [dict(row) for row in rows]


def tier(conn, name: str) -> dict:
    row = conn.execute("SELECT * FROM rate_limit_tiers WHERE tier = ?", (name,)).fetchone()
    if row is None:
        raise TierNotFound(f"no tier called {name!r}")
    return dict(row)


def set_tier_limits(conn, name: str, requests_per_minute: int, burst: int) -> dict:
    """Create a tier or change its limits. Buckets already part-empty keep their tokens."""
    if requests_per_minute < 1 or burst < 1:
        raise RateLimitError("requests_per_minute and burst must be at least 1")
    with transaction(conn):
        conn.execute(
            "INSERT INTO rate_limit_tiers (tier, requests_per_minute, burst, updated_at)"
            " VALUES (?, ?, ?, ?) ON CONFLICT (tier) DO UPDATE SET"
            " requests_per_minute = excluded.requests_per_minute, burst = excluded.burst,"
            " updated_at = excluded.updated_at",
            (name, requests_per_minute, burst, clock.now_iso()),
        )
    return tier(conn, name)


def take(conn, api_key: str, tier_name: str) -> int | None:
    """Take a token for one request. Returns ``None``, or the seconds to wait if none is left."""
    limits = tier(conn, tier_name)
    rate = limits["requests_per_minute"] / 60
    now = clock.now_iso()
    digest = key_hash(api_key)
    with transaction(conn):
        row = conn.execute(
            "SELECT tokens, refilled_at FROM api_rate_buckets WHERE api_key_sha256 = ?",
            (digest,),
        ).fetchone()
        if row is None:
            tokens = float(limits["burst"])
        else:
            elapsed = max(0, clock.seconds_between(row["refilled_at"], now))
            tokens = min(float(limits["burst"]), row["tokens"] + elapsed * rate)
        wait = None
        if tokens >= 1:
            tokens -= 1
        else:
            wait = max(1, math.ceil((1 - tokens) / rate))
        conn.execute(
            "INSERT INTO api_rate_buckets (api_key_sha256, tokens, refilled_at) VALUES (?, ?, ?)"
            " ON CONFLICT (api_key_sha256) DO UPDATE SET tokens = excluded.tokens,"
            " refilled_at = excluded.refilled_at",
            (digest, tokens, now),
        )
    return wait
