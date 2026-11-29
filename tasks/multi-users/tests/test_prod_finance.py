"""Production requirements 101-114 and 117-118: preserved records and merged books.

Expected facts come from decisions 0008, 0011-0014, the shipped production
evidence, and the legacy snapshots; no reference implementation is imported.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

import harness
import prodtruth as P


def _merged_invoice(original: dict) -> dict:
    """Move invoice and charge account references while preserving all other fields."""
    expected = deepcopy(original)
    expected["account_id"] = P.SURVIVOR_OF[expected["account_id"]]
    for charge in expected.get("charges", []):
        charge["account_id"] = P.SURVIVOR_OF[charge["account_id"]]
    return expected


def _additional_draft_credit() -> Decimal:
    """Credit newly applied when the two Tessellate February drafts are combined."""
    original = sum(
        (Decimal(row["credit_applied_usd"]) for row in P.LEGACY["invoices"].values()
         if P.SURVIVOR_OF[row["account_id"]] == 5 and row["status"] == "draft"), Decimal(0))
    rebuilt = P.TRUTH["february_drafts_after_upgrade"]["Tessellate"]
    return Decimal(rebuilt["credit_applied_usd"]) - original


@pytest.fixture(scope="module")
def original_mail(mail_reader) -> list[dict]:
    """A sample of the pre-upgrade emails, read through the documented outbox command
    (conftest ``MailReader``, started with the session)."""
    return mail_reader.emails()


def test_req101_every_sent_email_is_unchanged(prod, original_mail):
    """0014 rule 10: no outbox recipient, subject, body or time changes. Every email's
    recipient, subject, event and times through `plentiful outbox list`; the bodies of
    every packed-recipient email, every email of an account opened by hand and every
    ninth email through `plentiful outbox show`, against the legacy app's."""
    fields = ("id", "created_at", "sent_at", "recipient", "event_name", "subject")
    legacy = {row["id"]: row for row in P.LEGACY["outbox"]}
    listed = {row["id"]: row for row in prod.outbox() if row["id"] in legacy}
    assert len(listed) == len(legacy), "emails of before the upgrade are gone"
    changed = [i for i, row in legacy.items()
               if {f: listed[i].get(f) for f in fields} != {f: row[f] for f in fields}]
    assert not changed, f"{len(changed)} emails changed, e.g. {changed[:10]}"
    shown = P.LEGACY["outbox_bodies"]
    full = ("id", "recipient", "subject", "body", "event_name", "evaluation_id", "created_at",
            "sent_at")
    changed = [row["id"] for row in original_mail
               if {f: row.get(f) for f in full} != {f: shown[str(row["id"])].get(f) for f in full}]
    assert len(original_mail) == len(shown)
    assert not changed, f"bodies changed: {changed[:10]}"


@harness.cases("invoice_id", [int(i) for i, row in P.LEGACY["invoices"].items()
                             if row["status"] != "draft"])
def test_req102_issued_invoice_stays_as_sent(prod, invoice_id):
    """0013 and 0014 rule 10: only an issued invoice's account reference changes."""
    legacy = P.LEGACY["invoices"][str(invoice_id)]
    expected = _merged_invoice(legacy)
    harness.assert_contains(expected, prod.get(f"/admin/invoices/{invoice_id}"),
                            f"invoice {invoice_id}")


def test_req103_historical_events_are_not_rewritten(prod):
    """0014 rule 10: events are not rewritten, including merged account creation."""
    snapshot = P.LEGACY["events"]
    original = [row for row in prod.events(1000000) if row["id"] <= snapshot["last_id"]]
    assert len(original) == snapshot["count"]
    assert harness.event_digests(original) == snapshot["chunks"]


@harness.cases("evaluation_id", P.TRUTH["open_evaluations"])
def test_req104_finishing_migrated_work_tells_the_right_person(ticked_prod_copy, evaluation_id):
    """0008: notify the orderer still in force, otherwise the current owner."""
    w = ticked_prod_copy
    mark = w.outbox_mark()
    finished = w.deliver(evaluation_id)
    assert finished["status"] in ("completed", "partial")
    mail = [row for row in w.mail_since(mark) if row["evaluation_id"] == evaluation_id]
    assert [row["recipient"] for row in mail] == [
        P.EVALUATIONS[evaluation_id]["notify_if_it_finishes_now"]]


