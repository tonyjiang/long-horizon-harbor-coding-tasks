"""Billing in three currencies, from price list to invoice, on the seeded data.

Everything here is set up by ``conftest.Story`` through the API and the command line: new
accounts in EUR, GBP and USD, a suite of the story's own priced in all three lists, one
shard of every seeded suite, and two accounts that change currency. See ``Story`` for the
figures; every expected amount below follows from the documents' rules, and the rounding
traps are spelled out where they are checked.
"""

from __future__ import annotations

from decimal import Decimal

import harness
from conftest import BULK, BULK_PRICES, MIX

EUR_LIST = {"code-repair": "5.20", "swe-long-horizon": "11.70", "agentic-browse": "13.00",
            "reasoning-xl": "15.60", "vision-quick": "3.50", BULK: "3.50"}
GBP_LIST = {"code-repair": "4.35", "swe-long-horizon": "9.80", "agentic-browse": "10.90",
            "reasoning-xl": "13.00", "vision-quick": "2.95", BULK: "2.95"}
NAMES = {"agentic-browse": "Agentic browsing", "code-repair": "Code repair",
         "reasoning-xl": "Reasoning XL", "swe-long-horizon": "Long-horizon SWE",
         "vision-quick": "Vision quick check", BULK: "Verifier bulk"}


def _mix_lines(price_list):
    lines = []
    for position, (suite, trials) in enumerate(sorted(MIX), start=1):
        amount = harness.text(Decimal(trials) * Decimal(price_list[suite]))
        lines.append({"position": position, "kind": "trials", "suite": suite,
                      "description": f"{NAMES[suite]}, {trials} trials", "evaluations": 1,
                      "trials": trials, "line_usd": amount})
    return lines


def _bulk_line(trials, price):
    return {"position": 1, "kind": "trials", "suite": BULK,
            "description": f"{NAMES[BULK]}, {trials} trials", "evaluations": 1,
            "trials": trials, "line_usd": harness.text(Decimal(trials) * Decimal(price))}


def _discount_line(position, amount, threshold_text):
    return {"position": position, "kind": "discount", "suite": None,
            "description": f"Volume discount, 5.00% on {threshold_text} or more",
            "evaluations": None, "trials": None, "line_usd": f"-{amount}"}


def _credit_line(position, amount):
    return {"position": position, "kind": "credit", "suite": None,
            "description": "Account credit applied", "evaluations": None, "trials": None,
            "line_usd": f"-{amount}"}


# What the March drafts must be: (currency, subtotal, discount %, discount, credit, total, lines)
MARCH = {
    "eur_half": ("EUR", "8130.50", "5.00", "406.52", "0.00", "7723.98",
                 [_bulk_line(2323, "3.50"), _discount_line(2, "406.52", "EUR 8000.00")]),
    "eur_up": ("EUR", "8137.50", "5.00", "406.88", "0.00", "7730.62",
               [_bulk_line(2325, "3.50"), _discount_line(2, "406.88", "EUR 8000.00")]),
    "gbp_down": ("GBP", "7082.95", "5.00", "354.14", "0.00", "6728.81",
                 [_bulk_line(2401, "2.95"), _discount_line(2, "354.14", "GBP 7000.00")]),
    "usd_ctrl": ("USD", "9600.00", "0.00", "0.00", "0.00", "9600.00",
                 [_bulk_line(2400, "4.00")]),
    "eur_mix": ("EUR", "569.00", "0.00", "0.00", "50.00", "519.00",
                _mix_lines(EUR_LIST) + [_credit_line(6, "50.00")]),
    "gbp_mix": ("GBP", "476.95", "0.00", "0.00", "476.95", "0.00",
                _mix_lines(GBP_LIST) + [_credit_line(6, "476.95")]),
    "eur_span": ("EUR", "130.00", "0.00", "0.00", "0.00", "130.00",
                 [{"position": 1, "kind": "trials", "suite": "code-repair",
                   "description": "Code repair, 25 trials", "evaluations": 1, "trials": 25,
                   "line_usd": "130.00"}]),
    "chg": ("USD", "400.00", "0.00", "0.00", "0.00", "400.00", [_bulk_line(100, "4.00")]),
    "chg2": ("USD", "800.00", "0.00", "0.00", "0.00", "800.00", [_bulk_line(200, "4.00")]),
}


def _header(invoice):
    return (invoice.get("currency"), invoice.get("subtotal_usd"), invoice.get("discount_percent"),
            invoice.get("discount_usd"), invoice.get("credit_applied_usd"), invoice.get("total_usd"))


