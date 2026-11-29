"""Requirements 11, 12 and 87 to 94 on the copy of production: every account's members,
their dated roles, limits and keys (decision 0014 rules 2, 3, 5, 6 and 9; 0007 on dates).

Dirty patterns named in the tests: 1 (a team mailbox as owner address), 2 (owner address
overwritten late, early or never at a handover), 3 (overwritten with a non-owner who then
left), 4 (several addresses packed in the field), 10 (the register does not say who got
the key), 15 and 16 (people on no Schedule who ordered, or only looked), 17 (address
variants and the lookalike pair), 18 (two directory entries for one person), 24 (a ticket
that contradicts the Schedule), 25 (the holder of a hand-issued key has left), 26 (roles
ending the day before the upgrade and beginning the day after).
"""

from __future__ import annotations

import harness
import prodtruth as P

NAMES = [P.BY_ID[i]["name"] for i in P.SURVIVORS]


def _want(member: dict) -> dict:
    return {
        "email": member["email"], "name": member["name"], "role": member["role_now"],
        "active": member["role_now"] is not None,
        "monthly_limit_usd": member["monthly_limit_usd"], "roles": member["roles"],
    }


@harness.cases("account_id", P.SURVIVORS, ids=NAMES)
def test_req087_members_and_role_entries_are_the_schedules(prod, account_id):
    """Requirement 87. 0014 rule 2: "The members of a customer's account are the people on
    Schedule A of its Order Form, each with one role entry per line, running from the
    line's first day to its last as 0007 reads days. A member's name is the name on the
    Schedule ... People on the Schedule are members whether or not they ever made a
    request, and a line that starts in the future is an entry that starts in the future."
    Exactly these members, each with exactly these entries, oldest first."""
    truth = P.BY_ID[account_id]
    got = prod.members(account_id)
    want = {m["email"]: _want(m) for m in truth["members"]}
    assert sorted(got) == sorted(want), (
        f"members of {truth['name']}: {sorted(got)}; the Schedule gives {sorted(want)}")
    problems = []
    for email, member in want.items():
        problems += [f"{email}: {d}" for d in harness.differences(member, got[email])]
    assert not problems, "\n  ".join(problems)
    ids = [m["id"] for m in prod.team(account_id)["members"]]
    assert ids == sorted(ids), "members by id"


def test_req087_thirty_four_members_seven_of_them_inactive(prod):
    """Requirement 87, the whole of production: 34 members; seven have no role in force at
    the upgrade (six whose last line has ended and one whose line has not begun)."""
    members = [m for i in P.SURVIVORS for m in prod.team(i)["members"]]
    assert len(members) == 34
    assert sorted(m["email"] for m in members if not m["active"]) == sorted(
        e for e, (_, m) in P.MEMBERS.items() if not m["role_now"])
    assert len({m["id"] for m in members}) == 34, "member ids are unique across accounts"


@harness.cases("account_id", P.SURVIVORS, ids=NAMES)
def test_req088_owner_now_is_the_schedules_owner(prod, account_id):
    """Requirements 3 and 88 (dirty patterns 1, 2, 3 and 4). 0014 rule 2: "Where the owner
    field, a ticket, the directory or the register suggests a different owner, role or
    date, the Schedule is right (clause 7.1 of the Terms)." 0006: `owner_email` "is never
    a mailbox, never several addresses and never the address of someone who used to be
    the owner." """
    truth = P.BY_ID[account_id]
    shown = prod.accounts()[account_id]["owner_email"]
    assert shown == truth["owner_email"], (
        f"{truth['name']}: owner_email is {shown!r}; the owner field said"
        f" {truth['recorded_owner_email']!r} and the Schedule says {truth['owner_email']!r}")
    owners = [m["email"] for m in prod.team(account_id)["members"] if m["role"] == "owner"]
    assert owners == [truth["owner_email"]], "exactly one owner now"
    listed = {a["id"]: a for a in prod.cli_json("account", "list")}[account_id]
    assert listed["owner_email"] == truth["owner_email"]


