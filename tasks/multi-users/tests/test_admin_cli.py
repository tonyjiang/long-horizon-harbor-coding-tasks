"""Requirements 3 to 6, 9 and 71 to 79: the old names read anew (decision 0006), the admin
routes of ``docs/api/admin-multi-users.md`` and the commands of ``docs/api/cli-multi-users.md``.

All on the verifier's own team on seeded data (conftest ``Team``) unless a test says
otherwise.
"""

from __future__ import annotations

import csv
import io
import json

import harness

NOW = "2026-03-01T00:00:00Z"
LATER = "2026-03-03T10:00:00Z"
ADMIN = harness.expected("admin_get.json")


def _base(team) -> str:
    return f"/admin/accounts/{team.account_id}"


# -- 0006: owner_email and api_key ---------------------------------------------------


def test_req003_owner_email_is_the_owner_now_wherever_an_account_is_shown(team):
    """Requirement 3. 0006: "**`owner_email`** is the address of the member who is the
    owner now, in the canonical spelling of 0007. That holds wherever the field appears on
    an account: `GET /v1/account`, the admin account routes, `plentiful account list`."
    After a transfer every one of them shows the new owner."""
    w = team.world
    w.post(f"{_base(team)}/transfer", {"member_id": team.id["engineer"]})
    want = team.email["engineer"]
    for role in ("owner", "engineer", "billing"):
        assert team.call(role, "GET", "/account", expect=200)["owner_email"] == want
    assert w.accounts()[team.account_id]["owner_email"] == want
    listed = {a["id"]: a for a in w.cli_json("account", "list")}
    assert listed[team.account_id]["owner_email"] == want
    assert w.team(team.account_id)["account"]["owner_email"] == want
    suspended = w.post(f"{_base(team)}/suspend")
    assert suspended["owner_email"] == want
    assert w.post(f"{_base(team)}/reactivate")["owner_email"] == want


def test_req004_receivables_name_whom_an_invoice_would_be_addressed_to(world):
    """Requirement 4. 0006: "On `GET /v1/admin/receivables` and `plentiful invoice
    receivables` the field says whom to chase for money, so there it is the address an
    invoice issued now would be addressed to (0008)." Seeded Quillfeather has an invoice
    outstanding; it gets a billing contact, then a second, then loses both."""
    w = world
    account_id = 6

    def chase() -> tuple[str, str]:
        api = {r["account_id"]: r for r in w.get("/admin/receivables")}
        cli = {r["account_id"]: r for r in w.cli_json("invoice", "receivables")}
        return api[account_id]["owner_email"], cli[account_id]["owner_email"]

    owner = w.accounts()[account_id]["owner_email"]
    assert chase() == (owner, owner)
    w.set_now("2026-03-02T00:00:00Z")
    first = w.add_member(account_id, "Imogen.Hart+AP@quillfeather.example", "billing")
    assert chase() == ("imogen.hart@quillfeather.example",) * 2
    w.set_now("2026-03-03T00:00:00Z")
    second = w.add_member(account_id, "aa@quillfeather.example", "billing")
    assert chase() == ("imogen.hart@quillfeather.example",) * 2, "the longest-standing"
    w.delete(f"/admin/accounts/{account_id}/members/{first['id']}")
    assert chase() == ("aa@quillfeather.example",) * 2
    w.delete(f"/admin/accounts/{account_id}/members/{second['id']}")
    assert chase() == (owner, owner)
    assert w.accounts()[account_id]["owner_email"] == owner, "the account's owner_email"


def test_req005_api_key_is_the_owners_earliest_working_key(team):
    """Requirement 5. 0006: "**`api_key`**, on the admin account routes and in `plentiful
    account list`, is the owner's key: of the keys that belong to the member who is the
    owner now and that work now, the one created first, lowest id first among keys created
    at the same moment. It is null when the owner holds no working key." """
    w = team.world

    def shown():
        api = w.accounts()[team.account_id]["api_key"]
        cli = {a["id"]: a for a in w.cli_json("account", "list")}[team.account_id]["api_key"]
        assert api == cli == w.team(team.account_id)["account"]["api_key"]
        return api

    original = team.key["owner"]
    assert shown() == original
    w.set_now("2026-03-02T00:00:00Z")
    second = w.issue_key(team.account_id, team.id["owner"], expires_at="2026-03-05T00:00:00Z")
    third = w.issue_key(team.account_id, team.id["owner"])
    fourth = w.issue_key(team.account_id, team.id["owner"])
    assert third["id"] < fourth["id"]
    assert shown() == original, "the one created first"
    first_id = next(k["id"] for k in w.team(team.account_id)["keys"]
                    if k["fingerprint"] == harness.fingerprint(original))
    w.delete(f"{_base(team)}/keys/{first_id}")
    assert shown() == second["api_key"], "the next one created"
    w.set_now("2026-03-06T00:00:00Z")
    assert shown() == third["api_key"], "an expired key does not work; lowest id of the two"
    w.delete(f"{_base(team)}/keys/{third['id']}")
    w.delete(f"{_base(team)}/keys/{fourth['id']}")
    assert shown() is None


