"""The books stay in dollars (decisions 0008, 0010, 0012), on the story's three months.

Rates in play (finance/README.md: "multiply by the rate when the currency is the base of
its row, and divide by the rate when it is the quote"):

    March  EUR,USD booking 1.1790, USD,GBP booking 0.7400, averages blank (the sheet)
    April  EUR,USD 1.2034, USD,GBP 0.7612 (set by the story, no averages)
    May    EUR,USD 1.1500, USD,GBP 0.7000

In the ``drafts`` stage nothing of March is issued, so March converts at March's average,
which is blank, so at March's booking rate (0008). In ``settled`` the March invoices were
issued on 2 April and convert at April's booking rate (0010).
"""

from __future__ import annotations

import csv
import io
from decimal import Decimal

import harness
from conftest import APRIL, BULK, MARCH_BOOKING, MAY
from test_billing import MARCH

V1_SCHEMA = harness.expected("journal-v1.schema.json")
V2_SCHEMA = harness.expected("journal-v2.schema.json")
V1_CSV = ["month", "line", "account_code", "account_name", "debit_usd", "credit_usd",
          "counterparty", "counterparty_type", "reference", "memo"]

PROMO = {"eur_mix"}  # its credit is promotional; gbp_mix's is prepaid
STORY_KEYS = sorted(MARCH)


def _rate(code, rates):
    return rates.get(code, "1")


def _expected_row(key, rates):
    """margin/by-account for March, by 0008: each figure converted once, revenue by
    subtraction."""
    code, subtotal, _pct, discount, credit, _total, _lines = MARCH[key]
    rate = _rate(code, rates)
    charge = harness.to_usd(subtotal, code, rate)
    disc = harness.to_usd(discount, code, rate)
    promo = harness.to_usd(credit if key in PROMO else "0.00", code, rate)
    revenue = harness.text(Decimal(charge) - Decimal(disc) - Decimal(promo))
    return {"currency": code, "charge_usd": charge, "discount_usd": disc,
            "promo_credit_usd": promo, "revenue_usd": revenue}


def _by_account(w, month):
    return {row["account_id"]: row for row in w.get(f"/admin/margin/by-account?month={month}")}


def _pick(row, keys=("currency", "charge_usd", "discount_usd", "promo_credit_usd",
                     "revenue_usd")):
    return {k: row.get(k) for k in keys}


# -- which rate -----------------------------------------------------------------------


@harness.cases("key", STORY_KEYS)
def test_drafts_convert_at_the_delivery_months_average_or_its_booking_rate(story, key):
    """0008: "Charges that are not on an issued invoice, whether they sit on a draft or on
    no invoice at all, are converted at the average rate of the month their shards were
    delivered in, and so are the discount and credit of a draft. While that month's average
    is still blank, its booking rate is used instead." "Add first, convert once ... rounded
    half up to the cent." 0007: by-account rows gain currency; money stays dollars."""
    rows = _by_account(story.world("drafts"), "2026-03")
    got = rows.get(story.ids[key])
    assert got is not None, f"{key} has no by-account row for March"
    assert _pick(got) == _expected_row(key, MARCH_BOOKING)


@harness.cases("key", ["eur_half", "eur_up", "gbp_down", "usd_ctrl", "eur_mix", "gbp_mix"])
def test_issued_invoice_converts_at_the_issue_months_booking_rate(story, key):
    """0010: "An issued invoice converts at the booking rate of the month it was issued in.
    That is the month of its issued_at, not the month it covers. Everything 0008 converts
    at the invoice's rate follows: the charges on the invoice, its discount, the
    promotional credit spent on it and the prepaid credit it drew." March invoices issued on
    2 April: April's booking rates. "An invoice keeps that rate when it is paid." """
    rows = _by_account(story.world("settled"), "2026-03")
    assert _pick(rows[story.ids[key]]) == _expected_row(key, APRIL)


def test_unissued_drafts_still_convert_at_the_average(story):
    """0008, in the settled stage: chg2's and eur_span's March drafts were never issued and
    still convert at March's (blank) average, so its booking rate."""
    rows = _by_account(story.world("settled"), "2026-03")
    for key in ("eur_span", "chg2"):
        assert _pick(rows[story.ids[key]]) == _expected_row(key, MARCH_BOOKING), key


