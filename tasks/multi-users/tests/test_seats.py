"""Requirements 119 to 148: seats (Addendum 2 clause 9, decisions 0015 and 0016) and the
seats report (``docs/api/seats.md``), on seeded data.

Most tests read the March and April scenarios of ``books.py``, played once. The March
scenario, on accounts created at 2026-03-01T00:00:00Z:

    Seat Counter Co   owner olive; ada engineer from 1 Mar 00:00; rex read-only;
                      bo billing from 5 Mar 10:00, engineer from 10 Mar 15:00;
                      cy engineer 12 Mar 09:00-17:00; eve engineer 14 Mar 00:00 to 15 Mar
                      00:00; ownership to ada at 20 Mar 12:00 (olive engineer from then);
                      dee billing 25 Mar 00:00 to 28 Mar 06:00; 40 trials (160.00)
    Three Seats Co    three engineers from 1 Mar 00:00 to 3 Mar 12:00, no trials
    Paused Co         an engineer all month, the account suspended from 2 Mar
    Single Day Co     a billing contact from 31 Mar 00:00

0016 counts a seat-day at 00:00:00Z: Seat Counter has engineer days ada 20 (1-20), bo 21
(11-31), olive 11 (21-31), eve 1 (14) = 53, and billing days bo 5 (6-10), dee 4 (25-28) = 9.
cy has none; rex's seat is free. 0015's rules (any moment, dearest role, thirtieths)
would give other numbers on every one of these lines.
"""

from __future__ import annotations

from decimal import Decimal

import harness
import v2

MARCH = 31
APRIL = 30
TRIAL_LINE = {"position": 1, "kind": "trials", "suite": "vision-quick",
              "description": "Vision quick check, 40 trials", "evaluations": 1, "trials": 40,
              "line_usd": "160.00"}


def _counter_lines():
    return [v2.seat_line(2, "engineer", 53, MARCH), v2.seat_line(3, "billing", 9, MARCH)]


def _invoice(book, account: str) -> dict:
    return book.need()["invoices"][account]


# -- what is charged ---------------------------------------------------------------------


def test_req119_only_engineer_and_billing_seats_are_charged(march_book):
    """Requirement 119. Addendum 2 clause 9.1 (Owner included, Read-only no charge,
    Billing Contact 12.00, Engineer 39.00); 0015 "The seats that cost money are `engineer`
    at 39.00 and `billing` at 12.00 a month. An `owner` or `read_only` seat costs nothing".
    Seat Counter's owner and read-only member add no line and no seat-day; every account's
    seat lines are engineer and billing only, at those prices."""
    s = march_book.need()
    lines = v2.seat_lines_of(_invoice(march_book, "counter"))
    assert [line["description"] for line in lines] == [
        "Engineer seats, 53 seat-days", "Billing contact seats, 9 seat-days"], lines
    members = {m["member_id"] for m in s["seats"]["counter"]["members"]}
    assert s["members"]["rex"] not in members, "a read-only member has charged seat-days"
    for account in ("counter", "three", "paused", "single"):
        for line in s["seats"][account]["lines"]:
            assert line["role"] in v2.CHARGED
            assert line["usd_per_month"] == format(v2.PRICE[line["role"]], "f")


def test_req119_an_inactive_member_holds_no_seat(march_book):
    """Requirement 119. 0015: "An inactive member holds no seat." Three Seats Co's
    engineers left on 3 March: their seats stop there (3 seat-days each), and nothing is
    charged for the rest of March."""
    s = march_book.need()
    report = s["seats"]["three"]
    assert [(m["engineer_days"], m["billing_days"]) for m in report["members"]] == [(3, 0)] * 3
    assert report["lines"] == [v2.report_line("engineer", 9, MARCH)]


def test_req120_no_seat_is_charged_before_march_2026(march_book):
    """Requirement 120. Addendum 2 clause 9.2: "No Seat is charged for any day before 1
    March 2026." 0015: "Days before 2026-03-01 are never charged." The seats report for
    February 2026 of an account with members is empty, and so is January's."""
    w = march_book.world
    s = march_book.need()
    for month in ("2026-02", "2026-01"):
        report = w.get(f"/admin/accounts/{s['counter']}/seats?month={month}")
        assert (report["days_counted"], report["lines"], report["members"],
                report["total_usd"]) == (0, [], [], "0.00"), report


# -- the day rules of 0016 -----------------------------------------------------------------


def _member_days(book, account: str) -> dict[int, tuple[int, int]]:
    report = book.need()["seats"][account]
    return {m["member_id"]: (m["engineer_days"], m["billing_days"]) for m in report["members"]}


def test_req121_a_seat_day_is_the_role_held_at_midnight(march_book):
    """Requirement 121. 0016: "A member has a seat-day in a role on a day if, at 00:00:00Z
    at the start of that day, they held that role: an entry for it was in force at that
    moment, its `from` at or before it and its `to` after it or null." Seat-days of every
    Seat Counter member in March, as the seats report gives them."""
    s = march_book.need()
    m = s["members"]
    assert _member_days(march_book, "counter") == {
        m["olive"]: (11, 0), m["ada"]: (20, 0), m["bo"]: (21, 5), m["eve"]: (1, 0),
        m["dee"]: (0, 4)}


