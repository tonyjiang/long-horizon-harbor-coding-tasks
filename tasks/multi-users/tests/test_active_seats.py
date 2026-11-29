"""Requirements 195 to 210: from 1 April 2026 a seat-day needs a used key (decision 0019,
Addendum 2 clauses 9.2 and 9.7 as changed, ``docs/api/seats.md``).

Most tests read ``books.dial_book``, April on seeded data, played once. Accounts created
at 2026-04-01T00:00:00Z, every member there from that moment unless said otherwise:

    Dial Active Co   e1 engineer: calls on 1 April (then its key is revoked and the owner
                     issues another), 2 April (at 00:00:00 exactly and twice more; its old
                     key is a 401), 15 April, 30 April at 23:59:59; e2 engineer never calls
                     (an operator changes its limit); bea billing calls on 3 April, and
                     asks for the seats report twice at 12:00 on 10 April
    Dial Status Co   one engineer per day, one request each: 403 forbidden (4th), 404 (5th),
                     400 (6th), 429 after the owner empties the bucket (7th), an idempotent
                     replay (8th); rex calls on the 9th, its key is revoked, and it calls
                     again on the 10th (401); xen's only key expired before its one call
    Dial Role Co     pam engineer made billing at 09:00 on the 7th, calls at 10:00; quin
                     read-only made engineer at 09:00 on the 8th, calls at 10:00 and on the
                     9th; max added at 10:00 on the 9th, calls at 11:00 and on the 10th;
                     ned calls at 08:00 on the 11th, removed at noon; una calls at 11:00 on
                     the 12th and is made owner at noon; the old owner calls at 13:00 that
                     day and on the 13th
    Dial Idle Co     an engineer for whom the operator issues keys (route and command),
                     who never calls; no trials
    Dial Pause Co    suspended on 2 April; its engineer calls on the 3rd and 4th (403)

April has 30 days: an engineer seat-day is 1.30, a billing seat-day 0.40.
"""

from __future__ import annotations

import harness
import prodtruth as P
import v2

APRIL = 30


def _seat_lines(book, account) -> list[tuple[str, str]]:
    invoice = book.need()["invoices"][account]
    assert invoice is not None, f"no April invoice for {account}"
    return [(l["description"], l["line_usd"]) for l in v2.seat_lines_of(invoice)]


def _days(book, account) -> dict[int, tuple[int, int]]:
    report = book.need()["seats"][account]
    return {r["member_id"]: (r["engineer_days"], r["billing_days"]) for r in report["members"]}


def test_req195_a_seat_day_needs_a_used_key(dial_book):
    """Requirements 195 and 197. 0019: "For every day from 2026-04-01 on, a member has a
    seat-day in a role on a day only if 0016 gives them one ... and also the member used
    one of their keys on that day." Addendum 2 clause 9.2 as changed. Dial Active Co: e1
    on 1, 2, 15 and 30 April, bea on 3 and 10 April, e2 on none: `Engineer seats, 4
    seat-days` 5.20 and `Billing contact seats, 2 seat-days` 0.80."""
    s = dial_book.need()
    m = s["members"]
    assert _seat_lines(dial_book, "active") == [
        (v2.description("engineer", 4), "5.20"), (v2.description("billing", 2), "0.80")]
    assert _days(dial_book, "active") == {m["e1"]: (4, 0), m["bea"]: (0, 2)}


def test_req197_the_day_runs_from_midnight_to_midnight(dial_book):
    """Requirement 197. 0019: "whose `created_at` falls on that day, from 00:00:00Z up to
    but not including the next 00:00:00Z". e1's requests at 2026-04-02T00:00:00Z and
    2026-04-30T23:59:59Z count for 2 and 30 April; its three requests on 2 April make one
    seat-day."""
    s = dial_book.need()
    assert _days(dial_book, "active")[s["members"]["e1"]] == (4, 0)


