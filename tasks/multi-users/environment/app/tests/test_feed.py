"""The event feed's cursor: GET /v1/events starts after it, POST /v1/events/ack moves it."""

import pytest

from plentiful import accounts, db, feed, migrate

from api_support import auth, client, error_code, order, other, suite, tick  # noqa: F401


def events(client, account, query=""):
    response = client.get(f"/v1/events{query}", headers=auth(account))
    assert response.status_code == 200, response.get_json()
    return response.get_json()["data"]


def ack(client, account, event_id):
    return client.post("/v1/events/ack", json={"event_id": event_id}, headers=auth(account))


@pytest.fixture
def history(client, account, other, suite):
    """Two evaluations of Acme's, started, and one of Globex's in between."""
    order(client, account, trials=10)
    order(client, other, trials=10)
    order(client, account, trials=10)
    tick(client)


def test_a_new_account_reads_from_the_start(client, account, history):
    assert account.events_cursor == 0
    assert [e["name"] for e in events(client, account)] == [
        "evaluation.submitted",
        "evaluation.submitted",
        "evaluation.started",
        "evaluation.started",
    ]


def test_ack_moves_the_cursor_and_the_feed_starts_after_it(client, conn, account, history):
    seen = events(client, account)
    response = ack(client, account, seen[1]["id"])
    assert response.get_json() == {"data": {"events_cursor": seen[1]["id"]}}
    assert [e["id"] for e in events(client, account)] == [e["id"] for e in seen[2:]]
    assert accounts.get(conn, account.id).events_cursor == seen[1]["id"]
    mine = client.get("/v1/account", headers=auth(account)).get_json()["data"]
    assert mine["events_cursor"] == seen[1]["id"]


def test_since_overrides_the_cursor(client, account, history):
    seen = events(client, account)
    ack(client, account, seen[-1]["id"])
    assert events(client, account) == []
    assert events(client, account, "?since=0") == seen
    assert events(client, account, f"?since={seen[0]['id']}") == seen[1:]


def test_a_page_cursor_keeps_its_own_place(client, account, history):
    seen = events(client, account)
    ack(client, account, seen[0]["id"])
    first = client.get("/v1/events?limit=1", headers=auth(account)).get_json()
    assert [e["id"] for e in first["data"]] == [seen[1]["id"]]
    following = events(client, account, f"?limit=5&cursor={first['pagination']['next_cursor']}")
    assert [e["id"] for e in following] == [e["id"] for e in seen[2:]]


def test_the_cursor_only_moves_forward(client, account, history):
    seen = events(client, account)
    ack(client, account, seen[2]["id"])
    response = ack(client, account, seen[0]["id"])
    assert response.get_json()["data"]["events_cursor"] == seen[2]["id"]


def test_each_account_has_its_own_cursor(client, account, other, history):
    ack(client, account, events(client, account)[-1]["id"])
    assert [e["name"] for e in events(client, other)] == [
        "evaluation.submitted",
        "evaluation.started",
    ]


def test_bad_acks_are_400(client, conn, account, history):
    newest = conn.execute("SELECT MAX(id) FROM events").fetchone()[0]
    response = ack(client, account, newest + 1)
    assert (response.status_code, error_code(response)) == (400, "invalid_event")
    response = client.post("/v1/events/ack", json={}, headers=auth(account))
    assert (response.status_code, error_code(response)) == (400, "invalid_request")
    bad = client.get("/v1/events?since=-1", headers=auth(account))
    assert (bad.status_code, error_code(bad)) == (400, "invalid_parameter")


def test_latest_is_the_newest_event_the_account_can_see(conn, client, account, other, history):
    seen = events(client, account)
    assert feed.latest(conn, account.id) == seen[-1]["id"]
    assert feed.latest(conn, other.id) < seen[-1]["id"]


def test_migration_0013_goes_down_and_up_again(conn, account):
    feed.ack(conn, account.id, 0)
    steps = len([v for v in migrate.applied(conn) if v >= "0013"])
    migrate.downgrade(conn, steps=steps)
    assert "events_cursor" not in db.columns(conn, "accounts")
    migrate.upgrade(conn)
    assert accounts.get(conn, account.id).events_cursor == 0
