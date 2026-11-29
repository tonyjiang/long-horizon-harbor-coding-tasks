"""Rate limits on ordering and quoting: a token bucket per API key, by contract tier."""

import json

import pytest
from click.testing import CliRunner

from plentiful import accounts, cli, clock, db, migrate, ratelimit

from api_support import ADMIN, auth, client, error_code, other, suite  # noqa: F401

BODY = {"suite": "swe-long-horizon", "model_name": "acme-coder-v3", "trials": 1}


@pytest.fixture
def tight(conn):
    """A tier of 6 requests a minute with a burst of 3: a token every ten seconds."""
    return ratelimit.set_tier_limits(conn, "tight", 6, 3)


def quote(client, account):
    return client.post(
        "/v1/evaluations/quote", json={"suite": "swe-long-horizon", "trials": 1},
        headers=auth(account),
    )


def submit(client, account):
    return client.post("/v1/evaluations", json=BODY, headers=auth(account))


def test_tiers_come_with_the_schema(conn):
    assert [(t["tier"], t["requests_per_minute"], t["burst"]) for t in ratelimit.tiers(conn)] == [
        ("standard", 60, 120),
        ("growth", 120, 240),
        ("enterprise", 300, 600),
    ]


def test_every_account_starts_on_standard(conn, account):
    assert account.tier == "standard"


def test_the_burst_is_allowed_then_429_with_retry_after(client, conn, account, suite, tight):
    accounts.set_tier(conn, account.id, "tight")
    assert [submit(client, account).status_code for _ in range(3)] == [201, 201, 201]
    refused = submit(client, account)
    assert (refused.status_code, error_code(refused)) == (429, "rate_limited")
    assert refused.headers["Retry-After"] == "10"
    assert conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == 3


def test_ordering_and_quoting_share_the_bucket(client, conn, account, suite, tight):
    accounts.set_tier(conn, account.id, "tight")
    # The suite has no price, so the quotes are refused, but each took a token.
    assert [quote(client, account).status_code for _ in range(2)] == [409, 409]
    assert submit(client, account).status_code == 201
    assert quote(client, account).status_code == 429
    assert client.get("/v1/evaluations", headers=auth(account)).status_code == 200


def test_the_bucket_refills_by_the_clock(client, conn, account, suite, tight):
    accounts.set_tier(conn, account.id, "tight")
    for _ in range(3):
        submit(client, account)
    clock.advance(9)
    refused = submit(client, account)
    assert (refused.status_code, refused.headers["Retry-After"]) == (429, "1")
    clock.advance(1)
    assert submit(client, account).status_code == 201
    clock.advance(3600)
    assert [submit(client, account).status_code for _ in range(4)] == [201, 201, 201, 429]


def test_each_key_has_its_own_bucket(client, conn, account, other, suite, tight):
    accounts.set_tier(conn, account.id, "tight")
    accounts.set_tier(conn, other.id, "tight")
    for _ in range(3):
        submit(client, account)
    assert submit(client, account).status_code == 429
    assert submit(client, other).status_code == 201


def test_a_bigger_tier_takes_effect_on_the_next_request(client, conn, account, suite, tight):
    accounts.set_tier(conn, account.id, "tight")
    for _ in range(3):
        submit(client, account)
    ratelimit.set_tier_limits(conn, "tight", 600, 3)
    clock.advance(1)
    assert submit(client, account).status_code == 201


def test_unauthenticated_requests_take_nothing(client, conn, account, suite, tight):
    accounts.set_tier(conn, account.id, "tight")
    bad = {"Authorization": "Bearer pk_live_nope"}
    for _ in range(5):
        assert client.post("/v1/evaluations", json=BODY, headers=bad).status_code == 401
    assert conn.execute("SELECT COUNT(*) FROM api_rate_buckets").fetchone()[0] == 0
    assert submit(client, account).status_code == 201


def test_a_refusal_is_logged_like_any_request(client, conn, account, suite, tight):
    accounts.set_tier(conn, account.id, "tight")
    for _ in range(4):
        submit(client, account)
    statuses = [r[0] for r in conn.execute("SELECT status FROM api_request_log ORDER BY id")]
    assert statuses == [201, 201, 201, 429]


def test_unknown_tier_is_refused(conn, account):
    with pytest.raises(accounts.AccountError, match="unknown tier"):
        accounts.set_tier(conn, account.id, "platinum")
    with pytest.raises(ratelimit.RateLimitError):
        ratelimit.set_tier_limits(conn, "standard", 0, 10)


def test_admin_routes(client, conn, account):
    tiers = client.get("/v1/admin/rate-limits", headers=ADMIN).get_json()["data"]
    assert [t["tier"] for t in tiers] == ["standard", "growth", "enterprise"]
    changed = client.put(
        "/v1/admin/rate-limits/growth", json={"requests_per_minute": 150, "burst": 300},
        headers=ADMIN,
    ).get_json()["data"]
    assert (changed["requests_per_minute"], changed["burst"]) == (150, 300)
    moved = client.put(
        f"/v1/admin/accounts/{account.id}/tier", json={"tier": "growth"}, headers=ADMIN
    )
    assert moved.get_json()["data"]["tier"] == "growth"
    bad = client.put(
        f"/v1/admin/accounts/{account.id}/tier", json={"tier": "gold"}, headers=ADMIN
    )
    assert (bad.status_code, error_code(bad)) == (400, "invalid_account")
    bad = client.put(
        "/v1/admin/rate-limits/growth", json={"requests_per_minute": 0, "burst": 1},
        headers=ADMIN,
    )
    assert (bad.status_code, error_code(bad)) == (400, "invalid_rate_limit")


def test_cli_lists_sets_and_assigns(conn, account):
    runner = CliRunner()
    result = runner.invoke(cli.main, ["ratelimit", "set", "partner", "90", "90"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(cli.main, ["ratelimit", "list", "--format", "json"])
    assert "partner" in [t["tier"] for t in json.loads(result.output)]
    result = runner.invoke(cli.main, ["account", "set-tier", str(account.id), "partner"])
    assert result.exit_code == 0 and "partner" in result.output
    result = runner.invoke(cli.main, ["account", "set-tier", str(account.id), "gold"])
    assert result.exit_code == 1 and "unknown tier" in result.output


def test_migration_0012_goes_down_and_up_again(conn, account):
    newest = migrate.current(conn)
    steps = len([v for v in migrate.applied(conn) if v >= "0012"])
    migrate.downgrade(conn, steps=steps)
    assert not db.table_exists(conn, "rate_limit_tiers")
    assert "tier" not in db.columns(conn, "accounts")
    migrate.upgrade(conn)
    assert migrate.current(conn) == newest
    assert accounts.get(conn, account.id).tier == "standard"