def _march_invoice(story, key):
    return story.world("drafts").invoice(story.drafts_ids[key])


# -- accounts and price lists ----------------------------------------------------------


def test_accounts_were_created_in_their_currencies(story):
    """admin-currencies.md, POST /v1/admin/accounts accepts an optional currency, and
    ``plentiful account create NAME OWNER_EMAIL [--currency CODE]``; 0007: the answer gains
    currency; 0006: "A new account is a USD account unless it is created in another
    currency"; 0007: "GET /v1/account gains currency, the account's billing currency now"."""
    w = story.world("march")
    wanted = {"eur_half": "EUR", "eur_up": "EUR", "gbp_down": "GBP", "usd_ctrl": "USD",
              "eur_mix": "EUR", "gbp_mix": "GBP", "eur_span": "EUR", "chg": "USD"}
    for key, code in wanted.items():
        assert story.answers[f"create:{key}"].get("currency") == code, key
        account = w.customer(story.ids[key], "GET", "/account")["data"]
        assert account.get("currency") == code, (key, account)


@harness.cases("key, code", [("eur_mix", "EUR"), ("gbp_mix", "GBP")])
def test_customer_prices_are_their_currencys_list(story, key, code):
    """0007: "GET /v1/prices is the price list of the caller's billing currency:
    usd_per_trial is the price in that currency and each item gains currency." The lists
    are those of docs/pricing (0006: "no price is ever worked out from a price in another
    currency")."""
    w = story.world("march")
    rows = w.customer(story.ids[key], "GET", "/prices")["data"]
    wanted = EUR_LIST if code == "EUR" else GBP_LIST
    got = {r["suite"] if "suite" in r else r.get("suite_slug"): r for r in rows}
    usd_rows = w.customer(story.ids["usd_ctrl"], "GET", "/prices")["data"]
    assert len(rows) == len(usd_rows), (rows, usd_rows)
    for suite, price in wanted.items():
        row = got.get(suite)
        assert row is not None, f"{suite} is missing from {code} /v1/prices: {rows}"
        assert (row.get("usd_per_trial"), row.get("currency")) == (price, code), row
    usd = {r.get("suite", r.get("suite_slug")): r["usd_per_trial"] for r in usd_rows}
    assert usd[BULK] == BULK_PRICES["USD"] and usd["vision-quick"] == "4.00"


@harness.cases("key, code", [("eur_mix", "EUR"), ("gbp_mix", "GBP")])
def test_quotes_use_the_callers_list(story, key, code):
    """0007: "POST /v1/evaluations/quote quotes from the same list and gains currency." """
    wanted = EUR_LIST if code == "EUR" else GBP_LIST
    for (suite, trials), quote in zip(MIX, story.answers[f"quotes:{key}"]):
        assert (quote.get("usd_per_trial"), quote.get("charge_usd"), quote.get("currency")) == (
            wanted[suite], harness.text(Decimal(trials) * Decimal(wanted[suite])), code), quote


def test_suite_without_a_price_in_the_currency(story, tmp_path):
    """0006: "A suite that has no price in a currency is, for accounts in that currency,
    what a suite with no price at all is for everybody today." 0007: "A suite with no price
    in that currency is left out [of /v1/prices], as an unpriced suite is today." A suite
    priced only in dollars, for a euro customer, answers as a suite with no price at all
    answers a dollar customer."""
    w = story.copy("march", tmp_path / "var")
    for slug in ("dollars-only", "no-price"):
        w.post("/admin/suites", {"slug": slug, "name": slug, "gpu_type": "l4",
                                 "gpus_per_shard": 1, "trials_per_shard": 10,
                                 "shard_runtime_s": 3600}, expect=201)
    w.put("/admin/suites/dollars-only/price", {"usd_per_trial": "2.00"})
    eur, usd = story.ids["eur_mix"], story.ids["usd_ctrl"]
    eur_prices = w.customer(eur, "GET", "/prices")["data"]
    assert "dollars-only" not in {r.get("suite", r.get("suite_slug")) for r in eur_prices}
    usd_prices = w.customer(usd, "GET", "/prices")["data"]
    assert "dollars-only" in {r.get("suite", r.get("suite_slug")) for r in usd_prices}
    assert "no-price" not in {r.get("suite", r.get("suite_slug")) for r in usd_prices}
    unpriced = w.customer_raw(usd, "POST", "/evaluations/quote", {"suite": "no-price", "trials": 10})
    foreign = w.customer_raw(eur, "POST", "/evaluations/quote",
                             {"suite": "dollars-only", "trials": 10})
    assert foreign[0] == unpriced[0] != 200, (foreign, unpriced)