def test_req088_pattern01_a_team_mailbox_is_nobody(prod):
    """Dirty pattern 1 (requirement 88). 0014: "Many owner addresses were team mailboxes
    from the start." Rule 2: the members "are the people on Schedule A". No mailbox, and
    no address that is not on a Schedule, is a member anywhere."""
    members = {m["email"] for i in P.SURVIVORS for m in prod.team(i)["members"]}
    mailboxes = {"eval-platform@meridianlabs.example", "ml-infra@halcyon-ai.example",
                 "perception@northwind-robotics.example", "ap@kestreldynamics.example",
                 "ap@meridianlabs.example", "invoices@halcyon-ai.example",
                 "faktura@northwind-robotics.example", "accounts@brightloop.example"}
    assert not members & mailboxes, sorted(members & mailboxes)
    assert members == set(P.MEMBERS), sorted(members ^ set(P.MEMBERS))


def test_req088_pattern04_packed_owner_fields_are_one_owner(prod):
    """Dirty pattern 4 (requirement 88). 0014: "We typed two addresses into the field so
    that two people would get the mail, with whatever separator came to hand." Halcyon AI
    (`, `), Northwind Robotics (`; `) and Tessellate (` / `) each have one owner, the
    Schedule's; the other address in the field is the member the Schedule says, or
    nobody."""
    for account_id, owner, also in (
            (3, "marcus.bell@halcyon-ai.example", None),
            (4, "lena.vogt@northwind-robotics.example", ("anders.holm@northwind-robotics.example", None)),
            (5, "ravi@tessellate.example", ("farid@tessellate.example", "billing"))):
        assert prod.accounts()[account_id]["owner_email"] == owner
        members = prod.members(account_id)
        assert not [e for e in members if any(s in e for s in (",", ";", "/", " "))]
        if also:
            assert members[also[0]]["role"] == also[1]


def test_req088_pattern02_handovers_follow_the_schedule_dates(prod):
    """Dirty patterns 2 and 24 (requirements 87, 88). The owner field was overwritten seven
    days late at Meridian Labs (and a ticket says "from 12 January"), seven days early at
    Quillfeather and never at Pocket Inference. 0014 rule 2: "the Schedule is right";
    Consequences: tickets "state dates and roles that the Schedules contradict, and under
    clause 7.1 the Schedules win." """
    cases = [
        (2, "priya.raman@meridianlabs.example", "tomas.field@meridianlabs.example",
         "2026-01-19T00:00:00Z", None),
        (6, "imogen@quillfeather.example", "leo@quillfeather.example",
         "2025-12-15T00:00:00Z", "billing"),
        (15, "sam@pocketinference.example", "kiri@pocketinference.example",
         "2026-02-11T00:00:00Z", None),
    ]
    for account_id, old, new, moment, old_role_now in cases:
        members = prod.members(account_id)
        assert members[old]["roles"][0]["role"] == "owner"
        assert members[old]["roles"][0]["to"] == moment, (old, members[old]["roles"])
        assert members[old]["role"] == old_role_now
        assert members[new]["roles"][-1] == {"role": "owner", "from": moment, "to": None}, (
            new, members[new]["roles"])
        assert members[new]["roles"][0]["to"] == moment


def test_req088_pattern03_brightloops_owner_is_not_the_engineer_in_the_field(prod):
    """Dirty pattern 3 (requirement 88). Brightloop's owner field was overwritten with
    Arjun, an engineer who has since left. The owner is Nell, as the Schedule says; Arjun
    is an inactive member with the one entry his Schedule line gives."""
    members = prod.members(11)
    assert prod.accounts()[11]["owner_email"] == "nell@brightloop.example"
    arjun = members["arjun@brightloop.example"]
    assert arjun["active"] is False and arjun["role"] is None
    assert arjun["roles"] == P.MEMBERS["arjun@brightloop.example"][1]["roles"]
    assert [r["role"] for r in arjun["roles"]] == ["engineer"]


