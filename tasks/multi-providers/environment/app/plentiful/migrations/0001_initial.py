"""Accounts, evaluation suites, evaluations, GPU quota, jobs, usage, events."""

STATEMENTS = [
    """
    CREATE TABLE accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        owner_email TEXT NOT NULL,
        api_key TEXT NOT NULL UNIQUE,
        status TEXT NOT NULL DEFAULT 'active',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE eval_suites (
        slug TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        gpu_type TEXT NOT NULL,
        gpus_per_shard INTEGER NOT NULL CHECK (gpus_per_shard > 0),
        trials_per_shard INTEGER NOT NULL CHECK (trials_per_shard > 0),
        shard_runtime_s INTEGER NOT NULL CHECK (shard_runtime_s > 0),
        active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE evaluations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES accounts(id),
        suite_slug TEXT NOT NULL REFERENCES eval_suites(slug),
        model_name TEXT NOT NULL,
        trials_requested INTEGER NOT NULL CHECK (trials_requested > 0),
        priority INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'queued',
        trials_completed INTEGER NOT NULL DEFAULT 0,
        trials_passed INTEGER NOT NULL DEFAULT 0,
        submitted_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT
    )
    """,
    "CREATE INDEX idx_evaluations_account ON evaluations (account_id, id)",
    "CREATE INDEX idx_evaluations_status ON evaluations (status)",
    """
    CREATE TABLE evaluation_shards (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        evaluation_id INTEGER NOT NULL REFERENCES evaluations(id),
        shard_index INTEGER NOT NULL,
        trials INTEGER NOT NULL CHECK (trials > 0),
        status TEXT NOT NULL DEFAULT 'pending',
        attempts INTEGER NOT NULL DEFAULT 1,
        trials_completed INTEGER NOT NULL DEFAULT 0,
        trials_passed INTEGER NOT NULL DEFAULT 0,
        failure_reason TEXT,
        finished_at TEXT,
        UNIQUE (evaluation_id, shard_index)
    )
    """,
    """
    CREATE TABLE gpu_quota (
        gpu_type TEXT PRIMARY KEY,
        quota INTEGER NOT NULL CHECK (quota >= 0),
        in_use INTEGER NOT NULL DEFAULT 0 CHECK (in_use >= 0),
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES accounts(id),
        name TEXT NOT NULL,
        gpu_type TEXT NOT NULL,
        gpu_count INTEGER NOT NULL CHECK (gpu_count > 0),
        status TEXT NOT NULL DEFAULT 'pending',
        priority INTEGER NOT NULL DEFAULT 0,
        max_runtime_s INTEGER NOT NULL,
        submitted_at TEXT NOT NULL,
        started_at TEXT,
        ended_at TEXT,
        failure_reason TEXT,
        start_attempts INTEGER NOT NULL DEFAULT 0,
        last_error TEXT,
        aws_region TEXT,
        aws_az TEXT,
        evaluation_id INTEGER REFERENCES evaluations(id),
        shard_id INTEGER REFERENCES evaluation_shards(id)
    )
    """,
    "CREATE INDEX idx_jobs_status ON jobs (status, priority DESC, submitted_at)",
    "CREATE INDEX idx_jobs_account ON jobs (account_id)",
    "CREATE INDEX idx_jobs_shard ON jobs (shard_id, id)",
    """
    CREATE TABLE job_instances (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER NOT NULL REFERENCES jobs(id),
        aws_instance_id TEXT NOT NULL UNIQUE,
        instance_type TEXT NOT NULL,
        az TEXT NOT NULL,
        launched_at TEXT NOT NULL,
        terminated_at TEXT
    )
    """,
    "CREATE INDEX idx_job_instances_job ON job_instances (job_id)",
    """
    CREATE TABLE usage_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER NOT NULL UNIQUE REFERENCES jobs(id),
        account_id INTEGER NOT NULL REFERENCES accounts(id),
        gpu_type TEXT NOT NULL,
        gpu_count INTEGER NOT NULL,
        instance_type TEXT NOT NULL,
        started_at TEXT NOT NULL,
        ended_at TEXT NOT NULL,
        gpu_seconds INTEGER NOT NULL
    )
    """,
    "CREATE INDEX idx_usage_account ON usage_records (account_id, ended_at)",
    """
    CREATE TABLE events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_events_name ON events (name, id)",
]

TABLES = [
    "events",
    "usage_records",
    "job_instances",
    "jobs",
    "evaluation_shards",
    "evaluations",
    "eval_suites",
    "gpu_quota",
    "accounts",
]


def up(conn):
    for statement in STATEMENTS:
        conn.execute(statement)


def down(conn):
    for table in TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