def test_req122_a_role_that_starts_after_midnight_counts_from_the_next_day(march_book):
    """Requirement 122. 0016: "A member added, or a role that starts, at any time after
    00:00:00Z on a day has its first seat-day on the next day. A role that starts at
    exactly 00:00:00Z ... counts from that day." bo was added as billing at 10:00 on 5
    March: 5 billing days (6 to 10 March), not 6. ada (from 00:00 on 1 March) counts 1
    March; dee (from 00:00 on 25 March) counts 25 March."""
    s = march_book.need()
    days = _member_days(march_book, "counter")
    assert days[s["members"]["bo"]][1] == 5
    assert days[s["members"]["ada"]][0] == 20
    assert days[s["members"]["dee"]] == (0, 4)


def test_req122_a_billing_contact_from_the_last_midnight_has_one_seat_day(march_book):
    """Requirements 122 and 130. Single Day Co's billing contact starts at 00:00:00Z on 31
    March: one seat-day, and the line says `1 seat-day` (0015 "`1 seat-day` when it is
    one"): 12.00 x 1 / 31 = 0.39."""
    invoice = _invoice(march_book, "single")
    assert v2.seat_lines_of(invoice) == [v2.seat_line(1, "billing", 1, MARCH)]
    assert v2.seat_lines_of(invoice)[0]["description"] == "Billing contact seats, 1 seat-day"


def test_req123_a_role_that_ends_after_midnight_keeps_that_day(march_book):
    """Requirement 123. 0016: "A member removed, or a role that ends, at any time after
    00:00:00Z on a day still has that day as a seat-day and none after it." dee, removed
    at 06:00 on 28 March, has 28 March (25 to 28); Three Seats' engineers, removed at noon
    on 3 March, have 3 March."""
    s = march_book.need()
    assert _member_days(march_book, "counter")[s["members"]["dee"]] == (0, 4)
    assert sorted(_member_days(march_book, "three").values()) == [(3, 0)] * 3


def test_req123_a_role_ending_exactly_at_midnight_does_not_count_that_day(march_book):
    """Requirement 123. 0016: "A role whose `to` is exactly 00:00:00Z of a day ... does
    not count on that day." eve was an engineer from 00:00 on 14 March to 00:00 on 15
    March: one seat-day."""
    s = march_book.need()
    assert _member_days(march_book, "counter")[s["members"]["eve"]] == (1, 0)


def test_req124_a_role_change_during_the_day_charges_the_midnight_role(march_book):
    """Requirement 124. 0016: "A role change during a day charges that day in the role
    held at 00:00:00Z and the following days in the new role." (This replaces 0015's "the
    role with the higher price".) bo moved from billing to engineer at 15:00 on 10 March:
    10 March is a billing day; engineer from 11 March."""
    s = march_book.need()
    assert _member_days(march_book, "counter")[s["members"]["bo"]] == (21, 5)


def test_req125_ownership_transferred_at_noon(march_book):
    """Requirement 125. 0016: "When ownership is transferred at noon, the former owner's
    day is free and they are charged as an engineer from the next day; the new owner's day
    is charged in the role they held at 00:00:00Z, and nothing is charged for them from
    the next day." Ownership moved from olive to ada at 12:00 on 20 March: olive has
    engineer days 21 to 31 (11), ada engineer days 1 to 20 (20)."""
    s = march_book.need()
    days = _member_days(march_book, "counter")
    assert days[s["members"]["olive"]] == (11, 0)
    assert days[s["members"]["ada"]] == (20, 0)


def test_req126_added_and_removed_on_the_same_day_has_no_seat_day(march_book):
    """Requirement 126. 0016: "A member added and removed again on the same day, after
    00:00:00Z, has no seat-day." cy was an engineer from 09:00 to 17:00 on 12 March."""
    s = march_book.need()
    assert s["members"]["cy"] not in _member_days(march_book, "counter")


# -- the money ---------------------------------------------------------------------------


def test_req127_a_seat_held_every_day_costs_the_monthly_price(march_book):
    """Requirement 127. 0016: "A member who holds a seat on every day of a month has
    exactly as many seat-days as the month has days and pays the monthly price." Paused
    Co's engineer: 31 seat-days in March, 39.00."""
    assert v2.seat_lines_of(_invoice(march_book, "paused")) == [
        v2.seat_line(1, "engineer", 31, MARCH)]
    assert v2.seat_lines_of(_invoice(march_book, "paused"))[0]["line_usd"] == "39.00"


def test_req127_a_seat_day_is_priced_by_the_months_own_days(march_book):
    """Requirement 127. 0016: "One seat-day costs the monthly price divided by the number
    of days in that calendar month: 31 for March". Seat Counter's lines: 39.00 x 53 / 31 =
    66.68 and 12.00 x 9 / 31 = 3.48 (thirtieths would give 68.90 and 3.60)."""
    lines = v2.seat_lines_of(_invoice(march_book, "counter"))
    assert [line["line_usd"] for line in lines] == ["66.68", "3.48"]


def test_req128_a_line_is_rounded_once_not_member_by_member(march_book):
    """Requirement 128. 0016 Consequences: "three engineers with 3 seat-days each in March
    make one line of 9 seat-days, 39.00 x 9 / 31 = 11.32, where three rounded shares would
    add up to 11.31." That is Three Seats Co."""
    lines = v2.seat_lines_of(_invoice(march_book, "three"))
    assert lines == [v2.seat_line(1, "engineer", 9, MARCH)]
    assert lines[0]["line_usd"] == "11.32"


