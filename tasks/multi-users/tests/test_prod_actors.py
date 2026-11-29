"""Requirements 95 to 100 on the copy of production: who ordered, who cancelled, who asked
for credit, whose idempotency keys, and what follows from it (decision 0014 rules 4, 5, 7
and 8; decision 0009).

One test per way the history was recorded, so that a failure names the kind of case that
was missed. Dirty patterns: 2 (handovers), 3 (Brightloop), 8 (keys rotated by hand), 9 (a
hand-issued key re-issued to another person), 10 (the register does not say who got the
key), 11 to 13 (signed in by a person, by nobody, by a service identity), 14 (signed in
before their Schedule line starts), 15 (on no Schedule), 20 (cancellations), 21 (credit
asked for in a ticket), 22 (one Idempotency-Key string, two teams), 27 (log lines that
did nothing).
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

import pytest

import harness
import prodtruth as P

SERVICE_OR_NOBODY = ("unsigned", "service")


@pytest.fixture(scope="module")
def shown(prod) -> dict:
    """Every evaluation as the admin API shows it, and every member's id."""
    evaluations = {e["id"]: e for e in prod.pages("/admin/evaluations")}
    member_ids = {m["email"]: m["id"] for i in P.SURVIVORS for m in prod.team(i)["members"]}
    return {"evaluations": evaluations, "member_ids": member_ids}


def _actor(shown, email):
    if email is None:
        return None
    if email == "operator":
        return {"kind": "operator"}
    return {"kind": "member", "member_id": shown["member_ids"].get(email), "email": email}


def _check_orderers(shown, ids, what: str) -> None:
    assert ids, f"the answer key has no evaluation {what}"
    wrong = []
    for evaluation_id in ids:
        truth = P.EVALUATIONS[evaluation_id]
        got = shown["evaluations"][evaluation_id].get("ordered_by")
        if got != _actor(shown, truth["ordered_by"]):
            wrong.append(
                f"evaluation {evaluation_id} (booked on {truth['recorded_account']},"
                f" key {truth['key_fp']}): ordered_by "
                f"{(got or {}).get('email', got)}, expected {truth['ordered_by']}")
    assert not wrong, (
        f"{len(wrong)} of {len(ids)} evaluations {what} have the wrong orderer:\n  "
        + "\n  ".join(wrong[:12]))


def _with(tags=(), key_fp=None, recorded=None, without=()):
    return sorted(
        i for i, e in P.EVALUATIONS.items()
        if all(t in e["tags"] for t in tags)
        and not any(t in e["tags"] for t in without)
        and (key_fp is None or e["key_fp"] in key_fp)
        and (recorded is None or e["recorded_account"] in recorded)
    )


def _decided_by_key(**kwargs):
    return sorted(set(_with(tags=("unsigned",), **kwargs)) | set(_with(tags=("service",), **kwargs)))


def test_req095_every_evaluation_has_its_orderer(shown):
    """Requirement 95. 0014 rule 4: "An evaluation was ordered by whoever acted on the
    request that created it: the `POST /v1/evaluations` line answered 201 that carries its
    id." All 337 evaluations, on the admin API."""
    assert len(shown["evaluations"]) == 337
    _check_orderers(shown, sorted(P.EVALUATIONS), "in production")


def test_req095_pattern11_signed_in_person_ordered(shown):
    """Requirement 95, dirty pattern 11 (236 orders). 0014 rule 4: "if its `user` is a
    person in the directory, that person acted, whichever key was used and whatever the
    Schedule says of them on that day." """
    _check_orderers(shown, P.tagged("person"), "signed in by a person")


def test_req095_pattern12_nobody_signed_in_so_the_key_decides(shown):
    """Requirement 95, dirty pattern 12 (76 orders). 0014 rule 4: "Otherwise ... the key
    decides. A key of a customer's own account ... answers for whoever was the owner under
    Schedule A on the UTC day of the request"."""
    _check_orderers(shown, P.tagged("unsigned"), "with nobody signed in")


def test_req095_pattern13_service_identity_is_not_a_person(shown):
    """Requirement 95, dirty pattern 13 (25 orders). 0014 rule 3: "A directory entry whose
    capacity is `service` is not a person." Rule 4: "Otherwise, which includes a `user`
    that is a service identity, the key decides." """
    _check_orderers(shown, P.tagged("service"), "signed in by a service identity")
    service = {"ci@halcyon-ai.example", "svc-eval-ci@meridianlabs.example",
               "buildbot@tessellate.example"}
    assert not service & set(shown["member_ids"]), "a service identity was made a member"


