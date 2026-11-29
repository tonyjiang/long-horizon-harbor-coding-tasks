"""Webhooks: queued with the event, signed with the account's key, retried by the clock."""

import hashlib
import hmac
import json

import pytest
from click.testing import CliRunner

from plentiful import accounts, cli, clock, config, db, migrate, notifications, webhooks

from api_support import (  # noqa: F401
    ADMIN,
    auth,
    client,
    error_code,
    order,
    other,
    report,
    shard_jobs,
    suite,
    tick,
)

URL = "https://hooks.acme.test/plentiful"


@pytest.fixture(autouse=True)
def registered():
    notifications.register()


@pytest.fixture
def hooked(conn, account):
    return accounts.set_webhook_url(conn, account.id, URL)


def deliveries(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM webhook_deliveries ORDER BY id")]


def written(account_id, delivery_id):
    path = config.load().webhooks_dir / str(account_id) / f"{delivery_id}.json"
    return json.loads(path.read_text())


def verify(request, api_key):
    expected = hmac.new(api_key.encode(), request["body"].encode(), hashlib.sha256).hexdigest()
    return request["headers"]["X-Plentiful-Signature"] == "sha256=" + expected


def finish(client, evaluation_id):
    tick(client)
    for job_id in shard_jobs(client, evaluation_id):
        report(client, job_id, 4)


# -- queueing -----------------------------------------------------------------


def test_each_customer_event_is_queued_for_an_account_with_a_url(client, conn, hooked, suite):
    evaluation = order(client, hooked, trials=10)
    finish(client, evaluation["id"])
    queued = deliveries(conn)
    assert [d["event_name"] for d in queued] == [
        "evaluation.submitted",
        "evaluation.started",
        "evaluation.completed",
    ]
    assert {(d["status"], d["attempts"], d["url"]) for d in queued} == {("pending", 0, URL)}
    assert all(d["next_attempt_at"] == clock.now_iso() for d in queued)


def test_nothing_is_queued_without_a_url(client, conn, account, other, suite, hooked):
    order(client, other, trials=10)
    assert deliveries(conn) == []


def test_a_retried_shard_is_not_sent(client, conn, hooked, suite, aws):
    evaluation = order(client, hooked, trials=10)
    tick(client)
    job = shard_jobs(client, evaluation["id"])[0]
    instance = client.get(f"/v1/admin/jobs/{job}", headers=ADMIN).get_json()["data"]
    aws.interrupt(instance["instances"][0]["instance_id"])
    tick(client)
    names = [d["event_name"] for d in deliveries(conn)]
    assert "evaluation.shard_retried" not in names
    assert names == ["evaluation.submitted", "evaluation.started"]


def test_a_url_must_be_http_or_https(conn, account):
    with pytest.raises(accounts.AccountError, match="invalid webhook url"):
        accounts.set_webhook_url(conn, account.id, "ftp://hooks.acme.test/x")
    assert accounts.set_webhook_url(conn, account.id, " http://localhost:9000/in ").webhook_url == (
        "http://localhost:9000/in"
    )
    assert accounts.set_webhook_url(conn, account.id, None).webhook_url is None


# -- delivering ---------------------------------------------------------------


def test_a_delivery_is_written_with_a_signature_the_customer_can_check(client, conn, hooked, suite):
    evaluation = order(client, hooked, trials=10)
    sent = webhooks.deliver_due(conn)
    assert [(d["status"], d["attempts"], d["delivered_at"]) for d in sent] == [
        ("delivered", 1, clock.now_iso())
    ]
    request = written(hooked.id, sent[0]["id"])
    assert request["url"] == URL
    assert request["headers"]["X-Plentiful-Event"] == "evaluation.submitted"
    assert request["headers"]["X-Plentiful-Delivery"] == str(sent[0]["id"])
    assert verify(request, hooked.api_key)
    assert not verify(request, "pk_live_" + "0" * 32)
    body = json.loads(request["body"])
    assert body["account_id"] == hooked.id
    assert body["event"]["name"] == "evaluation.submitted"
    assert body["event"]["payload"] == {
        "evaluation_id": evaluation["id"],
        "suite": "swe-long-horizon",
        "trials": 10,
    }


def test_the_body_says_nothing_about_how_we_ran_it(client, conn, hooked, suite):
    evaluation = order(client, hooked, trials=10)
    finish(client, evaluation["id"])
    for delivery in webhooks.deliver_due(conn):
        text = written(hooked.id, delivery["id"])["body"]
        for word in ("gpu", "job", "instance", "aws", "zone", "cost"):
            assert word not in text.lower(), (word, text)


def test_the_signature_uses_the_key_the_account_has_when_it_is_sent(client, conn, hooked, suite):
    order(client, hooked, trials=10)
    conn.execute("UPDATE accounts SET api_key = 'pk_live_rotated' WHERE id = ?", (hooked.id,))
    conn.commit()
    sent = webhooks.deliver_due(conn)
    request = written(hooked.id, sent[0]["id"])
    assert verify(request, "pk_live_rotated")
    assert not verify(request, hooked.api_key)


def test_only_due_deliveries_go_and_each_goes_once(client, conn, hooked, suite):
    order(client, hooked, trials=10)
    assert len(webhooks.deliver_due(conn)) == 1
    assert webhooks.deliver_due(conn) == []


def test_an_unreachable_receiver_is_retried_on_the_schedule_then_given_up(client, conn, account,
                                                                          suite):
    accounts.set_webhook_url(conn, account.id, "https://hooks.acme.invalid/in")
    order(client, account, trials=10)
    started = clock.now()
    attempts = []
    for delay in (0, *webhooks.RETRY_DELAYS_S):
        if delay:
            clock.advance(delay - 1)
            assert webhooks.deliver_due(conn) == []
            clock.advance(1)
        attempted = webhooks.deliver_due(conn)
        assert len(attempted) == 1
        attempts.append(attempted[0])
    assert [a["attempts"] for a in attempts] == [1, 2, 3, 4, 5, 6]
    assert [a["status"] for a in attempts] == ["pending"] * 5 + ["failed"]
    assert attempts[-1]["next_attempt_at"] is None
    assert "could not resolve hooks.acme.invalid" in attempts[-1]["last_error"]
    assert (clock.now() - started).total_seconds() == sum(webhooks.RETRY_DELAYS_S)
    clock.advance(hours=48)
    assert webhooks.deliver_due(conn) == []
    assert not (config.load().webhooks_dir / str(account.id)).exists()


def test_a_corrected_url_does_not_change_deliveries_already_queued(client, conn, account, suite):
    accounts.set_webhook_url(conn, account.id, "https://hooks.acme.invalid/in")
    order(client, account, trials=10)
    accounts.set_webhook_url(conn, account.id, URL)
    order(client, account, trials=10)
    by_url = {d["url"]: d["status"] for d in webhooks.deliver_due(conn)}
    assert by_url == {"https://hooks.acme.invalid/in": "pending", URL: "delivered"}


# -- routes and commands --------------------------------------------------------


def test_admin_sets_a_url_and_the_customer_sees_it(client, account):
    response = client.put(
        f"/v1/admin/accounts/{account.id}/webhook", json={"url": URL}, headers=ADMIN
    )
    assert response.status_code == 200
    assert response.get_json()["data"]["webhook_url"] == URL
    mine = client.get("/v1/account", headers=auth(account)).get_json()["data"]
    assert mine["webhook_url"] == URL
    bad = client.put(f"/v1/admin/accounts/{account.id}/webhook", json={"url": "nope"},
                     headers=ADMIN)
    assert (bad.status_code, error_code(bad)) == (400, "invalid_account")
    cleared = client.put(f"/v1/admin/accounts/{account.id}/webhook", json={"url": None},
                         headers=ADMIN)
    assert cleared.get_json()["data"]["webhook_url"] is None


def test_admin_delivers_and_lists(client, conn, hooked, suite):
    order(client, hooked, trials=10)
    sent = client.post("/v1/admin/webhooks/deliver", headers=ADMIN).get_json()["data"]
    assert [d["status"] for d in sent] == ["delivered"]
    listed = client.get(
        f"/v1/admin/webhooks/deliveries?account_id={hooked.id}&status=delivered", headers=ADMIN
    ).get_json()["data"]
    assert [d["id"] for d in listed] == [sent[0]["id"]]
    bad = client.get("/v1/admin/webhooks/deliveries?status=lost", headers=ADMIN)
    assert (bad.status_code, error_code(bad)) == (400, "invalid_filter")


def test_cli_sets_delivers_and_lists(client, conn, account, suite):
    runner = CliRunner()
    result = runner.invoke(cli.main, ["webhook", "set", str(account.id), URL])
    assert result.exit_code == 0, result.output
    order(client, account, trials=10)
    result = runner.invoke(cli.main, ["webhook", "deliver", "--format", "json"])
    assert [d["status"] for d in json.loads(result.output)] == ["delivered"]
    assert runner.invoke(cli.main, ["webhook", "deliver"]).output.strip() == "nothing due"
    result = runner.invoke(cli.main, ["webhook", "list", "--account", str(account.id)])
    assert "evaluation.submitted" in result.output
    result = runner.invoke(cli.main, ["webhook", "clear", str(account.id), "--format", "json"])
    assert json.loads(result.output)["webhook_url"] is None


def test_migration_0010_goes_down_and_up_again(conn, account):
    accounts.set_webhook_url(conn, account.id, URL)
    newest = migrate.current(conn)
    steps = len([v for v in migrate.applied(conn) if v >= "0010"])
    migrate.downgrade(conn, steps=steps)
    assert not db.table_exists(conn, "webhook_deliveries")
    assert "webhook_url" not in db.columns(conn, "accounts")
    assert accounts.get(conn, account.id).webhook_url is None
    migrate.upgrade(conn)
    assert migrate.current(conn) == newest