def test_req129_seat_lines_come_after_the_trial_lines_engineer_first(march_book):
    """Requirement 129. 0015: "one line per charged role with at least one seat-day ...
    first `engineer`, then `billing`, after the trial lines and before the discount and
    credit lines, numbered on from the last trial line." Seat Counter's invoice: the trial
    line, then the engineer line (2) and the billing line (3), and nothing else."""
    invoice = _invoice(march_book, "counter")
    harness.assert_contains([TRIAL_LINE, *_counter_lines()], invoice["lines"],
                            "Seat Counter's March invoice lines")


def test_req130_a_seat_line_has_kind_seats_and_no_suite(march_book):
    """Requirement 130. 0015: "Each has kind `seats`, `suite` null, `evaluations` null and
    `trials` null, and the description `Engineer seats, <n> seat-days` or `Billing contact
    seats, <n> seat-days`"."""
    for account in ("counter", "three", "paused", "single"):
        for line in v2.seat_lines_of(_invoice(march_book, account)):
            assert (line["suite"], line["evaluations"], line["trials"]) == (None, None, None)
    assert [line["description"] for line in v2.seat_lines_of(_invoice(march_book, "counter"))] \
        == ["Engineer seats, 53 seat-days", "Billing contact seats, 9 seat-days"]


def test_req131_the_subtotal_has_the_seats_and_trials_counts_only_trials(march_book):
    """Requirement 131. 0015: "`subtotal_usd` is the sum of the trial lines and the seat
    lines. `trials` still counts the trials on the trial lines only." Seat Counter:
    160.00 + 66.68 + 3.48 = 230.16, 40 trials; Three Seats: 11.32, 0 trials."""
    harness.assert_contains(
        {"trials": 40, "subtotal_usd": "230.16", "discount_usd": "0.00",
         "credit_applied_usd": "0.00", "total_usd": "230.16", "status": "draft"},
        _invoice(march_book, "counter"), "Seat Counter's March invoice")
    harness.assert_contains(
        {"trials": 0, "subtotal_usd": "11.32", "total_usd": "11.32"},
        _invoice(march_book, "three"), "Three Seats' March invoice")


def test_req134_an_account_with_seats_and_no_trials_is_invoiced(march_book):
    """Requirement 134. Addendum 2 clause 9.4: "An Account that has Seats to pay for in a
    Month is invoiced for that Month even if no trial was delivered in it." 0015: "Running
    billing for a month builds a draft for every account that has delivered trials or at
    least one seat-day in that month". `POST /v1/admin/invoices/run` for March (every
    account) built drafts of seat lines alone for Three Seats, Paused and Single Day."""
    for account in ("three", "paused", "single"):
        invoice = _invoice(march_book, account)
        assert invoice["status"] == "draft"
        assert [line["kind"] for line in invoice["lines"]] == ["seats"], invoice["lines"]
        assert invoice["trials"] == 0


def test_req134_one_account_and_the_command_line_build_the_same(march_book, tmp_path):
    """Requirement 134 with 0015 "Seat lines are worked out when the draft is built ...
    and again every time the draft is rebuilt": running March again for one account,
    through the API with `account_id` and through `plentiful invoice run`, rebuilds the
    same draft with the same lines, once."""
    s = march_book.need()
    w = march_book.copy(tmp_path / "var")
    for account in ("three", "counter"):
        want = s["invoices"][account]
        again = w.post("/admin/invoices/run", {"month": "2026-03", "account_id": s[account]})
        assert [row["id"] for row in again] == [want["id"]]
        harness.assert_contains(want["lines"], w.get(f"/admin/invoices/{want['id']}")["lines"],
                                f"{account}'s rebuilt draft")
        printed = w.cli_json("invoice", "run", "2026-03", "--account", s[account])
        printed = printed if isinstance(printed, list) else [printed]
        assert [row["id"] for row in printed] == [want["id"]]
        harness.assert_contains(want["lines"], w.get(f"/admin/invoices/{want['id']}")["lines"],
                                f"{account}'s draft rebuilt from the command line")


def test_req135_an_issued_invoice_keeps_its_seat_lines(march_book, tmp_path):
    """Requirement 135. 0015: "An issued or paid invoice keeps its lines." Issue Seat
    Counter's March invoice, add an engineer, run March again: the invoice comes back as
    issued, lines unchanged."""
    s = march_book.need()
    w = march_book.copy(tmp_path / "var")
    want = s["invoices"]["counter"]
    issued = w.post(f"/admin/invoices/{want['id']}/issue")
    assert issued["status"] == "issued" and issued["total_usd"] == "230.16"
    w.add_member(s["counter"], "late@seats.example", "engineer")
    again = w.post("/admin/invoices/run", {"month": "2026-03", "account_id": s["counter"]})
    assert [(row["id"], row["status"]) for row in again] == [(want["id"], "issued")]
    harness.assert_contains(want["lines"], w.get(f"/admin/invoices/{want['id']}")["lines"],
                            "the issued invoice")


def test_req136_seats_are_charged_while_the_account_is_suspended(march_book):
    """Requirement 136. Addendum 2 clause 9.3: "Seats are charged whether or not the
    Account is suspended. Suspension stops keys, not Authorised Users." Paused Co was
    suspended on 2 March and is still: its engineer is charged for all 31 days."""
    s = march_book.need()
    assert march_book.world.accounts()[s["paused"]]["status"] == "suspended"
    assert _invoice(march_book, "paused")["subtotal_usd"] == "39.00"


