"""Requirements 10 and 13 to 23: members, roles and addresses, through the customer routes
of ``docs/api/team.md`` (decisions 0007 and 0011, Terms clause 3).

Each test works on the verifier's own team (conftest ``Team``): a fresh account on seeded
data with an owner, a billing contact, two engineers and a read-only user. The dated side
of roles (requirements 11 and 12) needs entries that begin or end on a date, which only
the production migration creates; it is in ``test_prod_members.py``.
"""

from __future__ import annotations

import harness

NOW = "2026-03-01T00:00:00Z"
MID = "2026-03-02T09:00:00Z"
LATER = "2026-03-03T10:00:00Z"


def _members(team, role="owner") -> dict[str, dict]:
    return {m["email"]: m for m in team.call(role, "GET", "/members", expect=200)}


def _admin_member(team, member_id) -> dict:
    found = [m for m in team.world.team(team.account_id)["members"] if m["id"] == member_id]
    assert found, f"member {member_id} is not on GET /v1/admin/accounts/<id>/team"
    return found[0]


def test_req010_member_object_has_the_documented_fields(team):
    """Requirement 10. TEAM "The member object": `id`, `email`, `name`, `role`, `active`,
    `monthly_limit_usd`, `roles` ("the member's whole history, oldest first; `to` is the
    moment an entry stops being in force, or null")."""
    member = team.call(
        "owner", "POST", "/members",
        {"email": "wei.chen@verifier.example", "role": "engineer", "name": "Wei Chen",
         "monthly_limit_usd": "20000.00"},
        expect=201,
    )
    assert set(member) >= {"id", "email", "name", "role", "active", "monthly_limit_usd", "roles"}
    assert isinstance(member["id"], int)
    harness.assert_contains(
        {"email": "wei.chen@verifier.example", "name": "Wei Chen", "role": "engineer",
         "active": True, "monthly_limit_usd": "20000.00",
         "roles": [{"role": "engineer", "from": NOW, "to": None}]},
        member, "the new member",
    )


def test_req010_name_and_limit_default_to_null(team):
    """Requirement 10. TEAM: "`name` may be null ... `monthly_limit_usd` is a two-decimal
    string or null"; POST /members takes them as "optional"."""
    member = team.call(
        "owner", "POST", "/members", {"email": "plain@verifier.example", "role": "read_only"},
        expect=201,
    )
    assert member["name"] is None and member["monthly_limit_usd"] is None, member


def test_req010_limit_is_shown_with_two_decimals(team):
    """Requirement 10. TEAM: "`monthly_limit_usd` is a two-decimal string or null"."""
    member = team.call(
        "owner", "PATCH", f"/members/{team.id['engineer']}", {"monthly_limit_usd": "1500"},
        expect=200,
    )
    assert member["monthly_limit_usd"] == "1500.00", member


def test_req010_member_ids_are_unique_across_accounts(team):
    """Requirement 10. TEAM: "Member ids are unique across accounts." """
    w = team.world
    seen: dict[int, int] = {}
    for account_id in w.accounts():
        for member in w.team(account_id)["members"]:
            assert member["id"] not in seen, (
                f"member id {member['id']} is used on accounts {seen[member['id']]} and"
                f" {account_id}"
            )
            seen[member["id"]] = account_id


def test_req013_owner_cannot_be_removed(team):
    """Requirement 13. TEAM: "The owner cannot be removed: 409 `owner_required`." Terms
    3.1: "An Account has exactly one Owner at every moment." """
    team.refused("owner", "DELETE", f"/members/{team.id['owner']}", None, 409, "owner_required")
    owner = _members(team)[team.email["owner"]]
    assert owner["role"] == "owner" and owner["active"] is True
    assert team.call("owner", "GET", "/account")[0] == 200, "the owner's key still works"


def test_req014_owner_role_cannot_be_changed(team):
    """Requirement 14. TEAM: "Changing the owner's role is a 409 `owner_required`"."""
    team.refused(
        "owner", "PATCH", f"/members/{team.id['owner']}", {"role": "engineer"}, 409,
        "owner_required",
    )
    assert _members(team)[team.email["owner"]]["role"] == "owner"


def test_req014_nobody_is_given_owner_by_patch(team):
    """Requirement 14. TEAM: "giving anyone the role `owner` is a 400 `invalid_member`"."""
    team.refused(
        "owner", "PATCH", f"/members/{team.id['engineer']}", {"role": "owner"}, 400,
        "invalid_member",
    )
    members = _members(team)
    assert members[team.email["engineer"]]["role"] == "engineer"
    assert members[team.email["owner"]]["role"] == "owner"


