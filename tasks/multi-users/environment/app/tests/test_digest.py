"""The daily digest: one email per account owner and day, about what finished that day."""

import json
from datetime import date

import pytest
from click.testing import CliRunner

from plentiful import accounts, cli, clock, db, digest, migrate, notifications

from api_support import (  # noqa: F401
    ADMIN,
    client,
    error_code,
    order,
    other,
    report,
    shard_jobs,
    suite,
    tick,
)
from billing_helpers import at

DAY = date(2026, 3, 2)


@pytest.fixture(autouse=True)
def registered():
    notifications.register()


def finish(client, evaluation_id, passed=4):
    tick(client)
    for job_id in shard_jobs(client, evaluation_id):
        report(client, job_id, passed)


@pytest.fixture
def monday(client, account, other, suite):
    """On 2 March Acme finishes two evaluations and cancels a third; Globex finishes one.
    Acme's fourth is still running at midnight."""
    first = order(client, account, trials=10)
    finish(client, first["id"])
    clock.advance(hours=1)
    second = order(client, account, trials=20)
    finish(client, second["id"], passed=7)
    cancelled = order(client, account, trials=10)
    client.post(f"/v1/admin/evaluations/{cancelled['id']}/cancel", headers=ADMIN)
    theirs = order(client, other, trials=10)
    finish(client, theirs["id"])
    order(client, account, trials=10)
    tick(client)
    clock.freeze(at("2026-03-03 07:00:00"))
    return {"first": first, "second": second, "cancelled": cancelled, "theirs": theirs}


def digests(conn):
    return [e for e in notifications.outbox(conn) if e["event_name"] == digest.EVENT_NAME]


def test_one_digest_per_account_for_yesterday(conn, account, other, monday):
    sent = digest.send(conn)
    assert [(d["account_id"], d["day"], d["evaluations"]) for d in sent] == [
        (account.id, "2026-03-02", 3),
        (other.id, "2026-03-02", 1),
    ]
    emails = digests(conn)
    assert [e["recipient"] for e in emails] == ["ops@acme.test", "it@globex.test"]
    assert [d["outbox_id"] for d in sent] == [e["id"] for e in emails]
    assert emails[0]["subject"] == "Your Plentiful evaluations on 2 March 2026"
    first, second, cancelled = monday["first"], monday["second"], monday["cancelled"]
    assert emails[0]["body"] == "\n".join([
        "Hello Acme Robotics,",
        "",
        "3 evaluations finished on 2 March 2026:",
        "",
        f"  Evaluation {first['id']} (Long-horizon SWE), acme-coder-v3: completed,"
        " 10 of 10 trials completed, 4 passed.",
        f"  Evaluation {second['id']} (Long-horizon SWE), acme-coder-v3: completed,"
        " 20 of 20 trials completed, 14 passed.",
        f"  Evaluation {cancelled['id']} (Long-horizon SWE), acme-coder-v3: cancelled,"
        " 0 of 10 trials completed, 0 passed.",
        "",
        "You pay only for completed trials.",
        "",
        "Plentiful.ai",
    ])


def test_a_day_is_digested_once(conn, monday):
    assert len(digest.send(conn)) == 2
    assert digest.send(conn) == []
    assert digest.send(conn, DAY) == []
    assert len(digests(conn)) == 2


def test_a_quiet_day_sends_nothing(conn, monday):
    clock.freeze(at("2026-03-05 07:00:00"))
    assert digest.send(conn) == []


def test_today_cannot_be_digested(conn, monday):
    with pytest.raises(digest.DigestError, match="not over yet"):
        digest.send(conn, date(2026, 3, 3))


def test_the_digest_goes_to_the_owner_address_as_it_is_now(conn, account, monday):
    conn.execute("UPDATE accounts SET owner_email = 'new-owner@acme.test' WHERE id = ?",
                 (account.id,))
    sent = digest.send(conn)
    assert sent[0]["recipient"] == "new-owner@acme.test"


def test_a_suspended_account_still_gets_its_digest(conn, account, monday):
    accounts.set_status(conn, account.id, "suspended")
    assert account.id in [d["account_id"] for d in digest.send(conn)]


def test_admin_routes(client, conn, account, monday):
    sent = client.post("/v1/admin/digests/send", json={}, headers=ADMIN).get_json()["data"]
    assert len(sent) == 2
    listed = client.get(f"/v1/admin/digests?day=2026-03-02&account_id={account.id}",
                        headers=ADMIN).get_json()["data"]
    assert [d["id"] for d in listed] == [sent[0]["id"]]
    again = client.post("/v1/admin/digests/send", json={"day": "2026-03-02"}, headers=ADMIN)
    assert again.get_json()["data"] == []
    bad = client.post("/v1/admin/digests/send", json={"day": "2026-03-03"}, headers=ADMIN)
    assert (bad.status_code, error_code(bad)) == (400, "invalid_digest")
    bad = client.post("/v1/admin/digests/send", json={"day": "March"}, headers=ADMIN)
    assert (bad.status_code, error_code(bad)) == (400, "invalid_request")


def test_cli_sends_and_lists(conn, monday):
    runner = CliRunner()
    result = runner.invoke(cli.main, ["digest", "send", "--format", "json"])
    assert result.exit_code == 0, result.output
    assert len(json.loads(result.output)) == 2
    assert runner.invoke(cli.main, ["digest", "send"]).output.strip() == "no new digests"
    result = runner.invoke(cli.main, ["digest", "list", "--day", "2026-03-02"])
    assert "ops@acme.test" in result.output and "it@globex.test" in result.output


def test_migration_0014_goes_down_and_up_again(conn, monday):
    digest.send(conn)
    steps = len([v for v in migrate.applied(conn) if v >= "0014"])
    migrate.downgrade(conn, steps=steps)
    assert not db.table_exists(conn, "daily_digests")
    migrate.upgrade(conn)
    assert db.table_exists(conn, "daily_digests")
