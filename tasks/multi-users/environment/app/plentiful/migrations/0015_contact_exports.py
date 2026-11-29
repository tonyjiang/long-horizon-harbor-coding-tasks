"""A record of each contacts file handed to the CRM."""

STATEMENTS = [
    """
    CREATE TABLE contact_exports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        month TEXT NOT NULL,
        format TEXT NOT NULL,
        accounts INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        exported_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_contact_exports_month ON contact_exports (month, id)",
]


def up(conn):
    for statement in STATEMENTS:
        conn.execute(statement)


def down(conn):
    conn.execute("DROP TABLE IF EXISTS contact_exports")