def test_req005_api_key_follows_the_owner_through_a_transfer(team):
    """Requirement 5. 0006: "the keys that belong to the member who is the owner now"."""
    w = team.world
    w.post(f"{_base(team)}/transfer", {"member_id": team.id["billing"]})
    assert w.accounts()[team.account_id]["api_key"] == team.key["billing"]
    nokey = w.add_member(team.account_id, "nokey@verifier.example", "read_only")
    w.post(f"{_base(team)}/transfer", {"member_id": nokey["id"]})
    assert w.accounts()[team.account_id]["api_key"] is None
    assert team.call("owner", "GET", "/account")[0] == 200, "the first owner's key still works"


@harness.cases("how", ["admin_route", "cli"])
def test_req006_the_old_door_creates_account_owner_and_first_key(world, how):
    """Requirement 6. 0006: "`POST /v1/admin/accounts` and `plentiful account create`
    still take a name and an `owner_email` and still answer with the new account and its
    `api_key`. They create the account, its first member, who is the owner from that
    moment, and that member's first key." """
    w = world
    w.set_now(LATER)
    if how == "cli":
        account = w.cli_json("account", "create", "Fresh Co", "Boss+Evals@Fresh.Example")
    else:
        account = w.post("/admin/accounts",
                         {"name": "Fresh Co", "owner_email": "Boss+Evals@Fresh.Example"}, 201)
    harness.assert_contains(
        {"name": "Fresh Co", "owner_email": "boss@fresh.example", "status": "active",
         "created_at": LATER}, account, "the new account")
    secret = account["api_key"]
    assert isinstance(secret, str) and secret
    team = w.team(account["id"])
    assert len(team["members"]) == 1 and len(team["keys"]) == 1, team
    member, key = team["members"][0], team["keys"][0]
    harness.assert_contains(
        {"email": "boss@fresh.example", "role": "owner", "active": True,
         "monthly_limit_usd": None, "roles": [{"role": "owner", "from": LATER, "to": None}]},
        member, "its first member")
    harness.assert_contains(
        {"fingerprint": harness.fingerprint(secret), "member_id": member["id"],
         "created_at": LATER, "expires_at": None, "revoked_at": None, "status": "live"},
        key, "its first key")
    assert team["account"]["monthly_cap_usd"] is None and team["merged_from"] == []
    me = w.call(secret, "GET", "/account", expect=200)
    assert me["member"]["id"] == member["id"] and me["owner_email"] == "boss@fresh.example"
    assert w.order(secret, trials=4)["ordered_by"]["member_id"] == member["id"]


# -- requirement 9 -------------------------------------------------------------------

HIDDEN = ("job", "gpu", "instance", "cost", "aws", "margin")


def test_req009_customer_routes_say_nothing_about_jobs_gpus_or_cost(team):
    """Requirement 9. 0006: "Customers still see nothing about jobs, GPUs, instances or
    cost. The new routes of `docs/api/team.md` follow the same rule." TEAM: "nothing in
    any answer says anything about jobs, GPUs or what an evaluation costs us." Every
    customer route, old and new, with an evaluation that ran on a GPU and was charged."""
    w = team.world
    eid = team.order("owner", trials=40)["id"]
    w.deliver(eid)
    other = team.order("engineer", trials=40)["id"]
    team.call("owner", "POST", f"/evaluations/{other}/cancel", expect=200)
    key_id = team.call("owner", "POST", "/keys", {"member_id": team.id["read_only"]},
                       expect=201)["id"]
    calls = [
        ("GET", "/account", None), ("GET", "/suites", None), ("GET", "/prices", None),
        ("POST", "/evaluations/quote", {"suite": "vision-quick", "trials": 3}),
        ("GET", "/evaluations", None), ("GET", f"/evaluations/{eid}", None),
        ("GET", f"/evaluations/{other}", None), ("GET", "/events", None),
        ("GET", "/charges/unbilled", None), ("GET", "/invoices", None),
        ("GET", "/credits", None), ("GET", "/members", None), ("GET", "/spend", None),
        ("GET", "/keys", None), ("GET", "/requests", None),
        ("POST", "/members", {"email": "extra@verifier.example", "role": "read_only"}),
        ("PATCH", f"/members/{team.id['engineer2']}", {"name": "E Two"}),
        ("PUT", "/account/cap", {"monthly_cap_usd": "9000.00"}),
        ("DELETE", f"/keys/{key_id}", None),
        ("DELETE", f"/members/{team.id['read_only']}", None),
        ("POST", "/evaluations", {"suite": "vision-quick", "model_name": "m", "trials": 2}),
        ("POST", "/account/transfer", {"member_id": team.id["billing"]}),
    ]
    leaks = []
    for method, path, body in calls:
        status, payload = team.call("owner", method, path, body)
        assert status in (200, 201), f"{method} {path}: {status} {payload}"
        leaks += [f"{method} /v1{path}: {where}" for where in harness.keys_named(payload, HIDDEN)]
    assert not leaks, "customer answers name operator-side things:\n  " + "\n  ".join(leaks)