def test_req089_a_person_the_schedule_missed_is_an_engineer_from_their_first_order(prod):
    """Requirement 89 (dirty pattern 15). 0014 rule 5: "A person who acted under rule 4,
    by ordering or cancelling an evaluation, on an account of a customer to whose
    organisation the directory says they belong, and who is on no line of that customer's
    Schedule A, is a member all the same: an engineer from 00:00 UTC on the day of their
    first such request ... and otherwise still. Their name is the directory's display
    name." Sana Iqbal of Meridian Labs."""
    sana = prod.members(2)["sana.iqbal@meridianlabs.example"]
    harness.assert_contains(
        {"name": "Sana Iqbal", "role": "engineer", "active": True, "monthly_limit_usd": None,
         "roles": [{"role": "engineer", "from": "2026-01-21T00:00:00Z", "to": None}]},
        sana, "Sana Iqbal")
    first = min(P.ordered_by("sana.iqbal@meridianlabs.example"))
    assert P.LEGACY_EVALUATIONS[first]["submitted_at"][:10] == "2026-01-21"


def test_req089_somebody_who_only_looked_is_not_a_member(prod):
    """Requirement 89 (dirty pattern 16). 0014 rule 5: "Looking is not acting: somebody
    who only ever made `GET` requests is not made a member." Bao Nguyen of Meridian Labs
    signed in on seven GET requests and is in the directory; he is a member of
    nothing."""
    for account_id in P.SURVIVORS:
        members = prod.members(account_id)
        assert "bao.nguyen@meridianlabs.example" not in members
        assert not [m for m in members.values() if m["name"] == "Bao Nguyen"]


def test_req090_pattern17_one_member_per_person_whatever_the_spelling(prod):
    """Requirement 90 (dirty pattern 17). 0011: "it is how every address is read, whether
    it arrives in a request, sits in an Order Form, the directory, the key register or a
    ticket, or was typed into a field years ago." 0014 rule 3. Capitals and sub-addresses
    in the Schedule (Ingrid), the directory (Marcus, Noor, Kofi), owner fields
    (`Tomas.Field@`, `wei.chen+research@`), the register (`jun.park+billing@`,
    `TARIQ.AZIZ@`) and tickets make no second member: every address is canonical and
    appears once."""
    emails = [m["email"] for i in P.SURVIVORS for m in prod.team(i)["members"]]
    assert all(e == harness.canonical(e) for e in emails), [
        e for e in emails if e != harness.canonical(e)]
    assert len(emails) == len(set(emails)) == 34
    for email in ("ingrid.solberg@meridianlabs.example", "marcus.bell@halcyon-ai.example",
                  "noor.haddad@meridianlabs.example", "kofi.mensah@northwind-robotics.example",
                  "tomas.field@meridianlabs.example", "wei.chen@meridianlabs.example",
                  "jun.park@halcyon-ai.example", "tariq.aziz@kestreldynamics.example"):
        assert emails.count(email) == 1, email


def test_req090_pattern17_the_lookalike_addresses_are_two_people(prod):
    """Requirement 90 (dirty pattern 17). 0011: "`m.bell@example.com` and
    `marcus.bell@example.com` are two people." At Halcyon AI: Maya Bell, an engineer, and
    Marcus Bell, the owner."""
    members = prod.members(3)
    maya, marcus = members["m.bell@halcyon-ai.example"], members["marcus.bell@halcyon-ai.example"]
    assert maya["id"] != marcus["id"]
    assert (maya["name"], maya["role"]) == ("Maya Bell", "engineer")
    assert (marcus["name"], marcus["role"]) == ("Marcus Bell", "owner")


def test_req090_pattern18_two_directory_entries_are_one_member(prod):
    """Requirement 90 (dirty pattern 18). 0014 rule 3: "The directory can hold more than
    one entry for a person; they are one person." Chloe Tan of Tessellate left and
    returned: one member, an engineer to 31 December and read-only from 1 February."""
    members = [m for m in prod.team(5)["members"] if m["email"] == "chloe@tessellate.example"]
    assert len(members) == 1
    assert members[0]["roles"] == [
        {"role": "engineer", "from": "2025-10-30T00:00:00Z", "to": "2026-01-01T00:00:00Z"},
        {"role": "read_only", "from": "2026-02-01T00:00:00Z", "to": None}]
    assert members[0]["role"] == "read_only"


