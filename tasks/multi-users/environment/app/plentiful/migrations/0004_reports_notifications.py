"""The email outbox, and the calendar table that day-by-day reports join against."""

from datetime import date, timedelta

STATEMENTS = [
    # account_id, job_id and evaluation_id say what the email is about; any may be NULL.
    """
    CREATE TABLE email_outbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        recipient TEXT NOT NULL,
        subject TEXT NOT NULL,
        body TEXT NOT NULL,
        event_name TEXT NOT NULL,
        account_id INTEGER REFERENCES accounts(id),
        job_id INTEGER REFERENCES jobs(id),
        evaluation_id INTEGER REFERENCES evaluations(id),
        created_at TEXT NOT NULL,
        sent_at TEXT
    )
    """,
    "CREATE INDEX idx_email_outbox_pending ON email_outbox (sent_at, id)",
    "CREATE INDEX idx_email_outbox_event ON email_outbox (event_name, created_at)",
    # One row per UTC day. next_day saves every report from doing date arithmetic.
    """
    CREATE TABLE calendar_days (
        day TEXT PRIMARY KEY,
        next_day TEXT NOT NULL,
        month TEXT NOT NULL
    )
    """,
]

FIRST_DAY = date(2025, 1, 1)
LAST_DAY = date(2030, 12, 31)

TABLES = ["calendar_days", "email_outbox"]


def up(conn):
    for statement in STATEMENTS:
        conn.execute(statement)
    days = []
    day = FIRST_DAY
    while day <= LAST_DAY:
        following = day + timedelta(days=1)
        days.append((day.isoformat(), following.isoformat(), day.isoformat()[:7]))
        day = following
    conn.executemany("INSERT INTO calendar_days (day, next_day, month) VALUES (?, ?, ?)", days)


def down(conn):
    for table in TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