# -- admin routes ----------------------------------------------------------------------


def test_req071_admin_team_shows_everything_about_one_account(team):
    """Requirement 71. ADMIN: "`account` is the account as `GET /v1/admin/accounts` lists
    it, plus `monthly_cap_usd`. `members` is every member the account has or has had,
    inactive ones included, by id. `keys` is every key of those members, by id, whatever
    its status. `merged_from` ... is empty for most accounts." """
    w = team.world
    w.put(f"{_base(team)}/cap", {"monthly_cap_usd": "20000.00"})
    w.delete(f"{_base(team)}/members/{team.id['engineer2']}")
    extra = w.issue_key(team.account_id, team.id["engineer"])
    w.delete(f"{_base(team)}/keys/{extra['id']}")
    answer = w.team(team.account_id)
    assert set(answer) >= {"account", "members", "keys", "merged_from"}
    listed = w.accounts()[team.account_id]
    harness.assert_contains({**listed, "monthly_cap_usd": "20000.00"}, answer["account"],
                            "`account` on the team route")
    members = answer["members"]
    assert [m["id"] for m in members] == sorted(team.id.values()), "every member, by id"
    by_id = {m["id"]: m for m in members}
    assert by_id[team.id["engineer2"]]["active"] is False
    assert by_id[team.id["engineer2"]]["role"] is None
    keys = answer["keys"]
    assert [k["id"] for k in keys] == sorted(k["id"] for k in keys) and len(keys) == 6
    statuses = {k["id"]: k["status"] for k in keys}
    assert statuses[extra["id"]] == "revoked"
    assert sorted(statuses.values()) == ["live"] * 4 + ["revoked"] * 2
    assert not harness.keys_named(keys, ("api_key",)), "secrets are shown once"
    assert answer["merged_from"] == []


def test_req072_admin_member_routes_do_what_the_owners_do(team):
    """Requirement 72. ADMIN: "`POST /v1/admin/accounts/<id>/members`, `PATCH ...` and
    `DELETE ...` do for an operator what `POST /members`, `PATCH /members/<id>` and
    `DELETE /members/<id>` do for an owner, with the same bodies, checks, status codes and
    answers." """
    w = team.world
    base = _base(team)
    w.set_now(LATER)
    added = w.post(f"{base}/members", {"email": "New.Hire+x@Verifier.example",
                                       "role": "engineer", "name": "New Hire",
                                       "monthly_limit_usd": "100.00"}, 201)
    harness.assert_contains(
        {"email": "new.hire@verifier.example", "name": "New Hire", "role": "engineer",
         "active": True, "monthly_limit_usd": "100.00",
         "roles": [{"role": "engineer", "from": LATER, "to": None}]}, added, "POST answer")
    w.advance(1)
    changed = w.patch(f"{base}/members/{added['id']}",
                      {"role": "billing", "monthly_limit_usd": None})
    assert changed["role"] == "billing" and changed["monthly_limit_usd"] is None
    assert [r["role"] for r in changed["roles"]] == ["engineer", "billing"]
    gone = w.delete(f"{base}/members/{team.id['engineer']}")
    assert gone["active"] is False and gone["role"] is None
    team.refused("engineer", "GET", "/account", None, 401, "unauthorized")


def test_req072_admin_member_routes_make_the_same_checks(team):
    """Requirement 72. ADMIN: "with the same bodies, checks, status codes and answers":
    `owner_required`, `invalid_member`, `member_exists`, `member_not_found`."""
    w = team.world
    base = _base(team)
    token = harness.ADMIN_TOKEN
    before = w.team(team.account_id)
    w.refused(token, "DELETE", f"{base}/members/{team.id['owner']}", None, 409,
              "owner_required")
    w.refused(token, "PATCH", f"{base}/members/{team.id['owner']}", {"role": "billing"}, 409,
              "owner_required")
    w.refused(token, "PATCH", f"{base}/members/{team.id['billing']}", {"role": "owner"}, 400,
              "invalid_member")
    w.refused(token, "POST", f"{base}/members", {"email": "x@verifier.example",
                                                 "role": "owner"}, 400, "invalid_member")
    w.refused(token, "POST", f"{base}/members", {"email": "nonsense", "role": "billing"}, 400,
              "invalid_member")
    w.refused(token, "POST", f"{base}/members", {"email": "ERIN+z@verifier.example",
                                                 "role": "billing"}, 409, "member_exists")
    w.refused(token, "PATCH", f"{base}/members/99999999", {"name": "x"}, 404,
              "member_not_found")
    foreign = w.owner(harness.MERIDIAN)["id"]
    w.refused(token, "DELETE", f"{base}/members/{foreign}", None, 404, "member_not_found")
    w.refused(token, "PATCH", f"{base}/members/{team.id['engineer']}",
              {"monthly_limit_usd": "-1.00"}, 400, None)
    assert w.team(team.account_id) == before, "refused requests change nothing"


