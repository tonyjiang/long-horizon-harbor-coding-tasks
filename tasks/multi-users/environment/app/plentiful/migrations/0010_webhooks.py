"""Webhooks: where an account wants its evaluation events, and each delivery of one."""

STATEMENTS = [
    "ALTER TABLE accounts ADD COLUMN webhook_url TEXT",
    # One row per event per account. The request itself is built and signed
    # at each attempt; only its outcome is kept here.
    """
    CREATE TABLE webhook_deliveries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES accounts(id),
        event_id INTEGER NOT NULL REFERENCES events(id),
        event_name TEXT NOT NULL,
        url TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending', 'delivered', 'failed')),
        attempts INTEGER NOT NULL DEFAULT 0,
        next_attempt_at TEXT,
        last_error TEXT,
        created_at TEXT NOT NULL,
        delivered_at TEXT
    )
    """,
    "CREATE INDEX idx_webhook_deliveries_due ON webhook_deliveries (status, next_attempt_at)",
    "CREATE INDEX idx_webhook_deliveries_account ON webhook_deliveries (account_id, id)",
]


def up(conn):
    for statement in STATEMENTS:
        conn.execute(statement)


def down(conn):
    conn.execute("DROP TABLE IF EXISTS webhook_deliveries")
    conn.execute("ALTER TABLE accounts DROP COLUMN webhook_url")
