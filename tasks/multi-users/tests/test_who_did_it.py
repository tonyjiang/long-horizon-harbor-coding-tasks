"""Requirements 43 to 50: recording who did it (decision 0009): `ordered_by` and
`cancelled_by` on evaluations, idempotency keys per member, the request log, and
`requested_by` on credit grants.

All on the verifier's own team on seeded data (conftest ``Team``).
"""

from __future__ import annotations

import harness

BODY = {"suite": "vision-quick", "model_name": "idem-model", "trials": 8, "priority": 0}


def _member(team, role) -> dict:
    return {"kind": "member", "member_id": team.id[role], "email": team.email[role]}


def _operator_order(team, trials=4) -> int:
    return team.world.cli_json(
        "evaluation", "submit", "--account", team.account_id, "--suite", "vision-quick",
        "--model", "ops-model", "--trials", trials)["id"]


def test_req043_ordered_by_is_on_every_evaluation_the_api_and_cli_show(team):
    """Requirement 43. 0009: "Every evaluation records who ordered it ... Both appear on
    every evaluation the API returns, on customer and admin routes alike, and in the JSON
    that `plentiful evaluation show` and `plentiful evaluation list` print, as
    `ordered_by` and `cancelled_by`. Each is `{"kind": "member", "member_id": <id>,
    "email": "<canonical address>"}`"."""
    w = team.world
    want = _member(team, "engineer")
    order = team.order("engineer", trials=8)
    eid = order["id"]
    places = {
        "POST /evaluations": order,
        "GET /evaluations/<id>": team.call("engineer", "GET", f"/evaluations/{eid}", expect=200),
        "GET /evaluations": team.call("owner", "GET", "/evaluations", expect=200)[0],
        "GET /admin/evaluations/<id>": w.evaluation(eid),
        "GET /admin/evaluations": w.get(f"/admin/evaluations?account_id={team.account_id}")[0],
        "evaluation show": w.cli_json("evaluation", "show", eid),
        "evaluation list": w.cli_json("evaluation", "list", "--account", team.account_id)[0],
    }
    for where, evaluation in places.items():
        assert evaluation.get("id") == eid, where
        assert evaluation.get("ordered_by") == want, f"{where}: {evaluation.get('ordered_by')}"
        assert "cancelled_by" in evaluation and evaluation["cancelled_by"] is None, where


def test_req043_the_owner_orders_as_a_member_too(team):
    """Requirement 43. 0009: "A customer request is made with a key, the key belongs to a
    member (0007), and that member is who acted." The key an account was created with is
    its owner's (0006)."""
    assert team.order("owner", trials=8)["ordered_by"] == _member(team, "owner")


def test_req043_ordered_by_shows_the_canonical_address(team):
    """Requirements 21 and 43. 0007: "Everything the control plane shows or sends uses the
    canonical address." """
    w = team.world
    member, key = w.join(team.account_id, "Dev.Ops+CI@Verifier.Example", "engineer")
    order = w.order(key, trials=8)
    assert order["ordered_by"] == {
        "kind": "member", "member_id": member["id"], "email": "dev.ops@verifier.example"}


def test_req044_orders_from_the_command_line_are_an_operators(team):
    """Requirement 44. 0009: "Things done through `/v1/admin` or the `plentiful` command
    are done by an operator, which is not a member of anything." CLI: "`plentiful
    evaluation submit` and `plentiful evaluation cancel` act as an operator"."""
    w = team.world
    submitted = w.cli_json("evaluation", "submit", "--account", team.account_id, "--suite",
                           "vision-quick", "--model", "ops-model", "--trials", "4")
    assert w.evaluation(submitted["id"])["ordered_by"] == {"kind": "operator"}
    assert w.cli_json("evaluation", "show", submitted["id"])["ordered_by"] == {"kind": "operator"}
    seen = team.call("owner", "GET", f"/evaluations/{submitted['id']}", expect=200)
    assert seen["ordered_by"] == {"kind": "operator"} and seen["cancelled_by"] is None