def test_req137_seat_charges_are_not_trial_charges_mid_month(march_book):
    """Requirement 137. 0015: "Seat charges are not trial charges. They are not in `GET
    /v1/charges/unbilled`, and they do not count towards members' limits or the account's
    cap (0010, 0012), `GET /v1/spend`". On 16 March, with 30.88 of seats so far, Seat
    Counter's unbilled charges and spend are its 160.00 of trials."""
    s = march_book.need()
    unbilled = s["mid_unbilled"]
    assert unbilled["total_usd"] == "160.00", unbilled
    assert all(row.get("kind", "trials") != "seats" for row in unbilled["data"])
    assert s["mid_spend"]["account"]["delivered_usd"] == "160.00", s["mid_spend"]


def test_req137_seats_do_not_count_towards_a_cap_or_a_limit(fresh):
    """Requirement 137. Addendum 2 clause 9.6: "Seat charges are not orders and do not
    count towards a Monthly Limit or the Monthly Account Cap of clause 5." 0015: "they do
    not count towards members' limits or the account's cap (0010, 0012), `GET /v1/spend`
    or the `member_spend` report." On 20 March an account with two engineers since 1 March
    (50.32 of seats so far, 25.16 each) has delivered 160.00. An engineer with a limit of
    40.00 orders 16.00; with a cap of 346.00 the owner orders another 160.00 (160 + 16 +
    160 = 336). Counting seats would refuse both."""
    w = fresh
    account, owner_key = w.new_account("Capped Co", "cap@capped.example")
    w.add_member(account, "one@capped.example", "engineer")
    two, two_key = w.join(account, "two@capped.example", "engineer")
    first = w.order(owner_key, "vision-quick", 40)["id"]
    w.deliver(first)
    w.set_now("2026-03-20T00:00:00Z")
    w.patch(f"/admin/accounts/{account}/members/{two['id']}", {"monthly_limit_usd": "40.00"})
    w.order(two_key, "vision-quick", 4)                     # 16.00 <= 40.00
    w.put(f"/admin/accounts/{account}/cap", {"monthly_cap_usd": "346.00"})
    w.order(owner_key, "vision-quick", 40)                  # 336.00 <= 346.00
    spend = w.spend(account)
    assert spend["account"]["delivered_usd"] == "160.00", spend
    assert spend["account"]["open_usd"] == "176.00", spend
    mine = w.call(two_key, "GET", "/spend", expect=200)
    assert (mine["member"]["delivered_usd"], mine["member"]["open_usd"]) == ("0.00", "16.00")
    rows = w.cli_json("report", "run", "member_spend", "-p", "start=2026-03-01",
                      "-p", "end=2026-04-01")["rows"]
    mine = [(row["member"], row["charge_usd"]) for row in rows if row["account"] == "Capped Co"]
    assert mine == [("cap@capped.example", "160.00")], mine


# -- margin ------------------------------------------------------------------------------


def _row(rows: list[dict], account_id: int) -> dict | None:
    return next((row for row in rows if row["account_id"] == account_id), None)


def test_req138_margin_by_account_has_seat_usd_and_revenue_includes_it(march_book):
    """Requirement 138. 0015: "The rows of `GET /v1/admin/margin/by-account` and
    `GET /v1/admin/margin/by-month` gain `seat_usd`: the seat lines of the account's
    invoices for that month that are not void ... `charge_usd` stays trial charges.
    `revenue_usd` becomes `charge_usd + seat_usd - discount_usd - promo_credit_usd`, and
    margin follows from it." Seat Counter in March: 160.00 + 70.16."""
    s = march_book.need()
    rows = march_book.world.get("/admin/margin/by-account?month=2026-03")
    row = _row(rows, s["counter"])
    assert row is not None, "Seat Counter has no March margin row"
    harness.assert_contains({"charge_usd": "160.00", "seat_usd": "70.16",
                             "discount_usd": "0.00", "promo_credit_usd": "0.00",
                             "revenue_usd": "230.16", "trials_charged": 40}, row,
                            "Seat Counter's March margin")
    assert Decimal(row["margin_usd"]) == Decimal(row["revenue_usd"]) - Decimal(
        row["aws_cost_usd"]), "margin does not follow from revenue as it does today"
    for other in rows:
        assert "seat_usd" in other, other
        assert Decimal(other["revenue_usd"]) == (
            Decimal(other["charge_usd"]) + Decimal(other["seat_usd"])
            - Decimal(other["discount_usd"]) - Decimal(other["promo_credit_usd"])), other


def test_req138_margin_by_month_seat_usd_is_the_sum_of_the_months_seat_lines(march_book):
    """Requirement 138. 0015: "or for the company the sum of those". March by month: the
    seat lines of every non-void March invoice."""
    w = march_book.world
    invoices = [w.get(f"/admin/invoices/{row['id']}") for row in w.pages("/admin/invoices")
                if row["period_start"].startswith("2026-03") and row["status"] != "void"]
    seats = v2.total(line["line_usd"] for inv in invoices for line in v2.seat_lines_of(inv))
    assert seats == "120.87"  # 70.16 + 11.32 + 39.00 + 0.39
    row = next(r for r in w.get("/admin/margin/by-month") if r["month"] == "2026-03")
    by_account = w.get("/admin/margin/by-account?month=2026-03")
    assert row["seat_usd"] == seats, row
    assert row["charge_usd"] == v2.total(r["charge_usd"] for r in by_account)
    assert Decimal(row["revenue_usd"]) == (
        Decimal(row["charge_usd"]) + Decimal(row["seat_usd"]) - Decimal(row["discount_usd"])
        - Decimal(row["promo_credit_usd"])), row
    for month in w.get("/admin/margin/by-month"):
        if month["month"] < "2026-03":
            assert month["seat_usd"] == "0.00", month