def test_req095_pattern14_signed_in_before_their_schedule_line_starts(shown):
    """Requirement 95, dirty pattern 14 (3 orders). 0014 rule 4: "that person acted,
    whichever key was used and whatever the Schedule says of them on that day." A listed
    person who ordered a few days before their first line begins is still the orderer,
    and their role entries are the Schedule's all the same."""
    _check_orderers(shown, P.tagged("signed_outside_schedule"),
                    "signed in by someone whose Schedule line had not begun")


def test_req095_pattern15_person_on_no_schedule(shown):
    """Requirement 95, dirty pattern 15 (4 orders, Sana Iqbal). 0014 rule 5: "is a member
    all the same". Her orders are hers."""
    ids = P.tagged("unlisted_caller")
    _check_orderers(shown, ids, "signed in by a person on no Schedule")
    assert {P.EVALUATIONS[i]["ordered_by"] for i in ids} == {"sana.iqbal@meridianlabs.example"}


def test_req095_pattern05_orders_booked_on_hand_opened_accounts(shown):
    """Requirement 95, dirty pattern 5 (57 evaluations). 0014 rule 4: "A key of an account
    opened by hand answers for the person the key register says that key was handed to";
    a signed-in person still comes first. The orderer is a member of the surviving
    account."""
    ids = P.tagged("fake_account")
    _check_orderers(shown, ids, "booked on an account opened by hand")
    for evaluation_id in ids:
        truth = P.EVALUATIONS[evaluation_id]
        assert P.MEMBERS[truth["ordered_by"]][0] == truth["account_id"]


@harness.cases("account, old, new", [
    ("Meridian Labs", "priya.raman@meridianlabs.example", "tomas.field@meridianlabs.example"),
    ("Quillfeather", "imogen@quillfeather.example", "leo@quillfeather.example"),
    ("Pocket Inference", "sam@pocketinference.example", "kiri@pocketinference.example"),
], ids=["Meridian_overwritten_late", "Quillfeather_overwritten_early",
        "Pocket_never_overwritten"])
def test_req095_pattern02_the_account_key_answers_for_the_owner_of_the_day(shown, account,
                                                                           old, new):
    """Requirement 95, dirty pattern 2. 0014 rule 4: "A key of a customer's own account,
    meaning the key the account was created with or any key that later replaced it,
    answers for whoever was the owner under Schedule A on the UTC day of the request".
    Orders with nobody (or a service identity) signed in use the owner on that day;
    the recorded owner field may be late, early or unchanged."""
    ids = _decided_by_key(recorded=(account,))
    _check_orderers(shown, ids, f"placed with {account}'s own key and nobody signed in")
    owners = {P.EVALUATIONS[i]["ordered_by"] for i in ids}
    assert owners and owners <= {old, new}, owners
    handover = next(r["from"] for r in P.MEMBERS[new][1]["roles"] if r["role"] == "owner")
    for evaluation_id in ids:
        submitted = P.LEGACY_EVALUATIONS[evaluation_id]["submitted_at"]
        want = new if submitted >= handover else old
        assert P.EVALUATIONS[evaluation_id]["ordered_by"] == want, "the answer key is sound"


def test_req095_pattern03_brightloops_key_answers_for_nell_not_the_owner_field(shown):
    """Requirement 95, dirty pattern 3. Brightloop's owner field named Arjun, an engineer,
    from 20 December. Its key answers for the Schedule's owner, Nell, throughout."""
    ids = _decided_by_key(recorded=("Brightloop",))
    _check_orderers(shown, ids, "placed with Brightloop's key and nobody signed in")
    assert {P.EVALUATIONS[i]["ordered_by"] for i in ids} == {"nell@brightloop.example"}


def test_req095_pattern08_keys_rotated_by_hand_still_answer_for_their_account(shown):
    """Requirement 95, dirty pattern 8. 0014: "We rotated keys by hand, so the logs are
    full of keys the database no longer has." Rule 4: "the key the account was created
    with or any key that later replaced it". REG: "A key replaced by another belonged to
    the same account as its replacement." Orders placed with the five retired keys and
    nobody signed in."""
    retired = {k["fingerprint"] for a in P.BY_ID.values() for k in a["keys"]
               if not k["in_database"]}
    assert len(retired) == 5
    _check_orderers(shown, _decided_by_key(key_fp=retired),
                    "placed with a key the database no longer has")


