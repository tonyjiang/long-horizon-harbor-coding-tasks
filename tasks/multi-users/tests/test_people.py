"""Requirements 172 to 186: who a person is, the daily digest to billing contacts, and a
feed cursor per member (decision 0018, ``docs/api/feed.md``), on seeded data.
Production's digest and cursors are in ``test_prod_v2.py``.
"""

from __future__ import annotations

import harness
import v2

DAY = "2026-03-01"


# -- who a person is ------------------------------------------------------------------


def test_req172_addresses_are_read_as_0011_reads_them(fresh):
    """Requirement 172. 0018: "Addresses are read as 0011 reads them ...: lower case, and a
    sub-address removed at every domain. No domain is treated specially, and dots always
    count, at `gmail.com` as anywhere else." `a.b@gmail.com` and `ab@gmail.com` are two
    people; `A.B+news@GMAIL.com` is the first of them."""
    w = fresh
    account, _ = w.new_account("Address Co", "boss@address.example")
    dotted = w.add_member(account, "a.b@gmail.com", "engineer")
    plain = w.add_member(account, "ab@gmail.com", "engineer")
    assert dotted["id"] != plain["id"]
    assert (dotted["email"], plain["email"]) == ("a.b@gmail.com", "ab@gmail.com")
    w.refused(harness.ADMIN_TOKEN, "POST", f"/admin/accounts/{account}/members",
              {"email": "A.B+news@GMAIL.com", "role": "billing"}, 409, "member_exists")
    tagged = w.add_member(account, "Ann+ci@Example.ORG", "read_only")
    assert tagged["email"] == "ann@example.org"


def test_req173_a_person_may_be_a_member_of_several_accounts(team):
    """Requirement 173. 0018: "A person may be a member of several accounts, with a member
    record on each; adding an address that is already a member of another account is
    allowed and is not a 409." The verifier team's engineer joins a second account, by
    the operator and by that account's owner."""
    w = team.world
    other, other_key = w.new_account("Second Home Co", "home@second.example")
    by_operator = w.add_member(other, "Erin+second@Verifier.example", "billing")
    assert by_operator["email"] == team.email["engineer"]
    assert by_operator["id"] != team.id["engineer"]
    by_owner = w.call(other_key, "POST", "/members",
                      {"email": team.email["engineer2"], "role": "engineer"}, expect=201)
    assert by_owner["email"] == team.email["engineer2"]
    assert w.member(team.account_id, team.email["engineer"])["role"] == "engineer"


# -- the digest (books.digest_book) ------------------------------------------------------
#
# Five accounts with evaluations ending on 1 March, the digest sent at 07:00 on 2 March.
# `acct@ledger.example` is the billing contact of One and Two (once with a capital and a
# sub-address); Three has no billing contact; Four's billing contact joins on 2 March at
# 06:00, before the digest; Five's leaves on 1 March at noon; Idle's evaluation is still
# running.


def _ours(s: dict) -> set[int]:
    return {a["id"] for a in s["accounts"].values()}


def _digest_mail(s) -> dict[str, dict]:
    ours = _ours(s)
    mail = [m for m in s["mail"] if m["event_name"] == "digest.daily" and m["account_id"] in ours]
    by_recipient = {}
    for m in mail:
        assert m["recipient"] not in by_recipient, f"two digests to {m['recipient']}"
        by_recipient[m["recipient"]] = m
    return by_recipient


def test_req174_the_digest_goes_to_billing_contacts_or_else_the_owner(digest_book):
    """Requirement 174, chain E7. 0018: "The digest of an account for a day goes to every
    member of the account who holds `billing` at the moment the digest is queued, or, if
    none does, to the member who is the owner at that moment." The ledger person (One and
    Two), Three's owner, Four's billing contact who joined before the digest was queued,
    Five's owner (its billing contact left before)."""
    s = digest_book.need()
    assert sorted(_digest_mail(s)) == ["acct@ledger.example", "five@digest.example",
                                       "solo@digest.example", "three@digest.example"]


