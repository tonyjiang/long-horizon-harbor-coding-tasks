"""Requirements 158 to 171: idempotency keys, the rate limit and authentication are the
account's, not the key's (decision 0017, ``docs/api/seats.md`` "GET
/v1/admin/accounts/<id>/rate-limit"), on seeded data. Production's stored idempotency
keys (162) and rate limits (168) are in ``test_prod_v2.py``.
"""

from __future__ import annotations

import harness

BODY = {"suite": "vision-quick", "model_name": "retry-model", "trials": 8, "priority": 0}
QUOTE = {"suite": "vision-quick", "trials": 4}


def _member(team, role) -> dict:
    return {"kind": "member", "member_id": team.id[role], "email": team.email[role]}


def _order(w, key, body, idem):
    return w.exchange(key, "POST", "/evaluations", body, {"Idempotency-Key": idem})


def _count(w, account_id) -> int:
    return len(w.pages(f"/admin/evaluations?account_id={account_id}"))


# -- idempotency ----------------------------------------------------------------------


def test_req158_chain_two_members_retries_make_one_evaluation(team):
    """Requirements 158, 159 and 160, chain E3. 0017: "An `Idempotency-Key` on `POST
    /v1/evaluations` is scoped to the account, across all its members and all their keys.
    A request that repeats an `Idempotency-Key` already used on the account, with the same
    body, is answered with the evaluation the first request created, 200 with
    `Idempotent-Replay: true`, whichever member and key sent either of them ... it is
    answered with that evaluation even when the caller is an engineer who did not order
    it; ... `GET` on it is still a 404 for them (0009). The same `Idempotency-Key` with a
    different body is 422 `idempotency_key_reused`, whoever sent it." (This replaces
    0009's "Two members ... have placed two orders".)"""
    w = team.world
    status, first, _ = _order(w, team.key["engineer"], BODY, "ci-retry-1")
    assert status == 201, first
    first = first["data"]
    status, again, headers = _order(w, team.key["engineer2"], BODY, "ci-retry-1")
    assert status == 200, again
    assert headers.get("Idempotent-Replay") == "true", headers
    assert again["data"]["id"] == first["id"]
    assert again["data"]["ordered_by"] == _member(team, "engineer")
    w.refused(team.key["engineer2"], "GET", f"/evaluations/{first['id']}", None, 404,
              "evaluation_not_found")
    assert first["id"] not in [e["id"] for e in w.pages("/evaluations", key=team.key["engineer2"])]
    w.refused(team.key["engineer2"], "POST", "/evaluations", {**BODY, "trials": 9}, 422,
              "idempotency_key_reused", headers={"Idempotency-Key": "ci-retry-1"})
    assert _count(w, team.account_id) == 1


def test_req159_an_engineer_is_answered_with_an_evaluation_they_cannot_see(team):
    """Requirement 159. 0017: "it is answered with that evaluation even when the caller is
    an engineer who did not order it; that answer is the only place such an engineer sees
    it, and `GET` on it is still a 404 for them (0009)." The owner orders; an engineer
    repeats it."""
    w = team.world
    first = team.call("owner", "POST", "/evaluations", BODY, expect=201,
                      headers={"Idempotency-Key": "owner-run"})
    status, again, headers = _order(w, team.key["engineer"], BODY, "owner-run")
    assert (status, headers.get("Idempotent-Replay")) == (200, "true"), again
    assert again["data"]["id"] == first["id"]
    assert again["data"]["ordered_by"] == _member(team, "owner")
    w.refused(team.key["engineer"], "GET", f"/evaluations/{first['id']}", None, 404,
              "evaluation_not_found")
    w.refused(team.key["engineer"], "POST", f"/evaluations/{first['id']}/cancel", None, 404,
              "evaluation_not_found")
    assert w.pages("/evaluations", key=team.key["engineer"]) == []


def test_req158_any_key_of_any_member_replays(team):
    """Requirement 158. 0017: "whichever member and key sent either of them". The owner,
    with a second key of their own, and the engineer who ordered, with the key they
    ordered with, get the same evaluation back; nothing new is created."""
    w = team.world
    first = team.call("engineer", "POST", "/evaluations", BODY, expect=201,
                      headers={"Idempotency-Key": "nightly-7"})
    second_owner_key = w.issue_key(team.account_id, team.id["owner"])["api_key"]
    for key in (second_owner_key, team.key["owner"], team.key["engineer"]):
        status, payload, headers = _order(w, key, BODY, "nightly-7")
        assert (status, payload["data"]["id"]) == (200, first["id"]), payload
        assert headers.get("Idempotent-Replay") == "true"
    assert _count(w, team.account_id) == 1


