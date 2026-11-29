from datetime import datetime, timezone

import pytest

from plentiful import accounts, clock, db, events, migrate, quota
from plentiful.providers import aws as aws_mod

START = datetime(2026, 3, 2, 9, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PLENTIFUL_VAR_DIR", str(tmp_path))
    for name in ("PLENTIFUL_DB", "PLENTIFUL_AWS_STATE", "PLENTIFUL_AWS_REGION"):
        monkeypatch.delenv(name, raising=False)
    clock.freeze(START)
    saved = {name: list(handlers) for name, handlers in events._handlers.items()}
    yield
    events._handlers.clear()
    events._handlers.update(saved)
    clock.unfreeze()


@pytest.fixture
def conn():
    connection = db.connect()
    migrate.upgrade(connection)
    yield connection
    connection.close()


@pytest.fixture
def aws():
    return aws_mod.get_client()


@pytest.fixture
def account(conn):
    return accounts.create(conn, "Acme Robotics", "ops@acme.test")


@pytest.fixture
def fleet(conn):
    quota.set_quota(conn, "a10g", 8)
    quota.set_quota(conn, "l4", 4)
    quota.set_quota(conn, "h100", 2)