def test_req072_admin_transfer_and_cap_answer_as_the_team_route(team):
    """Requirement 72. ADMIN: "`POST /v1/admin/accounts/<id>/transfer` with `{"member_id":
    n}` makes that member the owner now and the former owner an engineer ... Answers as
    `GET /v1/admin/accounts/<id>/team`." And `PUT .../cap`: "sets or, with null, removes
    the cap. Answers as `GET /v1/admin/accounts/<id>/team`." """
    w = team.world
    base = _base(team)
    w.set_now(LATER)
    answer = w.post(f"{base}/transfer", {"member_id": team.id["read_only"]})
    assert answer == w.team(team.account_id)
    members = {m["id"]: m for m in answer["members"]}
    assert members[team.id["read_only"]]["role"] == "owner"
    assert members[team.id["owner"]]["role"] == "engineer"
    assert members[team.id["owner"]]["roles"][-1] == {
        "role": "engineer", "from": LATER, "to": None}
    assert members[team.id["read_only"]]["roles"][-1] == {
        "role": "owner", "from": LATER, "to": None}
    assert answer["account"]["owner_email"] == team.email["read_only"]
    assert answer["account"]["api_key"] == team.key["read_only"]
    answer = w.put(f"{base}/cap", {"monthly_cap_usd": "123.00"})
    assert answer == w.team(team.account_id)
    assert answer["account"]["monthly_cap_usd"] == "123.00"
    assert w.put(f"{base}/cap", {"monthly_cap_usd": None})["account"]["monthly_cap_usd"] is None


def test_req072_admin_transfer_checks_the_member(team):
    """Requirement 72. ADMIN: "The member must be active (404 `member_not_found`) and not
    already the owner (400 `invalid_member`)." """
    w = team.world
    base = _base(team)
    token = harness.ADMIN_TOKEN
    w.delete(f"{base}/members/{team.id['engineer2']}")
    w.refused(token, "POST", f"{base}/transfer", {"member_id": team.id["engineer2"]}, 404,
              "member_not_found")
    w.refused(token, "POST", f"{base}/transfer", {"member_id": 99999999}, 404,
              "member_not_found")
    w.refused(token, "POST", f"{base}/transfer", {"member_id": team.id["owner"]}, 400,
              "invalid_member")
    assert w.owner(team.account_id)["id"] == team.id["owner"]


def test_req073_admin_issues_and_revokes_keys(team):
    """Requirement 73. ADMIN: "`POST /v1/admin/accounts/<id>/keys` with `{"member_id": n}`
    and an optional `expires_at` creates a key for an active member of the account.
    Answers 201 with the key object plus `api_key`, the key itself, this once." "`DELETE
    /v1/admin/accounts/<id>/keys/<key_id>` revokes a key of the account now (404
    `key_not_found` if it is not one). Answers with the key." """
    w = team.world
    base = _base(team)
    w.set_now(LATER)
    issued = w.post(f"{base}/keys", {"member_id": team.id["billing"],
                                     "expires_at": "2026-04-01T00:00:00Z"}, 201)
    harness.assert_contains(
        {"fingerprint": harness.fingerprint(issued["api_key"]),
         "member_id": team.id["billing"], "email": team.email["billing"], "created_at": LATER,
         "expires_at": "2026-04-01T00:00:00Z", "revoked_at": None, "status": "live"},
        issued, "the issued key")
    me = w.call(issued["api_key"], "GET", "/account", expect=200)
    assert me["member"]["id"] == team.id["billing"]
    revoked = w.delete(f"{base}/keys/{issued['id']}")
    harness.assert_contains({"id": issued["id"], "status": "revoked", "revoked_at": LATER},
                            revoked, "the revoked key")
    assert "api_key" not in revoked
    w.refused(issued["api_key"], "GET", "/account", None, 401, "unauthorized")
    foreign = w.team(harness.MERIDIAN)["keys"][0]["id"]
    for key_id in (foreign, 99999999):
        w.refused(harness.ADMIN_TOKEN, "DELETE", f"{base}/keys/{key_id}", None, 404,
                  "key_not_found")
    assert w.call(w.account_key(harness.MERIDIAN), "GET", "/account")[0] == 200


