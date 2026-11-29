"""Rate limits: a contract tier per account, the limits of each tier, and the
token bucket of each API key.

The tiers are configuration, kept in the database so that operations can
change a limit without a release. Every account starts on ``standard``.
"""

STATEMENTS = [
    "ALTER TABLE accounts ADD COLUMN tier TEXT NOT NULL DEFAULT 'standard'",
    """
    CREATE TABLE rate_limit_tiers (
        tier TEXT PRIMARY KEY,
        requests_per_minute INTEGER NOT NULL CHECK (requests_per_minute > 0),
        burst INTEGER NOT NULL CHECK (burst > 0),
        updated_at TEXT NOT NULL
    )
    """,
    # tokens is fractional: a bucket refills by requests_per_minute / 60 a second.
    """
    CREATE TABLE api_rate_buckets (
        api_key_sha256 TEXT PRIMARY KEY,
        tokens REAL NOT NULL,
        refilled_at TEXT NOT NULL
    )
    """,
]

# (tier, requests a minute, burst) as agreed with sales in October 2025.
TIERS = (
    ("standard", 60, 120),
    ("growth", 120, 240),
    ("enterprise", 300, 600),
)


def up(conn):
    for statement in STATEMENTS:
        conn.execute(statement)
    conn.executemany(
        "INSERT INTO rate_limit_tiers (tier, requests_per_minute, burst, updated_at)"
        " VALUES (?, ?, ?, '2025-10-01T00:00:00Z')",
        TIERS,
    )


def down(conn):
    conn.execute("DROP TABLE IF EXISTS api_rate_buckets")
    conn.execute("DROP TABLE IF EXISTS rate_limit_tiers")
    conn.execute("ALTER TABLE accounts DROP COLUMN tier")
