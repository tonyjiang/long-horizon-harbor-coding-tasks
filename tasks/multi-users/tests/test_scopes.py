"""Requirements 34 to 42: what each role may call (``docs/api/team.md`` "Who may call
what", Terms clause 3, decision 0009 "What an engineer sees").

All on the verifier's own team on seeded data (conftest ``Team``): owner, billing,
engineer, engineer2, read_only, one key each.
"""

from __future__ import annotations

import harness

ORDER = {"suite": "vision-quick", "model_name": "scope-model", "trials": 4}

# label -> (method, path, body). "{eval}" is an evaluation the first engineer ordered,
# "{invoice}" an invoice id that does not exist, "{member}" the read-only member.
ROUTES = {
    "order": ("POST", "/evaluations", ORDER),
    "cancel": ("POST", "/evaluations/{eval}/cancel", None),
    "unbilled": ("GET", "/charges/unbilled", None),
    "invoices": ("GET", "/invoices", None),
    "invoice": ("GET", "/invoices/{invoice}", None),
    "credits": ("GET", "/credits", None),
    "add_member": ("POST", "/members", {"email": "extra@verifier.example", "role": "read_only"}),
    "change_member": ("PATCH", "/members/{member}", {"name": "Changed"}),
    "remove_member": ("DELETE", "/members/{member}", None),
    "transfer": ("POST", "/account/transfer", {"member_id": "{member}"}),
    "set_cap": ("PUT", "/account/cap", {"monthly_cap_usd": "6000.00"}),
}
MONEY = ["unbilled", "invoices", "invoice", "credits"]
MANAGE = ["add_member", "change_member", "remove_member", "transfer", "set_cap"]
FORBIDDEN = (
    [("billing", r) for r in ["order", "cancel"] + MANAGE]
    + [("engineer", r) for r in MONEY + MANAGE]
    + [("read_only", r) for r in ["order", "cancel"] + MONEY + MANAGE]
)
REQ = {"billing": "034", "engineer": "036", "read_only": "035"}


def _fill(team, label, evaluation_id=1):
    method, path, body = ROUTES[label]
    path = (path.replace("{eval}", str(evaluation_id)).replace("{invoice}", "99999999")
            .replace("{member}", str(team.id["read_only"])))
    if isinstance(body, dict) and body.get("member_id") == "{member}":
        body = {"member_id": team.id["read_only"]}
    return method, path, body


def _state(team) -> tuple:
    admin = team.world.team(team.account_id)
    evaluations = team.world.pages(f"/admin/evaluations?account_id={team.account_id}")
    return (admin["members"], admin["account"].get("monthly_cap_usd"),
            [(e["id"], e["status"]) for e in evaluations])


@harness.cases("role, route", FORBIDDEN)
def test_req034_036_role_is_forbidden(team, role, route):
    """Requirements 34 (billing), 35 (read-only), 36 (engineer) and 40 (member management
    and the cap are the owner's). TEAM table, and: ""no" is a 403 `forbidden`, whatever
    the request says." Terms 3.2: "A Billing Contact may not order or cancel evaluations."
    3.3: an Engineer "does not see invoices, uninvoiced charges or credit." 3.4: "A
    Read-only User may not order or cancel evaluations and does not see invoices,
    uninvoiced charges or credit." 3.1: "Only the Owner may add and remove Authorised
    Users, change their Roles, set the limits of clause 5". Nothing changes."""
    evaluation_id = team.order("engineer", trials=4)["id"]
    before = _state(team)
    method, path, body = _fill(team, route, evaluation_id)
    team.refused(role, method, path, body, 403, "forbidden")
    assert _state(team) == before, "a forbidden request changed something"


def test_req034_billing_sees_money_and_every_evaluation(team):
    """Requirement 34. Terms 3.2: "A Billing Contact may see the Account's invoices, its
    charges not yet invoiced and its credit, and may see the Account's evaluations." """
    first = team.order("engineer", trials=4)["id"]
    second = team.order("owner", trials=4)["id"]
    for path in ("/charges/unbilled", "/invoices", "/credits"):
        assert team.call("billing", "GET", path)[0] == 200, path
    team.refused("billing", "GET", "/invoices/99999999", None, 404, None)
    listed = [e["id"] for e in team.call("billing", "GET", "/evaluations", expect=200)]
    assert sorted(listed) == [first, second]
    for evaluation_id in (first, second):
        assert team.call("billing", "GET", f"/evaluations/{evaluation_id}")[0] == 200