def test_req075_an_unknown_account_is_not_found_on_every_team_route(team):
    """Requirement 75. ADMIN: "In every route here an account id that does not exist, or
    that belonged to an account since merged into another, is a 404 `account_not_found`."
    (A merged-away id is checked on production in test_prod_accounts.py.)"""
    w = team.world
    base = "/admin/accounts/999999"
    calls = [
        ("GET", f"{base}/team", None),
        ("POST", f"{base}/members", {"email": "a@b.example", "role": "engineer"}),
        ("PATCH", f"{base}/members/{team.id['engineer']}", {"name": "x"}),
        ("DELETE", f"{base}/members/{team.id['engineer']}", None),
        ("POST", f"{base}/transfer", {"member_id": team.id["engineer"]}),
        ("PUT", f"{base}/cap", {"monthly_cap_usd": None}),
        ("POST", f"{base}/keys", {"member_id": team.id["engineer"]}),
        ("DELETE", f"{base}/keys/1", None),
        ("GET", f"{base}/requests", None),
        ("GET", f"{base}/spend", None),
    ]
    for method, path, body in calls:
        w.refused(harness.ADMIN_TOKEN, method, path, body, 404, "account_not_found")
    assert w.member(team.account_id, team.email["engineer"])["active"] is True


def test_req075_team_routes_need_the_admin_token(team):
    """Requirement 75 / ADMIN: "the admin bearer token is required (anything else is a
    401)". A customer key, even the owner's, is not it."""
    w = team.world
    for token in (team.key["owner"], "wrong-token"):
        for method, path in (("GET", f"{_base(team)}/team"), ("GET", f"{_base(team)}/spend"),
                             ("GET", f"{_base(team)}/requests")):
            w.refused(token, method, path, None, 401, None)


# -- the command line ------------------------------------------------------------------


def test_req076_member_commands_print_the_api_objects(team):
    """Requirement 76. CLI: "`member list` prints active members, and with `--all`
    inactive ones too. The others do what the admin routes of the same purpose do ... and
    print the member"; "with `--format json` they print the same objects the API
    returns"."""
    w = team.world
    aid = team.account_id
    w.set_now(LATER)
    added = w.cli_json("member", "add", aid, "Cli.Person+x@Verifier.Example", "--role",
                       "engineer", "--name", "Cli Person", "--limit", "250.00")
    harness.assert_contains(
        {"email": "cli.person@verifier.example", "name": "Cli Person", "role": "engineer",
         "active": True, "monthly_limit_usd": "250.00",
         "roles": [{"role": "engineer", "from": LATER, "to": None}]}, added, "member add")
    changed = w.cli_json("member", "set-role", aid, added["id"], "read_only")
    assert changed["id"] == added["id"] and changed["role"] == "read_only"
    limited = w.cli_json("member", "set-limit", aid, added["id"], "75.00")
    assert limited["monthly_limit_usd"] == "75.00"
    assert w.cli_json("member", "set-limit", aid, added["id"], "none")[
        "monthly_limit_usd"] is None
    removed = w.cli_json("member", "remove", aid, team.id["engineer2"])
    assert removed["id"] == team.id["engineer2"] and removed["active"] is False

    active = w.cli_json("member", "list", aid)
    everyone = w.cli_json("member", "list", aid, "--all")
    team_now = w.team(aid)["members"]
    assert active == [m for m in team_now if m["active"]]
    assert everyone == team_now
    assert team.id["engineer2"] not in [m["id"] for m in active]


def test_req076_account_commands_print_the_account(team):
    """Requirement 76. CLI: "or for the two `account` commands the account as `plentiful
    account list` prints one." """
    w = team.world
    aid = team.account_id
    answer = w.cli_json("account", "transfer", aid, team.id["engineer"])
    listed = {a["id"]: a for a in w.cli_json("account", "list")}[aid]
    assert not harness.differences(listed, answer), (answer, listed)
    assert answer["owner_email"] == team.email["engineer"]
    assert answer["api_key"] == team.key["engineer"]
    assert w.owner(aid)["id"] == team.id["engineer"]
    assert w.member(aid, team.email["owner"])["role"] == "engineer"
    answer = w.cli_json("account", "set-cap", aid, "6000.00")
    assert answer["id"] == aid and answer["owner_email"] == team.email["engineer"]
    assert w.team(aid)["account"]["monthly_cap_usd"] == "6000.00"
    w.cli("account", "set-cap", aid, "none")
    assert w.team(aid)["account"]["monthly_cap_usd"] is None


def test_req076_key_commands(team):
    """Requirement 76. CLI: "`key issue` prints the key object with `api_key`, the only
    time the key is shown." `key list ACCOUNT_ID`, `key issue ACCOUNT_ID MEMBER_ID
    [--expires TIMESTAMP]`, `key revoke ACCOUNT_ID KEY_ID`."""
    w = team.world
    aid = team.account_id
    issued = w.cli_json("key", "issue", aid, team.id["read_only"], "--expires",
                        "2026-06-01T00:00:00Z")
    harness.assert_contains(
        {"fingerprint": harness.fingerprint(issued["api_key"]),
         "member_id": team.id["read_only"], "email": team.email["read_only"],
         "expires_at": "2026-06-01T00:00:00Z", "revoked_at": None, "status": "live"},
        issued, "key issue")
    assert w.call(issued["api_key"], "GET", "/account", expect=200)["member"]["id"] == (
        team.id["read_only"])
    listed = w.cli_json("key", "list", aid)
    assert listed == w.team(aid)["keys"]
    assert not harness.keys_named(listed, ("api_key",))
    w.cli("key", "revoke", aid, issued["id"])
    w.refused(issued["api_key"], "GET", "/account", None, 401, "unauthorized")
    assert {k["id"]: k["status"] for k in w.team(aid)["keys"]}[issued["id"]] == "revoked"