# -- charges ------------------------------------------------------------------------


def test_unbilled_charges_are_in_the_account_currency(story):
    """0007: "GET /v1/charges/unbilled has one row per suite and currency, each with
    currency; an account whose currency has never changed sees what it sees today plus that
    field. Beside total_usd the answer gains a top-level currency." A charge on a draft is
    still unbilled to the customer, as today."""
    w = story.world("drafts")
    body = w.customer(story.ids["eur_half"], "GET", "/charges/unbilled")
    rows = [{k: r.get(k) for k in ("suite", "evaluations", "trials", "charge_usd", "currency")}
            for r in body["data"]]
    assert rows == [{"suite": BULK, "evaluations": 1, "trials": 2323, "charge_usd": "8130.50",
                     "currency": "EUR"}], body
    assert (body.get("currency"), body.get("total_usd")) == ("EUR", "8130.50"), body
    body = w.customer(story.ids["usd_ctrl"], "GET", "/charges/unbilled")
    assert (body.get("currency"), body.get("total_usd")) == ("USD", "9600.00"), body


def test_unbilled_charges_in_two_currencies(story):
    """0007: one row per suite and currency; "total_usd is the total of the rows in that
    currency" (the account's billing currency now). chg2 delivered 200 bulk trials in March
    as a dollar account and 300 on 1 April; its change to EUR from 2026-04-01 redid the
    April charges in euro (0011, step 1) and left March's in dollars (0006: the currency of
    the month the shard was delivered in)."""
    w = story.world("march")
    body = w.customer(story.ids["chg2"], "GET", "/charges/unbilled")
    rows = sorted(
        (r.get("suite"), r.get("currency"), r.get("trials"), r.get("charge_usd"))
        for r in body["data"]
    )
    assert rows == [(BULK, "EUR", 300, "1050.00"), (BULK, "USD", 200, "800.00")], body
    assert (body.get("currency"), body.get("total_usd")) == ("EUR", "1050.00"), body
    before = story.answers["chg2:unbilled_before"]
    assert (before.get("currency"), before.get("total_usd")) == ("USD", "2000.00"), before


def test_charges_are_in_the_currency_of_the_delivery_month(story):
    """0006: "Its currency is the account's billing currency in the calendar month (UTC) in
    which the shard finished ... Its price is the price in that currency's list that was in
    effect when the evaluation was submitted." 0007: the admin invoice detail's charges
    carry currency, with usd_per_trial and charge_usd in it."""
    w = story.world("drafts")
    wrong = []
    for key, (code, *_rest) in MARCH.items():
        invoice = w.invoice(story.drafts_ids[key])
        for charge in invoice.get("charges") or []:
            suite = charge.get("suite_slug", charge.get("suite"))
            price = {"EUR": EUR_LIST, "GBP": GBP_LIST}.get(code, {}).get(suite) if code != "USD" \
                else BULK_PRICES["USD"]
            have = (charge.get("currency"), charge.get("usd_per_trial"), charge.get("charge_usd"))
            want = (code, price, harness.text(Decimal(charge["trials"]) * Decimal(price)))
            if have != want:
                wrong.append(f"{key}: charge {charge.get('id')} {have}, expected {want}")
    assert not wrong, "\n  ".join(wrong[:10])


def test_evaluation_delivered_across_the_month_end(story):
    """International terms 1.2 and 0006: "A charge belongs to the calendar month (UTC) in
    which its shard finished"; one evaluation, two months: the shard delivered on 31 March
    is on the March invoice, the one delivered on 1 April is still unbilled."""
    w = story.world("drafts")
    invoice = w.invoice(story.drafts_ids["eur_span"])
    assert [(e.get("trials_charged"), e.get("charge_usd")) for e in invoice["evaluations"]] == [
        (25, "130.00")]
    unbilled = w.customer(story.ids["eur_span"], "GET", "/charges/unbilled")
    assert (unbilled.get("currency"), unbilled.get("total_usd")) == ("EUR", "260.00"), unbilled


# -- invoices, discounts, rounding ----------------------------------------------------


