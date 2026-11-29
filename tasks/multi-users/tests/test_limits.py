"""Requirements 62 to 70: spending limits (decision 0010 as amended by 0012; Terms clause
5 as amended by Addendum 1).

All on the verifier's own team on seeded data (conftest ``Team``), which starts the month
with nothing delivered and nothing open. vision-quick costs $4.00 a trial and runs 40
trials to a shard.
"""

from __future__ import annotations

import harness

ZERO = "0.00"


def _limit(team, role, amount):
    team.call("owner", "PATCH", f"/members/{team.id[role]}", {"monthly_limit_usd": amount},
              expect=200)


def _cap(team, amount):
    team.call("owner", "PUT", "/account/cap", {"monthly_cap_usd": amount}, expect=200)


def _spend(team, role):
    return team.call(role, "GET", "/spend", expect=200)


def _evaluations(team) -> int:
    return len(team.world.pages(f"/admin/evaluations?account_id={team.account_id}"))


def _operator_order(team, trials) -> int:
    return team.world.cli_json(
        "evaluation", "submit", "--account", team.account_id, "--suite", "vision-quick",
        "--model", "ops-model", "--trials", trials)["id"]


def _refused(team, role, trials, code):
    before = _evaluations(team), team.world.spend(team.account_id)
    payload = team.refused(
        role, "POST", "/evaluations",
        {"suite": "vision-quick", "model_name": "limit-model", "trials": trials}, 403, code)
    assert (_evaluations(team), team.world.spend(team.account_id)) == before, (
        "a refused order created something")
    return payload


def test_req062_limits_and_cap_are_set_and_removed(team):
    """Requirement 62. 0010: "A member may have a `monthly_limit_usd` and an account a
    `monthly_cap_usd`. Each is a dollar amount or null, and null means no limit. The owner
    sets them". TEAM: "`PUT /account/cap` with `{"monthly_cap_usd": "6000.00"}`, or null to
    remove it. Answers with the account." """
    _limit(team, "engineer", "250.00")
    account = team.call("owner", "PUT", "/account/cap", {"monthly_cap_usd": "6000.00"},
                        expect=200)
    assert account["monthly_cap_usd"] == "6000.00" and account["id"] == team.account_id
    assert account["member"]["id"] == team.id["owner"]
    spend = _spend(team, "engineer")
    assert spend["member"]["monthly_limit_usd"] == "250.00"
    assert spend["account"]["monthly_cap_usd"] == "6000.00"
    _limit(team, "engineer", None)
    account = team.call("owner", "PUT", "/account/cap", {"monthly_cap_usd": None}, expect=200)
    assert account["monthly_cap_usd"] is None
    spend = _spend(team, "engineer")
    assert spend["member"]["monthly_limit_usd"] is None
    assert spend["account"]["monthly_cap_usd"] is None
    assert team.order("engineer", trials=1000)["status"] == "queued", "null means no limit"


@harness.cases("amount", ["-5.00", "plenty"], ids=["negative", "not_money"])
def test_req062_a_bad_cap_is_refused(team, amount):
    """Requirement 62. 0010: "Each is a dollar amount or null". (TEAM says of the member
    limit: "a negative amount or anything that is not money is a 400.")"""
    team.refused("owner", "PUT", "/account/cap", {"monthly_cap_usd": amount}, 400, None)
    assert team.call("owner", "GET", "/account", expect=200)["monthly_cap_usd"] is None


def test_req063_order_value_is_what_the_quote_answers(team):
    """Requirement 63. 0010: "The **order value** is what `POST /v1/evaluations/quote`
    would answer as `charge_usd` for the same suite and number of trials at that moment."
    Requirement 66: "A total equal to the limit passes." """
    quote = team.call("engineer", "POST", "/evaluations/quote",
                      {"suite": "swe-long-horizon", "trials": 37}, expect=200)
    assert quote["charge_usd"] == "499.50"
    _limit(team, "engineer", "499.49")
    payload = team.refused(
        "engineer", "POST", "/evaluations",
        {"suite": "swe-long-horizon", "model_name": "m", "trials": 37}, 403,
        "member_limit_exceeded")
    assert payload["error"]["code"] == "member_limit_exceeded"
    _limit(team, "engineer", "499.50")
    order = team.order("engineer", trials=37, suite="swe-long-horizon")
    assert _spend(team, "engineer")["member"]["open_usd"] == "499.50"
    assert order["ordered_by"]["member_id"] == team.id["engineer"]


