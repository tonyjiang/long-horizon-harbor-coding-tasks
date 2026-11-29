"""A record of each journal handed to accounting."""

STATEMENTS = [
    """
    CREATE TABLE journal_exports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        month TEXT NOT NULL,
        format TEXT NOT NULL,
        lines INTEGER NOT NULL,
        debit_usd TEXT NOT NULL,
        credit_usd TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        exported_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_journal_exports_month ON journal_exports (month, id)",
]


def up(conn):
    for statement in STATEMENTS:
        conn.execute(statement)


def down(conn):
    conn.execute("DROP TABLE IF EXISTS journal_exports")