def test_req035_read_only_sees_every_evaluation_and_event(team):
    """Requirement 35. Terms 3.4: "A Read-only User may see all of the Account's
    evaluations." TEAM table: `GET /evaluations`, `GET /evaluations/<id>`, `GET /events`
    are "all" for read_only."""
    first = team.order("engineer", trials=4)["id"]
    second = team.order("engineer2", trials=4)["id"]
    listed = [e["id"] for e in team.call("read_only", "GET", "/evaluations", expect=200)]
    assert sorted(listed) == [first, second]
    assert team.call("read_only", "GET", f"/evaluations/{second}")[0] == 200
    events = team.call("read_only", "GET", "/events", expect=200)
    assert {e["payload"].get("evaluation_id") for e in events} >= {first, second}


def test_req036_engineer_may_order_and_cancel_their_own(team):
    """Requirement 36. Terms 3.3: "An Engineer may order evaluations, and may see and
    cancel the evaluations that Engineer ordered." """
    order = team.order("engineer", trials=4)
    assert team.call("engineer", "GET", f"/evaluations/{order['id']}")[0] == 200
    cancelled = team.call("engineer", "POST", f"/evaluations/{order['id']}/cancel", expect=200)
    assert cancelled["status"] == "cancelled"


def test_req037_engineer_lists_only_their_own_evaluations(team):
    """Requirement 37. 0009: "for a member whose role is `engineer`, `GET /v1/evaluations`
    lists only evaluations with that member in `ordered_by`". Orders by another engineer,
    the owner and an operator are not there."""
    w = team.world
    mine = [team.order("engineer", trials=4)["id"], team.order("engineer", trials=8)["id"]]
    others = [team.order("engineer2", trials=4)["id"], team.order("owner", trials=4)["id"]]
    operator = w.cli_json("evaluation", "submit", "--account", team.account_id, "--suite",
                          "vision-quick", "--model", "ops", "--trials", "4")["id"]
    rows = w.pages("/evaluations", key=team.key["engineer"])
    assert sorted(e["id"] for e in rows) == mine
    assert all(e["ordered_by"]["member_id"] == team.id["engineer"] for e in rows)
    rows = w.pages("/evaluations?status=queued", key=team.key["engineer"])
    assert sorted(e["id"] for e in rows) == mine, "filters do not widen what an engineer sees"
    everyone = sorted(e["id"] for e in w.pages("/evaluations", key=team.key["owner"]))
    assert everyone == sorted(mine + others + [operator])


def test_req037_another_members_evaluation_does_not_exist_for_an_engineer(team):
    """Requirement 37. 0009: "an evaluation ordered by anyone else does not exist (404, as
    for another account's)". TEAM: "anyone else's is a 404 `evaluation_not_found`." On
    show and on cancel; the evaluation is untouched."""
    w = team.world
    theirs = team.order("engineer2", trials=4)["id"]
    owners = team.order("owner", trials=4)["id"]
    operator = w.cli_json("evaluation", "submit", "--account", team.account_id, "--suite",
                          "vision-quick", "--model", "ops", "--trials", "4")["id"]
    for evaluation_id in (theirs, owners, operator):
        team.refused("engineer", "GET", f"/evaluations/{evaluation_id}", None, 404,
                     "evaluation_not_found")
        team.refused("engineer", "POST", f"/evaluations/{evaluation_id}/cancel", None, 404,
                     "evaluation_not_found")
        assert w.evaluation(evaluation_id)["status"] == "queued"
    assert team.call("engineer2", "GET", f"/evaluations/{theirs}")[0] == 200