def test_published_average_is_used_and_nothing_is_stored_converted(story, tmp_path):
    """0008: drafts convert at the average of the month of delivery once it is published.
    admin-currencies.md: "Changing a rate changes every dollar figure that is worked out
    from it from then on. Nothing is stored converted." Publishing March's euro average
    (1.1700) changes the March figures of the euro drafts and nothing else."""
    w = story.copy("drafts", tmp_path / "var")
    w.set_rate("2026-03", "EUR", "1.1790", "1.1700")
    rows = _by_account(w, "2026-03")
    for key in STORY_KEYS:
        rates = {"EUR": "1.1700", "GBP": "0.7400"}
        assert _pick(rows[story.ids[key]]) == _expected_row(key, rates), key


def test_direction_of_the_pair_decides_multiply_or_divide(story, tmp_path):
    """finance/README.md: "To turn an amount into dollars, multiply by the rate when the
    currency is the base of its row, and divide by the rate when it is the quote."
    admin-currencies.md: a PUT replaces the entry "direction included". March's sterling
    entry re-quoted as GBP,USD 1.3500: GBP 7082.95 is now multiplied, USD 9561.98."""
    w = story.copy("drafts", tmp_path / "var")
    w.put("/admin/fx-rates/2026-03/GBP", {"base": "GBP", "quote": "USD", "booking_rate": "1.3500"})
    row = _by_account(w, "2026-03")[story.ids["gbp_down"]]
    assert row["charge_usd"] == "9561.98", row
    assert row["discount_usd"] == harness.books_round(Decimal("354.14") * Decimal("1.35")), row


def test_month_without_a_row_uses_the_latest_earlier_booking_rate(story, tmp_path):
    """0008: "If the sheet has no row at all for a month, the booking rate of the latest
    earlier month that has one is used for both purposes." June and July have no rows; May
    has a booking rate of 1.1500 and, here, an average of 1.1400. 1000 bulk trials delivered
    in June (EUR 3500.00): unbilled, then on an invoice issued in July, both at 1.1500."""
    w = story.copy("settled", tmp_path / "var")
    w.set_rate("2026-05", "EUR", "1.1500", "1.1400")
    w.set_now("2026-06-10T09:00:00Z")
    account = story.ids["eur_mix"]
    w.order_and_deliver(account, BULK, 1000)
    assert _by_account(w, "2026-06")[account]["charge_usd"] == "4025.00"
    w.set_now("2026-07-01T00:10:00Z")
    invoice = w.run_month("2026-06", account)[0]
    w.post(f"/admin/invoices/{invoice['id']}/issue")
    assert _by_account(w, "2026-06")[account]["charge_usd"] == "4025.00"


# -- add first, convert once ----------------------------------------------------------


def test_by_month_is_the_sum_of_the_by_account_rows(story):
    """0008: "margin/by-month is the sum of the by-account rows of the month." March and
    April, in both stages."""
    for stage in ("drafts", "settled"):
        w = story.world(stage)
        months = {row["month"]: row for row in w.get("/admin/margin/by-month")}
        for month in ("2026-03", "2026-04"):
            rows = _by_account(w, month).values()
            for field in ("charge_usd", "discount_usd", "promo_credit_usd", "revenue_usd"):
                total = harness.text(sum((Decimal(r[field]) for r in rows), Decimal(0)))
                assert months[month][field] == total, (stage, month, field)


def test_by_suite_adds_per_account_conversions(story):
    """0008: "In margin/by-suite, revenue is added up per account and suite for the month,
    each sum converted once, and the results added per suite." The bulk suite in March:
    six accounts in three currencies, each converted on its own."""
    w = story.world("drafts")
    rows = {r["suite_slug"]: r for r in w.get("/admin/margin/by-suite?month=2026-03")}
    keys = ["eur_half", "eur_up", "gbp_down", "usd_ctrl", "chg", "chg2"]
    total = sum((Decimal(_expected_row(k, MARCH_BOOKING)["charge_usd"]) for k in keys), Decimal(0))
    assert rows[BULK]["revenue_usd"] == harness.text(total), rows[BULK]
    assert rows[BULK]["trials_charged"] == 2323 + 2325 + 2401 + 2400 + 100 + 200