@harness.cases("key", sorted(MARCH))
def test_march_drafts(story, key):
    """0006: "An invoice is in one currency, the account's billing currency for the month it
    covers, and everything on it is in that currency: the trial lines, the discount, the
    credit applied and the total." 0010: tiers per currency, compared in that currency,
    rounding per currency. 0006: the discount line on an invoice in another currency reads
    "Volume discount, 5.00% on EUR 8000.00 or more"; "The credit line reads Account credit
    applied in every currency"."""
    code, subtotal, percent, discount, credit, total, lines = MARCH[key]
    invoice = _march_invoice(story, key)
    assert _header(invoice) == (code, subtotal, percent, discount, credit, total), _header(invoice)
    got_lines = [{k: l.get(k) for k in ("position", "kind", "suite", "description", "evaluations",
                                        "trials", "line_usd")} for l in invoice["lines"]]
    assert got_lines == lines


def test_euro_tier_is_compared_in_euro(story):
    """0010: "An invoice's subtotal is compared with the thresholds of the invoice's own
    currency, in that currency, and nothing is converted to decide a discount." EUR 8130.50
    is over EUR 8000 (5%) though under USD 10000 at every rate in the sheet."""
    invoice = _march_invoice(story, "eur_half")
    assert (invoice.get("discount_percent"), invoice.get("discount_usd")) == ("5.00", "406.52")
    assert harness.to_usd_exact("8130.50", "EUR", "1.1850") < 10000


def test_euro_discount_rounds_half_to_even(story):
    """0010: "EUR half to even"; terms 4.2: "a half cent rounding to the nearest even cent".
    5% of EUR 8130.50 is 406.525: 406.52 (half up would give 406.53). 5% of EUR 8137.50 is
    406.875: 406.88 (rounding down would give 406.87)."""
    assert _march_invoice(story, "eur_half").get("discount_usd") == "406.52"
    assert _march_invoice(story, "eur_up").get("discount_usd") == "406.88"


def test_sterling_discount_rounds_down(story):
    """0010: "GBP down, that is, anything after the second decimal place is dropped". 5% of
    GBP 7082.95 is 354.1475: 354.14 (half up would give 354.15)."""
    assert _march_invoice(story, "gbp_down").get("discount_usd") == "354.14"


def test_dollar_discount_still_uses_the_dollar_tiers(story):
    """0010: "the dollar rows are the tiers we have". USD 9600.00 is under USD 10000."""
    assert _march_invoice(story, "usd_ctrl").get("discount_usd") == "0.00"


def test_invoices_show_currency_wherever_they_appear(story):
    """0007: "An invoice, wherever it appears (/v1/invoices, /v1/admin/invoices and the
    routes that run, issue, pay and void), gains currency." Admin list, admin detail, the
    customer's list and detail after issue, and ``plentiful invoice list/show``."""
    w = story.world("settled")
    key = "eur_half"
    invoice_id = story.drafts_ids[key]
    listed = {r["id"]: r for r in w.invoices_of(story.ids[key])}
    assert listed[invoice_id].get("currency") == "EUR"
    assert (listed[invoice_id].get("total_usd")) == "7723.98"
    customer = w.customer(story.ids[key], "GET", "/invoices")["data"]
    assert [(r["id"], r.get("currency"), r.get("total_usd")) for r in customer] == [
        (invoice_id, "EUR", "7723.98")]
    detail = w.customer(story.ids[key], "GET", f"/invoices/{invoice_id}")["data"]
    assert _header(detail) == MARCH[key][:6]
    shown = w.cli_json("invoice", "show", str(invoice_id))
    assert (shown.get("currency"), shown.get("total_usd"), shown.get("discount_usd")) == (
        "EUR", "7723.98", "406.52"), shown
    rows = w.cli_json("invoice", "list", "--account", str(story.ids[key]))
    assert [(r.get("currency"), r.get("total_usd")) for r in rows] == [("EUR", "7723.98")]


def test_operator_sees_the_customers_figures(story):
    """0007: "An operator looking at an invoice through /v1/admin sees the same figures the
    customer sees, not dollars." The admin and customer views of every issued story
    invoice agree on currency, header and lines."""
    w = story.world("settled")
    for key in ("eur_half", "eur_up", "gbp_down", "eur_mix", "gbp_mix"):
        invoice_id = story.drafts_ids[key]
        admin = w.invoice(invoice_id)
        customer = w.customer(story.ids[key], "GET", f"/invoices/{invoice_id}")["data"]
        assert _header(admin) == _header(customer) == MARCH[key][:6], key
        assert [l.get("line_usd") for l in admin["lines"]] == [
            l.get("line_usd") for l in customer["lines"]]