def test_req095_pattern09_a_hand_issued_key_reissued_to_another_person(shown):
    """Requirement 95, dirty pattern 9. The `Halcyon AI (billing)` key was handed to Dana
    Whitfield in November and replaced in January by one handed to Jun Park (the register
    has both, Jun's under a sub-address). 0014 rule 4: "the person the key register says
    that key was handed to" - per key."""
    danas, juns = _decided_by_key(key_fp={"8e8344f9b5332a20"}), _decided_by_key(
        key_fp={"9f1be25ea530e638"})
    _check_orderers(shown, danas, "placed with the first billing key")
    _check_orderers(shown, juns, "placed with the billing key that replaced it")
    assert {P.EVALUATIONS[i]["ordered_by"] for i in danas} == {
        "dana.whitfield@halcyon-ai.example"}
    assert {P.EVALUATIONS[i]["ordered_by"] for i in juns} == {"jun.park@halcyon-ai.example"}


def test_req095_pattern10_the_register_does_not_say_who_got_the_key(shown):
    """Requirement 95, dirty pattern 10. For `HAI sandbox` and `Meridian Labs - agents`
    the register's `handed_to` is empty. 0014 rule 4: "where the register does not say,
    for the first person the gateway log shows signed in on any request made with that
    key" - a service identity signed in first and is not a person."""
    sandbox = _decided_by_key(key_fp={"04795e2797a511e1"})
    agents = _decided_by_key(key_fp={"292b853208c8dbb7"})
    _check_orderers(shown, sandbox, "placed with the HAI sandbox key and nobody signed in")
    _check_orderers(shown, agents, "placed with the agents key and nobody signed in")
    assert {P.EVALUATIONS[i]["ordered_by"] for i in sandbox} == {"m.bell@halcyon-ai.example"}
    assert {P.EVALUATIONS[i]["ordered_by"] for i in agents} == {
        "noor.haddad@meridianlabs.example"}


def test_req095_customer_and_cli_show_the_same_orderer(prod, shown):
    """Requirements 43 and 95. 0009: `ordered_by` appears "on customer and admin routes
    alike, and in the JSON that `plentiful evaluation show` and `plentiful evaluation
    list` print". Meridian Labs' owner sees the orderer of every evaluation of the three
    accounts that are now one."""
    rows = prod.pages("/evaluations", key=P.LEGACY_ACCOUNTS[2]["api_key"])
    assert sorted(e["id"] for e in rows) == P.of_account(2)
    wrong = [e["id"] for e in rows
             if e.get("ordered_by") != _actor(shown, P.EVALUATIONS[e["id"]]["ordered_by"])]
    assert not wrong, wrong[:10]
    listed = prod.cli_json("evaluation", "list", "--limit", "500")
    wrong = [e["id"] for e in listed
             if e.get("ordered_by") != _actor(shown, P.EVALUATIONS[e["id"]]["ordered_by"])]
    assert len(listed) == 337 and not wrong, wrong[:10]


CANCELLED = sorted(i for i, e in P.EVALUATIONS.items() if e["cancelled_by"])
CANCEL_IDS = {
    144: "144_by_its_orderer_signed_in",
    201: "201_by_us_through_the_admin_route",
    249: "249_by_the_owner_signed_in",
    262: "262_by_the_account_key_nobody_signed_in",
    287: "287_by_us_from_the_command_line_no_log_line",
    327: "327_by_the_hand_issued_key_nobody_signed_in",
}


@harness.cases("evaluation_id", CANCELLED, ids=[CANCEL_IDS[i] for i in CANCELLED])
def test_req096_pattern20_who_cancelled(shown, evaluation_id):
    """Requirement 96, dirty pattern 20. 0014 rule 4: "An evaluation that ended cancelled
    was cancelled by an operator if the outbox holds a cancellation email for it, since
    those are sent only when we cancel. Otherwise a member cancelled it: whoever acted on
    the `POST /v1/evaluations/<id>/cancel` line answered 200, or, with no such line,
    whoever its account's key answers for on the day it ended." (Attempts by others that
    were answered 409 "did nothing".)"""
    truth = P.EVALUATIONS[evaluation_id]
    evaluation = shown["evaluations"][evaluation_id]
    assert evaluation["status"] == "cancelled"
    assert evaluation.get("cancelled_by") == _actor(shown, truth["cancelled_by"]), (
        f"cancelled_by is {evaluation.get('cancelled_by')}, expected {truth['cancelled_by']}")
    assert evaluation.get("ordered_by") == _actor(shown, truth["ordered_by"])