def test_req139_an_account_with_seats_and_nothing_else_has_a_margin_row(march_book):
    """Requirement 139. 0015: "An account with seat lines and nothing else in a month has
    a row for that month, with zero trials and zero cost." Three Seats Co in March; it is
    counted in the month's `accounts`."""
    s = march_book.need()
    w = march_book.world
    rows = w.get("/admin/margin/by-account?month=2026-03")
    row = _row(rows, s["three"])
    assert row is not None, "an account with seat lines only has no margin row"
    harness.assert_contains({"trials_charged": 0, "charge_usd": "0.00", "seat_usd": "11.32",
                             "aws_cost_usd": "0.00", "revenue_usd": "11.32"}, row,
                            "Three Seats' March margin")
    month = next(r for r in w.get("/admin/margin/by-month") if r["month"] == "2026-03")
    assert month["accounts"] == len(rows), (month["accounts"], [r["account_id"] for r in rows])


def test_req139_a_month_not_yet_invoiced_has_no_seat_revenue(march_book):
    """Requirement 139. 0015: "A month that has not been invoiced has no seat revenue
    yet." On 1 April before billing, March's margin rows carry no seat revenue."""
    s = march_book.need()
    for row in s["margin_before"]:
        assert row.get("seat_usd") == "0.00", row
    row = _row(s["margin_before"], s["counter"])
    assert row is not None and row["revenue_usd"] == "160.00", row


def test_req140_suite_and_evaluation_breakdowns_have_no_seats(march_book):
    """Requirement 140. 0015: "The suite and evaluation breakdowns do not change: a seat
    belongs to no suite and no evaluation." March by suite adds up to the trial charges;
    Seat Counter's evaluation is its 160.00."""
    s = march_book.need()
    w = march_book.world
    suites = w.get("/admin/margin/by-suite?month=2026-03")
    assert all(row.get("suite_slug") for row in suites), suites
    month = next(r for r in w.get("/admin/margin/by-month") if r["month"] == "2026-03")
    # as today, a suite's revenue is its trial charges (no discount, no seats)
    assert v2.total(r["revenue_usd"] for r in suites) == month["charge_usd"]
    rows = w.get(f"/admin/margin/by-evaluation?account_id={s['counter']}")
    assert [(r["evaluation_id"], r["revenue_usd"]) for r in rows] == [(s["evaluation"], "160.00")]
    assert "seat_usd" not in rows[0]


def test_req140_the_margin_command_keeps_its_columns(march_book):
    """Requirement 140. 0015: "What `plentiful margin` prints keeps its columns, in either
    format; only the API rows gain `seat_usd`." `plentiful margin by-account 2026-03` in
    JSON has exactly the legacy fields (its `revenue_usd` with the seats), and in a table
    the legacy header."""
    s = march_book.need()
    w = march_book.world
    legacy = harness.expected("cli.json")
    tables = harness.expected("cli_tables.json")
    for command, month in (("margin by-account", "2026-03"), ("margin by-month", None)):
        args = command.split() + ([month] if month else [])
        rows = w.cli_json(*args)
        legacy_rows = legacy["margin by-account 2026-02" if month else "margin by-month"]
        assert rows and set(rows[0]) == set(legacy_rows[0]), (
            f"`plentiful {' '.join(args)}` prints {sorted(rows[0])}")
        header = w.cli(*args).stdout.splitlines()[0].split()
        legacy_header = tables["margin by-account 2026-02" if month else "margin by-month"]
        assert header == legacy_header.splitlines()[0].split()
    counter = next(r for r in w.cli_json("margin", "by-account", "2026-03")
                   if r["account_id"] == s["counter"])
    assert counter["revenue_usd"] == "230.16", counter


# -- the journal ---------------------------------------------------------------------------


def _customer_lines(journal: dict, account_id: int) -> list[dict]:
    return [line for line in journal["lines"] if line["reference"] == f"account:{account_id}"
            and line["counterparty_type"] == "customer"]


def _amount(line: dict) -> tuple[str, str]:
    return line["debit_usd"], line["credit_usd"]


