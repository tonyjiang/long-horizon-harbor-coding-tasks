"""AWS bills as imported, and the reconciliation runs made against them."""

STATEMENTS = [
    """
    CREATE TABLE aws_bills (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        month TEXT NOT NULL UNIQUE,
        source TEXT NOT NULL DEFAULT '',
        sha256 TEXT NOT NULL,
        usage_lines INTEGER NOT NULL,
        fee_lines INTEGER NOT NULL,
        usage_usd TEXT NOT NULL,
        fees_usd TEXT NOT NULL,
        total_usd TEXT NOT NULL,
        imported_at TEXT NOT NULL
    )
    """,
    # line_type is 'Usage' (one EC2 instance) or 'CommitmentFee' (the reserved
    # hours of one instance type that nothing used). AWS states amounts to six
    # places; they are kept as given.
    """
    CREATE TABLE aws_bill_lines (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        bill_id INTEGER NOT NULL REFERENCES aws_bills(id),
        line_no INTEGER NOT NULL,
        line_type TEXT NOT NULL CHECK (line_type IN ('Usage', 'CommitmentFee')),
        aws_instance_id TEXT,
        instance_type TEXT NOT NULL,
        az TEXT,
        started_at TEXT NOT NULL,
        ended_at TEXT NOT NULL,
        billed_seconds INTEGER NOT NULL,
        rate_usd_per_hour TEXT NOT NULL,
        amount_usd TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_aws_bill_lines_bill ON aws_bill_lines (bill_id, line_no)",
    "CREATE INDEX idx_aws_bill_lines_instance ON aws_bill_lines (aws_instance_id)",
    """
    CREATE TABLE reconciliation_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        bill_id INTEGER NOT NULL REFERENCES aws_bills(id),
        month TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('reconciled', 'discrepancies')),
        matched INTEGER NOT NULL,
        missing_on_ours INTEGER NOT NULL,
        missing_on_theirs INTEGER NOT NULL,
        drifted INTEGER NOT NULL,
        billed_usd TEXT NOT NULL,
        booked_usd TEXT NOT NULL,
        difference_usd TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_reconciliation_runs_month ON reconciliation_runs (month, id)",
    # kind is 'instance' or 'commitment'. billed is AWS's figure, expected is
    # ours; either is NULL when that side has no such line.
    """
    CREATE TABLE reconciliation_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id INTEGER NOT NULL REFERENCES reconciliation_runs(id),
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        aws_instance_id TEXT,
        job_id INTEGER,
        instance_type TEXT NOT NULL,
        billed_seconds INTEGER,
        expected_seconds INTEGER,
        billed_usd TEXT,
        expected_usd TEXT,
        difference_usd TEXT
    )
    """,
    "CREATE INDEX idx_reconciliation_items_run ON reconciliation_items (run_id, status)",
]

TABLES = ["reconciliation_items", "reconciliation_runs", "aws_bill_lines", "aws_bills"]


def up(conn):
    for statement in STATEMENTS:
        conn.execute(statement)


def down(conn):
    for table in TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