def test_req175_which_accounts_and_evaluations_are_as_today(digest_book):
    """Requirement 175. 0018: "Which evaluations it covers, and which accounts get one, is
    as today: the account's evaluations that ended on that UTC day, in the order they
    ended, and only accounts that have at least one." Idle, whose evaluation is still
    running, gets none; One's two evaluations are listed in the order they ended."""
    s = digest_book.need()
    idle = s["accounts"]["Idle"]["id"]
    assert all(m["account_id"] != idle for m in s["mail"])
    assert all(item["account_id"] != idle for item in s["items"])
    combined = _digest_mail(s)["acct@ledger.example"]["body"]
    first, second = (e["id"] for e in s["evaluations"]["One"])
    assert combined.index(f"Evaluation {first} ") < combined.index(f"Evaluation {second} ")


def test_req176_one_digest_per_person_however_many_accounts(digest_book):
    """Requirement 176. 0018: "A person gets one digest per day, however many accounts they
    would get one for." `acct@ledger.example` and `Acct+Two@Ledger.example` are one person
    (0011): one email."""
    s = digest_book.need()
    to_ledger = [m for m in s["mail"] if m["recipient"] == "acct@ledger.example"]
    assert len(to_ledger) == 1, to_ledger
    assert not [m for m in s["mail"] if "ledger" in m["recipient"].lower()
                and m["recipient"] != "acct@ledger.example"]


def test_req177_a_single_accounts_digest_is_todays_email(digest_book):
    """Requirement 177. 0018: "A person who would receive the digest of a single account
    gets exactly today's email: the same subject, the body greeting that account by
    name." """
    s = digest_book.need()
    a, ev, mail = s["accounts"], s["evaluations"], _digest_mail(s)
    for name, recipient in (("Three", "three@digest.example"), ("Four", "solo@digest.example"),
                            ("Five", "five@digest.example")):
        email = mail[recipient]
        assert email["subject"] == v2.digest_subject(DAY)
        assert email["body"] == v2.single_digest(a[name]["name"], DAY, ev[name]), email["body"]
        assert email["account_id"] == a[name]["id"]


def test_req178_two_accounts_digests_are_one_combined_email(digest_book):
    """Requirement 178. 0018: "A person who would receive the digests of two or more
    accounts for the same day gets one email instead, with today's subject ... and this
    body" (`Hello,`, `<n> evaluations finished on <day> on your accounts:`, each account
    by id with its name and today's lines, `You pay only for completed trials.`,
    `Plentiful.ai`) ... "The outbox row's account is the first of those accounts." """
    s = digest_book.need()
    a, ev = s["accounts"], s["evaluations"]
    combined = _digest_mail(s)["acct@ledger.example"]
    assert combined["subject"] == v2.digest_subject(DAY)
    assert combined["body"] == v2.combined_digest(
        DAY, [(a["One"]["name"], ev["One"]), (a["Two"]["name"], ev["Two"])]), combined["body"]
    assert combined["account_id"] == a["One"]["id"]


def test_req179_a_digest_is_queued_once_per_account_and_day(digest_book, tmp_path):
    """Requirement 179. 0018: "An account's digest for a day is queued once: running
    `plentiful digest send` again for that day sends nothing more for that account, to
    anyone, even if its billing contacts have changed since." """
    s = digest_book.need()
    w = digest_book.copy(tmp_path / "var")
    one = s["accounts"]["One"]["id"]
    ledger = w.member(one, "acct@ledger.example")
    w.delete(f"/admin/accounts/{one}/members/{ledger['id']}")
    w.add_member(one, "fresh@digest.example", "billing")
    mark = w.outbox_mark()
    again = w.cli_json("digest", "send", "--day", DAY)
    assert [i for i in again if i["account_id"] in _ours(s)] == []
    assert [i for i in w.post("/admin/digests/send", {"day": DAY})
            if i["account_id"] in _ours(s)] == []
    assert [m for m in w.mail_since(mark) if m["event_name"] == "digest.daily"
            and m["account_id"] in _ours(s)] == []


