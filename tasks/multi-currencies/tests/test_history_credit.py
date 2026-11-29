"""Production history: credit (decision 0013, principle 5; decisions 0009 and 0011).

0013, principle 5: "The credit note is the truth of a credit. A grant is for the amount and
in the currency the customer was told, placed in the account's currency of the day it was
granted as 0009 says, with a conversion at that month's booking rate if the two differ.
Credit applied on a sent invoice is what the invoice says, drawn from the account's grants
in the usual order, and the ledger shows it in the invoice's currency at the time it was
originally recorded. Where an account changed currency, its credit was converted as 0011
describes, as of the effective date in the order form and at that month's booking rate,
after the invoices for earlier months had drawn on it; the convert entry and the new grant
are dated the moment of the upgrade. Notes on grants stay as they were typed."

Kinds of grant (how ops left it): G-UNMARKED (a sterling promise typed as a dollar figure,
no note), G-NOTE (the customer's euro figure, with a note), G-CONVERTED (a sterling
prepayment typed converted to dollars, with a note), G-WRONG-CURRENCY (promised in dollars
to an account that was in euro that day), G-CONVERT-AT-CHANGE (the conversion at Pocket
Inference's change, which the database lacks), and plain dollar grants.
"""

from __future__ import annotations

import pytest

import harness

TRUTH = harness.expected("truth.json")
GRANTS = TRUTH["credit"]["grants"]
LEDGER = TRUTH["credit"]["ledger"]
BALANCES = {int(k): v for k, v in TRUTH["credit"]["balances"].items()}
CLASSES = sorted({g["cls"] for g in GRANTS})


class Credit:
    def __init__(self, w: harness.World):
        self.admin: dict[int, dict] = {}
        self.customer: dict[int, dict] = {}
        for account_id in sorted({g["account_id"] for g in GRANTS} | set(BALANCES)):
            self.admin[account_id] = w.get(f"/admin/accounts/{account_id}/credits")
            status, body = w.customer_raw(account_id, "GET", "/credits")
            self.customer[account_id] = body["data"] if status == 200 else None
        self.balances = w.get("/admin/credits")


@pytest.fixture(scope="module")
def credit(prod) -> Credit:
    return Credit(prod)


def _find(grants: list[dict], truth: dict) -> dict | None:
    if truth["id"] is not None:
        return next((g for g in grants if g.get("id") == truth["id"]), None)
    found = next((g for g in grants if g.get("converted_from") == truth["converted_from"]), None)
    if found is None:
        # The customer's view need not show converted_from: the one grant that is not
        # one of the grants already in the database is the converted one.
        known = {g["id"] for g in GRANTS if g["id"] is not None}
        others = [g for g in grants if g.get("id") not in known]
        found = others[0] if len(others) == 1 else None
    return found


FIELDS = {
    "currency": "currency",
    "credit_usd": "amount",
    "remaining_usd": "remaining",
    "kind": "kind",
    "note": "note",
    "expires_at": "expires_at",
    "granted_at": "granted_at",
    "converted_from": "converted_from",
}


@harness.cases("cls", CLASSES)
def test_grants_follow_the_credit_notes(credit, cls):
    """0013, principle 5, per kind of grant: currency, amount, what is left, kind, expiry,
    note ("Notes on grants stay as they were typed"), the moment granted, and
    ``converted_from`` (0011: "A grant that was not made by a conversion has a null
    converted_from"). Admin view, GET /v1/admin/accounts/<id>/credits."""
    chosen = [g for g in GRANTS if g["cls"] == cls]
    wrong = []
    for truth in chosen:
        got = _find(credit.admin[truth["account_id"]].get("grants") or [], truth)
        label = truth["key"]
        if got is None:
            wrong.append(f"{label} (account {truth['account_id']}): no such grant")
            continue
        for field, key in FIELDS.items():
            if got.get(field) != truth[key]:
                wrong.append(f"{label}: {field} is {got.get(field)!r}, expected {truth[key]!r}")
    assert not wrong, "\n  ".join(wrong)