def test_req065_work_in_progress_counts_against_the_member_limit(team):
    """Requirements 65 and 66. 0012: "The order is refused with `member_limit_exceeded`
    when the member's delivered amount plus the member's open amount plus the order value
    is more than the member's limit". Addendum 5.3: "(b) the value of the trials not yet
    delivered on that Authorised User's evaluations still in progress ... An order that
    would bring the total exactly to the limit is accepted." Under 0010, which 0012
    replaces, the third order would pass: nothing has been delivered."""
    _limit(team, "engineer", "1000.00")
    team.order("engineer", trials=100)   # 400.00 open
    team.order("engineer", trials=150)   # 600.00 more: exactly at the limit
    spend = _spend(team, "engineer")["member"]
    harness.assert_contains({"monthly_limit_usd": "1000.00", "delivered_usd": ZERO,
                             "open_usd": "1000.00"}, spend, "the member's spend")
    _refused(team, "engineer", 1, "member_limit_exceeded")
    # Another member's limit is their own.
    assert team.order("engineer2", trials=1)["status"] == "queued"


def test_req064_delivered_trials_count_by_the_month_the_shard_finished(team):
    """Requirements 64 and 69. 0010: "A member's **delivered** amount is the sum of the
    charges for the shards that were delivered and finished in the current calendar month
    (UTC), on evaluations that member ordered". 0012: "As a shard delivers, its value
    moves from open to delivered". 0010 Consequences: "The month in which money counts is
    the month the shard finished". """
    w = team.world
    _limit(team, "engineer", "1000.00")
    first = team.order("engineer", trials=100)["id"]   # shards of 40, 40 and 20
    jobs = w.start(first)
    w.post(f"/admin/jobs/{jobs[0]['id']}/result", {"trials_passed": 5})
    spend = _spend(team, "engineer")
    assert spend["month"] == "2026-03"
    assert spend["member"]["delivered_usd"] == "160.00"
    assert spend["member"]["open_usd"] == "240.00"
    for job in jobs[1:]:
        w.post(f"/admin/jobs/{job['id']}/result", {"trials_passed": 5})
    spend = _spend(team, "engineer")["member"]
    assert (spend["delivered_usd"], spend["open_usd"]) == ("400.00", ZERO)
    team.order("engineer", trials=150)                  # 400 delivered + 600 open
    _refused(team, "engineer", 1, "member_limit_exceeded")

    w.set_now("2026-04-01T00:00:00Z")
    spend = _spend(team, "engineer")
    assert spend["month"] == "2026-04"
    assert spend["member"]["delivered_usd"] == ZERO, "March's deliveries are March's"
    assert spend["member"]["open_usd"] == "600.00", "open amounts carry across the month end"
    team.order("engineer", trials=100)                  # 600 open + 400: at the limit
    _refused(team, "engineer", 1, "member_limit_exceeded")


def test_req064_an_order_from_last_month_delivered_now_counts_now(team):
    """Requirement 64. 0010 Consequences: "An evaluation ordered on the last evening of
    February and delivered in March counts against March." (Here: March and April.)"""
    w = team.world
    _limit(team, "engineer", "500.00")
    w.set_now("2026-03-31T22:00:00Z")
    eid = team.order("engineer", trials=40)["id"]
    w.set_now("2026-04-01T01:00:00Z")
    w.deliver(eid)
    spend = _spend(team, "engineer")
    assert spend["month"] == "2026-04"
    harness.assert_contains({"monthly_limit_usd": "500.00", "delivered_usd": "160.00",
                             "open_usd": ZERO}, spend["member"], "the member's spend")
    team.order("engineer", trials=85)                   # 160 + 340 = 500
    _refused(team, "engineer", 1, "member_limit_exceeded")