def test_req014_nobody_is_added_as_owner(team):
    """Requirement 14. TEAM: "asking for `owner` is a 400 `invalid_member`, because
    ownership moves only by transfer." """
    team.refused(
        "owner", "POST", "/members", {"email": "second@verifier.example", "role": "owner"},
        400, "invalid_member",
    )
    assert "second@verifier.example" not in team.world.members(team.account_id)


def test_req015_transfer_makes_the_target_owner_and_the_caller_engineer(team):
    """Requirement 15. TEAM: "`POST /account/transfer` with `{"member_id": n}` makes that
    member the owner from this moment and the caller an engineer from the same moment.
    Everyone keeps their keys." 0007: "ends the old owner's entry, starts the new owner's,
    and makes the old owner an engineer, all at the same moment." """
    team.world.set_now(LATER)
    account = team.call(
        "owner", "POST", "/account/transfer", {"member_id": team.id["billing"]}, expect=200
    )
    # "Answers with the account, as GET /account now shows it to the caller."
    assert account["owner_email"] == team.email["billing"], account
    assert account["member"]["id"] == team.id["owner"]
    assert account["member"]["role"] == "engineer"

    members = team.world.members(team.account_id)
    new, old = members[team.email["billing"]], members[team.email["owner"]]
    assert new["role"] == "owner" and old["role"] == "engineer"
    assert new["roles"] == [
        {"role": "billing", "from": NOW, "to": LATER},
        {"role": "owner", "from": LATER, "to": None},
    ], new["roles"]
    assert old["roles"] == [
        {"role": "owner", "from": NOW, "to": LATER},
        {"role": "engineer", "from": LATER, "to": None},
    ], old["roles"]
    assert [m["email"] for m in members.values() if m["role"] == "owner"] == [
        team.email["billing"]
    ], "exactly one owner"
    # Everyone keeps their keys, with the scope of the new role.
    assert team.call("billing", "POST", "/members",
                     {"email": "x@verifier.example", "role": "read_only"})[0] == 201
    team.refused("owner", "POST", "/members",
                 {"email": "y@verifier.example", "role": "read_only"}, 403, "forbidden")
    assert team.call("owner", "GET", "/account")[0] == 200


def test_req015_transfer_target_must_be_an_active_member_of_the_account(team):
    """Requirement 15. TEAM: "The member must be active and not the caller (404
    `member_not_found`, 400 `invalid_member`)." """
    other_account = team.world.owner(harness.MERIDIAN)["id"]
    team.refused("owner", "POST", "/account/transfer", {"member_id": 99999999}, 404,
                 "member_not_found")
    team.refused("owner", "POST", "/account/transfer", {"member_id": other_account}, 404,
                 "member_not_found")
    team.call("owner", "DELETE", f"/members/{team.id['engineer2']}", expect=200)
    team.refused("owner", "POST", "/account/transfer", {"member_id": team.id["engineer2"]},
                 404, "member_not_found")
    team.refused("owner", "POST", "/account/transfer", {"member_id": team.id["owner"]}, 400,
                 "invalid_member")
    assert team.world.owner(team.account_id)["id"] == team.id["owner"]


def test_req016_removed_member_stays_on_record_and_returns_as_the_same_member(team):
    """Requirement 16. 0007: "A member whose last role has ended stays on record, with no
    role, and is called inactive; their history is kept, and if they come back they are
    the same member with a new entry." TEAM POST /members: "If it is that of an inactive
    member, that member becomes active again, with the same id and a new entry in
    `roles`." """
    w = team.world
    w.set_now(MID)
    gone = team.call("owner", "DELETE", f"/members/{team.id['engineer']}", expect=200)
    assert gone["id"] == team.id["engineer"]
    assert gone["active"] is False and gone["role"] is None, gone
    assert gone["roles"] == [{"role": "engineer", "from": NOW, "to": MID}], gone["roles"]
    assert team.email["engineer"] not in _members(team), "GET /members lists active members"
    record = _admin_member(team, team.id["engineer"])
    assert record["active"] is False and record["role"] is None

    w.set_now(LATER)
    back = team.call(
        "owner", "POST", "/members", {"email": team.email["engineer"], "role": "read_only"},
        expect=201,
    )
    assert back["id"] == team.id["engineer"], "a returning person is the same member"
    assert back["active"] is True and back["role"] == "read_only"
    assert back["roles"] == [
        {"role": "engineer", "from": NOW, "to": MID},
        {"role": "read_only", "from": LATER, "to": None},
    ], back["roles"]


def test_req017_adding_a_member_starts_the_role_now(team):
    """Requirement 17. TEAM: "`POST /members` adds one ... The role starts now. Answers
    201 with the member." """
    team.world.set_now(LATER)
    member = team.call(
        "owner", "POST", "/members", {"email": "new@verifier.example", "role": "billing"},
        expect=201,
    )
    assert member["roles"] == [{"role": "billing", "from": LATER, "to": None}]
    assert member["role"] == "billing" and member["active"] is True
    listed = _members(team)["new@verifier.example"]
    assert listed["id"] == member["id"]