def test_by_evaluation_adds_per_delivery_month(story):
    """0008: "In margin/by-evaluation and the margin block of an evaluation, revenue is
    added up per month of delivery, each sum converted once, and the results added."
    eur_span's evaluation: EUR 130.00 in March (on a draft: March's rate, 1.1790) and EUR
    130.00 in April (unbilled: April's average is blank, so 1.2034)."""
    w = story.world("drafts")
    evaluation_id = story.evaluations["eur_span"][0]
    wanted = harness.text(Decimal(harness.to_usd("130.00", "EUR", "1.1790"))
                          + Decimal(harness.to_usd("130.00", "EUR", "1.2034")))
    rows = {r["evaluation_id"]: r for r in
            w.get(f"/admin/margin/by-evaluation?account_id={story.ids['eur_span']}")}
    assert rows[evaluation_id]["revenue_usd"] == wanted, rows[evaluation_id]
    assert rows[evaluation_id]["trials_charged"] == 50
    margin = w.evaluation(evaluation_id).get("margin") or {}
    assert margin.get("revenue_usd") == wanted, margin


def test_revenue_by_currency_report(story):
    """0008: "a new report, revenue_by_currency, with no parameters: one row per month and
    billing currency that has charges, ordered by month and then currency, with the columns
    month, currency, accounts (accounts with charges), trials_charged, charged (the charges
    in that currency) and charge_usd (the same charges in dollars: the sum of charge_usd
    over those accounts' rows in margin/by-account)." Also ``plentiful report list``."""
    w = story.world("drafts")
    names = [r.get("name") for r in w.cli_json("report", "list")]
    assert "revenue_by_currency" in names
    out = w.cli("report", "run", "revenue_by_currency", "--format", "csv").stdout
    rows = harness.csv_rows(out)
    columns = ["month", "currency", "accounts", "trials_charged", "charged", "charge_usd"]
    assert rows and list(rows[0])[:6] == columns, out[:300]
    got = {(r["month"], r["currency"]): r for r in rows}
    order = [(r["month"], r["currency"]) for r in rows]
    assert order == sorted(order), order
    assert [k for k in order if k[0] < "2026-03"] == [
        ("2025-11", "USD"), ("2025-12", "USD"), ("2026-01", "USD"), ("2026-02", "USD")]
    march = _by_account(w, "2026-03")
    for code, keys in (("EUR", ["eur_half", "eur_up", "eur_mix", "eur_span"]),
                       ("GBP", ["gbp_down", "gbp_mix"]),
                       ("USD", ["usd_ctrl", "chg", "chg2"])):
        row = got[("2026-03", code)]
        charged = sum((Decimal(MARCH[k][1]) for k in keys), Decimal(0))
        charge_usd = sum((Decimal(march[story.ids[k]]["charge_usd"]) for k in keys), Decimal(0))
        trials = sum(march[story.ids[k]]["trials_charged"] for k in keys)
        assert (row["accounts"], row["trials_charged"], row["charged"], row["charge_usd"]) == (
            str(len(keys)), str(trials), harness.text(charged), harness.text(charge_usd)), row
    april = got[("2026-04", "EUR")]
    assert (april["accounts"], april["charged"]) == ("2", "1180.00"), april


# -- the journal ------------------------------------------------------------------------


def _journal(w, month, schema=None):
    path = f"/admin/exports/journal?month={month}" + (f"&schema={schema}" if schema else "")
    return w.admin("GET", path)["data"]


def _customer_lines(document, account_id):
    return [l for l in document["lines"] if l["reference"] == f"account:{account_id}"]


def _side(line):
    return ("debit", line["debit_usd"]) if line["debit_usd"] != "0.00" else ("credit", line["credit_usd"])


def _expected_customer_lines(key, rates):
    """0008, "The journal": revenue, discount and promotional credit from the by-account
    figures; prepaid credit converted once at the invoice's rate; the receivable is revenue
    less that. Zero amounts are left out, as today. journal-v2.md: currency and
    original_amount (charges; discount; credit of that kind; charges less those three)."""
    code, subtotal, _pct, discount, credit, _total, _lines = MARCH[key]
    rate = _rate(code, rates)
    row = _expected_row(key, rates)
    prepaid = "0.00" if key in PROMO else credit
    prepaid_usd = harness.to_usd(prepaid, code, rate)
    receivable = harness.text(Decimal(row["revenue_usd"]) - Decimal(prepaid_usd))
    promo = credit if key in PROMO else "0.00"
    receivable_original = harness.text(Decimal(subtotal) - Decimal(discount) - Decimal(promo)
                                       - Decimal(prepaid))
    lines = [
        ("4000", ("credit", row["charge_usd"]), subtotal),
        ("4900", ("debit", row["discount_usd"]), discount),
        ("4910", ("debit", row["promo_credit_usd"]), promo),
        ("2300", ("debit", prepaid_usd), prepaid),
        ("1200", ("debit", receivable), receivable_original),
    ]
    return [(code_, side, code, original) for code_, side, original in lines
            if side[1] != "0.00"]