def test_req065_open_amount_uses_the_price_of_the_evaluation(team):
    """Requirement 65. 0012: "the shard's trials times the price per trial of its
    evaluation, which is the price that will be charged when the shard delivers". The
    price changes after the order: the open amount does not, and a new order is valued at
    the new price (0010: "at that moment")."""
    w = team.world
    _limit(team, "engineer", "1000.00")
    team.order("engineer", trials=100)                  # 400.00 at 4.00
    w.set_now("2026-03-02T00:00:00Z")
    w.put("/admin/suites/vision-quick/price", {"usd_per_trial": "5.00"})
    assert _spend(team, "engineer")["member"]["open_usd"] == "400.00"
    _refused(team, "engineer", 121, "member_limit_exceeded")   # 605.00
    team.order("engineer", trials=120)                         # 600.00: at the limit
    assert _spend(team, "engineer")["member"]["open_usd"] == "1000.00"


def test_req067_account_cap_counts_every_evaluation_of_the_account(team):
    """Requirement 67. 0012: "and otherwise with `account_cap_exceeded` when the account's
    delivered amount plus the account's open amount plus the order value is more than the
    cap". Terms 5.4: "over the evaluations of the whole Account, whoever ordered them."
    The owner's orders are checked like anyone's."""
    w = team.world
    _cap(team, "1000.00")
    w.deliver(team.order("owner", trials=50)["id"])     # 200.00 delivered
    team.order("engineer2", trials=100)                 # 400.00 open
    _operator_order(team, 50)                           # 200.00 open, an operator's
    account = _spend(team, "engineer")["account"]
    harness.assert_contains({"monthly_cap_usd": "1000.00", "delivered_usd": "200.00",
                             "open_usd": "600.00"}, account, "the account's spend")
    _refused(team, "engineer", 51, "account_cap_exceeded")
    _refused(team, "owner", 51, "account_cap_exceeded")
    team.order("engineer", trials=50)                   # exactly at the cap
    _refused(team, "owner", 1, "account_cap_exceeded")


def test_req067_the_member_limit_is_tested_first(team):
    """Requirement 67. Terms 5.4: "Where both a Monthly Limit and the Cap apply, the
    Monthly Limit is tested first." 0012: "refused with `member_limit_exceeded` when ...
    and otherwise with `account_cap_exceeded`"."""
    _cap(team, "100.00")
    _limit(team, "engineer", "100.00")
    _refused(team, "engineer", 26, "member_limit_exceeded")    # 104.00 breaks both
    _limit(team, "engineer", "200.00")
    _refused(team, "engineer", 26, "account_cap_exceeded")     # now only the cap
    assert team.order("engineer", trials=25)["status"] == "queued"


def test_req068_operator_orders_are_never_refused_but_count_to_the_cap(team):
    """Requirement 68. 0010: "Orders an operator places, through the CLI or otherwise, are
    never refused for a limit." Terms 5.5: "Once placed they count towards the Cap like
    any other." """
    _cap(team, "100.00")
    eid = _operator_order(team, 100)                    # 400.00 against a cap of 100.00
    assert team.world.evaluation(eid)["status"] == "queued"
    account = _spend(team, "owner")["account"]
    assert account["open_usd"] == "400.00"
    _refused(team, "owner", 1, "account_cap_exceeded")


def test_req068_a_replayed_order_is_not_checked(team):
    """Requirement 68. 0010: "A repeat of an order that is answered from its
    `Idempotency-Key` (0009) is not a new order and is not checked." """
    _limit(team, "engineer", "400.00")
    headers = {"Idempotency-Key": "nightly-1"}
    body = {"suite": "vision-quick", "model_name": "limit-model", "trials": 100}
    first = team.call("engineer", "POST", "/evaluations", body, expect=201, headers=headers)
    again = team.call("engineer", "POST", "/evaluations", body, expect=200, headers=headers)
    assert again["id"] == first["id"]
    _refused(team, "engineer", 1, "member_limit_exceeded")