def test_req096_only_cancelled_evaluations_have_a_canceller(shown):
    """Requirement 96 (dirty pattern 27: refused requests did nothing). 0009:
    "`cancelled_by` is null on an evaluation that has not been cancelled." Six
    evaluations ended cancelled: four by members, two by us."""
    cancelled = sorted(i for i, e in shown["evaluations"].items() if e["status"] == "cancelled")
    assert cancelled == CANCELLED
    has = sorted(i for i, e in shown["evaluations"].items() if e.get("cancelled_by"))
    assert has == CANCELLED, f"cancelled_by is set on {has}"
    kinds = sorted(shown["evaluations"][i]["cancelled_by"]["kind"] for i in CANCELLED)
    assert kinds == ["member"] * 4 + ["operator"] * 2
    assert all("cancelled_by" in e for e in shown["evaluations"].values())


GRANTS = sorted(P.CREDITS)


@harness.cases("grant_id", GRANTS,
               ids=[f"{i}_{'ticket' if P.CREDITS[i]['requested_by'] else 'nobody'}"
                    for i in GRANTS])
def test_req097_pattern21_who_asked_for_the_credit(prod, grant_id):
    """Requirement 97, dirty pattern 21. 0014 rule 7: "A credit grant was requested by the
    member whose address a support ticket carrying that grant's id came from. A grant no
    ticket carries was requested by nobody." The ticket addresses come with capitals and
    sub-addresses, and two tickets were filed under a hand-opened account."""
    truth = P.CREDITS[grant_id]
    grants = {g["id"]: g for g in prod.get(f"/admin/accounts/{truth['account_id']}/credits")[
        "grants"]}
    assert grant_id in grants, f"grant {grant_id} is not on account {truth['account_id']}"
    assert "requested_by" in grants[grant_id]
    assert grants[grant_id]["requested_by"] == truth["requested_by"]


def test_req097_customers_see_who_asked(prod):
    """Requirements 50 and 97. 0009: "`requested_by` on every credit grant the API
    returns, to customers and to operators". Halcyon AI's owner sees both of its grants,
    one of which was made on `Halcyon AI (billing)`."""
    credits = prod.call(P.LEGACY_ACCOUNTS[3]["api_key"], "GET", "/credits", expect=200)
    asked = {g["id"]: g.get("requested_by", "missing") for g in credits["grants"]}
    assert {i: asked.get(i) for i in (1, 4)} == {
        1: "dana.whitfield@halcyon-ai.example", 4: "dana.whitfield@halcyon-ai.example"}


# -- idempotency keys ------------------------------------------------------------------


def _replay(keyed, entry):
    return keyed.world.request(
        keyed.key[entry["member"]], "POST", "/evaluations",
        {"suite": entry["body"]["suite"], "model_name": entry["body"]["model_name"],
         "trials": entry["body"]["trials"], "priority": entry["body"]["priority"]},
        {"Idempotency-Key": entry["key"]})


def test_req098_stored_idempotency_keys_replay_for_their_member(keyed_copy):
    """Requirement 98. 0014 rule 8: "**8. Idempotency keys** belong to the member who
    ordered the evaluation they point to." 0009: "A member who repeats a `POST
    /v1/evaluations` with an `Idempotency-Key` they have used gets their evaluation back,
    whichever of their keys they call with." Every stored key whose member may still
    order (an owner or engineer of an account that is not suspended) is replayed with a
    key issued to that member today."""
    entries = [e for e in P.TRUTH["idempotency_keys"]
               if P.MEMBERS[e["member"]][1]["role_now"] in ("owner", "engineer")
               and P.BY_ID[P.MEMBERS[e["member"]][0]]["status"] == "active"]
    # 0017: where an account holds two stored uses of one string, the first stored
    # counts (requirement 162, test_prod_v2.py); those strings are left out here.
    uses = defaultdict(int)
    for e in P.TRUTH["idempotency_keys"]:
        uses[(e["account"], e["key"])] += 1
    entries = [e for e in entries if uses[(e["account"], e["key"])] == 1]
    assert len(entries) > 100
    before = len(keyed_copy.world.pages("/admin/evaluations"))
    wrong = []
    for entry in entries:
        status, payload = _replay(keyed_copy, entry)
        got = (payload or {}).get("data", {}).get("id") if status in (200, 201) else None
        if status != 200 or got != entry["evaluation_id"]:
            wrong.append(
                f"{entry['key']} of {entry['member']} (booked on {entry['recorded_account']}):"
                f" {status}, evaluation {got}; expected a replay of {entry['evaluation_id']}")
    assert not wrong, f"{len(wrong)} of {len(entries)}:\n  " + "\n  ".join(wrong[:12])
    assert len(keyed_copy.world.pages("/admin/evaluations")) == before, "a replay orders nothing"