def test_req076_commands_the_api_would_refuse_fail_and_change_nothing(team):
    """Requirement 76. CLI: "A command that the API would refuse fails with a non-zero
    exit status and the reason on standard error, changing nothing." """
    w = team.world
    aid = team.account_id
    before = w.team(aid)
    refused = [
        ("member", "add", aid, team.email["billing"], "--role", "engineer"),
        ("member", "add", aid, "new@verifier.example", "--role", "owner"),
        ("member", "add", aid, "not-an-address", "--role", "engineer"),
        ("member", "set-role", aid, team.id["owner"], "engineer"),
        ("member", "set-role", aid, team.id["engineer"], "owner"),
        ("member", "set-limit", aid, team.id["engineer"], "-5.00"),
        ("member", "remove", aid, team.id["owner"]),
        ("member", "remove", aid, 99999999),
        ("member", "list", 999999),
        ("account", "transfer", aid, team.id["owner"]),
        ("account", "transfer", 999999, team.id["engineer"]),
        ("account", "set-cap", aid, "-1.00"),
        ("key", "issue", aid, 99999999),
        ("key", "revoke", aid, 99999999),
    ]
    for args in refused:
        w.cli_refused(*args)
    assert w.team(aid) == before


# -- importing members -----------------------------------------------------------------

HEADER = "account_id,email,name,role,monthly_limit_usd\n"


def _write(team, text: str) -> str:
    path = team.world.var_dir / "members.csv"
    path.write_text(HEADER + text)
    return str(path)


def test_req077_import_members_adds_moves_and_updates(team):
    """Requirement 77. CLI "Importing members": "A row for somebody who is not an active
    member of that account adds them in that role from now, as `POST /members` would. A
    row for an active member moves them to that role from now if it differs from the one
    they hold, and sets their name and limit to the row's, an empty limit meaning none."
    "A successful import emits `import.completed`." """
    w = team.world
    aid = team.account_id
    w.patch(f"{_base(team)}/members/{team.id['engineer2']}", {"monthly_limit_usd": "900.00"})
    w.advance(1)
    w.delete(f"{_base(team)}/members/{team.id['read_only']}")
    w.set_now(LATER)
    path = _write(team, (
        f"{aid},Nadia.Rahman+Team@Verifier.Example,Nadia Rahman,engineer,1200.00\n"
        f"{aid},{team.email['engineer']},Erin Example,billing,\n"
        f"{aid},EMIL@verifier.example,Emil Example,engineer,\n"
        f"{aid},{team.email['read_only']},Rhea Example,engineer,300\n"
        f"{harness.MERIDIAN},analyst@meridianlabs.example,,read_only,\n"
    ))
    events_before = len(w.events(100000, "import.completed"))
    w.cli("import", "members", path)
    members = w.members(aid)
    harness.assert_contains(
        {"name": "Nadia Rahman", "role": "engineer", "active": True,
         "monthly_limit_usd": "1200.00",
         "roles": [{"role": "engineer", "from": LATER, "to": None}]},
        members["nadia.rahman@verifier.example"], "a new person")
    harness.assert_contains(
        {"id": team.id["engineer"], "name": "Erin Example", "role": "billing",
         "monthly_limit_usd": None,
         "roles": [{"role": "engineer", "from": NOW, "to": LATER},
                   {"role": "billing", "from": LATER, "to": None}]},
        members[team.email["engineer"]], "an active member moved to another role")
    harness.assert_contains(
        {"id": team.id["engineer2"], "name": "Emil Example", "role": "engineer",
         "monthly_limit_usd": None,
         "roles": [{"role": "engineer", "from": NOW, "to": None}]},
        members[team.email["engineer2"]], "an active member in the same role: limit removed")
    harness.assert_contains(
        {"id": team.id["read_only"], "name": "Rhea Example", "role": "engineer",
         "active": True, "monthly_limit_usd": "300.00"},
        members[team.email["read_only"]], "an inactive member returns")
    assert len(members[team.email["read_only"]]["roles"]) == 2
    other = w.members(harness.MERIDIAN)["analyst@meridianlabs.example"]
    assert other["role"] == "read_only" and other["monthly_limit_usd"] is None
    events = w.events(100000, "import.completed")
    assert len(events) == events_before + 1, "a successful import emits import.completed"