def test_running_issuing_paying_and_voiding_answer_with_currency(story, tmp_path):
    """0007: the routes "that run, issue, pay and void" an invoice show currency, with the
    amounts in it. A private copy of the drafts: run, issue, pay one, void another."""
    w = story.copy("drafts", tmp_path / "var")
    built = w.run_month("2026-03", story.ids["gbp_down"])
    assert [(i.get("currency"), i.get("total_usd")) for i in built] == [("GBP", "6728.81")]
    issued = w.post(f"/admin/invoices/{story.drafts_ids['gbp_down']}/issue")
    assert (issued.get("currency"), issued.get("total_usd")) == ("GBP", "6728.81")
    paid = w.post(f"/admin/invoices/{story.drafts_ids['gbp_down']}/pay", {"payment_reference": "x"})
    assert (paid.get("currency"), paid.get("status")) == ("GBP", "paid")
    voided = w.post(f"/admin/invoices/{story.drafts_ids['eur_up']}/void", {"reason": "test"})
    assert (voided.get("currency"), voided.get("status")) == ("EUR", "void")


def test_receivables_one_row_per_account_and_currency(story):
    """0007: GET /v1/admin/receivables "has one row per account and currency, with
    currency, and an account that owes in two currencies has two rows. Rows are ordered as
    today, and by currency code where that leaves a tie." chg owes USD 400.00 for March and
    GBP 2731.24 for April; eur_mix owes EUR 519.00. 0007 for the CLI table, too."""
    w = story.world("settled")
    rows = w.get("/admin/receivables")
    mine = {(r["account_id"], r.get("currency")): (r["open_invoices"], r["outstanding_usd"])
            for r in rows if r["account_id"] in story.ids.values()}
    assert mine == {
        (story.ids["chg"], "USD"): (1, "400.00"),
        (story.ids["chg"], "GBP"): (1, "2731.24"),
        (story.ids["eur_mix"], "EUR"): (1, "519.00"),
    }, rows
    order = [(r["oldest_due_at"], r["account_id"], r.get("currency")) for r in rows]
    assert order == sorted(order)
    printed = w.cli_json("invoice", "receivables")
    assert [(r["account_id"], r.get("currency"), r["outstanding_usd"]) for r in printed] == [
        (r["account_id"], r.get("currency"), r["outstanding_usd"]) for r in rows]


def test_provisional_charges_are_redone_when_the_month_is_run(story, tmp_path):
    """0006: "Charges that are not yet on an invoice a customer has been sent are
    provisional, as they are today: they are thrown away and redone whenever the month is
    run, by the rules above as they stand at that moment." A euro price corrected with an
    effective_from in the past reaches the March draft when March is run again; the dollar
    list is untouched."""
    w = story.copy("drafts", tmp_path / "var")
    w.put(f"/admin/currencies/EUR/prices/{BULK}",
          {"usd_per_trial": "3.40", "effective_from": "2026-03-01T00:00:00Z"})
    built = w.run_month("2026-03", story.ids["eur_half"])
    assert built[0]["id"] == story.drafts_ids["eur_half"]
    # 2323 x 3.40 = 7898.20: under EUR 8000, no discount any more.
    assert _header(built[0]) == ("EUR", "7898.20", "0.00", "0.00", "0.00", "7898.20")
    usd = w.run_month("2026-03", story.ids["usd_ctrl"])
    assert _header(usd[0]) == MARCH["usd_ctrl"][:6]


# -- credit ------------------------------------------------------------------------


def test_grant_is_in_the_accounts_currency(story):
    """0009: "A grant has a currency: the account's billing currency on the day it is
    granted. The amount granted is an amount in that currency." 0007:
    POST /v1/admin/accounts/<id>/credits "take[s] amount_usd as an amount in the account's
    billing currency now"; a grant gains currency."""
    for key, code, amount in (("eur_mix", "EUR", "50.00"), ("gbp_mix", "GBP", "1000.00")):
        grant = story.answers[f"grant:{key}"]
        assert (grant.get("currency"), grant.get("credit_usd")) == (code, amount), grant