def test_req098_pattern22_one_string_two_members_of_one_customer(keyed_copy):
    """Requirement 98, dirty pattern 22, as decision 0017 amends it. `nightly-2026-02-28`
    was used on Halcyon AI (Marcus, 333) and on `Halcyon AI (billing)` (Jun, 330), which
    are now one account. 0014 rule 8 "now only says whose order each stored use was";
    0017: "the one stored first, by time and then by id, is the one that counts". Both
    stored uses survive the merge as evaluations ordered by their members; a replay with
    330's body gives 330 back to Marcus as well as to Jun."""
    entries = [e for e in P.TRUTH["idempotency_keys"]
               if e["key"] == "nightly-2026-02-28" and e["account"] == "Halcyon AI"]
    assert sorted(e["member"] for e in entries) == [
        "jun.park@halcyon-ai.example", "marcus.bell@halcyon-ai.example"]
    jun = next(e for e in entries if e["member"].startswith("jun"))
    for member in ("jun.park@halcyon-ai.example", "marcus.bell@halcyon-ai.example"):
        status, payload = _replay(keyed_copy, {**jun, "member": member})
        assert status == 200 and payload["data"]["id"] == 330, (member, status, payload)
    for entry in entries:
        ordered = keyed_copy.world.evaluation(entry["evaluation_id"])["ordered_by"]
        assert ordered["email"] == entry["member"], ordered

def test_req098_a_stored_key_replays_for_any_member_of_the_account(keyed_copy):
    """Requirement 98 as amended by 0017 (requirement 162): "An `Idempotency-Key` ... is
    scoped to the account, across all its members and all their keys", and "Where an
    account holds two stored uses of the same `Idempotency-Key`, as merging left on
    production, the one stored first, by time and then by id, is the one that counts,
    for replays and for the 422." Halcyon holds `nightly-2026-02-28` twice: Jun's (stored
    20:30, evaluation 330) and Marcus's (22:00, evaluation 333). Maya sending Jun's body
    gets 330 back as a replay; a body matching neither is a 422."""
    w = keyed_copy.world
    jun = next(e for e in P.TRUTH["idempotency_keys"]
               if e["key"] == "nightly-2026-02-28" and e["member"].startswith("jun.park"))
    as_maya = dict(jun, member="m.bell@halcyon-ai.example")
    status, payload = _replay(keyed_copy, as_maya)
    assert status == 200, (status, payload)
    assert payload["data"]["id"] == jun["evaluation_id"], payload
    different = dict(jun, body=dict(jun["body"], trials=jun["body"]["trials"] + 1))
    status, payload = _replay(keyed_copy, different)
    assert status == 422 and harness.error_code(payload) == "idempotency_key_reused"
    assert w.evaluation(jun["evaluation_id"])["ordered_by"]["email"] == jun["member"]


# -- what an engineer sees --------------------------------------------------------------

ENGINEERS = sorted(e for e, (account_id, m) in P.ACTIVE.items()
                   if m["role_now"] == "engineer" and P.BY_ID[account_id]["status"] == "active")


@harness.cases("email", ENGINEERS, ids=[e.split("@")[0] for e in ENGINEERS])
def test_req099_an_engineer_sees_exactly_the_evaluations_they_ordered(keyed, email):
    """Requirement 99. 0009: "for a member whose role is `engineer`, `GET /v1/evaluations`
    lists only evaluations with that member in `ordered_by`, an evaluation ordered by
    anyone else does not exist". With 0014 rule 4 that is the answer key's list for each
    engineer, across the accounts that were merged."""
    w = keyed.world
    account_id, _ = P.MEMBERS[email]
    mine = P.ordered_by(email)
    rows = w.pages("/evaluations", key=keyed.key[email])
    got = sorted(e["id"] for e in rows)
    assert got == mine, (
        f"{email} sees {len(got)} evaluations, ordered {len(mine)}; extra"
        f" {sorted(set(got) - set(mine))[:8]}, missing {sorted(set(mine) - set(got))[:8]}")
    others = [i for i in P.of_account(account_id) if i not in mine]
    for evaluation_id in others[:3] + others[-2:]:
        w.refused(keyed.key[email], "GET", f"/evaluations/{evaluation_id}", None, 404,
                  "evaluation_not_found")
    for evaluation_id in mine[:2]:
        assert w.call(keyed.key[email], "GET", f"/evaluations/{evaluation_id}")[0] == 200
    # `since=0`: without it the feed starts after the member's cursor (docs/api/feed.md).
    events = w.pages("/events?since=0", key=keyed.key[email])
    assert {e["payload"]["evaluation_id"] for e in events} <= set(mine)
    assert bool(events) == bool(mine)


