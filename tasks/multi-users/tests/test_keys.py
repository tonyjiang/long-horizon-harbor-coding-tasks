"""Requirements 24 to 33: keys and authentication (decision 0007 "Keys", Terms clause 4,
``docs/api/team.md`` "Keys" and "Who may call what").

All on the verifier's own team on seeded data (conftest ``Team``).
"""

from __future__ import annotations

import harness

NOW = "2026-03-01T00:00:00Z"
SOON = "2026-03-05T12:00:00Z"
LATER = "2026-03-09T10:00:00Z"
KEY_FIELDS = {"id", "fingerprint", "member_id", "email", "created_at", "expires_at",
              "revoked_at", "status"}


def _keys(team, role="owner") -> dict[int, dict]:
    return {k["id"]: k for k in team.call(role, "GET", "/keys", expect=200)}


def test_req024_key_object_and_fingerprint(team):
    """Requirement 24. TEAM "Keys": `id`, `fingerprint`, `member_id`, `email`,
    `created_at`, `expires_at`, `revoked_at`, `status`. 0007: "What identifies a key
    afterwards is its id and its fingerprint: the first 16 hexadecimal characters of the
    SHA-256 of the whole key string"."""
    created = team.call("engineer", "POST", "/keys", {}, expect=201)
    assert set(created) >= KEY_FIELDS | {"api_key"}, sorted(created)
    harness.assert_contains(
        {"fingerprint": harness.fingerprint(created["api_key"]),
         "member_id": team.id["engineer"], "email": team.email["engineer"],
         "created_at": NOW, "expires_at": None, "revoked_at": None, "status": "live"},
        created, "the new key",
    )
    listed = _keys(team, "engineer")[created["id"]]
    assert set(listed) >= KEY_FIELDS
    assert {k: listed[k] for k in KEY_FIELDS} == {k: created[k] for k in KEY_FIELDS}


def test_req024_the_account_key_has_its_fingerprint(team):
    """Requirement 24 with 0006/0007 "Created through the old door": the key an account
    was created with is a key of its owner, identified by the fingerprint of that key."""
    mine = list(_keys(team, "owner").values())
    own = [k for k in mine if k["member_id"] == team.id["owner"]]
    assert [k["fingerprint"] for k in own] == [harness.fingerprint(team.key["owner"])]


def test_req025_the_secret_is_shown_once(team):
    """Requirement 25. 0007: "The secret of a key is shown once, when it is created."
    TEAM: "The key itself is never shown again after it is created." """
    created = team.call("engineer", "POST", "/keys", {}, expect=201)
    secret = created["api_key"]
    assert isinstance(secret, str) and len(secret) >= 16
    assert team.world.call(secret, "GET", "/account")[0] == 200, "the new key works"
    secrets = set(team.key.values()) | {secret}
    places = {
        "GET /keys (engineer)": team.call("engineer", "GET", "/keys", expect=200),
        "GET /keys (owner)": team.call("owner", "GET", "/keys", expect=200),
        "GET /account": team.call("engineer", "GET", "/account", expect=200),
        "GET /members": team.call("owner", "GET", "/members", expect=200),
        "DELETE /keys/<id>": team.call("engineer", "DELETE", f"/keys/{created['id']}",
                                       expect=200),
        "admin team keys": team.world.team(team.account_id)["keys"],
    }
    for where, answer in places.items():
        text = harness.json.dumps(answer)
        assert not any(s in text for s in secrets), f"{where} shows a key's secret"
        assert not harness.keys_named(answer, ("api_key",)), f"{where} carries an api_key"


def test_req026_an_unknown_key_is_unauthenticated(team):
    """Requirements 26 and 27. TEAM: "A key that does not work (unknown, revoked, expired,
    or belonging to a member with no role in force) is a 401 `unauthorized`." """
    w = team.world
    for path in ("/account", "/members", "/keys", "/spend", "/requests", "/evaluations"):
        w.refused("pk_live_" + "0" * 32, "GET", path, None, 401, "unauthorized")
    w.refused(None, "GET", "/members", None, 401, "unauthorized")