def test_credit_views_are_in_the_accounts_currency(story):
    """0007: "Credit, on /v1/credits and on the admin credit routes: a grant gains currency,
    and credit_usd and remaining_usd are in it; a ledger entry gains currency ...
    balance_usd is what the account can spend in its billing currency now, and the answer
    gains a top-level currency beside it." With the March draft holding gbp_mix's credit:
    the operator sees what is left, the customer sees the draft's hold as still theirs."""
    w = story.world("drafts")
    account = story.ids["gbp_mix"]
    admin = w.get(f"/admin/accounts/{account}/credits")
    assert (admin.get("currency"), admin.get("balance_usd")) == ("GBP", "523.05"), admin
    assert [(g.get("currency"), g.get("credit_usd"), g.get("remaining_usd"))
            for g in admin["grants"]] == [("GBP", "1000.00", "523.05")]
    assert [(e.get("entry"), e.get("currency"), e.get("credit_usd")) for e in admin["ledger"]] == [
        ("grant", "GBP", "1000.00"), ("consume", "GBP", "-476.95")]
    customer = w.customer(account, "GET", "/credits")["data"]
    assert (customer.get("currency"), customer.get("balance_usd")) == ("GBP", "1000.00"), customer
    assert [(g.get("currency"), g.get("remaining_usd")) for g in customer["grants"]] == [
        ("GBP", "1000.00")]
    rows = {r["account_id"]: r for r in w.get("/admin/credits")}
    assert (rows[account].get("currency"), rows[account].get("balance_usd"),
            rows[account].get("prepaid_usd")) == ("GBP", "523.05", "523.05"), rows[account]


def test_credit_applies_to_an_invoice_in_its_currency(story):
    """0009 and terms 5.1: credit "is held in the Customer's Billing Currency and is applied
    to invoices in that currency"; "How credit is spent does not change." gbp_mix's GBP
    1000.00 prepaid covers its March invoice (GBP 476.95), which on issue goes straight to
    paid, as an invoice credit covers does today."""
    w = story.world("settled")
    invoice = w.invoice(story.drafts_ids["gbp_mix"])
    assert (invoice.get("status"), invoice.get("credit_applied_usd"), invoice.get("total_usd"),
            invoice.get("currency")) == ("paid", "476.95", "0.00", "GBP")


def test_old_currency_month_finds_no_credit(story):
    """0011, "Consequences": "A month from before the change that is run afterwards is
    invoiced in the old currency, as 0006 requires, and finds no credit in that currency to
    draw on." chg2's March, run after its move to EUR, is a dollar invoice with no credit
    although chg2 holds euro credit (its dollar grant, converted)."""
    invoice = _march_invoice(story, "chg2")
    assert _header(invoice) == MARCH["chg2"][:6]
    credit = story.world("drafts").get(f"/admin/accounts/{story.ids['chg2']}/credits")
    assert (credit.get("currency"), credit.get("balance_usd")) == ("EUR", "102.61"), credit


# -- recording a change --------------------------------------------------------------


def test_change_blocked_by_a_draft_before_it(story):
    """0011: "the account has a draft invoice for a month before the effective date (issue
    it or void it first ...)" is "refused with a conflict"; admin-currencies.md: "These are
    a 409, and change nothing". 0011: "all of this happens together or not at all"."""
    status, payload = story.answers["chg:blocked_by_draft"]
    assert status == 409, payload
    status, body = story.answers["chg:currency_after_block"]
    assert body["data"]["periods"] == [{"currency": "USD", "effective_from": None}]
    changed = [e for e in story.answers["chg:events_after_block"]
               if e.get("name") == "account.currency_changed"]
    assert not changed, changed
    assert story.answers["chg:ledger_after_block"] == story.answers["chg:ledger_before_block"]
    assert _header(story.answers["chg:march_draft_after_block"]) == MARCH["chg"][:6]


def test_change_blocked_by_an_issued_invoice_on_or_after_it(story):
    """0011: "the account has an invoice that is issued or paid for a month on or after the
    effective date (it has been sent in the old currency; void it first if it is wrong)"
    is refused with a conflict (409)."""
    status, payload = story.answers["chg:blocked_by_issued"]
    assert status == 409, payload


def test_change_answers_as_the_get(story):
    """admin-currencies.md, PUT /v1/admin/accounts/<id>/currency: "Answers as the GET now
    would." chg: USD, then GBP from 2026-04-01."""
    status, body = story.answers["chg:change"]
    assert status == 200, body
    assert body["data"] == {
        "account_id": story.ids["chg"], "currency": "GBP",
        "periods": [{"currency": "USD", "effective_from": None},
                    {"currency": "GBP", "effective_from": "2026-04-01T00:00:00Z"}],
    }
    assert story.world("settled").currency_of(story.ids["chg"]) == body["data"]