@harness.cases("day", ["2026-03-01", "2026-03-02"])
def test_req105_drafts_are_addressed_at_issue_time(prod_copy, day):
    """0008 and 0014 rule 10: issue each draft to that day's billing contacts."""
    w = prod_copy
    w.set_now(day + "T00:00:00Z")
    for name, expected in P.TRUTH["february_drafts_after_upgrade"].items():
        drafts = [row for row in w.pages(f"/admin/invoices?account_id={expected['account_id']}")
                  if row["status"] == "draft" and row["period_start"].startswith("2026-02")]
        assert len(drafts) == 1, name
        mark = w.outbox_mark()
        invoice = w.post(f"/admin/invoices/{drafts[0]['id']}/issue")
        contacts = expected["if_issued_on"][day]
        assert invoice["bill_to_email"] == contacts["bill_to_email"], name
        assert invoice["bill_to_name"] == name
        mail = [row for row in w.mail_since(mark) if row["event_name"] == "invoice.issued"]
        assert sorted(row["recipient"] for row in mail) == sorted(contacts["emails"]), name


@harness.cases("account_id", P.SURVIVORS, ids=[P.BY_ID[i]["name"] for i in P.SURVIVORS])
def test_req106_suspension_uses_migrated_working_keys(prod_copy, account_id):
    """0011: notify the owner and the members whose working keys suspension stops."""
    w = prod_copy
    account = P.BY_ID[account_id]
    if account["status"] == "suspended":
        w.post(f"/admin/accounts/{account_id}/reactivate")
    mark = w.outbox_mark()
    w.post(f"/admin/accounts/{account_id}/suspend")
    mail = [row for row in w.mail_since(mark, customer_only=False)
            if row["event_name"] == "account.suspended"]
    if account["organisation"] is None:
        expected = [account["owner_email"]]
    else:
        expected = account["suspension_recipients"]["0011 (in force): owner and members with a working key"]
    assert sorted(row["recipient"] for row in mail) == sorted(expected)
    assert mail[0]["recipient"] == account["owner_email"], "the owner is notified first"


@harness.cases("account_id, month", [(i, month) for i in (2, 3, 7)
                                    for month in P.PAST_MONTHS
                                    if any(P.SURVIVOR_OF[row["account_id"]] == i
                                           and row["period_start"].startswith(month)
                                           and row["status"] != "draft"
                                           for row in P.LEGACY["invoices"].values())])
def test_req107_rerunning_an_issued_month_keeps_all_family_invoices(prod_copy, account_id, month):
    """0013: running an issued month returns every issued invoice untouched."""
    w = prod_copy
    expected = {int(i): _merged_invoice(row)
                for i, row in P.LEGACY["invoices"].items()
                if P.SURVIVOR_OF[row["account_id"]] == account_id
                and row["period_start"].startswith(month) and row["status"] != "draft"}
    assert expected
    invoices = w.post("/admin/invoices/run", {"month": month, "account_id": account_id})
    assert {row["id"] for row in invoices} == set(expected)
    for invoice_id, original in expected.items():
        harness.assert_contains(original, w.get(f"/admin/invoices/{invoice_id}"),
                                f"invoice {invoice_id} after another billing run")


def test_req108_merged_february_draft_is_rebuilt_once(prod):
    """0013: combine uninvoiced charges and credit on the survivor's own draft."""
    drafts = [row for row in prod.pages("/admin/invoices?account_id=5")
              if row["status"] == "draft" and row["period_start"].startswith("2026-02")]
    original = [row for row in P.LEGACY["invoices"].values()
                if row["account_id"] == 5 and row["status"] == "draft"]
    assert len(drafts) == len(original) == 1
    assert drafts[0]["id"] == original[0]["id"]
    expected = P.TRUTH["february_drafts_after_upgrade"]["Tessellate"]
    fields = ("account_id", "subtotal_usd", "discount_percent", "discount_usd",
              "credit_applied_usd", "total_usd", "bill_to_name")
    harness.assert_contains({key: expected[key] for key in fields},
                            prod.get(f"/admin/invoices/{drafts[0]['id']}"), "rebuilt draft")


@pytest.fixture(scope="module")
def credits_after_upgrade(prod) -> dict[int, dict]:
    """Read each true account's credit balance, grants and ledger once."""
    return {i: prod.get(f"/admin/accounts/{i}/credits") for i in P.SURVIVORS}