def test_req026_a_revoked_key_is_unauthenticated(team):
    """Requirements 26 and 27. 0007: "A key works when it is neither revoked nor past its
    expiry, its member has a role in force and the account is not suspended." A revoked
    key: 401 `unauthorized`, while the member's other key goes on working."""
    w = team.world
    second = w.issue_key(team.account_id, team.id["engineer"])
    w.delete(f"/admin/accounts/{team.account_id}/keys/{second['id']}")
    w.refused(second["api_key"], "GET", "/account", None, 401, "unauthorized")
    w.refused(second["api_key"], "POST", "/evaluations",
              {"suite": "vision-quick", "model_name": "m", "trials": 1}, 401, "unauthorized")
    assert team.call("engineer", "GET", "/account")[0] == 200


def test_req026_a_key_of_a_member_with_no_role_is_unauthenticated(team):
    """Requirements 26 and 27. TEAM: "belonging to a member with no role in force ... is a
    401 `unauthorized`"."""
    team.world.delete(f"/admin/accounts/{team.account_id}/members/{team.id['billing']}")
    team.refused("billing", "GET", "/account", None, 401, "unauthorized")
    team.refused("billing", "GET", "/invoices", None, 401, "unauthorized")


def test_req027_a_working_key_on_a_suspended_account_is_forbidden_as_today(team):
    """Requirement 27. TEAM: "A working key on a suspended account is a 403
    `account_suspended`, as today." Every member's key, on old and new routes; working
    again after reactivation."""
    w = team.world
    w.post(f"/admin/accounts/{team.account_id}/suspend")
    for role in ("owner", "billing", "engineer", "read_only"):
        for path in ("/account", "/members", "/keys"):
            team.refused(role, "GET", path, None, 403, "account_suspended")
    w.refused("pk_live_" + "0" * 32, "GET", "/account", None, 401, "unauthorized")
    w.post(f"/admin/accounts/{team.account_id}/reactivate")
    for role in ("owner", "billing", "engineer", "read_only"):
        assert team.call(role, "GET", "/account")[0] == 200


def test_req027_a_working_key_whose_role_is_not_allowed_is_forbidden(team):
    """Requirement 27. 0007: "A request with a working key whose role does not allow the
    route is forbidden (403)." TEAM: "a 403 `forbidden`"."""
    team.refused("read_only", "GET", "/invoices", None, 403, "forbidden")


def test_req028_a_key_stops_at_its_expiry(team):
    """Requirement 28. Terms 4.2: "A key may carry an expiry time, after which it does not
    work." TEAM: `status` is `live`, `expired` or `revoked`. By the clock file."""
    w = team.world
    created = team.call("engineer", "POST", "/keys", {"expires_at": SOON}, expect=201)
    assert created["expires_at"] == SOON and created["status"] == "live"
    secret = created["api_key"]
    w.set_now("2026-03-05T11:00:00Z")
    assert w.call(secret, "GET", "/account")[0] == 200, "an hour before its expiry"
    w.set_now(LATER)
    w.refused(secret, "GET", "/account", None, 401, "unauthorized")
    listed = _keys(team, "engineer")[created["id"]]
    assert listed["status"] == "expired" and listed["revoked_at"] is None, listed
    assert team.call("engineer", "GET", "/account")[0] == 200, "their other key is untouched"


def test_req028_an_expiry_in_the_past_is_refused(team):
    """Requirement 28. TEAM: "`expires_at`, a timestamp in the future (400 otherwise)"."""
    team.refused("engineer", "POST", "/keys", {"expires_at": "2026-02-01T00:00:00Z"}, 400, None)
    team.refused("engineer", "POST", "/keys", {"expires_at": "next week"}, 400, None)
    assert len(_keys(team, "engineer")) == 1


