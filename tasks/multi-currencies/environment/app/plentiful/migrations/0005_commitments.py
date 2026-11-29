"""EC2 reserved capacity: commitments, and what each job cost drew from them.

``job_costs`` gains the reserved part of a job's instance-seconds. The cost
views are rebuilt to carry it. ``expected_job_costs`` works a job's reserved
seconds out again from usage alone, in SQL, so that reports can check the
stored figures; it must stay in step with ``costs.job_costs``.
"""

ATTRIBUTED_BEFORE = """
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
"""

ATTRIBUTED = ATTRIBUTED_BEFORE.replace(
    "c.aws_cost_usd\n",
    "c.aws_cost_usd,\n"
    "           c.aws_reserved_seconds,\n"
    "           c.aws_reserved_usd_per_hour,\n"
    "           c.aws_effective_usd_per_hour,\n"
    "           c.aws_commitment_id\n",
)

STATEMENTS = [
    # Reserved instance-hours per calendar month for one EC2 instance type.
    # start_month and end_month are 'YYYY-MM', both inclusive. At most one
    # commitment covers an instance type in any month.
    """
    CREATE TABLE aws_commitments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        instance_type TEXT NOT NULL,
        hours_per_month INTEGER NOT NULL CHECK (hours_per_month > 0),
        usd_per_hour TEXT NOT NULL,
        start_month TEXT NOT NULL,
        end_month TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        CHECK (start_month <= end_month)
    )
    """,
    "CREATE INDEX idx_aws_commitments_type ON aws_commitments (instance_type, start_month)",
    # No foreign key on the commitment: SQLite cannot drop such a column again.
    "ALTER TABLE job_costs ADD COLUMN aws_reserved_seconds INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE job_costs ADD COLUMN aws_reserved_usd_per_hour TEXT",
    "ALTER TABLE job_costs ADD COLUMN aws_effective_usd_per_hour TEXT",
    "ALTER TABLE job_costs ADD COLUMN aws_commitment_id INTEGER",
    "UPDATE job_costs SET aws_effective_usd_per_hour = aws_usd_per_hour",
    "CREATE INDEX idx_job_costs_commitment ON job_costs (aws_commitment_id)",
    "DROP VIEW attributed_job_costs",
    ATTRIBUTED,
    # One row per commitment per month it covers, with the reserved seconds
    # that month's job costs drew from it.
    """
    CREATE VIEW aws_commitment_months AS
    SELECT k.id AS commitment_id,
           k.instance_type,
           m.month,
           k.hours_per_month,
           k.usd_per_hour,
           k.hours_per_month * 3600 AS reserved_seconds,
           COALESCE((SELECT SUM(c.aws_reserved_seconds)
                       FROM job_costs c
                       JOIN usage_records u ON u.id = c.usage_record_id
                      WHERE c.aws_commitment_id = k.id
                        AND substr(u.ended_at, 1, 7) = m.month), 0) AS used_seconds
      FROM aws_commitments k
      JOIN (SELECT DISTINCT month FROM calendar_days) m
        ON m.month BETWEEN k.start_month AND k.end_month
    """,
    # FIXME(dk): this view knows nothing of PLENTIFUL_LEGACY_COSTING or
    # PLENTIFUL_COST_RATE_SOURCES. With either set, job_cost_audit reports
    # every reserved job as a mismatch.
    # The costing rule a second time, from usage alone: 60-second minimum per
    # instance, the on-demand price at the job's start, and the month's
    # reservation drawn down in job start order. Usage with no price on file
    # is left out, as it is from job_costs.
    """
    CREATE VIEW expected_job_costs AS
    WITH priced AS (
        SELECT u.id AS usage_record_id, u.job_id, u.instance_type, u.started_at,
               substr(u.ended_at, 1, 7) AS month,
               u.gpu_count * MAX(u.gpu_seconds / u.gpu_count, 60) AS aws_instance_seconds,
               (SELECT p.usd_per_hour FROM aws_instance_prices p
                 WHERE p.instance_type = u.instance_type
                   AND p.effective_from <= u.started_at
                 ORDER BY p.effective_from DESC LIMIT 1) AS aws_usd_per_hour
          FROM usage_records u
    ),
    ranked AS (
        SELECT n.*,
               k.id AS aws_commitment_id,
               k.usd_per_hour AS aws_reserved_usd_per_hour,
               COALESCE(k.hours_per_month, 0) * 3600 AS committed_seconds,
               COALESCE(SUM(n.aws_instance_seconds) OVER (
                   PARTITION BY n.month, n.instance_type
                   ORDER BY n.started_at, n.job_id
                   ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
               ), 0) AS seconds_before
          FROM priced n
          LEFT JOIN aws_commitments k
            ON k.instance_type = n.instance_type
           AND n.month BETWEEN k.start_month AND k.end_month
         WHERE n.aws_usd_per_hour IS NOT NULL
    )
    SELECT usage_record_id, job_id, month, instance_type, started_at,
           aws_instance_seconds, aws_usd_per_hour,
           MAX(0, MIN(aws_instance_seconds, committed_seconds - seconds_before))
               AS aws_reserved_seconds,
           aws_reserved_usd_per_hour,
           CASE WHEN committed_seconds > seconds_before THEN aws_commitment_id END
               AS aws_commitment_id
      FROM ranked
    """,
]

COLUMNS = [
    "aws_commitment_id",
    "aws_effective_usd_per_hour",
    "aws_reserved_usd_per_hour",
    "aws_reserved_seconds",
]


def up(conn):
    for statement in STATEMENTS:
        conn.execute(statement)


def down(conn):
    for view in ("expected_job_costs", "aws_commitment_months", "attributed_job_costs"):
        conn.execute(f"DROP VIEW IF EXISTS {view}")
    conn.execute("DROP INDEX IF EXISTS idx_job_costs_commitment")
    for column in COLUMNS:
        conn.execute(f"ALTER TABLE job_costs DROP COLUMN {column}")
    conn.execute("DROP TABLE IF EXISTS aws_commitments")
    conn.execute(ATTRIBUTED_BEFORE)