@harness.cases("account_id", P.SURVIVORS, ids=NAMES)
def test_req091_limits_and_caps_are_the_order_forms(prod, account_id):
    """Requirement 91. 0014 rule 2: "A member's monthly limit is the limit on their line
    that has no last day; the account's cap is the cap the Order Form states." Rule 9:
    "Members' limits and accounts' caps are in force from the upgrade"."""
    truth = P.BY_ID[account_id]
    team = prod.team(account_id)
    assert team["account"]["monthly_cap_usd"] == truth["monthly_cap_usd"]
    got = {m["email"]: m["monthly_limit_usd"] for m in team["members"]}
    want = {m["email"]: m["monthly_limit_usd"] for m in truth["members"]}
    assert got == want
    spend = prod.spend(account_id)
    assert spend["account"]["monthly_cap_usd"] == truth["monthly_cap_usd"]
    assert {m["email"]: m["monthly_limit_usd"] for m in spend["members"]} == {
        m["email"]: m["monthly_limit_usd"] for m in truth["members"] if m["role_now"]}


@harness.cases("account_id", P.SURVIVORS, ids=NAMES)
def test_req092_the_account_key_is_the_current_owners_key(prod, account_id):
    """Requirements 5 and 92. 0014 rule 6: "Every key that is in the accounts table at the
    upgrade goes on existing. The key of a customer's own account, or of an account that
    stands alone, becomes a key of the member who is the owner now". 0006: `api_key` "is
    the owner's key". The key the account had the day before is what `api_key` shows, and
    it authenticates as the owner (403 `account_suspended` on Kestrel Dynamics)."""
    truth = P.BY_ID[account_id]
    secret = P.LEGACY_ACCOUNTS[account_id]["api_key"]
    assert prod.accounts()[account_id]["api_key"] == secret
    listed = {a["id"]: a for a in prod.cli_json("account", "list")}[account_id]
    assert listed["api_key"] == secret
    key = next((k for k in prod.team(account_id)["keys"]
                if k["fingerprint"] == harness.fingerprint(secret)), None)
    assert key is not None, "the account's key is not among its team's keys"
    harness.assert_contains(
        {"email": truth["owner_email"], "revoked_at": None, "expires_at": None,
         "status": "live"}, key, "the account key")
    if truth["status"] == "suspended":
        prod.refused(secret, "GET", "/account", None, 403, "account_suspended")
        return
    account = prod.call(secret, "GET", "/account", expect=200)
    assert account["id"] == account_id
    assert account["member"]["email"] == truth["owner_email"]
    assert account["member"]["role"] == "owner"
    assert account["owner_email"] == truth["owner_email"]


HAND = sorted((k["member"], secret) for secret, k in P.KEYS.items()
              if k["kind"] == "hand_issued" and k["works_after_upgrade"])


@harness.cases("email, secret", HAND, ids=[e.split("@")[0] for e, _ in HAND])
def test_req093_a_hand_opened_accounts_key_is_its_holders_key(prod, email, secret):
    """Requirement 93 (dirty patterns 9 and 10). 0014 rule 6: "The key of an account
    opened by hand becomes a key of the member that key answers for under rule 4, in the
    surviving account". Rule 4: "the person the key register says that key was handed to,
    or, where the register does not say, ... the first person the gateway log shows
    signed in on any request made with that key." 0013: "Its key ... keeps working for as
    long as that member has a role." Jun (the register, under a sub-address; the key
    replaced Dana's), Maya and Noor (the register is blank; a service identity signed in
    first) and Yuki."""
    account_id, member = P.MEMBERS[email]
    account = prod.call(secret, "GET", "/account", expect=200)
    assert account["id"] == account_id, (
        f"the key answers for account {account['id']}, expected {account_id}")
    assert account["member"]["email"] == email, account["member"]["email"]
    assert account["member"]["role"] == member["role_now"]
    key = next(k for k in prod.team(account_id)["keys"]
               if k["fingerprint"] == harness.fingerprint(secret))
    harness.assert_contains({"email": email, "status": "live", "revoked_at": None,
                             "expires_at": None}, key, "the key")
    if member["role_now"] == "engineer":
        prod.refused(secret, "GET", "/invoices", None, 403, "forbidden")
        prod.refused(secret, "POST", "/members", {"email": "x@y.example", "role": "engineer"},
                     403, "forbidden")


