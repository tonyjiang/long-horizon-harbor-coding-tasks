"""Where each account has read its event feed up to."""


def up(conn):
    # The id of the last event the account has acknowledged; 0 is none yet.
    conn.execute("ALTER TABLE accounts ADD COLUMN events_cursor INTEGER NOT NULL DEFAULT 0")


def down(conn):
    conn.execute("ALTER TABLE accounts DROP COLUMN events_cursor")