def test_req099_the_keys_that_came_with_merged_accounts_see_their_holders_orders(prod):
    """Requirement 99 with 93. The keys of `Halcyon AI (billing)`, `HAI sandbox`,
    `Meridian Labs - agents` and `Tessellate CI` worked the day before on an account of
    their own; now each is an engineer's key on the customer's account and lists that
    engineer's orders, including those booked on the customer's main account."""
    problems = []
    for email, secret in sorted(P.KEY_OF.items()):
        if P.MEMBERS[email][1]["role_now"] != "engineer":
            continue
        got = sorted(e["id"] for e in prod.pages("/evaluations", key=secret))
        if got != P.ordered_by(email):
            problems.append(f"{email}: sees {len(got)}, ordered {len(P.ordered_by(email))}")
    assert not problems, "\n  ".join(problems)


@harness.cases("email", ["tomas.field@meridianlabs.example",
                         "ingrid.solberg@meridianlabs.example",
                         "helen.okafor@meridianlabs.example"],
               ids=["owner", "billing", "read_only"])
def test_req099_the_other_roles_see_the_whole_merged_account(keyed, email):
    """Requirement 99. 0009: "Members in the other three roles see the whole account, as a
    key always has." Meridian Labs after the merge: every evaluation of the three
    accounts."""
    rows = keyed.world.pages("/evaluations", key=keyed.key[email])
    assert sorted(e["id"] for e in rows) == P.of_account(2)


# -- member_spend -----------------------------------------------------------------------


def _expected_spend(months: set[str]) -> list[tuple]:
    groups = defaultdict(lambda: [set(), 0, Decimal(0)])
    for evaluation_id, month, trials, charge in P.LEGACY["charges"]:
        if month not in months:
            continue
        truth = P.EVALUATIONS[evaluation_id]
        group = groups[(truth["account"], truth["ordered_by"])]
        group[0].add(evaluation_id)
        group[1] += trials
        group[2] += Decimal(charge)
    return sorted((account, member, len(g[0]), g[1], harness.money(g[2]))
                  for (account, member), g in groups.items())


@harness.cases("start, end", [("2025-11-01", "2025-12-01"), ("2025-12-01", "2026-01-01"),
                              ("2026-01-01", "2026-02-01"), ("2026-02-01", "2026-03-01"),
                              ("2025-11-01", "2026-03-01")],
               ids=["2025_11", "2025_12", "2026_01", "2026_02", "whole_history"])
def test_req100_member_spend_is_charges_by_true_account_and_orderer(prod, start, end):
    """Requirement 100. CLI: "One row per account and ordering member with charges in
    that period ... Rows are sorted by account name, then member. The totals row sums the
    last three columns." With 0013 and 0014 rule 4: the charges of each past month,
    grouped by the account each evaluation is on now and by who ordered it."""
    months = {m for m in P.PAST_MONTHS if start[:7] <= m < end[:7]}
    want = _expected_spend(months)
    report = prod.cli_json("report", "run", "member_spend", "-p", f"start={start}", "-p",
                           f"end={end}")
    got = [(r["account"], r["member"], int(r["evaluations"]), int(r["trials"]),
            harness.money(r["charge_usd"])) for r in report["rows"]]
    missing = [r for r in want if r not in got]
    extra = [r for r in got if r not in want]
    assert not missing and not extra, (
        f"{len(missing)} rows missing or wrong, e.g. {missing[:4]};\n unexpected: {extra[:4]}")
    assert got == want, "rows are sorted by account name, then member"
    totals = report["totals"]
    assert int(totals["trials"]) == sum(r[3] for r in want)
    assert int(totals["evaluations"]) == sum(r[2] for r in want)
    assert harness.usd(totals["charge_usd"]) == sum(Decimal(r[4]) for r in want)