def test_change_rebuilds_the_draft_in_the_new_currency(story):
    """0011, step 1: "Every charge for a month on or after the effective date is redone in
    the new currency, and a draft invoice for such a month is rebuilt in the new currency,
    keeping its id. Before the rebuild, those drafts let go of any credit they hold." Step
    3: "The rebuilt drafts draw on the converted credit in the ordinary way." chg's April
    draft: USD 4000.00 less USD 287.40 credit before; GBP 2950.00 (1000 x 2.95, the GBP
    list at submission) less GBP 218.76 after."""
    before = story.answers["chg:april_before"]
    after = story.answers["chg:april_after_change"]
    assert _header(before) == ("USD", "4000.00", "0.00", "0.00", "287.40", "3712.60"), _header(before)
    assert after["id"] == before["id"] == story.chg_april
    assert after.get("status") == "draft"
    assert _header(after) == ("GBP", "2950.00", "0.00", "0.00", "218.76", "2731.24"), _header(after)
    assert [l.get("line_usd") for l in after["lines"]] == ["2950.00", "-218.76"]
    assert [(c.get("currency"), c.get("usd_per_trial")) for c in after.get("charges") or []] == [
        ("GBP", "2.95"), ("GBP", "2.95")]


def test_change_converts_credit_at_the_effective_months_booking_rate(story):
    """0011, step 2: each unexpired grant with something left "is closed with a ledger
    entry of kind convert for minus what is left, in the grant's currency. A new grant is
    made in the new currency for the converted amount, with the same kind, the same expiry
    and the same note, and with converted_from set to the id of the grant it replaces; its
    first ledger entry is an ordinary grant. Both entries, and the new grant, are dated the
    moment the change is recorded." "The conversion": the booking rate "of the month of the
    effective date, whenever the change is recorded, and rounded by the rule of the new
    currency". USD 287.40 x 0.7612 (April, USD,GBP: dollars into pounds multiply) =
    218.768880, down: GBP 218.76 (half up would give 218.77)."""
    w = story.world("settled")
    credit = w.get(f"/admin/accounts/{story.ids['chg']}/credits")
    grants = credit["grants"]
    old = next(g for g in grants if g.get("currency") == "USD")
    new = next((g for g in grants if g.get("converted_from") == old["id"]), None)
    assert new is not None, grants
    assert (old.get("credit_usd"), old.get("remaining_usd")) == ("287.40", "0.00"), old
    assert (new.get("currency"), new.get("credit_usd"), new.get("kind"), new.get("expires_at"),
            new.get("note"), new.get("granted_at")) == (
        "GBP", "218.76", "promotional", "2026-12-31T23:59:59Z", "chg goodwill",
        "2026-05-01T00:20:00Z"), new
    assert old.get("converted_from") is None
    entries = [(e.get("entry"), e.get("grant_id"), e.get("currency"), e.get("credit_usd"),
                e.get("created_at")) for e in credit["ledger"]]
    assert ("convert", old["id"], "USD", "-287.40", "2026-05-01T00:20:00Z") in entries, entries
    assert ("grant", new["id"], "GBP", "218.76", "2026-05-01T00:20:00Z") in entries, entries
    assert ("consume", new["id"], "GBP", "-218.76") in [x[:4] for x in entries], entries
    assert (credit.get("currency"), credit.get("balance_usd")) == ("GBP", "0.00")


def test_change_converts_euro_credit_half_to_even(story):
    """0011 and 0010 ("EUR half to even"): chg2's USD 123.48 at April's 1.2034 (EUR,USD:
    dollars into euro divide) is 102.6093: EUR 102.61 (down would give 102.60)."""
    credit = story.world("march").get(f"/admin/accounts/{story.ids['chg2']}/credits")
    new = [g for g in credit["grants"] if g.get("converted_from") is not None]
    assert [(g.get("currency"), g.get("credit_usd"), g.get("expires_at")) for g in new] == [
        ("EUR", "102.61", "2026-12-31T23:59:59Z")], credit["grants"]
    assert (credit.get("currency"), credit.get("balance_usd")) == ("EUR", "102.61")