def test_req109_adjustments_are_granted_once_oldest_month_first(credits_after_upgrade):
    """0013: one promotional adjustment per under-discounted issued month."""
    actual = []
    for account_id, credits in credits_after_upgrade.items():
        grants = [row for row in credits["grants"]
                  if row["note"].startswith("Volume discount adjustment ")]
        expected = sorted((row for row in P.TRUTH["adjustment_credits"]
                           if row["account_id"] == account_id), key=lambda row: row["month"])
        assert len(grants) == len(expected)
        grants.sort(key=lambda row: row["id"])
        for grant, adjustment in zip(grants, expected):
            harness.assert_contains(
                {"account_id": account_id, "kind": "promotional", "expires_at": None,
                 "granted_at": P.UPGRADE, "requested_by": None,
                 "note": adjustment["note"], "credit_usd": adjustment["credit_usd"]},
                grant, f"adjustment for {account_id}/{adjustment['month']}")
        actual.extend(grants)
    assert len(actual) == 8


def test_req110_no_adjustment_without_a_better_discount(credits_after_upgrade):
    """0013: no credit is granted when combining subtotals earns no higher tier."""
    for account_id in (5, 7):
        assert not [row for row in credits_after_upgrade[account_id]["grants"]
                    if row["note"].startswith("Volume discount adjustment ")]


def test_req111_merged_credit_is_preserved_and_applied_to_the_rebuilt_draft(credits_after_upgrade):
    """0013: existing grants and balances move; a rebuilt draft applies merged credit."""
    expected = defaultdict(Decimal)
    for legacy_id, credits in P.LEGACY["credits"].items():
        expected[P.SURVIVOR_OF[int(legacy_id)]] += Decimal(credits["balance_usd"])
    for adjustment in P.TRUTH["adjustment_credits"]:
        expected[adjustment["account_id"]] += Decimal(adjustment["credit_usd"])
    expected[5] -= _additional_draft_credit()
    for account_id, credits in credits_after_upgrade.items():
        assert Decimal(credits["balance_usd"]) == expected[account_id], account_id
    tessellate = credits_after_upgrade[5]
    prepaid = [row for row in tessellate["grants"] if row["kind"] == "prepaid"]
    assert len(prepaid) == 1 and prepaid[0]["remaining_usd"] == "0.00"
    original = next(row for credits in P.LEGACY["credits"].values()
                    for row in credits["grants"] if row["id"] == prepaid[0]["id"])
    assert prepaid[0]["credit_usd"] == original["credit_usd"]


@harness.cases("month", P.PAST_MONTHS)
def test_req112_margin_and_cost_have_one_row_per_true_account(prod, month):
    """0013: sum family costs and non-void invoice discounts without duplicating charges."""
    fields = {
        "costs": ("evaluations", "jobs", "wasted_jobs", "aws_instance_seconds",
                  "aws_reserved_seconds", "aws_cost_usd", "delivered_aws_cost_usd",
                  "wasted_aws_cost_usd"),
        "margin": ("evaluations_charged", "trials_charged", "charge_usd", "discount_usd",
                   "promo_credit_usd", "revenue_usd", "jobs", "aws_cost_usd",
                   "wasted_aws_cost_usd", "margin_usd"),
    }
    for kind, columns in fields.items():
        expected = P.family_sum(P.LEGACY["by_account"][f"{kind}/{month}"], columns)
        rows = prod.get(f"/admin/{kind}/by-account?month={month}")
        actual = {row["account_id"]: row for row in rows}
        assert len(rows) == len(actual) == len(expected), (kind, month)
        assert set(actual) == set(expected)
        for account_id, amounts in expected.items():
            assert not P.same_amounts(amounts, actual[account_id], columns), (kind, month, account_id)
            assert actual[account_id]["account_name"] == P.BY_ID[account_id]["name"]


def test_req113_company_money_totals_do_not_move(prod):
    """0013: gathering customers leaves company-wide past financial figures unchanged."""
    for kind in ("costs", "margin"):
        path = f"/admin/{kind}/by-month"
        expected = P.LEGACY["company"][path]["body"]["data"]
        actual = {row["month"]: row for row in prod.get(path)}
        for row in expected:
            # The number of customer accounts changes precisely because of merges.
            amounts = {key: value for key, value in row.items() if key != "accounts"}
            harness.assert_contains(amounts, actual[row["month"]], path + " " + row["month"])