@harness.cases("key", STORY_KEYS)
def test_journal_customer_lines(story, key):
    """0008 and journal-v2.md: the customer lines of March's journal (drafts stage, so
    March's rate), in v1 and v2: same account, side, dollar amount, counterparty, reference
    and memo in both; v2 adds the currency the amount arose in and its amount in it."""
    w = story.world("drafts")
    account = story.ids[key]
    v1 = _customer_lines(_journal(w, "2026-03"), account)
    v2 = _customer_lines(_journal(w, "2026-03", "journal-v2"), account)
    wanted = _expected_customer_lines(key, MARCH_BOOKING)
    assert [(l["account_code"], _side(l)) for l in v1] == [(c, s) for c, s, _, _ in wanted]
    assert [(l["account_code"], _side(l), l.get("currency"), l.get("original_amount"))
            for l in v2] == wanted
    for a, b in zip(v1, v2):
        assert {k: b.get(k) for k in a if k != "line"} == {k: v for k, v in a.items() if k != "line"}


def test_journal_customer_lines_at_the_issue_rate(story):
    """0008/0010: once issued, the journal's customer lines use the invoice's rate (April's
    booking rate for the March invoices issued on 2 April), prepaid credit included."""
    w = story.world("settled")
    for key in ("eur_half", "gbp_down", "gbp_mix", "eur_mix"):
        v2 = _customer_lines(_journal(w, "2026-03", "journal-v2"), story.ids[key])
        assert [(l["account_code"], _side(l), l.get("currency"), l.get("original_amount"))
                for l in v2] == _expected_customer_lines(key, APRIL), key


@harness.cases("stage, month", [("drafts", "2026-03"), ("settled", "2026-03"),
                                ("settled", "2026-04"), ("settled", "2026-05")])
def test_journals_validate_and_balance(story, stage, month):
    """0012: "journal-v1 ... valid against the journal-v1 schema as it ships today. It has
    no exchange-difference lines, in any month ... It balances without them, because each
    difference is a pair." journal-v2.md: validated against journal-v2.json; "Every line
    journal-v1 has for the month is in the journal-v2 document for the same month, in the
    same order"; vendor lines are USD with their dollar amount; "totals include these
    lines"."""
    w = story.world(stage)
    v1 = _journal(w, month)
    v2 = _journal(w, month, "journal-v2")
    assert not harness.schema_problems(V1_SCHEMA, v1), harness.schema_problems(V1_SCHEMA, v1)[:5]
    assert not harness.schema_problems(V2_SCHEMA, v2), harness.schema_problems(V2_SCHEMA, v2)[:5]
    assert all(l["account_code"] != "7200" for l in v1["lines"])
    for doc in (v1, v2):
        debit = sum((Decimal(l["debit_usd"]) for l in doc["lines"]), Decimal(0))
        credit = sum((Decimal(l["credit_usd"]) for l in doc["lines"]), Decimal(0))
        assert doc["totals"] == {"debit_usd": harness.text(debit), "credit_usd": harness.text(credit)}
        assert debit == credit
    common = v2["lines"][: len(v1["lines"])]
    assert [{k: l[k] for k in l if k not in ("currency", "original_amount")} for l in common] == v1["lines"]
    for line in common:
        if line["counterparty_type"] == "vendor":
            amount = line["debit_usd"] if line["debit_usd"] != "0.00" else line["credit_usd"]
            assert (line["currency"], line["original_amount"]) == ("USD", amount), line
    assert [l["line"] for l in v2["lines"]] == list(range(1, len(v2["lines"]) + 1))


def _difference(total, code, issued_rate, paid_rate):
    booked = harness.to_usd(total, code, issued_rate)
    settled = harness.to_usd(total, code, paid_rate)
    return booked, settled, harness.text(Decimal(settled) - Decimal(booked))


