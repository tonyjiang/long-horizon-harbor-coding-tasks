"""API tables: idempotency keys for evaluation submission and the request log."""

STATEMENTS = [
    """
    CREATE TABLE api_idempotency_keys (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES accounts(id),
        key TEXT NOT NULL,
        request_hash TEXT NOT NULL,
        evaluation_id INTEGER NOT NULL REFERENCES evaluations(id),
        created_at TEXT NOT NULL,
        UNIQUE (account_id, key)
    )
    """,
    """
    CREATE TABLE api_request_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        method TEXT NOT NULL,
        path TEXT NOT NULL,
        account_id INTEGER,
        actor TEXT NOT NULL,
        status INTEGER NOT NULL,
        duration_ms INTEGER NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_api_request_log_account ON api_request_log (account_id, id)",
    "CREATE INDEX idx_api_request_log_created ON api_request_log (created_at)",
]

TABLES = ["api_request_log", "api_idempotency_keys"]


def up(conn):
    for statement in STATEMENTS:
        conn.execute(statement)


def down(conn):
    for table in TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