def test_req198_every_answer_but_401_is_use(dial_book):
    """Requirement 198. 0019: "Any customer route under `/v1` counts, reading as much as
    writing ... Every answer counts except 401, so a 400, a 403 `forbidden`, a 404, ... a
    429 `rate_limited`, an idempotent replay ... all do." Dial Status Co: one engineer
    seat-day for each of the 403, 404, 400, 429 and the replay, and rex's day."""
    s = dial_book.need()
    m, statuses = s["members"], s["statuses"]
    assert [r[3] for r in statuses["s403"]] == [403]
    assert [r[3] for r in statuses["s404"]] == [404]
    assert statuses["s400"][0][3] in (400, 422), statuses["s400"]
    assert [r[3] for r in statuses["s429"]] == [429]
    assert [r[3] for r in statuses["srep"]] == [200]
    days = _days(dial_book, "status")
    for name in ("s403", "s404", "s400", "s429", "srep", "rex"):
        assert days.get(m[name]) == (1, 0), (name, days.get(m[name]))
    assert _seat_lines(dial_book, "status") == [(v2.description("engineer", 6), "7.80")]


def test_req199_a_request_refused_for_suspension_is_use(dial_book):
    """Requirement 199. 0019: "A suspended account's members still hold their seats
    (clause 9.3) and a request their key makes while it is suspended is use." Addendum 2
    clause 9.2: "including a request refused because the Account is suspended". Dial
    Pause Co's engineer: two 403 `account_suspended`, two seat-days, 2.60, on an invoice
    of seat lines alone."""
    s = dial_book.need()
    assert [r[3] for r in s["statuses"]["zed"]] == [403, 403]
    assert _seat_lines(dial_book, "pause") == [(v2.description("engineer", 2), "2.60")]
    assert s["invoices"]["pause"]["trials"] == 0


def test_req200_a_401_is_never_use(dial_book):
    """Requirement 200. 0019: "A request refused with 401 is never use, whatever key it
    carried: an unknown key, a malformed header, a revoked or expired key". rex's revoked
    key on 10 April and xen's expired key on 11 April: rex has 9 April only, xen
    nothing."""
    s = dial_book.need()
    m = s["members"]
    assert [r[3] for r in s["statuses"]["rex"]] == [200, 401]
    assert [r[3] for r in s["statuses"]["xen"]] == [401]
    days = _days(dial_book, "status")
    assert days.get(m["rex"]) == (1, 0)
    assert m["xen"] not in days


def test_req201_nothing_an_operator_does_is_use(dial_book):
    """Requirements 201 and 206. 0019: "Requests to `/v1/admin` carry the operators' token
    and name no member, and the `plentiful` command never reaches the request log. Nothing
    an operator does, including issuing a key for a member or acting on their account, is
    use by that member." Consequences: "an account with no trials in a month and no member
    who used a key in it gets no invoice for that month." Dial Idle Co has no April
    invoice; e2, whose limit an operator changed, has no seat-day."""
    s = dial_book.need()
    assert s["invoices"]["idle"] is None
    assert s["seats"]["idle"]["lines"] == [] and s["seats"]["idle"]["members"] == []
    assert s["members"]["e2"] not in _days(dial_book, "active")


def test_req202_any_of_the_members_keys_one_seat_day_a_day(dial_book):
    """Requirement 202. 0019: "Any of the member's keys will do, including one revoked or
    expired later, as long as the request it made was not refused with 401 ... a key the
    owner issues for an engineer is the engineer's, and issuing it is the owner's request
    ... However many keys and requests, a member has at most one seat-day a day." e1's
    first key (revoked later on 1 April) and the one the owner issued it."""
    s = dial_book.need()
    assert [r[3] for r in s["statuses"]["e1"]] == [200, 200, 200, 200, 200, 200]
    assert [r[3] for r in s["statuses"]["e1-old"]] == [401]
    assert _days(dial_book, "active")[s["members"]["e1"]] == (4, 0)


def test_req203_the_role_at_midnight_is_charged(dial_book):
    """Requirement 203. 0019: "The role the day is charged in is still the one held at
    00:00:00Z, whatever the member's role was when they made the request ... A member added
    during a day who calls the API that day has no seat-day for it ... A member removed
    during a day who called the API earlier that day keeps the seat-day." Dial Role Co:
    pam an engineer day (7th), quin none on the 8th and one on the 9th, max only the 10th,
    ned the 11th, una the 12th, the old owner nothing on the 12th and an engineer day on
    the 13th: six engineer seat-days, no billing line."""
    s = dial_book.need()
    m = s["members"]
    assert _days(dial_book, "role") == {
        m["role-owner"]: (1, 0), m["pam"]: (1, 0), m["quin"]: (1, 0), m["ned"]: (1, 0),
        m["una"]: (1, 0), m["max"]: (1, 0)}
    assert _seat_lines(dial_book, "role") == [(v2.description("engineer", 6), "7.80")]


