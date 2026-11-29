"""The monthly AWS spend budget, and the forecast alerts already sent for it."""

STATEMENTS = [
    # month is 'YYYY-MM'. A month with no row of its own uses the latest
    # earlier one.
    """
    CREATE TABLE aws_budgets (
        month TEXT PRIMARY KEY,
        budget_usd TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL
    )
    """,
    # One row per threshold crossed in a month; the UNIQUE is what makes an
    # alert go out once.
    """
    CREATE TABLE aws_budget_alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        month TEXT NOT NULL,
        threshold_percent INTEGER NOT NULL,
        budget_usd TEXT NOT NULL,
        spent_usd TEXT NOT NULL,
        forecast_usd TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (month, threshold_percent)
    )
    """,
]

TABLES = ["aws_budget_alerts", "aws_budgets"]


def up(conn):
    for statement in STATEMENTS:
        conn.execute(statement)


def down(conn):
    for table in TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