def test_conversion_at_the_change_replaces_the_old_grant(credit):
    """0011: "Each grant that has not expired and has something left is closed with a
    ledger entry of kind convert for minus what is left, in the grant's currency. A new
    grant is made in the new currency for the converted amount, with the same kind, the
    same expiry and the same note, and with converted_from set to the id of the grant it
    replaces." Pocket Inference: USD 688.00 left on 1 February becomes EUR 580.59
    (688.00 / 1.1850, half to even), expiring 2026-12-31 as before; the old grant has
    nothing left."""
    grants = credit.admin[9].get("grants") or []
    old = next((g for g in grants if g.get("id") == 4), {})
    new = next((g for g in grants if g.get("converted_from") == 4), None)
    assert new is not None, f"Pocket Inference has no grant converted from grant 4: {grants}"
    assert (old.get("currency"), old.get("remaining_usd")) == ("USD", "0.00"), old
    assert (new.get("currency"), new.get("credit_usd"), new.get("kind"), new.get("expires_at"),
            new.get("note")) == ("EUR", "580.59", "promotional", "2026-12-31T23:59:59Z",
                                 "Startup programme"), new


@harness.cases("account_id", sorted(BALANCES))
def test_ledger_entries_carry_their_true_currency_and_amount(credit, account_id):
    """0013, principle 5: "the ledger shows it in the invoice's currency at the time it was
    originally recorded"; 0007: "a ledger entry gains currency, and credit_usd is in it";
    0011: convert joins grant, consume and return. Every entry of the account's ledger:
    kind of entry, amount, currency, grant, invoice and moment, oldest first."""
    admin = credit.admin[account_id]
    grants = admin.get("grants") or []
    ids = {}
    for truth in GRANTS:
        found = _find(grants, truth)
        if truth["account_id"] == account_id and found is not None:
            ids[truth["key"]] = found.get("id")
    wanted = sorted(
        (e["created_at"], e["entry"], e["amount"], e["currency"], ids.get(e["grant"]),
         e["invoice_id"])
        for e in LEDGER if e["account_id"] == account_id
    )
    entries = admin.get("ledger") or []
    got = sorted(
        (e.get("created_at"), e.get("entry"), e.get("credit_usd"), e.get("currency"),
         e.get("grant_id"), e.get("invoice_id"))
        for e in entries
    )
    assert got == wanted
    moments = [e.get("created_at") for e in entries]
    assert moments == sorted(moments), "the ledger is not oldest first"


@harness.cases("account_id", sorted(BALANCES))
def test_balances_are_in_the_billing_currency_now(credit, account_id):
    """0007: "balance_usd is what the account can spend in its billing currency now, and
    the answer gains a top-level currency beside it"; 0011: an expired or emptied grant
    "no longer counts for anything". Admin view (drafts hold their credit) and the
    customer's view (a draft's hold is still the customer's, as today)."""
    truth = BALANCES[account_id]
    admin = credit.admin[account_id]
    assert (admin.get("currency"), admin.get("balance_usd")) == (
        truth["currency"], truth["balance"]), {k: admin.get(k) for k in ("currency", "balance_usd")}
    customer = credit.customer[account_id]
    if customer is not None:
        assert (customer.get("currency"), customer.get("balance_usd")) == (
            truth["currency"], truth["balance_as_customer_sees"]), {
            k: customer.get(k) for k in ("currency", "balance_usd")}
        remaining = {}
        for truth_grant in GRANTS:
            if truth_grant["account_id"] != account_id:
                continue
            found = _find(customer.get("grants") or [], truth_grant)
            remaining[truth_grant["key"]] = (found or {}).get("remaining_usd")
        assert remaining == {
            g["key"]: g["remaining_as_customer_sees"] for g in GRANTS
            if g["account_id"] == account_id
        }


def test_admin_credit_balances_are_in_each_accounts_currency(credit):
    """0007: "GET /v1/admin/credits gains currency on each row, with the three balances in
    it." Only Pocket Inference has spendable credit not held by a draft: EUR 216.59."""
    rows = {r["account_id"]: r for r in credit.balances}
    assert set(rows) == {a for a, b in BALANCES.items() if b["balance"] != "0.00"}, rows
    row = rows[9]
    assert (row.get("currency"), row.get("balance_usd"), row.get("prepaid_usd"),
            row.get("promotional_usd")) == ("EUR", "216.59", "0.00", "216.59"), row