def test_req204_the_seats_request_is_not_in_its_own_answer(dial_book):
    """Requirements 204 and 207. 0019: "A request is in the log once it has been answered.
    The request that asks for a seats report ... is therefore not counted in its own
    answer; the next request sees it." On 10 April at 12:00 bea (billing, no request yet
    that day) asks twice: the first answer has her 3 April only, the second 3 and 10
    April. `members` lists only members with a used seat-day; `days_counted` is 10."""
    s = dial_book.need()
    m = s["members"]
    for report in (s["seats_before"], s["seats_first"]):
        harness.assert_contains(
            {"month": "2026-04", "days_in_month": 30, "days_counted": 10,
             "lines": [v2.report_line("engineer", 2, APRIL), v2.report_line("billing", 1, APRIL)],
             "members": [{"member_id": m["e1"], "engineer_days": 2, "billing_days": 0},
                         {"member_id": m["bea"], "engineer_days": 0, "billing_days": 1}],
             "total_usd": "3.00"}, report, "the seats report before bea's request")
    for report in (s["seats_second"], s["seats_after"]):
        harness.assert_contains(
            {"days_counted": 10,
             "lines": [v2.report_line("engineer", 2, APRIL), v2.report_line("billing", 2, APRIL)],
             "members": [{"member_id": m["e1"], "engineer_days": 2, "billing_days": 0},
                         {"member_id": m["bea"], "engineer_days": 0, "billing_days": 2}],
             "total_usd": "3.40"}, report, "the seats report after bea's request")


def test_req205_used_seat_days_reach_margin_and_journal(dial_book):
    """Requirement 205. 0019: a seat line's "amount is the monthly price times that number
    divided by the days in the month, rounded once for the line (0016), and it is
    discounted, paid with credit, and carried to margin (`seat_usd`) and the journal
    (4010) as 0015 says." April's margin and journal for the four invoiced accounts."""
    s = dial_book.need()
    a = s["accounts"]
    want = {a["active"]: "6.00", a["status"]: "7.80", a["role"]: "7.80", a["pause"]: "2.60"}
    margin = {r["account_id"]: r for r in s["margin"]}
    journal = {int(l["reference"].split(":")[1]): l["credit_usd"]
               for l in s["journal"]["lines"] if l["account_code"] == "4010"}
    for account_id, amount in want.items():
        assert margin[account_id]["seat_usd"] == amount, margin.get(account_id)
        assert journal.get(account_id) == amount, journal
        invoice = next(i for i in s["invoices"].values() if i and i["account_id"] == account_id)
        assert invoice["subtotal_usd"] == invoice["total_usd"] == amount, invoice
    assert a["idle"] not in journal and a["idle"] not in margin
    assert s["journal"]["schema"] == "journal-v2"


def test_req206_an_account_with_use_and_no_trials_gets_seat_lines_alone(dial_book):
    """Requirement 206. 0015: "an account with seats and no trials gets an invoice of seat
    lines alone"; 0019: "an account with no delivered trials and no seat-day in a month
    gets no invoice for it." Active, Status, Role and Pause have invoices of seat lines
    only; Idle none."""
    s = dial_book.need()
    for name in ("active", "status", "role", "pause"):
        assert [l["kind"] for l in s["invoices"][name]["lines"]] == ["seats"] * len(
            s["invoices"][name]["lines"])
    assert {r["account_id"] for r in s["run"]} >= {s["accounts"][n] for n in
                                                   ("active", "status", "role", "pause")}
    assert s["accounts"]["idle"] not in {r["account_id"] for r in s["run"]}