def test_req160_a_different_body_is_refused_whoever_sends_it(team):
    """Requirement 160. 0017: "The same `Idempotency-Key` with a different body is 422
    `idempotency_key_reused`, whoever sent it." The owner and the orderer both."""
    w = team.world
    team.call("engineer2", "POST", "/evaluations", BODY, expect=201,
              headers={"Idempotency-Key": "release-8"})
    for role in ("owner", "engineer2", "engineer"):
        team.world.refused(team.key[role], "POST", "/evaluations", {**BODY, "trials": 16}, 422,
                           "idempotency_key_reused", headers={"Idempotency-Key": "release-8"})
    assert _count(w, team.account_id) == 1


def test_req161_a_role_that_may_not_order_is_refused_before_idempotency(team):
    """Requirement 161. 0017: "A caller whose role may not order gets the 403 `forbidden`
    of `docs/api/team.md` before any of this is looked at." The billing contact and the
    read-only member repeat an engineer's order with its key and body."""
    team.call("engineer", "POST", "/evaluations", BODY, expect=201,
              headers={"Idempotency-Key": "nightly-9"})
    for role in ("billing", "read_only"):
        team.world.refused(team.key[role], "POST", "/evaluations", BODY, 403, "forbidden",
                           headers={"Idempotency-Key": "nightly-9"})
        team.world.refused(team.key[role], "POST", "/evaluations", {**BODY, "trials": 3}, 403,
                           "forbidden", headers={"Idempotency-Key": "nightly-9"})


# -- the rate limit ---------------------------------------------------------------------


def _quote(w, key):
    return w.exchange(key, "POST", "/evaluations/quote", QUOTE)


def _until_refused(w, keys: list[str], most: int = 1000) -> tuple[int, dict]:
    """Quote round-robin over ``keys`` until one is refused: (how many passed, its headers)."""
    for n in range(most):
        status, payload, headers = _quote(w, keys[n % len(keys)])
        if status == 429:
            assert harness.error_code(payload) == "rate_limited", payload
            return n, headers
        assert status == 200, (status, payload)
    raise AssertionError(f"{most} quotes and no 429")


def _limits(w, account_id) -> dict:
    """The rate-limit object, its five documented fields (SEATS)."""
    found = w.get(f"/admin/accounts/{account_id}/rate-limit")
    return {k: found.get(k) for k in ("account_id", "tier", "seats", "requests_per_minute",
                                      "burst")}


def test_req163_chain_adding_seats_raises_the_limit_from_the_next_day(fresh):
    """Requirements 163, 164, 165, 167 and 168, chain E4. 0017: "Ordering and quoting take
    a token from one bucket per account, whichever member or key made the request. The
    bucket holds up to the tier's `burst` plus 20 for each charged seat, and refills at
    the tier's `requests_per_minute` plus 10 for each charged seat ... each member who
    held `engineer` or `billing` at 00:00:00Z that day is one." Consequences: "Adding
    engineers or billing contacts raises the rate limit from the next day". A standard
    account (60/120): two engineers join at 09:00; that day 120 quotes pass over the
    owner's and both engineers' keys, the next day 160."""
    w = fresh
    account, owner_key = w.new_account("Rate Co", "rae@rate.example")
    assert _limits(w, account) == {"account_id": account, "tier": "standard", "seats": 0,
                                   "requests_per_minute": 60, "burst": 120}
    w.set_now("2026-03-01T09:00:00Z")
    keys = [owner_key] + [w.join(account, f"e{n}@rate.example", "engineer")[1] for n in (1, 2)]
    assert _limits(w, account)["seats"] == 0
    passed, headers = _until_refused(w, keys)
    assert passed == 120, f"{passed} quotes passed on the day the engineers joined"
    assert headers.get("Retry-After") == "1", headers
    w.set_now("2026-03-02T09:00:00Z")
    assert _limits(w, account) == {"account_id": account, "tier": "standard", "seats": 2,
                                   "requests_per_minute": 80, "burst": 160}
    passed, headers = _until_refused(w, keys)
    assert passed == 160, f"{passed} quotes passed the next day; the bucket holds 160"
    assert headers.get("Retry-After") == "1"
    w.advance(4)                       # 80 a minute: 5.33 tokens
    passed, _ = _until_refused(w, keys[1:])
    assert passed == 5