def test_req038_engineer_events_are_those_of_their_own_evaluations(team):
    """Requirement 38. 0009: "`GET /v1/events` carries only the events of the engineer's
    own evaluations. Members in the other three roles see the whole account, as a key
    always has." """
    w = team.world
    mine = team.order("engineer", trials=4)["id"]
    theirs = team.order("engineer2", trials=4)["id"]
    operator = w.cli_json("evaluation", "submit", "--account", team.account_id, "--suite",
                          "vision-quick", "--model", "ops", "--trials", "4")["id"]
    team.call("engineer2", "POST", f"/evaluations/{theirs}/cancel", expect=200)
    w.deliver(mine)
    seen = w.pages("/events", key=team.key["engineer"])
    assert seen, "the engineer sees the events of their own evaluation"
    assert {e["payload"].get("evaluation_id") for e in seen} == {mine}
    assert {"evaluation.submitted", "evaluation.completed"} <= {e["name"] for e in seen}
    for role in ("owner", "billing", "read_only"):
        whole = w.pages("/events", key=team.key[role])
        assert {e["payload"].get("evaluation_id") for e in whole} >= {mine, theirs, operator}
        assert len(whole) > len(seen)


def test_req039_owner_may_cancel_any_evaluation(team):
    """Requirement 39. TEAM table: `POST /evaluations/<id>/cancel` is "any" for the owner
    and "own" for an engineer. Terms 3.1: "The Owner may do anything any other Role may
    do." """
    w = team.world
    theirs = team.order("engineer", trials=4)["id"]
    operator = w.cli_json("evaluation", "submit", "--account", team.account_id, "--suite",
                          "vision-quick", "--model", "ops", "--trials", "4")["id"]
    for evaluation_id in (theirs, operator):
        answer = team.call("owner", "POST", f"/evaluations/{evaluation_id}/cancel", expect=200)
        assert answer["status"] == "cancelled"
        assert answer["cancelled_by"]["member_id"] == team.id["owner"]


def test_req040_owner_manages_members_and_the_cap(team):
    """Requirement 40. Terms 3.1: "Only the Owner may add and remove Authorised Users,
    change their Roles, set the limits of clause 5 and issue or revoke keys for other
    people." Every management route answers the owner."""
    for label, status in (("add_member", 201), ("change_member", 200), ("set_cap", 200),
                          ("remove_member", 200)):
        method, path, body = _fill(team, label)
        got, payload = team.call("owner", method, path, body)
        assert got == status, f"owner {method} {path}: {got} {payload}"
    account = team.call("owner", "GET", "/account", expect=200)
    assert account["monthly_cap_usd"] == "6000.00"


@harness.cases("role", ["owner", "billing", "engineer", "read_only"])
def test_req040_every_role_reads_the_common_routes(team, role):
    """Requirements 23, 40 and Terms 3.5: "Every Authorised User may see the Account's
    details, the catalogue and prices, quotes, the list of the Account's Authorised Users,
    their own keys and the record of their own requests." TEAM table rows 1, 6 and 8."""
    for path in ("/account", "/suites", "/prices", "/members", "/spend", "/keys", "/requests",
                 "/evaluations", "/events"):
        status, payload = team.call(role, "GET", path)
        assert status == 200, f"{role} GET {path}: {status} {payload}"
    quote = team.call(role, "POST", "/evaluations/quote",
                      {"suite": "vision-quick", "trials": 10}, expect=200)
    assert quote["charge_usd"] == "40.00"


def test_req041_scope_follows_the_role_in_force_at_the_request(team):
    """Requirement 41. Terms 4.2: "A key may do what its holder's Role allows at the
    moment it is used, and nothing else." 0007 "What a key may do". The same key before
    and after its holder's role changes."""
    team.refused("read_only", "POST", "/evaluations", ORDER, 403, "forbidden")
    team.call("owner", "PATCH", f"/members/{team.id['read_only']}", {"role": "engineer"},
              expect=200)
    assert team.call("read_only", "POST", "/evaluations", ORDER)[0] == 201
    team.refused("billing", "POST", "/evaluations", ORDER, 403, "forbidden")
    assert team.call("billing", "GET", "/invoices")[0] == 200
    team.call("owner", "PATCH", f"/members/{team.id['billing']}", {"role": "read_only"},
              expect=200)
    team.refused("billing", "GET", "/invoices", None, 403, "forbidden")
    team.call("owner", "PATCH", f"/members/{team.id['engineer']}", {"role": "billing"},
              expect=200)
    assert team.call("engineer", "GET", "/credits")[0] == 200
    team.refused("engineer", "POST", "/evaluations", ORDER, 403, "forbidden")