def test_realised_differences_of_the_month(story):
    """0012: "For an invoice in euro or sterling that has been paid by the customer ... the
    booked value is its total converted at the booking rate of the month it was issued in
    (0010), and the settled value is its total converted at the booking rate of the month of
    its paid_at ... The realised difference is settled less booked: a gain when positive, a
    loss when negative. It belongs to the month of paid_at. An invoice issued and paid in
    the same month has none, and neither does a dollar invoice or one that credit covered in
    full." Issued in April, paid in May: eur_up (EUR 7730.62, a loss), gbp_down (GBP
    6728.81, a gain). eur_half (paid in April), gbp_mix (covered) and usd_ctrl have none."""
    w = story.world("settled")
    assert w.get("/admin/fx/realised?month=2026-04") == []
    got = w.get("/admin/fx/realised?month=2026-05")
    wanted = []
    for key, code, total in (("eur_up", "EUR", "7730.62"), ("gbp_down", "GBP", "6728.81")):
        invoice_id = story.drafts_ids[key]
        booked, settled, diff = _difference(total, code, APRIL[code], MAY[code])
        wanted.append({"invoice_id": invoice_id, "number": f"INV-202603-{invoice_id:06d}",
                       "account_id": story.ids[key], "currency": code, "total": total,
                       "booked_usd": booked, "settled_usd": settled, "difference_usd": diff})
    assert [{k: r.get(k) for k in wanted[0]} for r in got] == wanted
    assert wanted[0]["difference_usd"].startswith("-") and not wanted[1]["difference_usd"].startswith("-")
    printed = w.cli_json("fx", "realised", "2026-05")
    assert [{k: r.get(k) for k in wanted[0]} for r in printed] == wanted


def test_exchange_difference_lines_in_journal_v2(story):
    """journal-v2.md: "After all the lines journal-v1 would have, the document carries two
    lines for each invoice that has a realised difference in the month (0012), invoices in
    order of invoice number: a line on 1200, Accounts receivable: a debit of the difference
    for a gain, a credit of its absolute value for a loss; a line on 7200, Realised FX
    differences: the opposite side, the same amount. On both lines counterparty is the
    account's name, counterparty_type is customer, reference is invoice: followed by the
    invoice number, currency is the invoice's currency and original_amount is the invoice
    total." Memo is free text and not checked. journal-v1 for May has none of them."""
    w = story.world("settled")
    v1 = _journal(w, "2026-05")
    v2 = _journal(w, "2026-05", "journal-v2")
    extra = v2["lines"][len(v1["lines"]):]
    wanted = []
    for key, code, total, name in (("eur_up", "EUR", "7730.62", "Atelier SARL"),
                                   ("gbp_down", "GBP", "6728.81", "Foundry Ltd")):
        invoice_id = story.drafts_ids[key]
        _, _, diff = _difference(total, code, APRIL[code], MAY[code])
        amount = diff.lstrip("-")
        gain = not diff.startswith("-")
        receivable = ("debit", amount) if gain else ("credit", amount)
        fx = ("credit", amount) if gain else ("debit", amount)
        for account_code, account_name, side in (("1200", "Accounts receivable", receivable),
                                                 ("7200", "Realised FX differences", fx)):
            wanted.append((account_code, account_name, side, name, "customer",
                           f"invoice:INV-202603-{invoice_id:06d}", code, total))
    assert [(l["account_code"], l["account_name"], _side(l), l["counterparty"],
             l["counterparty_type"], l["reference"], l.get("currency"), l.get("original_amount"))
            for l in extra] == wanted


def test_journal_v2_csv_and_command(story, tmp_path):
    """journal-v2.md: "The CSV form of journal-v2 has the columns of the v1 CSV followed by
    currency and original_amount, and one row per line of the document."
    admin-currencies.md: ``plentiful export journal --month M [--schema journal-v1|
    journal-v2]``; "Export records ... gain schema." """
    w = story.copy("settled", tmp_path / "var")
    document = _journal(w, "2026-05", "journal-v2")
    out = w.cli("export", "journal", "--month", "2026-05", "--schema", "journal-v2",
                "--format", "csv").stdout
    rows = list(csv.reader(io.StringIO(out)))
    assert rows[0] == V1_CSV + ["currency", "original_amount"], rows[0]
    assert len(rows) - 1 == len(document["lines"])
    for row, line in zip(rows[1:], document["lines"]):
        assert row[0] == "2026-05"
        assert row[1:] == [str(line[c]) for c in V1_CSV[1:]] + [line["currency"], line["original_amount"]]
    v1_csv = w.cli("export", "journal", "--month", "2026-05", "--format", "csv").stdout
    assert list(csv.reader(io.StringIO(v1_csv)))[0] == V1_CSV
    printed = w.cli("export", "journal", "--month", "2026-05", "--schema", "journal-v2").stdout
    assert harness.json.loads(printed)["schema"] == "journal-v2"
    records = w.cli_json("export", "list")
    assert [r.get("schema") for r in records[-3:]] == ["journal-v2", "journal-v1", "journal-v2"]
    bad = w.cli("export", "journal", "--month", "2026-05", "--schema", "journal-v9", check=False)
    assert bad.returncode != 0
