"""Zone health: instance losses per availability zone, read from the event log."""

STATEMENTS = [
    "CREATE INDEX idx_job_instances_launched ON job_instances (launched_at)",
    # An instance is lost when the scheduler finds EC2 has taken it away. The
    # event carries only the instance id; the zone comes from job_instances.
    """
    CREATE VIEW zone_instance_losses AS
    SELECT e.id AS event_id,
           e.created_at AS lost_at,
           i.aws_instance_id,
           i.instance_type,
           i.az,
           i.job_id
      FROM events e
      JOIN job_instances i
        ON i.aws_instance_id = json_extract(e.payload, '$.instance_id')
     WHERE e.name = 'aws.instance.lost'
    """,
]


def up(conn):
    for statement in STATEMENTS:
        conn.execute(statement)


def down(conn):
    conn.execute("DROP VIEW IF EXISTS zone_instance_losses")
    conn.execute("DROP INDEX IF EXISTS idx_job_instances_launched")