def test_req077_import_members_is_all_or_nothing_with_line_numbers(team):
    """Requirement 77. CLI: "`role` may not be `owner`, and a row may not change the
    owner's role ... The file is all or nothing: every row is checked, and if any is wrong
    nothing is imported, each problem is reported with its line number, and the command
    fails." (The header is line 1, as in the other importers.)"""
    w = team.world
    aid = team.account_id
    before = w.team(aid)
    events_before = len(w.events(100000, "import.completed"))
    path = _write(team, (
        f"{aid},good.one@verifier.example,Good One,engineer,10.00\n"       # line 2: fine
        f"{aid},second.boss@verifier.example,,owner,\n"                    # line 3
        f"{aid},{team.email['owner']},,engineer,\n"                        # line 4
        f"999999,nobody@verifier.example,,engineer,\n"                     # line 5
        f"{aid},not-an-address,,engineer,\n"                               # line 6
        f"{aid},fine.too@verifier.example,,read_only,\n"                   # line 7: fine
        f"{aid},bad.money@verifier.example,,engineer,lots\n"               # line 8
        f"{aid},bad.role@verifier.example,,emperor,\n"                     # line 9
    ))
    proc = w.cli_refused("import", "members", path)
    report = proc.stderr + proc.stdout
    for line in (3, 4, 5, 6, 8, 9):
        assert f"line {line}" in report, f"no problem reported for line {line}:\n{report}"
    for line in (2, 7):
        assert f"line {line}," not in report and f"line {line}:" not in report, (
            f"line {line} is fine but was reported:\n{report}")
    assert w.team(aid) == before, "nothing is imported when any row is wrong"
    assert len(w.events(100000, "import.completed")) == events_before


def test_req077_import_members_dry_run_imports_nothing(team):
    """Requirement 77. CLI: "`--dry-run` checks and imports nothing." """
    w = team.world
    aid = team.account_id
    before = w.team(aid)
    path = _write(team, f"{aid},dry.run@verifier.example,Dry Run,engineer,10.00\n"
                        f"{aid},{team.email['billing']},,read_only,\n")
    w.cli("import", "members", path, "--dry-run")
    assert w.team(aid) == before
    bad = _write(team, f"{aid},dry.run@verifier.example,Dry Run,owner,\n")
    proc = w.cli_refused("import", "members", bad, "--dry-run")
    assert "line 2" in proc.stderr + proc.stdout


# -- the member_spend report -----------------------------------------------------------

COLUMNS = ["account", "member", "evaluations", "trials", "charge_usd"]


def _report(world, *params) -> dict:
    args = ["report", "run", "member_spend"]
    for param in params:
        args += ["-p", param]
    return world.cli_json(*args)


def _row(row) -> tuple:
    return (row["account"], row["member"], int(row["evaluations"]), int(row["trials"]),
            harness.money(row["charge_usd"]))


def test_req078_member_spend_is_listed_with_its_columns(shared_world):
    """Requirement 78. CLI: "with the columns `account` ..., `member` ..., `evaluations`
    ..., `trials` ... and `charge_usd` ... It is listed by `plentiful report list` like
    the others." """
    names = [row["name"] for row in shared_world.cli_json("report", "list")]
    assert "member_spend" in names, names
    proc = shared_world.cli("report", "run", "member_spend", "-p", "start=2026-01-01", "-p",
                            "end=2026-02-01", "--format", "csv")
    rows = list(csv.reader(io.StringIO(proc.stdout)))
    assert rows[0] == COLUMNS, rows[0]


@harness.cases("month", ["2025-11", "2026-01", "2026-02"])
def test_req078_member_spend_on_seeded_history_is_each_accounts_owner(shared_world, month):
    """Requirement 78 with 0014 rule 1 ("its key is that member's") and rule 4 ("An
    evaluation with no such line was ordered with its account's key and nobody signed
    in"): on seeded data every past evaluation was ordered by its account's one member, so
    the report has one row per account with charges in the period, equal to the legacy
    margin by account. "Rows are sorted by account name, then member. The totals row sums
    the last three columns." """
    year, number = int(month[:4]), int(month[5:])
    end = f"{year + (number == 12)}-{number % 12 + 1:02d}-01"
    report = _report(shared_world, f"start={month}-01", f"end={end}")
    legacy = next(e["body"]["data"] for e in ADMIN["margin"]
                  if e["path"] == f"/admin/margin/by-account?month={month}")
    owners = {a["name"]: a["owner_email"] for a in ADMIN["accounts"][0]["body"]["data"]}
    want = sorted(
        (r["account_name"], owners[r["account_name"]], r["evaluations_charged"],
         r["trials_charged"], r["charge_usd"])
        for r in legacy if r["trials_charged"]
    )
    got = [_row(r) for r in report["rows"]]
    assert got == want, f"rows: {got}\nexpected: {want}"
    totals = report["totals"]
    assert int(totals["evaluations"]) == sum(r[2] for r in want)
    assert int(totals["trials"]) == sum(r[3] for r in want)
    assert harness.usd(totals["charge_usd"]) == sum(harness.usd(r[4]) for r in want)


