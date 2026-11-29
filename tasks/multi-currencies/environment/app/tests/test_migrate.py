from plentiful import db, migrate


def test_upgrade_applies_everything_once():
    conn = db.connect()
    ran = migrate.upgrade(conn)
    assert ran and ran[0] == "0001"
    assert migrate.pending(conn) == []
    assert migrate.upgrade(conn) == []
    assert db.table_exists(conn, "jobs")


def test_downgrade_reverts_newest_first():
    conn = db.connect()
    ran = migrate.upgrade(conn)
    reverted = migrate.downgrade(conn, steps=len(ran))
    assert reverted == list(reversed(ran))
    assert migrate.current(conn) is None
    assert not db.table_exists(conn, "jobs")


def test_upgrade_to_target_stops_there():
    conn = db.connect()
    assert migrate.upgrade(conn, target="0001") == ["0001"]
    assert migrate.current(conn) == "0001"


def test_failed_migration_rolls_back(monkeypatch):
    conn = db.connect()
    first = migrate.discover()[0]

    def broken(connection):
        connection.execute("CREATE TABLE half_done (id INTEGER)")
        raise RuntimeError("boom")

    monkeypatch.setattr(first.module, "up", broken)
    try:
        migrate.upgrade(conn)
    except RuntimeError:
        pass
    assert not db.table_exists(conn, "half_done")
    assert migrate.applied(conn) == []