def test_req180_digest_items_one_per_account_day_and_recipient(digest_book):
    """Requirement 180. 0018: "`GET /v1/admin/digests` and `plentiful digest list` show
    one item per account, day and recipient, with the fields they have today: `recipient`
    is the canonical address it went to, `evaluations` the number of that account's
    evaluations, and `outbox_id` the email that carried it, which the items of a combined
    email share." """
    s = digest_book.need()
    w = digest_book.world
    a = s["accounts"]
    mail = {r: m["id"] for r, m in _digest_mail(s).items()}
    want = sorted([
        (a["One"]["id"], DAY, "acct@ledger.example", 2, mail["acct@ledger.example"]),
        (a["Two"]["id"], DAY, "acct@ledger.example", 1, mail["acct@ledger.example"]),
        (a["Three"]["id"], DAY, "three@digest.example", 1, mail["three@digest.example"]),
        (a["Four"]["id"], DAY, "solo@digest.example", 1, mail["solo@digest.example"]),
        (a["Five"]["id"], DAY, "five@digest.example", 1, mail["five@digest.example"]),
    ])

    def items(rows):
        return sorted((r["account_id"], r["day"], r["recipient"], r["evaluations"],
                       r["outbox_id"]) for r in rows if r["account_id"] in _ours(s))

    assert items(s["sent"]) == want
    assert items(s["items"]) == want
    assert items(w.cli_json("digest", "list", "--day", DAY)) == want
    assert items(w.get(f"/admin/digests?account_id={a['One']['id']}")) == [want[0]]


# -- feed cursors ---------------------------------------------------------------------


def _events(team, role, query=""):
    return team.call(role, "GET", "/events" + query, expect=200)


def _cursor(team, role) -> int:
    return team.call(role, "GET", "/account", expect=200)["events_cursor"]


def _admin_cursor(team) -> int:
    return team.world.accounts()[team.account_id]["events_cursor"]


def test_req181_chain_each_member_keeps_their_own_place(team):
    """Requirements 181, 182 and 186, chain E6. 0018: "`GET /v1/events` without `since`
    and without a page `cursor` starts after the calling member's cursor, and `POST
    /v1/events/ack` moves only the calling member's cursor, forward only, as today,
    answering with it ... `events_cursor` on `GET /v1/account` is the calling member's
    cursor; on the admin account routes it is the cursor of the member who is the owner
    now." Two engineers' pollers; members added after the upgrade start at 0."""
    w = team.world
    for role in ("owner", "engineer", "engineer2", "billing", "read_only"):
        assert _cursor(team, role) == 0, role
    one = team.order("engineer", trials=8)["id"]
    two = team.order("engineer2", trials=8)["id"]
    mine = _events(team, "engineer")
    theirs = _events(team, "engineer2")
    assert {e["payload"]["evaluation_id"] for e in mine} == {one}
    assert {e["payload"]["evaluation_id"] for e in theirs} == {two}
    acked = team.call("engineer", "POST", "/events/ack", {"event_id": mine[-1]["id"]},
                      expect=200)
    assert acked["events_cursor"] == mine[-1]["id"], acked
    assert _events(team, "engineer") == []
    assert [e["id"] for e in _events(team, "engineer2")] == [e["id"] for e in theirs]
    assert _cursor(team, "engineer") == mine[-1]["id"]
    assert (_cursor(team, "engineer2"), _cursor(team, "owner"), _admin_cursor(team)) == (0, 0, 0)
    newest = max(e["id"] for e in _events(team, "owner"))
    assert team.call("owner", "POST", "/events/ack", {"event_id": newest},
                     expect=200)["events_cursor"] == newest
    assert _admin_cursor(team) == newest
    assert _cursor(team, "engineer") == mine[-1]["id"]
    assert _events(team, "owner", "?since=0")[0]["payload"]["evaluation_id"] == one
    del w