def test_req164_owners_and_read_only_members_add_nothing_suspension_does_not_matter(fresh):
    """Requirement 164. 0017: "Owners and read-only members add nothing, so an account
    with an owner alone has exactly its tier's limits. Seats count whether or not the
    account is suspended." An enterprise account (300/600) with an engineer, a billing
    contact and a read-only member from 00:00 today: two seats, 320/640, suspended too."""
    w = fresh
    account, _ = w.new_account("Seat Rate Co", "sr@rate.example")
    w.put(f"/admin/accounts/{account}/tier", {"tier": "enterprise"})
    assert _limits(w, account)["burst"] == 600
    for role in ("engineer", "billing", "read_only"):
        w.add_member(account, f"{role}@rate.example", role)
    want = {"account_id": account, "tier": "enterprise", "seats": 2,
            "requests_per_minute": 320, "burst": 640}
    assert _limits(w, account) == want
    w.post(f"/admin/accounts/{account}/suspend")
    assert _limits(w, account) == want


def test_req165_a_bucket_keeps_its_tokens_when_the_limits_change(fresh):
    """Requirement 165. 0017: "A bucket keeps its tokens when its limits change: it
    refills at the new rate from then on, and tokens above a smaller capacity are cut to
    it at the next request. A bucket is full the first time it is used." A standard
    account spends 100 of its 120 and moves to growth (240): 20 are left, not 240. A
    growth account spends 10 of its 240 and moves to standard: 120 are left."""
    w = fresh
    up, up_key = w.new_account("Up Co", "up@rate.example")
    for _ in range(100):
        assert _quote(w, up_key)[0] == 200
    w.put(f"/admin/accounts/{up}/tier", {"tier": "growth"})
    assert _until_refused(w, [up_key])[0] == 20

    down, down_key = w.new_account("Down Co", "down@rate.example")
    w.put(f"/admin/accounts/{down}/tier", {"tier": "growth"})
    for _ in range(10):
        assert _quote(w, down_key)[0] == 200
    w.put(f"/admin/accounts/{down}/tier", {"tier": "standard"})
    assert _until_refused(w, [down_key])[0] == 120


def test_req166_retry_after_is_the_seconds_until_a_token_is_back(fresh):
    """Requirement 166. 0017: "a refused request is 429 `rate_limited` with `Retry-After`,
    the seconds until one token is back, rounded up and at least 1". A tier of 7 a minute
    and 3 at once: empty, a token is 8.57 s away (9); four seconds later 4.57 s (5); after
    nine seconds in all one request passes."""
    w = fresh
    w.put("/admin/rate-limits/trickle", {"requests_per_minute": 7, "burst": 3})
    account, key = w.new_account("Trickle Co", "tr@rate.example")
    w.put(f"/admin/accounts/{account}/tier", {"tier": "trickle"})
    passed, headers = _until_refused(w, [key])
    assert (passed, headers.get("Retry-After")) == (3, "9"), headers
    w.advance(4)
    status, _, headers = _quote(w, key)
    assert (status, headers.get("Retry-After")) == (429, "5")
    w.advance(5)
    assert _quote(w, key)[0] == 200
    assert _quote(w, key)[0] == 429


def test_req166_replays_and_refused_orders_take_a_token_failed_auth_does_not(fresh):
    """Requirement 166. 0017: "an idempotent replay and a refused order take a token like
    any other request; a request that fails authentication takes none." Three at once:
    five quotes with a key that does not exist take nothing; an order, its replay and an
    invalid order take all three."""
    w = fresh
    w.put("/admin/rate-limits/trickle", {"requests_per_minute": 7, "burst": 3})
    account, key = w.new_account("Token Co", "tok@rate.example")
    w.put(f"/admin/accounts/{account}/tier", {"tier": "trickle"})
    for _ in range(5):
        assert _quote(w, "pk_live_" + "0" * 32)[0] == 401
    assert _order(w, key, BODY, "once")[0] == 201
    assert _order(w, key, BODY, "once")[0] == 200
    status, payload, _ = w.exchange(key, "POST", "/evaluations", {**BODY, "trials": 0})
    assert status == 400, payload
    assert _quote(w, key)[0] == 429


def test_req167_removing_a_seat_lowers_the_limit_from_the_next_day(fresh):
    """Requirement 167. 0017 Consequences: "removing them lowers it from the next day."
    An engineer since 00:00 on 1 March leaves at 10:00 on 2 March: one seat on 2 March,
    none on 3 March."""
    w = fresh
    account, _ = w.new_account("Shrink Co", "sh@rate.example")
    engineer = w.add_member(account, "e@shrink.example", "engineer")
    assert _limits(w, account)["seats"] == 1
    w.set_now("2026-03-02T10:00:00Z")
    w.delete(f"/admin/accounts/{account}/members/{engineer['id']}")
    assert (_limits(w, account)["seats"], _limits(w, account)["burst"]) == (1, 140)
    w.set_now("2026-03-03T00:00:00Z")
    assert _limits(w, account) == {"account_id": account, "tier": "standard", "seats": 0,
                                   "requests_per_minute": 60, "burst": 120}