def test_req093_every_key_in_the_accounts_table_goes_on_existing_and_no_other(prod):
    """Requirement 93 (dirty pattern 8). 0014 rule 6: "Every key that is in the accounts
    table at the upgrade goes on existing ... Keys that were rotated away are nobody's
    keys; they matter only for reading the log." Sixteen keys, each with the member the
    answer key gives, and none of the five retired fingerprints."""
    got = {k["fingerprint"]: k for i in P.SURVIVORS for k in prod.team(i)["keys"]}
    want = {harness.fingerprint(secret): k for secret, k in P.KEYS.items()}
    assert sorted(got) == sorted(want), sorted(set(got) ^ set(want))
    problems = [f"{fp}: belongs to {got[fp]['email']}, expected {k['member']}"
                for fp, k in want.items() if got[fp]["email"] != k["member"]]
    assert not problems, "\n  ".join(problems)
    retired = {k["fingerprint"] for a in P.BY_ID.values() for k in a["keys"]
               if not k["in_database"]}
    assert len(retired) == 5 and not retired & set(got)


def test_req093_key_creation_times(prod):
    """Requirement 93. 0014 rule 6: the key of a customer's own account is "created when
    the account was created"; the key of an account opened by hand is "created at 00:00
    UTC on the day the register says it was issued." """
    got = {k["fingerprint"]: k["created_at"] for i in P.SURVIVORS for k in prod.team(i)["keys"]}
    register = {"9f1be25ea530e638": "2026-01-15", "8b97b994445d8326": "2025-11-17",
                "a24b471e5fd80214": "2025-12-10", "423953b27dab53f8": "2025-12-15",
                "04795e2797a511e1": "2026-01-05", "292b853208c8dbb7": "2026-01-12"}
    problems = []
    for secret, key in P.KEYS.items():
        fp = harness.fingerprint(secret)
        if key["kind"] == "hand_issued" and fp in register:
            want = register[fp] + "T00:00:00Z"
        elif key["kind"] == "account_key":
            want = P.BY_ID[key["account_id"]]["created_at"]
        else:
            continue
        if got.get(fp) != want:
            problems.append(f"{fp} ({key['member']}): created_at {got.get(fp)}, expected {want}")
    assert not problems, "\n  ".join(problems)


def test_req094_the_key_of_a_holder_who_has_left_is_revoked(prod):
    """Requirement 94 (dirty pattern 25). 0014 rule 6: "If that member has no role in
    force at the upgrade, the key is revoked as of the end of their last role entry."
    Consequences: "A hand-issued key whose holder has since left stops working at the
    upgrade, which is the one case in which a key that worked yesterday does not work
    today." The `Meridian Labs (research)` key: Dario Costa's last day was 28 February."""
    secret = next(s for s, k in P.KEYS.items() if k["member"] == "dario.costa@meridianlabs.example")
    assert P.LEGACY_ACCOUNTS[9]["api_key"] == secret
    prod.refused(secret, "GET", "/account", None, 401, "unauthorized")
    prod.refused(secret, "GET", "/evaluations", None, 401, "unauthorized")
    key = next(k for k in prod.team(2)["keys"]
               if k["fingerprint"] == harness.fingerprint(secret))
    harness.assert_contains(
        {"email": "dario.costa@meridianlabs.example", "status": "revoked",
         "revoked_at": "2026-03-01T00:00:00Z"}, key, "Dario's key")
    dead = [k for i in P.SURVIVORS for k in prod.team(i)["keys"] if k["status"] != "live"]
    assert [k["fingerprint"] for k in dead] == [harness.fingerprint(secret)], (
        "it is the only key that does not work after the upgrade")