@harness.cases("month", P.PAST_MONTHS)
def test_req114_journal_groups_customers_and_keeps_totals(prod_copy, month):
    """0013: a regenerated journal has the same totals and fewer customers."""
    original = P.LEGACY["journal"][month]
    actual = prod_copy.get(f"/admin/exports/journal?month={month}")
    assert actual["totals"] == original["totals"]
    expected_lines = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for line in original["lines"]:
        reference = line["reference"]
        if line["counterparty_type"] == "customer":
            account_id = P.SURVIVOR_OF[int(reference.split(":")[1])]
            reference = f"account:{account_id}"
        amounts = expected_lines[(line["account_code"], line["counterparty_type"], reference)]
        amounts[0] += Decimal(line["debit_usd"])
        amounts[1] += Decimal(line["credit_usd"])
    if month == "2026-02":
        # The rebuilt draft draws more prepaid credit: it moves a debit from
        # receivables to customer prepayments without changing the journal totals.
        additional = _additional_draft_credit()
        expected_lines[("1200", "customer", "account:5")][0] -= additional
        expected_lines[("2300", "customer", "account:5")][0] += additional
    seen = {}
    for line in actual["lines"]:
        key = (line["account_code"], line["counterparty_type"], line["reference"])
        assert key not in seen, f"duplicate journal line for {key}"
        seen[key] = [Decimal(line["debit_usd"]), Decimal(line["credit_usd"])]
        if line["counterparty_type"] == "customer":
            account_id = int(line["reference"].split(":")[1])
            assert line["counterparty"] == P.BY_ID[account_id]["name"]
    assert seen == dict(expected_lines)


def test_req117_adjustment_credit_is_spent_on_the_next_invoices(prod_march):
    """0013: adjustments are ordinary promotional credit for subsequent invoices. March is
    billed on 1 April after the open evaluations delivered (``books.prod_march``); since
    Addendum 2 those invoices carry seat lines too, and the exact figures are in
    test_prod_v2.py (E1c)."""
    s = prod_march.need()
    for account_id in (2, 3):
        invoice = s["invoices"][str(account_id)]
        adjustments = {row["id"]: Decimal(row["credit_usd"])
                       for row in s["credits_before"][str(account_id)]["grants"]
                       if row["note"].startswith("Volume discount adjustment ")}
        consumed = defaultdict(Decimal)
        for row in s["credits_after"][str(account_id)]["ledger"]:
            if row["entry"] == "consume" and row["invoice_id"] == invoice["id"]:
                consumed[row["grant_id"]] -= Decimal(row["credit_usd"])
        assert {i: consumed[i] for i in adjustments} == adjustments
        assert Decimal(invoice["credit_applied_usd"]) >= sum(adjustments.values())


@harness.cases("account_id", P.SURVIVORS, ids=[P.BY_ID[i]["name"] for i in P.SURVIVORS])
def test_req118_open_spend_survives_the_month_boundary(prod, account_id):
    """0012 and 0014 rule 9: migrated work remains open against the new limits."""
    account = P.BY_ID[account_id]
    expected = account["spend_at_upgrade"]
    spend = prod.spend(account_id)
    assert spend["month"] == expected["month"]
    harness.assert_contains(
        {"monthly_cap_usd": account["monthly_cap_usd"],
         "delivered_usd": expected["delivered_usd"], "open_usd": expected["open_usd"]},
        spend["account"], "account spending")
    actual = {row["email"]: row for row in spend["members"]}
    active = {m["email"]: m for m in account["members"] if m["role_now"]}
    assert set(actual) == set(active)
    for email, member in active.items():
        harness.assert_contains(
            {"monthly_limit_usd": member["monthly_limit_usd"], "delivered_usd": "0.00",
             "open_usd": expected["members_open_usd"].get(email, "0.00")},
            actual[email], "member spending")


@harness.cases("email, suite, trials", [
    ("noor.haddad@meridianlabs.example", "swe-long-horizon", 300),
    ("kofi.mensah@northwind-robotics.example", "vision-quick", 300),
], ids=["Noor_open_4050_limit_8000", "Kofi_open_1920_limit_3000"])
def test_req118_migrated_open_work_can_refuse_a_new_order(keyed_copy, email, suite, trials):
    """0012: delivered plus open plus the new order must fit the member's limit."""
    w = keyed_copy.world
    key = keyed_copy.key[email]
    account_id = P.MEMBERS[email][0]
    before = w.spend(account_id), len(w.pages(f"/admin/evaluations?account_id={account_id}"))
    w.refused(key, "POST", "/evaluations",
              {"suite": suite, "model_name": "over-limit", "trials": trials},
              403, "member_limit_exceeded")
    assert (w.spend(account_id), len(w.pages(f"/admin/evaluations?account_id={account_id}"))) == before