def test_req041_an_engineer_turned_billing_sees_every_evaluation(team):
    """Requirement 41 with 37: what a member sees follows the role in force too. 0009:
    "Members in the other three roles see the whole account"."""
    mine = team.order("engineer", trials=4)["id"]
    theirs = team.order("engineer2", trials=4)["id"]
    team.call("owner", "PATCH", f"/members/{team.id['engineer']}", {"role": "billing"},
              expect=200)
    listed = [e["id"] for e in team.call("engineer", "GET", "/evaluations", expect=200)]
    assert sorted(listed) == [mine, theirs]


@harness.cases("role", ["owner", "billing", "engineer", "read_only"])
def test_req042_account_shows_the_cap_and_the_calling_member(team, role):
    """Requirement 42. TEAM: "`GET /account` gains two fields: `monthly_cap_usd`, and
    `member`, the calling member as a member object." The existing fields stay (0006:
    `owner_email` "is the address of the member who is the owner now")."""
    team.world.put(f"/admin/accounts/{team.account_id}/cap", {"monthly_cap_usd": "900.00"})
    account = team.call(role, "GET", "/account", expect=200)
    harness.assert_contains(
        {"id": team.account_id, "name": "Verifier Co", "owner_email": team.email["owner"],
         "status": "active", "monthly_cap_usd": "900.00",
         "member": {"id": team.id[role], "email": team.email[role], "role": role,
                    "active": True, "monthly_limit_usd": None,
                    "roles": [{"role": role, "from": "2026-03-01T00:00:00Z", "to": None}]}},
        account, f"GET /account for the {role}",
    )
    assert "api_key" not in account


def test_req038_an_engineer_cannot_reach_another_members_events_by_filter(team):
    """Requirement 38 (no leak through a filter). 0009: "`GET /v1/events` carries only the
    events of the engineer's own evaluations." Asking for another member's evaluation by
    `evaluation_id` gives the engineer none of its events."""
    w = team.world
    team.order("engineer", trials=4)
    theirs = team.order("engineer2", trials=4)["id"]
    status, payload = team.call("engineer", "GET", f"/events?evaluation_id={theirs}")
    assert status in (200, 404), (status, payload)
    if status == 200:
        leaked = [e for e in payload["data"]
                  if (e.get("payload") or {}).get("evaluation_id") == theirs]
        assert not leaked, f"the engineer sees events of evaluation {theirs}: {leaked[:2]}"
    seen = team.call("engineer2", "GET", f"/events?evaluation_id={theirs}", expect=200)
    assert seen, "its orderer sees them"


def test_req023_nothing_of_another_account_is_visible_to_any_role(team):
    """Requirements 23, 32 and 49 across accounts. TEAM: "`GET /members` lists the
    account's active members"; "`GET /keys` lists the caller's keys, or every key of the
    account when the caller is the owner"; `GET /requests` gives "the caller's own, or
    the whole account's when the caller is the owner". 0009: another account's evaluation
    is a 404. Meridian Labs (seeded) has an owner, a key and request rows of its own:
    none of them reaches any member of the verifier's team."""
    w = team.world
    meridian_key = w.account_key(harness.MERIDIAN)
    w.call(meridian_key, "GET", "/account", expect=200)
    meridian_eval = w.pages(f"/admin/evaluations?account_id={harness.MERIDIAN}")[0]["id"]
    meridian = w.team(harness.MERIDIAN)
    their_members = {m["id"] for m in meridian["members"]}
    their_keys = {k["id"] for k in meridian["keys"]}
    for role in ("owner", "billing", "engineer", "read_only"):
        members = {m["id"] for m in team.call(role, "GET", "/members", expect=200)}
        assert not members & their_members, role
        keys = {k["id"] for k in team.call(role, "GET", "/keys", expect=200)}
        assert not keys & their_keys, role
        rows = w.pages("/requests", key=team.key[role])
        assert all(r["member_id"] in team.id.values() or r["member_id"] is None
                   for r in rows), role
        team.refused(role, "GET", f"/evaluations/{meridian_eval}", None, 404,
                     "evaluation_not_found")
        for key_id in their_keys:
            team.refused(role, "DELETE", f"/keys/{key_id}", None, 404, "key_not_found")
    w.call(meridian_key, "GET", "/account", expect=200)