def test_req017_adding_an_active_member_again_is_a_conflict(team):
    """Requirement 17. TEAM: "An address that, read as decision 0011 reads addresses, is
    that of an active member is a 409 `member_exists`." """
    before = team.world.team(team.account_id)["members"]
    team.refused(
        "owner", "POST", "/members", {"email": team.email["billing"], "role": "engineer"},
        409, "member_exists",
    )
    assert team.world.team(team.account_id)["members"] == before, "nothing changed"


@harness.cases("address", ["not-an-address", ""], ids=["no_at", "empty"])
def test_req017_a_bad_address_is_refused(team, address):
    """Requirement 17. TEAM: "An address that is not an email address is a 400
    `invalid_member`." (An empty address may equally be refused as a missing field, so
    only the status is checked for it.)"""
    code = "invalid_member" if address else None
    team.refused("owner", "POST", "/members", {"email": address, "role": "engineer"}, 400, code)
    assert len(_members(team)) == 5


def test_req018_role_change_ends_one_entry_and_starts_the_next(team):
    """Requirement 18. TEAM: "A new role takes effect now: the entry in force ends at this
    moment and the new one starts at it." """
    team.world.set_now(LATER)
    member = team.call(
        "owner", "PATCH", f"/members/{team.id['read_only']}", {"role": "engineer"}, expect=200
    )
    assert member["role"] == "engineer" and member["id"] == team.id["read_only"]
    assert member["roles"] == [
        {"role": "read_only", "from": NOW, "to": LATER},
        {"role": "engineer", "from": LATER, "to": None},
    ], member["roles"]


def test_req018_the_same_role_adds_no_entry(team):
    """Requirement 18. TEAM: "Giving the role the member already has changes nothing and
    adds no entry." """
    team.world.set_now(LATER)
    member = team.call(
        "owner", "PATCH", f"/members/{team.id['engineer']}", {"role": "engineer"}, expect=200
    )
    assert member["roles"] == [{"role": "engineer", "from": NOW, "to": None}], member["roles"]


def test_req018_patch_changes_name_and_limit_without_touching_the_role(team):
    """Requirement 18. TEAM: "`PATCH /members/<id>` changes `role`, `monthly_limit_usd`,
    `name`, or any of them ... `monthly_limit_usd` may be null to remove the limit"."""
    path = f"/members/{team.id['engineer']}"
    member = team.call("owner", "PATCH", path,
                       {"name": "Erin Example", "monthly_limit_usd": "750.50"}, expect=200)
    assert member["name"] == "Erin Example" and member["monthly_limit_usd"] == "750.50"
    assert member["roles"] == [{"role": "engineer", "from": NOW, "to": None}]
    member = team.call("owner", "PATCH", path, {"monthly_limit_usd": None}, expect=200)
    assert member["monthly_limit_usd"] is None and member["name"] == "Erin Example"
    assert _members(team)[team.email["engineer"]]["monthly_limit_usd"] is None


@harness.cases("amount", ["-1.00", "lots", 12.5], ids=["negative", "not_money", "float"])
def test_req018_a_bad_limit_is_refused(team, amount):
    """Requirement 18. TEAM: "a negative amount or anything that is not money is a 400."
    (0004: "The API returns both as strings. Floats are refused.")"""
    path = f"/members/{team.id['engineer']}"
    team.refused("owner", "PATCH", path, {"monthly_limit_usd": amount}, 400, None)
    assert _members(team)[team.email["engineer"]]["monthly_limit_usd"] is None


def test_req019_removing_a_member_ends_the_role_and_revokes_their_keys(team):
    """Requirement 19. TEAM: "`DELETE /members/<id>` ends the member's role now and revokes
    their keys ... Answers with the member, now inactive." 0007: "When a member becomes
    inactive their keys are revoked at that moment"."""
    w = team.world
    second = w.issue_key(team.account_id, team.id["engineer"])
    w.set_now(LATER)
    gone = team.call("owner", "DELETE", f"/members/{team.id['engineer']}", expect=200)
    assert gone["active"] is False and gone["role"] is None
    assert gone["roles"] == [{"role": "engineer", "from": NOW, "to": LATER}], gone["roles"]
    for secret in (team.key["engineer"], second["api_key"]):
        w.refused(secret, "GET", "/account", None, 401, "unauthorized")
    keys = [k for k in w.team(team.account_id)["keys"] if k["member_id"] == team.id["engineer"]]
    assert len(keys) == 2
    assert all(k["status"] == "revoked" and k["revoked_at"] == LATER for k in keys), keys