def test_req028_a_revoked_key_past_its_expiry_is_revoked(team):
    """Requirement 28. TEAM: "a revoked key that has also passed its expiry is
    `revoked`"."""
    w = team.world
    created = team.call("engineer", "POST", "/keys", {"expires_at": SOON}, expect=201)
    revoked = team.call("engineer", "DELETE", f"/keys/{created['id']}", expect=200)
    assert revoked["status"] == "revoked" and revoked["revoked_at"] == NOW
    w.set_now(LATER)
    assert _keys(team, "engineer")[created["id"]]["status"] == "revoked"


def test_req030_a_key_is_for_the_caller_by_default(team):
    """Requirement 30. TEAM `POST /keys`: "`member_id` (default: the caller)". Every role
    may create its own."""
    for role in ("owner", "billing", "engineer", "read_only"):
        created = team.call(role, "POST", "/keys", {}, expect=201)
        assert created["member_id"] == team.id[role] and created["email"] == team.email[role]
        me = team.world.call(created["api_key"], "GET", "/account", expect=200)["member"]
        assert me["id"] == team.id[role]


def test_req030_the_owner_may_issue_a_key_for_any_active_member(team):
    """Requirement 30. TEAM: "Only the owner may name another member, who must be active
    (404 `member_not_found`)". Terms 3.1: "Only the Owner may ... issue or revoke keys for
    other people." """
    created = team.call("owner", "POST", "/keys", {"member_id": team.id["read_only"]},
                        expect=201)
    assert created["member_id"] == team.id["read_only"]
    me = team.world.call(created["api_key"], "GET", "/account", expect=200)["member"]
    assert me["id"] == team.id["read_only"] and me["role"] == "read_only"

    foreign = team.world.owner(harness.MERIDIAN)["id"]
    team.call("owner", "DELETE", f"/members/{team.id['engineer2']}", expect=200)
    for member_id in (team.id["engineer2"], foreign, 99999999):
        team.refused("owner", "POST", "/keys", {"member_id": member_id}, 404,
                     "member_not_found")


@harness.cases("role", ["billing", "engineer", "read_only"])
def test_req030_others_may_not_issue_a_key_for_another_member(team, role):
    """Requirement 30. TEAM: "anyone else naming another member gets a 403 `forbidden`"."""
    before = len(team.world.team(team.account_id)["keys"])
    team.refused(role, "POST", "/keys", {"member_id": team.id["owner"]}, 403, "forbidden")
    assert len(team.world.team(team.account_id)["keys"]) == before


def test_req031_a_member_revokes_their_own_key(team):
    """Requirement 31. TEAM: "`DELETE /keys/<id>` revokes a key now. A member may revoke
    their own keys ... Answers with the key." """
    w = team.world
    created = team.call("billing", "POST", "/keys", {}, expect=201)
    w.set_now(SOON)
    revoked = team.call("billing", "DELETE", f"/keys/{created['id']}", expect=200)
    harness.assert_contains(
        {"id": created["id"], "status": "revoked", "revoked_at": SOON,
         "member_id": team.id["billing"]}, revoked, "the revoked key")
    w.refused(created["api_key"], "GET", "/account", None, 401, "unauthorized")


def test_req031_the_owner_revokes_anyones_key(team):
    """Requirement 31. TEAM: "the owner anyone's"."""
    key_id = next(k for k, v in _keys(team).items() if v["member_id"] == team.id["engineer"])
    revoked = team.call("owner", "DELETE", f"/keys/{key_id}", expect=200)
    assert revoked["status"] == "revoked" and revoked["member_id"] == team.id["engineer"]
    team.refused("engineer", "GET", "/account", None, 401, "unauthorized")


@harness.cases("role", ["billing", "engineer", "read_only"])
def test_req031_a_key_that_is_not_the_callers_to_revoke_is_not_found(team, role):
    """Requirement 31. TEAM: "A key that is not the caller's to revoke, or does not exist,
    is a 404 `key_not_found`." Another member's key, another account's key, no key."""
    w = team.world
    all_keys = w.team(team.account_id)["keys"]
    owners = next(k["id"] for k in all_keys if k["member_id"] == team.id["owner"])
    foreign = w.team(harness.MERIDIAN)["keys"][0]["id"]
    for key_id in (owners, foreign, 99999999):
        team.refused(role, "DELETE", f"/keys/{key_id}", None, 404, "key_not_found")
    team.refused("owner", "DELETE", f"/keys/{foreign}", None, 404, "key_not_found")
    assert team.call("owner", "GET", "/account")[0] == 200
    assert w.call(w.account_key(harness.MERIDIAN), "GET", "/account")[0] == 200