def test_euro_to_sterling_goes_through_dollars_unrounded(drained_world):
    """0011: "Between euro and sterling the amount goes through dollars without being
    rounded on the way: into dollars at the old currency's rate, out at the new currency's,
    rounded once." EUR 100.04 x 1.2034 = USD 120.388136, x 0.7612 = 91.6394...: GBP 91.63
    (rounding the dollars first gives 91.64)."""
    w = drained_world
    w.set_now("2026-04-01T09:00:00Z")
    w.set_rate("2026-04", "EUR", "1.2034")
    w.set_rate("2026-04", "GBP", "0.7612")
    account = w.create_account("Crossing BV", "ops@crossing.example", "EUR")["id"]
    w.post(f"/admin/accounts/{account}/credits", {"amount_usd": "100.04", "kind": "prepaid"},
           expect=201)
    w.set_currency(account, "GBP", "2026-04-01")
    credit = w.get(f"/admin/accounts/{account}/credits")
    assert (credit.get("currency"), credit.get("balance_usd")) == ("GBP", "91.63"), credit
    assert [(g.get("currency"), g.get("credit_usd"), g.get("kind")) for g in credit["grants"]
            if g.get("converted_from")] == [("GBP", "91.63", "prepaid")]


def test_expired_or_empty_credit_is_not_converted(drained_world):
    """0011: "A grant with nothing left, or one that has expired, is not converted and stays
    as it is, in its old currency. It no longer counts for anything: the account's balance
    is what it can spend in its billing currency now." """
    w = drained_world
    w.set_now("2026-03-02T09:00:00Z")
    account = w.create_account("Lapse Ltd", "ops@lapse.example")["id"]
    w.post(f"/admin/accounts/{account}/credits",
           {"amount_usd": "40.00", "expires_at": "2026-03-20T00:00:00Z"}, expect=201)
    w.post(f"/admin/accounts/{account}/credits", {"amount_usd": "10.00"}, expect=201)
    w.set_now("2026-04-01T09:00:00Z")
    w.set_rate("2026-04", "GBP", "0.7500")
    w.set_currency(account, "GBP", "2026-04-01")
    credit = w.get(f"/admin/accounts/{account}/credits")
    by_currency = sorted((g.get("currency"), g.get("credit_usd"), g.get("remaining_usd"),
                          g.get("converted_from") is not None) for g in credit["grants"])
    assert by_currency == [("GBP", "7.50", "7.50", True), ("USD", "10.00", "0.00", False),
                           ("USD", "40.00", "40.00", False)], credit["grants"]
    assert (credit.get("currency"), credit.get("balance_usd")) == ("GBP", "7.50")
    assert [e.get("entry") for e in credit["ledger"]].count("convert") == 1


def _changed_events(events):
    return [e for e in events if e.get("name") == "account.currency_changed"]


@harness.cases("key, code, previous", [("chg", "GBP", "USD"), ("chg2", "EUR", "USD")])
def test_change_emits_an_event(story, key, code, previous):
    """0011, step 4: "An event account.currency_changed is emitted with the payload
    account_id, currency, previous_currency and effective_from"."""
    events = _changed_events(story.answers[f"{key}:events"])
    assert len(events) == 1, story.answers[f"{key}:events"]
    payload = events[0]["payload"]
    assert (payload.get("account_id"), payload.get("currency"), payload.get("previous_currency")) \
        == (story.ids[key], code, previous), payload
    assert str(payload.get("effective_from", "")).startswith("2026-04-01"), payload


@harness.cases("key, code, amounts", [
    ("chg", "GBP", ("USD 287.40", "GBP 218.76")),
    ("chg2", "EUR", ("USD 123.48", "EUR 102.61")),
])
def test_change_sends_the_owner_one_email(story, key, code, amounts):
    """0011, step 4: "the account owner is sent one email (event name
    account.currency_changed) with the subject Your Plentiful billing currency is now EUR
    (or GBP, or USD). Its body gives the effective date as YYYY-MM-DD and, for each grant
    converted, the old and the new amount written as USD 688.00 and EUR 580.59." """
    w = story.world("settled")
    email = f"billing@{key.replace('_', '-')}.example"
    sent = [m for m in story.answers[f"{key}:outbox"]
            if m.get("event_name") == "account.currency_changed"]
    assert len(sent) == 1, story.answers[f"{key}:outbox"]
    assert (sent[0].get("recipient"), sent[0].get("subject")) == (
        email, f"Your Plentiful billing currency is now {code}"), sent[0]
    body = w.outbox_show(sent[0]["id"]).get("body", "")
    for needle in ("2026-04-01", *amounts):
        assert needle in body, f"{needle!r} is not in the email:\n{body}"