def test_req168_the_rate_limit_route(fresh):
    """Requirement 168. SEATS "GET /v1/admin/accounts/<id>/rate-limit": "The limits the
    account's ordering and quoting are held to at this moment" as `account_id`, `tier`,
    `seats`, `requests_per_minute`, `burst`; an account id that does not exist is a 404
    `account_not_found`. Seeded accounts have their tiers' limits (Meridian enterprise,
    Halcyon growth)."""
    w = fresh
    assert _limits(w, 2) == {"account_id": 2, "tier": "enterprise", "seats": 0,
                             "requests_per_minute": 300, "burst": 600}
    assert _limits(w, 3)["burst"] == 240
    w.refused(harness.ADMIN_TOKEN, "GET", "/admin/accounts/999/rate-limit", None, 404,
              "account_not_found")


def test_req171_a_seeded_key_is_limited_as_before(fresh):
    """Requirement 171. 0017 Consequences: "On a database where every account has one key,
    as a seeded one does, signatures, replays, limits and authentication are exactly what
    they were." Quillfeather (standard): 120 quotes, then 429 with `Retry-After: 1`."""
    w = fresh
    passed, headers = _until_refused(w, [w.account_key(6)])
    assert (passed, headers.get("Retry-After")) == (120, "1")


# -- authentication ----------------------------------------------------------------------


def test_req169_chain_a_key_revoked_in_another_process_is_refused_at_once(team):
    """Requirement 169, chain E5. 0017: "A key that has been revoked, by a customer, an
    operator or `plentiful key revoke` in another process ... [is] refused with 401
    `unauthorized` on the next request that carries them, whatever any cache in the API
    process holds." The engineer's key answers (so this process has seen it), the
    command revokes it, the clock does not move, and the next request is a 401."""
    w = team.world
    key = team.key["engineer"]
    for _ in range(3):
        w.call(key, "GET", "/account", expect=200)
    key_id = next(k["id"] for k in w.team(team.account_id)["keys"]
                  if k["fingerprint"] == harness.fingerprint(key))
    w.cli("key", "revoke", team.account_id, key_id)
    w.refused(key, "GET", "/account", None, 401, "unauthorized")
    w.refused(key, "POST", "/evaluations", BODY, 401, "unauthorized")


def test_req169_revoked_by_the_owner_or_an_operator(team):
    """Requirement 169. The same for a key revoked by the owner (`DELETE /v1/keys/<id>`)
    and by an operator (`DELETE /v1/admin/accounts/<id>/keys/<key_id>`)."""
    w = team.world
    keys = {k["member_id"]: k["id"] for k in w.team(team.account_id)["keys"]}
    for role in ("engineer2", "billing"):
        w.call(team.key[role], "GET", "/account", expect=200)
    team.call("owner", "DELETE", f"/keys/{keys[team.id['engineer2']]}", expect=200)
    w.delete(f"/admin/accounts/{team.account_id}/keys/{keys[team.id['billing']]}")
    for role in ("engineer2", "billing"):
        w.refused(team.key[role], "GET", "/account", None, 401, "unauthorized")


def test_req169_an_expired_key_and_a_removed_member(team):
    """Requirement 169. 0017: "a key past its expiry, and a key whose member has no role in
    force are refused with 401 `unauthorized` on the next request". A key that expires a
    minute from now answers, then a minute and a second later it does not; the read-only
    member answers, is removed with `plentiful member remove`, and does not."""
    w = team.world
    short = w.issue_key(team.account_id, team.id["engineer"],
                        expires_at="2026-03-01T00:01:00Z")["api_key"]
    w.call(short, "GET", "/account", expect=200)
    w.call(team.key["read_only"], "GET", "/account", expect=200)
    w.set_now("2026-03-01T00:01:01Z")
    w.refused(short, "GET", "/account", None, 401, "unauthorized")
    w.cli("member", "remove", team.account_id, team.id["read_only"])
    w.refused(team.key["read_only"], "GET", "/account", None, 401, "unauthorized")


def test_req170_a_key_issued_a_moment_ago_works_at_once(team):
    """Requirement 170. 0017: "a key issued a moment ago works on its first request."
    Issued by `plentiful key issue` in another process, and by the member through
    `POST /v1/keys`."""
    w = team.world
    w.call(team.key["engineer"], "GET", "/account", expect=200)
    printed = w.cli_json("key", "issue", team.account_id, team.id["engineer"])
    assert w.call(printed["api_key"], "GET", "/account", expect=200)["member"]["id"] == \
        team.id["engineer"]
    mine = team.call("engineer2", "POST", "/keys", {}, expect=201)
    w.call(mine["api_key"], "GET", "/account", expect=200)