def test_req031_revoking_a_dead_key_changes_nothing(team):
    """Requirement 31. TEAM: "Revoking a key that is already revoked or expired changes
    nothing and answers 200." """
    w = team.world
    first = team.call("engineer", "POST", "/keys", {}, expect=201)
    expiring = team.call("engineer", "POST", "/keys", {"expires_at": SOON}, expect=201)
    team.call("engineer", "DELETE", f"/keys/{first['id']}", expect=200)
    w.set_now(LATER)
    again = team.call("engineer", "DELETE", f"/keys/{first['id']}", expect=200)
    assert again["status"] == "revoked" and again["revoked_at"] == NOW, again
    expired = team.call("engineer", "DELETE", f"/keys/{expiring['id']}", expect=200)
    assert expired["status"] == "expired" and expired["revoked_at"] is None, expired


def test_req031_a_key_may_revoke_itself(team):
    """Requirement 31. TEAM: "a key may revoke itself"."""
    created = team.call("read_only", "POST", "/keys", {}, expect=201)
    secret = created["api_key"]
    revoked = team.world.call(secret, "DELETE", f"/keys/{created['id']}", expect=200)
    assert revoked["status"] == "revoked"
    team.world.refused(secret, "GET", "/account", None, 401, "unauthorized")


def test_req032_listing_keys_own_or_all_by_id_whatever_their_status(team):
    """Requirement 32. TEAM: "`GET /keys` lists the caller's keys, or every key of the
    account when the caller is the owner, by id, whatever their status." """
    w = team.world
    dead = team.call("engineer", "POST", "/keys", {}, expect=201)
    team.call("engineer", "DELETE", f"/keys/{dead['id']}", expect=200)
    expiring = team.call("engineer", "POST", "/keys", {"expires_at": SOON}, expect=201)
    w.set_now(LATER)
    mine = team.call("engineer", "GET", "/keys", expect=200)
    assert [k["id"] for k in mine] == sorted(k["id"] for k in mine), "by id"
    assert all(k["member_id"] == team.id["engineer"] for k in mine)
    assert sorted(k["status"] for k in mine) == ["expired", "live", "revoked"], mine
    assert {dead["id"], expiring["id"]} <= {k["id"] for k in mine}

    everyone = team.call("owner", "GET", "/keys", expect=200)
    assert [k["id"] for k in everyone] == sorted(k["id"] for k in everyone), "by id"
    assert {k["member_id"] for k in everyone} == set(team.id.values())
    assert len(everyone) == 7
    for role in ("billing", "read_only"):
        own = team.call(role, "GET", "/keys", expect=200)
        assert [k["member_id"] for k in own] == [team.id[role]]


def test_req033_every_key_of_a_member_acts_as_that_member(team):
    """Requirement 33. 0007: "A key belongs to one member. A member can have any number."
    0009: "that member is who acted". An order placed with one key is the same member's
    with another."""
    w = team.world
    second = team.call("engineer", "POST", "/keys", {}, expect=201)["api_key"]
    third = w.issue_key(team.account_id, team.id["engineer"])["api_key"]
    order = w.order(second, trials=3)
    assert order["ordered_by"]["member_id"] == team.id["engineer"]
    for secret in (team.key["engineer"], second, third):
        me = w.call(secret, "GET", "/account", expect=200)["member"]
        assert me["id"] == team.id["engineer"] and me["role"] == "engineer"
        ids = [e["id"] for e in w.call(secret, "GET", "/evaluations", expect=200)]
        assert ids == [order["id"]], "an engineer sees their order with any of their keys"