def test_req019_keys_stay_revoked_when_the_member_returns(team):
    """Requirements 19 and 29. 0007: "their keys are revoked at that moment, and stay
    revoked if the member returns." Terms 4.3: "do not start working again if the person
    later returns." """
    w = team.world
    team.call("owner", "DELETE", f"/members/{team.id['engineer']}", expect=200)
    w.set_now(LATER)
    team.call("owner", "POST", "/members",
              {"email": team.email["engineer"], "role": "engineer"}, expect=201)
    w.refused(team.key["engineer"], "GET", "/account", None, 401, "unauthorized")
    fresh = w.issue_key(team.account_id, team.id["engineer"])["api_key"]
    assert w.call(fresh, "GET", "/account")[0] == 200, "a new key for the returned member works"


@harness.cases("method", ["PATCH", "DELETE"])
def test_req020_an_id_that_is_not_an_active_member_of_the_account_is_not_found(team, method):
    """Requirement 20. TEAM: "In all three, an id that is not an active member of the
    caller's account is a 404 `member_not_found`." Unknown id, a member of another
    account, and an inactive member of this one."""
    body = {"name": "Nobody"} if method == "PATCH" else None
    foreign = team.world.owner(harness.MERIDIAN)["id"]
    team.refused("owner", method, "/members/99999999", body, 404, "member_not_found")
    team.refused("owner", method, f"/members/{foreign}", body, 404, "member_not_found")
    team.call("owner", "DELETE", f"/members/{team.id['engineer2']}", expect=200)
    team.refused("owner", method, f"/members/{team.id['engineer2']}", body, 404,
                 "member_not_found")
    assert team.world.owner(harness.MERIDIAN)["name"] != "Nobody"


def test_req021_canonical_address_is_lower_case_without_sub_address(team):
    """Requirement 21. 0011: "The canonical address of a member is the address in that
    form: lower case, no sub-address." TEAM: "`email` is the canonical address." """
    member = team.call(
        "owner", "POST", "/members",
        {"email": "Ana.Li+Evals@Verifier.Example", "role": "engineer"}, expect=201,
    )
    assert member["email"] == "ana.li@verifier.example", member["email"]
    assert "ana.li@verifier.example" in _members(team)


def test_req021_dots_and_hyphens_make_a_different_person(team):
    """Requirement 21. 0011: "Dots, hyphens and everything else still count:
    `m.bell@example.com` and `marcus.bell@example.com` are two people." """
    first = team.call("owner", "POST", "/members",
                      {"email": "m.bell@verifier.example", "role": "engineer"}, expect=201)
    for address in ("marcus.bell@verifier.example", "mbell@verifier.example",
                    "m-bell@verifier.example"):
        other = team.call("owner", "POST", "/members",
                          {"email": address, "role": "engineer"}, expect=201)
        assert other["id"] != first["id"] and other["email"] == address


@harness.cases("address", ["BILL@verifier.example", "bill+invoices@verifier.example",
                           "Bill+AP@Verifier.Example"],
               ids=["capitals", "sub_address", "both"])
def test_req022_the_same_person_under_another_spelling_is_a_conflict(team, address):
    """Requirement 22. 0011: "Adding a member whose address, read this way, is that of an
    existing member of the account is adding the same person." Addendum clause 8:
    "Addresses that differ only in capitalisation, or only in a sub-address ... are the
    same address". For an active member that is TEAM's 409 `member_exists`."""
    team.refused("owner", "POST", "/members", {"email": address, "role": "engineer"}, 409,
                 "member_exists")
    assert len(_members(team)) == 5


def test_req022_an_inactive_member_returns_under_another_spelling(team):
    """Requirements 16 and 22. 0011: "Adding a member whose address, read this way, is that
    of an existing member of the account is adding the same person." """
    team.call("owner", "DELETE", f"/members/{team.id['read_only']}", expect=200)
    back = team.call("owner", "POST", "/members",
                     {"email": "Rhea+Reports@VERIFIER.example", "role": "billing"}, expect=201)
    assert back["id"] == team.id["read_only"] and back["email"] == team.email["read_only"]


@harness.cases("role", ["owner", "billing", "engineer", "read_only"])
def test_req023_every_role_lists_the_active_members_by_id(team, role):
    """Requirement 23. TEAM: "`GET /members` lists the account's active members, by id."
    Terms 3.5: "Every Authorised User may see ... the list of the Account's Authorised
    Users". An inactive member is not listed."""
    team.world.delete(f"/admin/accounts/{team.account_id}/members/{team.id['engineer2']}")
    rows = team.call(role, "GET", "/members", expect=200)
    ids = [row["id"] for row in rows]
    assert ids == sorted(ids), "by id"
    want = {team.email[r]: r.rstrip("2") for r in ("owner", "billing", "engineer", "read_only")}
    assert {row["email"]: row["role"] for row in rows} == want
    assert all(row["active"] is True for row in rows)