def test_req078_member_spend_groups_by_ordering_member_and_operator(team):
    """Requirement 78. CLI: "One row per account and ordering member with charges in that
    period ... `member` (the canonical address of the member who ordered the evaluations,
    or `operator`), `evaluations` (how many evaluations those charges are for), `trials`
    (trials charged) and `charge_usd`." "the report covers shards that finished on or
    after `start` and before `end`"."""
    w = team.world
    w.set_now("2026-03-10T00:00:00Z")
    w.deliver(team.order("engineer", trials=40)["id"])
    w.deliver(team.order("engineer", trials=80)["id"])
    w.deliver(team.order("owner", trials=10)["id"])
    partly = team.order("engineer2", trials=100)["id"]          # one of three shards delivers
    w.post(f"/admin/jobs/{w.start(partly)[0]['id']}/result", {"trials_passed": 1})
    ops = w.cli_json("evaluation", "submit", "--account", team.account_id, "--suite",
                     "swe-long-horizon", "--model", "ops", "--trials", "10")["id"]
    w.deliver(ops)
    team.order("engineer", trials=40)                           # never delivered: no charge
    want = [
        ("Verifier Co", team.email["engineer2"], 1, 40, "160.00"),
        ("Verifier Co", team.email["engineer"], 2, 120, "480.00"),
        ("Verifier Co", team.email["owner"], 1, 10, "40.00"),
        ("Verifier Co", "operator", 1, 10, "135.00"),
    ]
    assert sorted(want, key=lambda r: r[1]) == want, "the expectation is sorted by member"
    report = _report(w, "start=2026-03-10", "end=2026-03-11")
    assert [_row(r) for r in report["rows"]] == want
    totals = report["totals"]
    assert (int(totals["evaluations"]), int(totals["trials"]),
            harness.money(totals["charge_usd"])) == (5, 180, "815.00")
    assert _report(w, "start=2026-03-11", "end=2026-04-01")["rows"] == []
    assert _report(w, "start=2026-03-01", "end=2026-03-10")["rows"] == []


# -- events ----------------------------------------------------------------------------


def _last(world, name: str) -> dict:
    events = world.events(5, name)
    assert events, f"no {name} event was recorded"
    return events[-1]


def test_req079_team_changes_are_recorded_in_the_event_log(team):
    """Requirement 79. CLI "Events": "The changes above are recorded in the event log like
    other state changes, under the names `member.added`, `member.role_changed`,
    `member.removed`, `account.transferred`, `key.issued` and `key.revoked`, each with at
    least `account_id` and `member_id` in its payload." """
    w = team.world
    aid = team.account_id
    added = w.cli_json("member", "add", aid, "event.person@verifier.example", "--role",
                       "engineer")
    assert _last(w, "member.added")["payload"].items() >= {
        "account_id": aid, "member_id": added["id"]}.items()
    w.cli("member", "set-role", aid, added["id"], "billing")
    assert _last(w, "member.role_changed")["payload"].items() >= {
        "account_id": aid, "member_id": added["id"]}.items()
    issued = w.cli_json("key", "issue", aid, added["id"])
    assert _last(w, "key.issued")["payload"].items() >= {
        "account_id": aid, "member_id": added["id"]}.items()
    w.cli("key", "revoke", aid, issued["id"])
    assert _last(w, "key.revoked")["payload"].items() >= {
        "account_id": aid, "member_id": added["id"]}.items()
    w.cli("member", "remove", aid, added["id"])
    assert _last(w, "member.removed")["payload"].items() >= {
        "account_id": aid, "member_id": added["id"]}.items()
    w.cli("account", "transfer", aid, team.id["engineer"])
    payload = _last(w, "account.transferred")["payload"]
    assert payload.get("account_id") == aid
    assert payload.get("member_id") in (team.id["engineer"], team.id["owner"]), payload


def test_req079_the_same_changes_by_an_owner_are_recorded_too(team):
    """Requirement 79, through the customer routes: "recorded in the event log like other
    state changes"."""
    w = team.world
    aid = team.account_id
    added = team.call("owner", "POST", "/members",
                      {"email": "api.person@verifier.example", "role": "engineer"}, expect=201)
    team.call("owner", "PATCH", f"/members/{added['id']}", {"role": "read_only"}, expect=200)
    key = team.call("owner", "POST", "/keys", {"member_id": added["id"]}, expect=201)
    team.call("owner", "DELETE", f"/keys/{key['id']}", expect=200)
    team.call("owner", "DELETE", f"/members/{added['id']}", expect=200)
    team.call("owner", "POST", "/account/transfer", {"member_id": team.id["billing"]},
              expect=200)
    for name in ("member.added", "member.role_changed", "key.issued", "key.revoked",
                 "member.removed"):
        assert _last(w, name)["payload"].items() >= {
            "account_id": aid, "member_id": added["id"]}.items(), name
    assert _last(w, "account.transferred")["payload"].get("account_id") == aid