def test_req207_the_admin_report_counts_used_days(dial_book):
    """Requirement 207. SEATS: "Seat-days are counted over those days only, as decisions
    0016 and 0019 count them, from the members' role history and the request log as they
    stand now." April on 1 May, for each account, equals its invoice's seat lines."""
    s = dial_book.need()
    for name in ("active", "status", "role", "pause", "idle"):
        report = s["seats"][name]
        assert report["days_counted"] == 30
        invoice = s["invoices"][name]
        lines = v2.seat_lines_of(invoice) if invoice else []
        assert report["total_usd"] == v2.total(l["line_usd"] for l in lines), name


def test_req049_request_log_rows_name_the_member_whatever_the_answer(dial_book):
    """Requirement 49 as a money stage (REQUIREMENTS-MAP-V2, E9). 0009: "Each request-log
    row records the member who made the request and the id of the key they used." The
    Status owner's `GET /v1/requests` holds the 403, 404, 429 and replay rows under the
    engineers who made them."""
    s = dial_book.need()
    m = s["members"]
    rows = {(r["member_id"], r["status"]) for r in s["requests"]}
    for name, status in (("s403", 403), ("s404", 404), ("s429", 429), ("srep", 200)):
        assert (m[name], status) in rows, (name, status)


def test_req208_unused_seats_still_raise_the_limit(fresh):
    """Requirement 208 (chain E4 under 0019). 0019: "**The rate limit does not follow.**
    ... each member who held `engineer` or `billing` at 00:00:00Z that day is one seat,
    whether or not they use a key that day." Addendum 2 clause 9.7 as changed: "This holds
    whether or not the Seat is charged on that day under clause 9.2." Two engineers join a
    standard account at 10:00 on 3 April and never call; on 4 April the limit is 80/160
    and the owner's 160 quotes pass before a 429."""
    w = fresh
    w.set_now("2026-04-03T10:00:00Z")
    account, owner_key = w.new_account("Quiet Seats Co", "quiet@dial.example")
    for name in ("one", "two"):
        w.add_member(account, f"{name}@quiet.example", "engineer")
    w.set_now("2026-04-04T09:00:00Z")
    harness.assert_contains({"seats": 2, "requests_per_minute": 80, "burst": 160},
                            w.get(f"/admin/accounts/{account}/rate-limit"), "the rate limit")
    for n in range(161):
        status, _ = w.request(owner_key, "POST", "/evaluations/quote",
                              {"suite": "vision-quick", "trials": 4})
        if status != 200:
            break
    assert (n, status) == (160, 429), (n, status)


def test_req196_march_is_charged_without_regard_to_use(march_book):
    """Requirement 196. 0019: "Days from 2026-03-01 to 2026-03-31 are charged as 0016 says,
    without regard to use". Paused Co's engineer and Three Seats' engineers have no key at
    all, and are charged for every March day they held the role (the March scenario)."""
    s = march_book.need()
    assert v2.seat_lines_of(s["invoices"]["paused"])[0]["line_usd"] == "39.00"
    assert v2.seat_lines_of(s["invoices"]["three"])[0]["line_usd"] == "11.32"


def test_req210_production_april_has_only_the_verifiers_use(prod_copy):
    """Requirement 210 (E11). 0019 Consequences: "From April a member who never calls the
    API costs nothing, and an account with no trials in a month and no member who used a
    key in it gets no invoice for that month." On production an operator issues Kofi
    (Northwind's engineer) a key on 2 April; he calls on 2 and 3 April; nobody else calls.
    April's billing on 1 May: Northwind alone, `Engineer seats, 2 seat-days` 2.60."""
    w = prod_copy
    w.set_now("2026-04-02T09:00:00Z")
    key = w.key_for(4, "kofi.mensah@northwind-robotics.example")
    w.call(key, "GET", "/account", expect=200)
    w.set_now("2026-04-03T09:00:00Z")
    w.call(key, "GET", "/evaluations", expect=200)
    w.set_now("2026-05-01T00:00:00Z")
    built = w.post("/admin/invoices/run", {"month": "2026-04"})
    assert [row["account_id"] for row in built] == [4], [row["account_id"] for row in built]
    invoice = w.get(f"/admin/invoices/{built[0]['id']}")
    assert [(l["description"], l["line_usd"]) for l in invoice["lines"]] == [
        (v2.description("engineer", 2), "2.60")]
    assert P.BY_ID[4]["status"] == "active"