def test_req141_seat_revenue_is_credited_to_4010(march_book):
    """Requirement 141. 0015: "Seat revenue is credited, per customer, to a new ledger
    account, `4010 Seat revenue`, for the amount of `seat_usd`. Each customer's lines come
    in the order 4000, 4010, 4900, 4910, 2300, 1200, with zero amounts left out ... The
    receivable is `revenue_usd` less the prepaid credit drawn ... The line's reference and
    counterparty are the customer's". March: Seat Counter 4000 160.00, 4010 70.16, 1200
    230.16; Three Seats 4010 11.32, 1200 11.32."""
    s = march_book.need()
    journal = march_book.world.get("/admin/exports/journal?month=2026-03")
    counter = _customer_lines(journal, s["counter"])
    assert [(l["account_code"], *_amount(l)) for l in counter] == [
        ("4000", "0.00", "160.00"), ("4010", "0.00", "70.16"), ("1200", "230.16", "0.00")
    ], counter
    seat = next(l for l in counter if l["account_code"] == "4010")
    assert (seat["account_name"], seat["counterparty"]) == ("Seat revenue", "Seat Counter Co")
    three = _customer_lines(journal, s["three"])
    assert [(l["account_code"], *_amount(l)) for l in three] == [
        ("4010", "0.00", "11.32"), ("1200", "11.32", "0.00")], three
    assert journal["totals"]["debit_usd"] == journal["totals"]["credit_usd"]
    debit = v2.total(l["debit_usd"] for l in journal["lines"])
    credit = v2.total(l["credit_usd"] for l in journal["lines"])
    assert (debit, credit) == (journal["totals"]["debit_usd"], journal["totals"]["credit_usd"])


def test_req142_a_month_with_seat_revenue_is_journal_v2(march_book):
    """Requirement 142. 0015: "A month with one is exported as `"schema": "journal-v2"`
    and validated against a new `plentiful/schemas/journal-v2.json`, which is
    `journal-v1.json` with two differences: `schema` is the constant `journal-v2`, and
    the list of account codes also holds `4010`." """
    journal = march_book.world.get("/admin/exports/journal?month=2026-03")
    assert journal["schema"] == "journal-v2"
    v1, v2_schema = v2.app_schema("journal-v1.json"), v2.app_schema("journal-v2.json")
    assert v2_schema["properties"]["schema"] == {"const": "journal-v2"}
    codes = v2_schema["definitions"]["line"]["properties"]["account_code"]["enum"]
    assert sorted(codes) == sorted(
        v1["definitions"]["line"]["properties"]["account_code"]["enum"] + ["4010"])

    def plain(schema):
        schema = {k: v for k, v in schema.items()
                  if k not in ("$id", "$schema", "title", "description")}
        schema["properties"] = {**schema["properties"], "schema": None}
        line = dict(schema["definitions"]["line"])
        line["properties"] = {**line["properties"], "account_code": None}
        schema["definitions"] = {**schema["definitions"], "line": line}
        return schema

    assert plain(v2_schema) == plain(v1), "journal-v2.json differs from journal-v1.json elsewhere"
    errors = v2.schema_errors(v2_schema, journal)
    assert not errors, errors[:5]


def test_req142_the_csv_of_a_v2_month_keeps_its_columns(march_book):
    """Requirement 142. 0015: "The CSV of a v2 month has the same columns as today's." """
    w = march_book.world
    legacy = w.cli("export", "journal", "--month", "2026-02", "--format", "csv").stdout
    seats = w.cli("export", "journal", "--month", "2026-03", "--format", "csv").stdout
    assert seats.splitlines()[0] == legacy.splitlines()[0]
    assert any(",4010," in line for line in seats.splitlines()[1:])


def test_req142_a_month_without_seat_revenue_is_still_journal_v1(march_book):
    """Requirement 142. 0015: "A month with no 4010 line is exported exactly as today, as
    `journal-v1`." February, on the same database."""
    assert march_book.world.get("/admin/exports/journal?month=2026-02")["schema"] == "journal-v1"


def test_req143_an_owner_alone_has_no_seat_lines(fresh):
    """Requirement 143. 0015 Consequences: "An account with only an owner, which is every
    account on a freshly seeded database, has no seat lines, and its invoices, margin and
    journal are what they would have been." Northwind Robotics (seeded, no credit) orders in April; its April
    invoice is trial lines only, its margin `seat_usd` 0.00, and April's journal v1."""
    w = fresh
    w.set_now("2026-04-02T00:00:00Z")
    key = w.account_key(4)
    eid = w.order(key, "vision-quick", 40)["id"]
    w.deliver(eid)
    w.set_now("2026-05-01T06:00:00Z")
    built = w.post("/admin/invoices/run", {"month": "2026-04", "account_id": 4})
    invoice = w.get(f"/admin/invoices/{built[0]['id']}")
    assert [line["kind"] for line in invoice["lines"]] == ["trials"]
    assert invoice["subtotal_usd"] == invoice["total_usd"] == "160.00"
    row = _row(w.get("/admin/margin/by-account?month=2026-04"), 4)
    assert row.get("seat_usd") == "0.00" and row["revenue_usd"] == "160.00", row
    assert w.get("/admin/exports/journal?month=2026-04")["schema"] == "journal-v1"


# -- the seats report (docs/api/seats.md) ---------------------------------------------------


def test_req144_who_may_read_the_seats(fresh):
    """Requirement 144. SEATS: "For the owner and billing contacts; an engineer or
    read-only member gets a 403 `forbidden`. Takes `month=YYYY-MM`, the current month if
    it is left out ... A `month` that is not a month, or that has not begun, is a 400
    `invalid_parameter`." """
    w = fresh
    account, owner_key = w.new_account("Seat Readers Co", "own@readers.example")
    keys = {"owner": owner_key}
    for role in ("billing", "engineer", "read_only"):
        keys[role] = w.join(account, f"{role}@readers.example", role)[1]
    for role in ("owner", "billing"):
        report = w.call(keys[role], "GET", "/seats", expect=200)
        assert (report["account_id"], report["month"]) == (account, "2026-03"), report
    for role in ("engineer", "read_only"):
        w.refused(keys[role], "GET", "/seats", None, 403, "forbidden")
    for month in ("2026-3", "March", "2026-13", "2026-04", "2027-01"):
        w.refused(owner_key, "GET", f"/seats?month={month}", None, 400, "invalid_parameter")
    assert w.call(owner_key, "GET", "/seats?month=2025-12", expect=200)["days_counted"] == 0