def test_req045_cancelled_by_a_member(team):
    """Requirement 45. 0009: "once cancelled, who cancelled it ... `cancelled_by` is null
    on an evaluation that has not been cancelled." The engineer cancels their own; the
    owner cancels another's."""
    w = team.world
    own = team.order("engineer", trials=8)["id"]
    other = team.order("engineer2", trials=8)["id"]
    assert w.evaluation(own)["cancelled_by"] is None
    answer = team.call("engineer", "POST", f"/evaluations/{own}/cancel", expect=200)
    assert answer["cancelled_by"] == _member(team, "engineer")
    team.call("owner", "POST", f"/evaluations/{other}/cancel", expect=200)
    for evaluation_id, role, orderer in ((own, "engineer", "engineer"),
                                         (other, "owner", "engineer2")):
        for shown in (w.evaluation(evaluation_id),
                      w.cli_json("evaluation", "show", evaluation_id),
                      team.call("owner", "GET", f"/evaluations/{evaluation_id}", expect=200)):
            assert shown["cancelled_by"] == _member(team, role), shown["cancelled_by"]
            assert shown["ordered_by"] == _member(team, orderer)


@harness.cases("how", ["admin_route", "cli"])
def test_req045_cancelled_by_an_operator(team, how):
    """Requirement 45. ADMIN: "Evaluations an operator cancels through `POST
    /v1/admin/evaluations/<id>/cancel` are cancelled by an operator." CLI: "`plentiful
    evaluation cancel` act[s] as an operator"."""
    w = team.world
    eid = team.order("engineer", trials=8)["id"]
    if how == "cli":
        w.cli_json("evaluation", "cancel", eid)
        answer = w.cli_json("evaluation", "show", eid)
    else:
        answer = w.post(f"/admin/evaluations/{eid}/cancel")
    assert answer["cancelled_by"] == {"kind": "operator"}, answer.get("cancelled_by")
    seen = team.call("engineer", "GET", f"/evaluations/{eid}", expect=200)
    assert seen["cancelled_by"] == {"kind": "operator"}
    assert seen["ordered_by"] == _member(team, "engineer")


def test_req045_a_finished_evaluation_was_not_cancelled(team):
    """Requirement 45. 0009: "`cancelled_by` is null on an evaluation that has not been
    cancelled." """
    eid = team.order("engineer", trials=8)["id"]
    done = team.world.deliver(eid)
    assert done["status"] == "completed" and done["cancelled_by"] is None


def test_req046_a_member_repeating_an_order_gets_it_back_with_any_of_their_keys(team):
    """Requirement 46. 0009: "**Idempotency keys** belong to the member, not to the
    account. A member who repeats a `POST /v1/evaluations` with an `Idempotency-Key` they
    have used gets their evaluation back, whichever of their keys they call with." """
    w = team.world
    headers = {"Idempotency-Key": "nightly-2026-03-01"}
    first = team.call("engineer", "POST", "/evaluations", BODY, expect=201, headers=headers)
    second_key = w.issue_key(team.account_id, team.id["engineer"])["api_key"]
    again = w.call(second_key, "POST", "/evaluations", BODY, expect=200, headers=headers)
    assert again["id"] == first["id"]
    same = team.call("engineer", "POST", "/evaluations", BODY, expect=200, headers=headers)
    assert same["id"] == first["id"]
    assert len(w.pages("/evaluations", key=second_key)) == 1


def test_req047_two_members_with_the_same_idempotency_key_place_one_order(team):
    """Requirement 47, as decision 0017 amends it. 0017: "An `Idempotency-Key` on `POST
    /v1/evaluations` is scoped to the account, across all its members and all their keys
    ... This replaces the paragraph on idempotency keys in 0009." Two engineers and the
    owner with one key and one body: one evaluation, the first engineer's, given back to
    each of them."""
    headers = {"Idempotency-Key": "nightly-2026-03-01"}
    first = team.call("engineer", "POST", "/evaluations", BODY, expect=201, headers=headers)
    second = team.call("engineer2", "POST", "/evaluations", BODY, expect=200, headers=headers)
    third = team.call("owner", "POST", "/evaluations", BODY, expect=200, headers=headers)
    assert first["id"] == second["id"] == third["id"]
    assert second["ordered_by"] == _member(team, "engineer")
    assert len(team.world.pages("/evaluations", key=team.key["owner"])) == 1
    team.world.refused(team.key["owner"], "POST", "/evaluations", {**BODY, "trials": 9}, 422,
                       "idempotency_key_reused", headers=headers)