def test_req066_an_invalid_order_is_refused_as_invalid_not_for_the_limit(team):
    """Requirement 66. 0010: "The check happens when a member places an order with `POST
    /v1/evaluations`, after the request has been found valid and before anything is
    created." A member at their limit sending an invalid order hears what they heard
    before limits existed."""
    _limit(team, "engineer", "0.00")
    team.refused("engineer", "POST", "/evaluations",
                 {"suite": "no-such-suite", "model_name": "m", "trials": 5}, 404,
                 "suite_not_found")
    team.refused("engineer", "POST", "/evaluations",
                 {"suite": "vision-quick", "model_name": "m", "trials": 0}, 400,
                 "invalid_evaluation")
    _refused(team, "engineer", 1, "member_limit_exceeded")


def test_req069_a_cancelled_evaluation_releases_its_open_amount(team):
    """Requirement 69. 0012: "A shard that failed for good or was cancelled has no open
    amount". Consequences: "As one fails for good or is cancelled, its value is
    released." What was delivered before the cancellation stays delivered."""
    w = team.world
    _limit(team, "engineer", "400.00")
    eid = team.order("engineer", trials=100)["id"]
    _refused(team, "engineer", 1, "member_limit_exceeded")
    jobs = w.start(eid)
    w.post(f"/admin/jobs/{jobs[0]['id']}/result", {"trials_passed": 1})
    team.call("engineer", "POST", f"/evaluations/{eid}/cancel", expect=200)
    spend = _spend(team, "engineer")["member"]
    assert (spend["delivered_usd"], spend["open_usd"]) == ("160.00", ZERO), spend
    team.order("engineer", trials=60)                   # 160 + 240 = 400
    _refused(team, "engineer", 1, "member_limit_exceeded")


def test_req069_a_shard_that_failed_for_good_releases_its_open_amount(team):
    """Requirement 69. 0012: "A shard that failed for good or was cancelled has no open
    amount". One of three shards fails (not a failure the app retries); the others stay
    open."""
    w = team.world
    eid = team.order("engineer", trials=100)["id"]      # shards of 40, 40 and 20
    jobs = w.start(eid)
    w.post(f"/admin/jobs/{jobs[2]['id']}/fail", {"reason": "oom"})
    w.tick()
    shards = {s["index"]: s["status"] for s in w.evaluation(eid)["shards"]}
    assert shards[2] == "failed", shards
    spend = _spend(team, "engineer")["member"]
    assert (spend["delivered_usd"], spend["open_usd"]) == (ZERO, "320.00"), spend


def test_req069_a_shard_waiting_to_be_retried_is_still_open(team):
    """Requirement 69. 0012: "a shard waiting to be retried is pending and has [an open
    amount]". EC2 takes the instance of one shard's job away; the app re-queues the
    shard."""
    w = team.world
    eid = team.order("engineer", trials=80)["id"]       # two shards of 40
    jobs = w.start(eid)
    instance = w.get(f"/admin/jobs/{jobs[0]['id']}")["instances"][-1]["instance_id"]
    w.set_now("2026-03-01T00:13:00Z")
    w.cli("fleet", "interrupt", instance)
    w.tick()
    evaluation = w.evaluation(eid)
    retried = [s for s in evaluation["shards"] if s["attempts"] == 2]
    assert len(retried) == 1 and retried[0]["status"] in ("pending", "running"), evaluation[
        "shards"]
    spend = _spend(team, "engineer")["member"]
    assert (spend["delivered_usd"], spend["open_usd"]) == (ZERO, "320.00"), spend