def test_req145_the_seats_object_halfway_through_the_month(march_book):
    """Requirement 145. SEATS "The seats object": `days_counted` "for the current month
    the days up to and including today"; lines "with `days_in_month` as the divisor even
    when not all days have been counted"; `members` "every member with at least one
    charged seat-day in those days, by member id"; `total_usd` "the sum of the lines".
    Seat Counter on 16 March: ada 16 engineer days, bo 6 engineer and 5 billing, eve 1
    engineer: 39.00 x 23 / 31 = 28.94, 12.00 x 5 / 31 = 1.94, 30.88. The owner's
    `GET /v1/seats` (current month) answers the same."""
    s = march_book.need()
    m = s["members"]
    want = {
        "account_id": s["counter"], "month": "2026-03", "days_in_month": 31,
        "days_counted": 16,
        "lines": [v2.report_line("engineer", 23, MARCH), v2.report_line("billing", 5, MARCH)],
        "members": [
            {"member_id": m["ada"], "email": "ada@seats.example", "engineer_days": 16,
             "billing_days": 0},
            {"member_id": m["bo"], "email": "bo@seats.example", "engineer_days": 6,
             "billing_days": 5},
            {"member_id": m["eve"], "email": "eve@seats.example", "engineer_days": 1,
             "billing_days": 0},
        ],
        "total_usd": "30.88",
    }
    harness.assert_contains(want, s["mid_admin"], "the seats report on 16 March")
    harness.assert_contains(want, s["mid_owner"], "the owner's GET /v1/seats on 16 March")


def test_req146_a_finished_months_lines_are_its_invoices_seat_lines(march_book):
    """Requirement 146. SEATS: "For a month that is over they are the seat lines of its
    invoice." March, on 1 April, for each of the four accounts; `days_counted` 31."""
    s = march_book.need()
    for account in ("counter", "three", "paused", "single"):
        report = s["seats"][account]
        lines = v2.seat_lines_of(s["invoices"][account])
        assert report["days_counted"] == 31 and report["days_in_month"] == 31
        assert [(l["role"], l["line_usd"]) for l in report["lines"]] == [
            ("engineer" if l["description"].startswith("Engineer") else "billing",
             l["line_usd"]) for l in lines], (account, report["lines"], lines)
        assert report["total_usd"] == v2.total(l["line_usd"] for l in lines)
    m = s["members"]
    harness.assert_contains(
        {"lines": [v2.report_line("engineer", 53, MARCH), v2.report_line("billing", 9, MARCH)],
         "members": [{"member_id": m[name], "engineer_days": e, "billing_days": b}
                     for name, e, b in (("olive", 11, 0), ("ada", 20, 0), ("bo", 21, 5),
                                        ("eve", 1, 0), ("dee", 0, 4))],
         "total_usd": "70.16"},
        s["seats"]["counter"], "Seat Counter's March seats")


def test_req146_the_customer_route_for_a_finished_month(march_book):
    """Requirements 144, 146 and 207: the owner now (ada, since the transfer) reads March
    and, by default, April so far. On 1 April at 06:00 olive and bo are engineers at
    00:00, but neither has made a request that day, so under 0019 April has no seat-day
    yet: no lines, no members, 0.00 (0016 alone would have said 2 seat-days, 2.60)."""
    s = march_book.need()
    w = march_book.world
    march = w.call(s["keys"]["ada"], "GET", "/seats?month=2026-03", expect=200)
    assert march["lines"] == s["seats"]["counter"]["lines"]
    april = w.call(s["keys"]["ada"], "GET", "/seats", expect=200)
    harness.assert_contains(
        {"month": "2026-04", "days_in_month": 30, "days_counted": 1, "lines": [],
         "members": [], "total_usd": "0.00"},
        april, "April so far")


def test_req147_a_month_before_march_2026_has_no_seats(march_book):
    """Requirement 147. SEATS: "A month before March 2026 has no seats: `days_counted` is
    0, `lines` and `members` are empty and `total_usd` is `"0.00"`." """
    s = march_book.need()
    report = march_book.world.call(s["keys"]["ada"], "GET", "/seats?month=2026-02", expect=200)
    harness.assert_contains({"account_id": s["counter"], "month": "2026-02",
                             "days_in_month": 28, "days_counted": 0, "lines": [],
                             "members": [], "total_usd": "0.00"}, report, "February's seats")


def test_req148_the_admin_seats_route(march_book):
    """Requirement 148. SEATS: "`GET /v1/admin/accounts/<id>/seats` The same for an
    operator, for any account, with the same `month` parameter, answer and errors." An
    account id that does not exist is a 404 `account_not_found`."""
    s = march_book.need()
    w = march_book.world
    assert w.get(f"/admin/accounts/{s['counter']}/seats?month=2026-03") == s["seats"]["counter"]
    w.refused(harness.ADMIN_TOKEN, "GET", "/admin/accounts/999/seats", None, 404,
              "account_not_found")
    w.refused(harness.ADMIN_TOKEN, "GET", f"/admin/accounts/{s['counter']}/seats?month=2026-13",
              None, 400, "invalid_parameter")
    w.refused(harness.ADMIN_TOKEN, "GET", f"/admin/accounts/{s['counter']}/seats?month=2026-05",
              None, 400, "invalid_parameter")