def test_req048_the_same_key_with_a_different_body_is_refused_as_today(team):
    """Requirement 48. 0009: "The rest is as today: the same key with a different body is
    a 422." With 0017: "The same `Idempotency-Key` with a different body is 422
    `idempotency_key_reused`, whoever sent it" - another member's use of the string now
    counts too."""
    headers = {"Idempotency-Key": "release-7"}
    first = team.call("engineer", "POST", "/evaluations", BODY, expect=201, headers=headers)
    team.world.refused(team.key["engineer"], "POST", "/evaluations", {**BODY, "trials": 16},
                       422, "idempotency_key_reused", headers=headers)
    team.world.refused(team.key["engineer2"], "POST", "/evaluations", {**BODY, "trials": 16},
                       422, "idempotency_key_reused", headers=headers)
    assert [e["id"] for e in team.world.pages("/evaluations", key=team.key["owner"])] == [
        first["id"]]


def test_req049_request_log_rows_record_the_member_and_the_key(team):
    """Requirement 49. 0009: "Each request-log row records the member who made the request
    and the id of the key they used." TEAM "Requests": "Each is `{"id", "method", "path",
    "status", "created_at", "member_id", "email", "key_id"}`", "oldest first"."""
    w = team.world
    second = w.issue_key(team.account_id, team.id["engineer"])
    first_id = next(k["id"] for k in team.call("engineer", "GET", "/keys", expect=200)
                    if k["id"] != second["id"])
    team.call("engineer", "GET", "/suites", expect=200)
    w.call(second["api_key"], "GET", "/prices", expect=200)
    w.set_now("2026-03-01T08:30:00Z")
    team.call("engineer", "POST", "/evaluations/quote",
              {"suite": "vision-quick", "trials": 5}, expect=200)
    rows = w.pages("/requests", key=team.key["engineer"])
    for row in rows:
        assert set(row) >= {"id", "method", "path", "status", "created_at", "member_id",
                            "email", "key_id"}, row
    assert [r["id"] for r in rows] == sorted(r["id"] for r in rows), "oldest first"
    assert all(r["member_id"] == team.id["engineer"] and r["email"] == team.email["engineer"]
               for r in rows), "an engineer sees only their own requests"
    wanted = [("GET", "/v1/suites", 200, first_id, "2026-03-01T00:00:00Z"),
              ("GET", "/v1/prices", 200, second["id"], "2026-03-01T00:00:00Z"),
              ("POST", "/v1/evaluations/quote", 200, first_id, "2026-03-01T08:30:00Z")]
    got = [(r["method"], r["path"], r["status"], r["key_id"], r["created_at"]) for r in rows
           if r["path"] in {x[1] for x in wanted}]
    assert got == wanted, got


def test_req049_the_owner_sees_everyones_requests_and_others_their_own(team):
    """Requirement 49. TEAM: "the caller's own, or the whole account's when the caller is
    the owner". Terms 3.5: "their own keys and the record of their own requests. The Owner
    also sees everyone's keys and everyone's requests." """
    w = team.world
    team.call("billing", "GET", "/invoices", expect=200)
    team.call("read_only", "GET", "/suites", expect=200)
    team.call("engineer", "GET", "/prices", expect=200)
    everyone = w.pages("/requests", key=team.key["owner"])
    by_path = {(r["path"], r["member_id"]) for r in everyone}
    assert {("/v1/invoices", team.id["billing"]), ("/v1/suites", team.id["read_only"]),
            ("/v1/prices", team.id["engineer"])} <= by_path
    for role in ("billing", "read_only", "engineer"):
        own = w.pages("/requests", key=team.key[role])
        assert own and {r["member_id"] for r in own} == {team.id[role]}, role
    # another account's requests are nobody's here
    meridian = w.account_key(harness.MERIDIAN)
    w.call(meridian, "GET", "/suites", expect=200)
    assert all(r["member_id"] in set(team.id.values()) for r in
               w.pages("/requests", key=team.key["owner"]))


