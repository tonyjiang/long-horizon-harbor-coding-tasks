"""Money. Two sides that never share a table:

Revenue: suite prices, trial charges, discount tiers, credits and invoices.
Cost:    the AWS on-demand price sheet and the cost of every job that ran.

Money is TEXT with two decimal places, hourly prices TEXT with four. Nothing
in these tables is ever a float.
"""

from plentiful import clock

REVENUE = [
    """
    CREATE TABLE suite_prices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        suite_slug TEXT NOT NULL REFERENCES eval_suites(slug),
        usd_per_trial TEXT NOT NULL,
        effective_from TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (suite_slug, effective_from)
    )
    """,
    """
    CREATE TABLE discount_tiers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        min_subtotal_usd TEXT NOT NULL UNIQUE,
        percent TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE invoices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES accounts(id),
        number TEXT UNIQUE,
        period_start TEXT NOT NULL,
        period_end TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft'
            CHECK (status IN ('draft', 'issued', 'paid', 'void')),
        bill_to_name TEXT NOT NULL,
        bill_to_email TEXT NOT NULL,
        trials INTEGER NOT NULL DEFAULT 0,
        discount_percent TEXT NOT NULL DEFAULT '0.00',
        subtotal_usd TEXT NOT NULL DEFAULT '0.00',
        discount_usd TEXT NOT NULL DEFAULT '0.00',
        credit_applied_usd TEXT NOT NULL DEFAULT '0.00',
        total_usd TEXT NOT NULL DEFAULT '0.00',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        issued_at TEXT,
        due_at TEXT,
        paid_at TEXT,
        payment_reference TEXT,
        voided_at TEXT,
        void_reason TEXT
    )
    """,
    # One live invoice per account per month. Void invoices do not count.
    """
    CREATE UNIQUE INDEX idx_invoices_live ON invoices (account_id, period_start)
        WHERE status != 'void'
    """,
    "CREATE INDEX idx_invoices_status ON invoices (status, due_at)",
    # line_usd is negative on discount and credit lines.
    """
    CREATE TABLE invoice_lines (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        invoice_id INTEGER NOT NULL REFERENCES invoices(id),
        position INTEGER NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('trials', 'discount', 'credit')),
        suite_slug TEXT REFERENCES eval_suites(slug),
        description TEXT NOT NULL,
        evaluations INTEGER,
        trials INTEGER,
        line_usd TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_invoice_lines_invoice ON invoice_lines (invoice_id, position)",
    # One charge per delivered shard, however many jobs the shard took.
    # shard_id is unique and invoice_id is a single column, so a shard can be
    # charged once and sit on at most one invoice at a time.
    """
    CREATE TABLE trial_charges (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        shard_id INTEGER NOT NULL UNIQUE REFERENCES evaluation_shards(id),
        trials INTEGER NOT NULL CHECK (trials > 0),
        suite_price_id INTEGER NOT NULL REFERENCES suite_prices(id),
        usd_per_trial TEXT NOT NULL,
        charge_usd TEXT NOT NULL,
        invoice_id INTEGER REFERENCES invoices(id),
        charged_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_trial_charges_invoice ON trial_charges (invoice_id)",
    """
    CREATE TABLE credit_grants (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES accounts(id),
        kind TEXT NOT NULL CHECK (kind IN ('prepaid', 'promotional')),
        credit_usd TEXT NOT NULL,
        expires_at TEXT,
        note TEXT NOT NULL DEFAULT '',
        granted_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_credit_grants_account ON credit_grants (account_id)",
    # Signed: a grant or a return is positive, consumption negative.
    """
    CREATE TABLE credit_ledger (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES accounts(id),
        grant_id INTEGER NOT NULL REFERENCES credit_grants(id),
        invoice_id INTEGER REFERENCES invoices(id),
        entry TEXT NOT NULL CHECK (entry IN ('grant', 'consume', 'return')),
        credit_usd TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_credit_ledger_grant ON credit_ledger (grant_id)",
    "CREATE INDEX idx_credit_ledger_invoice ON credit_ledger (invoice_id)",
]

COST = [
    """
    CREATE TABLE aws_instance_prices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        instance_type TEXT NOT NULL,
        usd_per_hour TEXT NOT NULL,
        effective_from TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (instance_type, effective_from)
    )
    """,
    # One row per usage record: every job that ran, whatever became of it.
    """
    CREATE TABLE job_costs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        usage_record_id INTEGER NOT NULL UNIQUE REFERENCES usage_records(id),
        aws_instance_seconds INTEGER NOT NULL,
        aws_price_id INTEGER NOT NULL REFERENCES aws_instance_prices(id),
        aws_usd_per_hour TEXT NOT NULL,
        aws_cost_usd TEXT NOT NULL,
        costed_at TEXT NOT NULL
    )
    """,
    # Each job cost with what it was spent on. A job with no evaluation is
    # overhead; a job whose shard it did not deliver is wasted. account_id and
    # suite_slug are the evaluation's and are NULL for overhead.
    """
    CREATE VIEW attributed_job_costs AS
    SELECT c.id AS job_cost_id,
           u.job_id,
           substr(u.ended_at, 1, 7) AS month,
           u.started_at,
           u.ended_at,
           u.instance_type,
           j.evaluation_id,
           j.shard_id,
           e.account_id,
           e.suite_slug,
           CASE WHEN j.evaluation_id IS NULL THEN 'overhead'
                WHEN j.status = 'succeeded' AND s.status = 'succeeded' THEN 'delivered'
                ELSE 'wasted'
           END AS outcome,
           COALESCE(j.failure_reason, j.status) AS job_ending,
           c.aws_instance_seconds,
           c.aws_usd_per_hour,
           c.aws_cost_usd
      FROM job_costs c
      JOIN usage_records u ON u.id = c.usage_record_id
      JOIN jobs j ON j.id = u.job_id
      LEFT JOIN evaluations e ON e.id = j.evaluation_id
      LEFT JOIN evaluation_shards s ON s.id = j.shard_id
    """,
]

# Launch pricing: 5% off a month of $10,000 or more, 10% off $50,000 or more.
DEFAULT_TIERS = [("0.00", "0.00"), ("10000.00", "5.00"), ("50000.00", "10.00")]

TABLES = [
    "job_costs",
    "aws_instance_prices",
    "credit_ledger",
    "credit_grants",
    "trial_charges",
    "invoice_lines",
    "invoices",
    "discount_tiers",
    "suite_prices",
]


def up(conn):
    for statement in REVENUE + COST:
        conn.execute(statement)
    conn.executemany(
        "INSERT INTO discount_tiers (min_subtotal_usd, percent, updated_at) VALUES (?, ?, ?)",
        [(subtotal, percent, clock.now_iso()) for subtotal, percent in DEFAULT_TIERS],
    )


def down(conn):
    conn.execute("DROP VIEW IF EXISTS attributed_job_costs")
    for table in TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