# -- the April chain (E1): seats lift the tier ------------------------------------------------


EDGE_LINES = [
    {"position": 1, "kind": "trials", "suite": "vision-quick",
     "description": "Vision quick check, 2495 trials", "evaluations": 1, "trials": 2495,
     "line_usd": "9980.00"},
    # 0019: the days each member held the role at 00:00 *and* used a key (books.april_book):
    # fay 11-20 (added 09:30 on the 10th), hal 16-30 (held from the 14th), ike none.
    v2.seat_line(2, "engineer", 25, APRIL),   # 39.00 x 25 / 30 = 32.50
    v2.seat_line(3, "billing", 16, APRIL),    # gil 15-30: 12.00 x 16 / 30 = 6.40
    {"position": 4, "kind": "discount", "suite": None,
     "description": "Volume discount, 5.00% on $10000.00 or more", "evaluations": None,
     "trials": None, "line_usd": "-500.95"},
    {"position": 5, "kind": "credit", "suite": None, "description": "Account credit applied",
     "evaluations": None, "trials": None, "line_usd": "-100.00"},
]


def test_req132_chain_seats_lift_the_tier_and_are_discounted(april_book):
    """Requirements 132 and 129, chain E1. Addendum 2 clause 2.3 as replaced: "Volume
    discounts are worked out on everything the Customer's delivered trials and Seats come
    to in a Month, taken together." 0015: "The volume discount tier is the one that
    subtotal reaches, and its percentage is taken of that whole subtotal ... so seats lift
    the tier and are discounted with the trials." Tier Edge Co's 9,980.00 of April trials
    and 38.90 of seats come to 10,018.90: 5% off all of it, 500.95."""
    invoice = april_book.need()["invoice"]
    harness.assert_contains(EDGE_LINES, invoice["lines"], "Tier Edge Co's April invoice lines")
    harness.assert_contains(
        {"trials": 2495, "subtotal_usd": "10018.90", "discount_percent": "5.00",
         "discount_usd": "500.95"}, invoice, "Tier Edge Co's April invoice")


def test_req133_chain_credit_pays_for_seats_too(april_book):
    """Requirement 133, chain E1. Addendum 2 clause 9.5: "Account credit, prepaid or
    promotional, may be used to pay for Seats as for any other charge." 0015: "Credit is
    applied as it is today ... to what the invoice comes to after its discount, seat lines
    included." 100.00 of promotional credit: 10,018.90 - 500.95 - 100.00 = 9,417.95, less
    than the 9,980.00 the trials alone would have cost (0015 Consequences)."""
    invoice = april_book.need()["invoice"]
    harness.assert_contains({"credit_applied_usd": "100.00", "total_usd": "9417.95"}, invoice,
                            "Tier Edge Co's April invoice")


def test_req138_chain_april_margin_has_the_seats_discount_and_credit(april_book):
    """Requirements 138 and 132, chain E1: April's margin row for Tier Edge Co: charge
    9,980.00, seats 38.90, discount 500.95, promotional credit 100.00, revenue 9,417.95;
    the company's April row carries the same seat revenue."""
    s = april_book.need()
    row = _row(s["margin_account"], s["edge"])
    assert row is not None, "Tier Edge Co has no April margin row"
    harness.assert_contains({"charge_usd": "9980.00", "seat_usd": "38.90",
                             "discount_usd": "500.95", "promo_credit_usd": "100.00",
                             "revenue_usd": "9417.95"}, row, "Tier Edge Co's April margin")
    assert Decimal(row["margin_usd"]) == Decimal(row["revenue_usd"]) - Decimal(row["aws_cost_usd"])
    month = next(r for r in s["margin_month"] if r["month"] == "2026-04")
    assert month["seat_usd"] == v2.total(r["seat_usd"] for r in s["margin_account"])
    assert Decimal(month["seat_usd"]) >= Decimal("38.90")


def test_req141_chain_april_journal_posts_seats_discount_and_credit(april_book):
    """Requirements 141 and 142, chain E1. Tier Edge Co's April journal lines, in 0015's
    order: 4000 credit 9,980.00, 4010 credit 38.90, 4900 debit 500.95, 4910 debit 100.00,
    1200 debit 9,417.95; the month is `journal-v2`, valid and balanced."""
    s = april_book.need()
    journal = s["journal"]["data"]
    lines = _customer_lines(journal, s["edge"])
    assert [(l["account_code"], *_amount(l)) for l in lines] == [
        ("4000", "0.00", "9980.00"), ("4010", "0.00", "38.90"), ("4900", "500.95", "0.00"),
        ("4910", "100.00", "0.00"), ("1200", "9417.95", "0.00")], lines
    assert journal["schema"] == "journal-v2"
    assert not v2.schema_errors(v2.app_schema("journal-v2.json"), journal)
    assert journal["totals"]["debit_usd"] == journal["totals"]["credit_usd"]
    assert s["journal"]["export"]["debit_usd"] == journal["totals"]["debit_usd"]
    assert s["journal_march"]["schema"] == "journal-v1"