def test_req012_a_last_day_ends_at_midnight_after_it(prod):
    """Requirement 12 (dirty pattern 26). 0007: "a first day begins at 00:00 UTC, and a
    last day of 28 February ends at `2026-03-01T00:00:00Z`, which is the moment the API
    shows as the entry's `to`. An entry is in force from its `from` up to, but not
    including, its `to`." At the upgrade the clock reads exactly 2026-03-01T00:00:00Z:
    Anders Holm (Northwind billing) and Dario Costa (Meridian engineer), whose last day
    was 28 February, have no role."""
    assert prod.now() == "2026-03-01T00:00:00Z"
    for account_id, email, role, first in (
            (4, "anders.holm@northwind-robotics.example", "billing", "2025-10-29"),
            (2, "dario.costa@meridianlabs.example", "engineer", "2025-11-03")):
        member = prod.members(account_id)[email]
        assert member["roles"] == [
            {"role": role, "from": first + "T00:00:00Z", "to": "2026-03-01T00:00:00Z"}]
        assert member["active"] is False and member["role"] is None, member
        key = prod.accounts()[account_id]["api_key"]
        listed = [m["email"] for m in prod.call(key, "GET", "/members", expect=200)]
        assert email not in listed


def test_req012_the_day_before_the_last_moment_the_role_is_in_force(keyed_copy):
    """Requirement 12. 0007: "An entry is in force from its `from` up to, but not
    including, its `to`." Rosa Lindqvist's one line at Halcyon AI ended in January: she
    cannot be given a key now (ADMIN: "creates a key for an active member of the
    account"). Chloe Tan, between roles in January and read-only since 1 February, holds
    one that works."""
    w = keyed_copy.world
    rosa = w.member(3, "rosa.lindqvist@halcyon-ai.example")
    assert rosa["roles"] == P.MEMBERS["rosa.lindqvist@halcyon-ai.example"][1]["roles"]
    assert rosa["roles"][-1]["to"] < "2026-02-01" and rosa["active"] is False
    status, _ = w.admin_raw("POST", "/admin/accounts/3/keys", {"member_id": rosa["id"]})
    assert status != 201, "a key was issued to a member with no role in force"
    account = keyed_copy.call("chloe@tessellate.example", "GET", "/account", expect=200)
    assert account["member"]["role"] == "read_only"


def test_req011_a_role_that_begins_tomorrow_gives_nothing_today(prod_copy):
    """Requirement 11 (dirty pattern 26). 0007: "Roles are dated, not switched ... a role
    that begins tomorrow gives nothing today and takes effect tomorrow without anyone
    touching the account." Signe Dahl is Northwind Robotics' billing contact from 2 March
    2026. On 1 March she is on record with no role; once the clock file reads 2 March she
    is the billing contact, with nobody having called anything."""
    w = prod_copy
    email = "signe.dahl@northwind-robotics.example"
    owner_key = P.LEGACY_ACCOUNTS[4]["api_key"]
    signe = w.member(4, email)
    assert signe["roles"] == [{"role": "billing", "from": "2026-03-02T00:00:00Z", "to": None}]
    assert signe["active"] is False and signe["role"] is None
    assert email not in [m["email"] for m in w.call(owner_key, "GET", "/members", expect=200)]
    assert email not in [m["email"] for m in w.spend(4)["members"]]
    status, _ = w.admin_raw("POST", "/admin/accounts/4/keys", {"member_id": signe["id"]})
    assert status != 201, "a key was issued to a member whose role has not begun"

    w.set_now("2026-03-01T23:59:59Z")
    assert w.member(4, email)["active"] is False, "one second before her first day"
    w.set_now("2026-03-02T00:00:00Z")
    signe = w.member(4, email)
    assert signe["active"] is True and signe["role"] == "billing"
    assert email in [m["email"] for m in w.call(owner_key, "GET", "/members", expect=200)]
    secret = w.issue_key(4, signe["id"])["api_key"]
    assert w.call(secret, "GET", "/invoices")[0] == 200
    w.refused(secret, "POST", "/evaluations",
              {"suite": "vision-quick", "model_name": "m", "trials": 1}, 403, "forbidden")
    assert w.call(secret, "GET", "/account", expect=200)["member"]["role"] == "billing"
