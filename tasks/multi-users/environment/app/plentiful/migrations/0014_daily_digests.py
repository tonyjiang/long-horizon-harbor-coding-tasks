"""The daily digest: one row per account and day a digest was queued for."""

STATEMENTS = [
    """
    CREATE TABLE daily_digests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES accounts(id),
        day TEXT NOT NULL,
        recipient TEXT NOT NULL,
        evaluations INTEGER NOT NULL,
        outbox_id INTEGER NOT NULL REFERENCES email_outbox(id),
        created_at TEXT NOT NULL,
        UNIQUE (account_id, day)
    )
    """,
    "CREATE INDEX idx_daily_digests_day ON daily_digests (day, id)",
]


def up(conn):
    for statement in STATEMENTS:
        conn.execute(statement)


def down(conn):
    conn.execute("DROP TABLE IF EXISTS daily_digests")