def test_req070_spend_shows_the_caller_and_the_account(team):
    """Requirement 70. TEAM "Spend": "`GET /spend` answers with where the caller and the
    account stand against their limits this month": `month`, `member` and `account`, each
    with its limit or cap, `delivered_usd` and `open_usd`."""
    w = team.world
    _limit(team, "engineer", "8000.00")
    w.deliver(team.order("engineer", trials=40)["id"])  # 160.00 delivered
    team.order("engineer", trials=10)                   # 40.00 open
    team.order("engineer2", trials=20)                  # 80.00 open
    _operator_order(team, 5)                            # 20.00 open, nobody's
    harness.assert_contains({
        "month": "2026-03",
        "member": {"monthly_limit_usd": "8000.00", "delivered_usd": "160.00",
                   "open_usd": "40.00"},
        "account": {"monthly_cap_usd": None, "delivered_usd": "160.00", "open_usd": "140.00"},
    }, _spend(team, "engineer"), "GET /spend for the engineer")
    for role in ("billing", "read_only", "owner"):
        harness.assert_contains({
            "month": "2026-03",
            "member": {"monthly_limit_usd": None, "delivered_usd": ZERO, "open_usd": ZERO},
            "account": {"monthly_cap_usd": None, "delivered_usd": "160.00",
                        "open_usd": "140.00"},
        }, _spend(team, role), f"GET /spend for the {role}")


def test_req070_admin_spend_shows_the_account_and_each_active_member(team):
    """Requirement 70. ADMIN: "`members` has one item per active member, by member id.
    Amounts on evaluations an operator ordered are in the account's figures and in no
    member's." """
    w = team.world
    _limit(team, "engineer", "8000.00")
    _cap(team, "20000.00")
    w.deliver(team.order("engineer", trials=40)["id"])
    team.order("engineer2", trials=20)
    _operator_order(team, 5)
    w.delete(f"/admin/accounts/{team.account_id}/members/{team.id['read_only']}")
    spend = w.spend(team.account_id)
    assert spend["month"] == "2026-03"
    harness.assert_contains({"monthly_cap_usd": "20000.00", "delivered_usd": "160.00",
                             "open_usd": "100.00"}, spend["account"], "the account's spend")
    rows = {m["member_id"]: m for m in spend["members"]}
    assert [m["member_id"] for m in spend["members"]] == sorted(rows), "by member id"
    assert set(rows) == {team.id[r] for r in ("owner", "billing", "engineer", "engineer2")}
    harness.assert_contains({
        "member_id": team.id["engineer"], "email": team.email["engineer"],
        "monthly_limit_usd": "8000.00", "delivered_usd": "160.00", "open_usd": ZERO},
        rows[team.id["engineer"]], "the engineer's row")
    assert rows[team.id["engineer2"]]["open_usd"] == "80.00"
    assert rows[team.id["owner"]]["open_usd"] == ZERO
    assert rows[team.id["owner"]]["delivered_usd"] == ZERO


def test_req062_operator_sets_limits_too(team):
    """Requirement 62. 0010: "The owner sets them (`docs/api/team.md`), and so can an
    operator." Through the admin routes and the command line."""
    w = team.world
    base = f"/admin/accounts/{team.account_id}"
    member = w.patch(f"{base}/members/{team.id['engineer']}", {"monthly_limit_usd": "40.00"})
    assert member["monthly_limit_usd"] == "40.00"
    answer = w.put(f"{base}/cap", {"monthly_cap_usd": "75.50"})
    assert answer["account"]["monthly_cap_usd"] == "75.50", "answers as the team route"
    assert {"members", "keys", "merged_from"} <= set(answer)
    _refused(team, "engineer", 11, "member_limit_exceeded")
    _refused(team, "engineer2", 19, "account_cap_exceeded")
    w.cli("member", "set-limit", team.account_id, team.id["engineer"], "none")
    w.cli("account", "set-cap", team.account_id, "none")
    assert w.team(team.account_id)["account"]["monthly_cap_usd"] is None
    assert team.order("engineer", trials=500)["status"] == "queued"