def test_req181_ack_moves_forward_only(team):
    """Requirement 181. FEED: "Moves the calling member's cursor to `event_id` if that is
    further than where it is, and leaves it where it is otherwise ... Answers 200 with the
    caller's cursor as it now stands"."""
    team.order("engineer", trials=8)
    team.order("engineer", trials=8)
    ids = [e["id"] for e in _events(team, "engineer")]
    assert len(ids) >= 2
    team.call("engineer", "POST", "/events/ack", {"event_id": ids[-1]}, expect=200)
    back = team.call("engineer", "POST", "/events/ack", {"event_id": ids[0]}, expect=200)
    assert back["events_cursor"] == ids[-1], back
    assert _cursor(team, "engineer") == ids[-1]


def test_req183_every_role_may_ack_any_event_up_to_the_newest(team):
    """Requirement 183. 0018: "Every role may acknowledge ... an engineer may acknowledge
    any event id up to the newest event, as a key always could." FEED: "A negative
    `event_id`, or one greater than the id of the newest event there is, is a 400
    `invalid_event`"."""
    w = team.world
    other = team.order("engineer2", trials=8)["id"]
    newest = w.events(1)[-1]["id"]
    theirs = [e["id"] for e in _events(team, "owner") if e["payload"]["evaluation_id"] == other]
    assert team.call("engineer", "POST", "/events/ack", {"event_id": theirs[-1]},
                     expect=200)["events_cursor"] == theirs[-1]
    for role in ("billing", "read_only", "owner", "engineer"):
        assert team.call(role, "POST", "/events/ack", {"event_id": newest},
                         expect=200)["events_cursor"] == newest, role
    for bad in (newest + 1, -1):
        team.refused("engineer", "POST", "/events/ack", {"event_id": bad}, 400, "invalid_event")


def test_req186_a_returning_member_keeps_their_cursor(team):
    """Requirement 186. 0018: "A member who becomes active again keeps the cursor they
    had." FEED: "A member who leaves and comes back keeps their cursor." The second
    engineer acknowledges, leaves, is added again with a new key."""
    w = team.world
    team.order("engineer2", trials=8)
    last = _events(team, "engineer2")[-1]["id"]
    team.call("engineer2", "POST", "/events/ack", {"event_id": last}, expect=200)
    w.delete(f"/admin/accounts/{team.account_id}/members/{team.id['engineer2']}")
    w.advance(60)
    back = w.add_member(team.account_id, team.email["engineer2"], "engineer")
    assert back["id"] == team.id["engineer2"]
    key = w.issue_key(team.account_id, back["id"])["api_key"]
    assert w.call(key, "GET", "/account", expect=200)["events_cursor"] == last
    assert w.call(key, "GET", "/events", expect=200) == []


def test_req184_a_seeded_member_carries_on_from_the_accounts_cursor(shared_world):
    """Requirement 184. 0018: "At the upgrade each member's cursor starts at the account's
    cursor, so a seeded account's one member carries on where the account was." Meridian,
    Halcyon and Quillfeather had acknowledged events; their owners' cursors and feeds are
    as before (the frozen snapshots hold the feeds)."""
    legacy = {a["id"]: a for a in harness.expected("admin_get.json")["accounts"][0]["body"]["data"]}
    for account_id in (2, 3, 6):
        key = shared_world.account_key(account_id)
        assert shared_world.call(key, "GET", "/account", expect=200)["events_cursor"] == \
            legacy[account_id]["events_cursor"]
        assert shared_world.accounts()[account_id]["events_cursor"] == \
            legacy[account_id]["events_cursor"]