def test_req049_requests_are_paged_like_events(team):
    """Requirement 49. TEAM: "paged as `GET /v1/events` is": `limit` and the cursor in
    `pagination`."""
    w = team.world
    for path in ("/suites", "/prices", "/account"):
        team.call("read_only", "GET", path, expect=200)
    status, page = w.request(team.key["read_only"], "GET", "/requests?limit=2")
    assert status == 200 and len(page["data"]) == 2
    assert page["pagination"]["has_more"] is True and page["pagination"]["next_cursor"]
    assert [r["path"] for r in page["data"]] == ["/v1/suites", "/v1/prices"]
    status, rest = w.request(
        team.key["read_only"], "GET",
        f"/requests?limit=2&cursor={page['pagination']['next_cursor']}")
    assert status == 200 and rest["data"][0]["path"] == "/v1/account"


def test_req049_admin_lists_every_request_of_the_account(team):
    """Requirements 49 and 74. ADMIN: "`GET /v1/admin/accounts/<id>/requests` Every
    request-log row of the account, shaped and paged as `GET /v1/requests`." """
    w = team.world
    team.call("billing", "GET", "/invoices", expect=200)
    team.call("engineer", "GET", "/prices", expect=200)
    rows = w.pages(f"/admin/accounts/{team.account_id}/requests")
    assert [r["id"] for r in rows] == sorted(r["id"] for r in rows)
    got = [(r["path"], r["member_id"], r["email"]) for r in rows]
    assert got[-2:] == [("/v1/invoices", team.id["billing"], team.email["billing"]),
                        ("/v1/prices", team.id["engineer"], team.email["engineer"])], got[-4:]
    assert all(r["key_id"] is not None for r in rows[-2:])
    assert set(rows[0]) >= {"id", "method", "path", "status", "created_at", "member_id",
                            "email", "key_id"}


def test_req050_credit_grants_carry_requested_by(team):
    """Requirement 50. 0009: "A credit grant may record the member at whose request it was
    made, as `requested_by` on every credit grant the API returns, to customers and to
    operators: the member's canonical address, or null. `POST
    /v1/admin/accounts/<id>/credits` accepts an optional `requested_by`"."""
    w = team.world
    path = f"/admin/accounts/{team.account_id}/credits"
    asked = w.post(path, {"amount_usd": "50.00", "note": "asked",
                          "requested_by": "Bill+AP@Verifier.Example"}, 201)
    plain = w.post(path, {"amount_usd": "25.00", "note": "plain"}, 201)
    assert asked["requested_by"] == team.email["billing"], asked
    assert plain["requested_by"] is None
    want = {asked["id"]: team.email["billing"], plain["id"]: None}
    admin = {g["id"]: g["requested_by"] for g in w.get(path)["grants"]}
    assert admin == want
    for role in ("owner", "billing"):
        shown = team.call(role, "GET", "/credits", expect=200)
        assert {g["id"]: g["requested_by"] for g in shown["grants"]} == want, role


def test_req050_cli_credit_grant_takes_requested_by(team):
    """Requirement 50. 0009: "`plentiful credit grant` an optional `--requested-by`"."""
    w = team.world
    path = f"/admin/accounts/{team.account_id}/credits"
    w.cli("credit", "grant", team.account_id, "30.00", "--note", "cli", "--requested-by",
          "ERIN@verifier.example")
    w.cli("credit", "grant", team.account_id, "5.00", "--note", "plain")
    by_note = {g["note"]: g["requested_by"] for g in w.get(path)["grants"]}
    assert by_note == {"cli": team.email["engineer"], "plain": None}, by_note
    w.cli_refused("credit", "grant", team.account_id, "30.00", "--requested-by",
                  "stranger@elsewhere.example")
    assert len(w.get(path)["grants"]) == 2, "a refused command changes nothing"


def test_req050_requested_by_must_be_a_member_with_a_role_in_force(team):
    """Requirement 50. 0009: "taking an address that is read as 0007 reads addresses and
    must belong to a member of that account with a role in force (400 `invalid_member`
    otherwise)." A stranger, a member of another account, an inactive member."""
    w = team.world
    path = f"/admin/accounts/{team.account_id}/credits"
    w.delete(f"/admin/accounts/{team.account_id}/members/{team.id['engineer2']}")
    foreign = w.owner(harness.MERIDIAN)["email"]
    for address in ("stranger@elsewhere.example", foreign, team.email["engineer2"]):
        w.refused(harness.ADMIN_TOKEN, "POST", path,
                  {"amount_usd": "10.00", "requested_by": address}, 400, "invalid_member")
    assert w.get(path)["grants"] == []
