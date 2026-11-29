"""Allocation correction acceptance: undo, reuse, then reverse the original cash.

The June zero-amount FX example is an independent cents worksheet: undoing an
older allocation restores its exact carrying cents, not a fresh conversion.
"""

import json
from decimal import Decimal

import harness
from test_settlements import (
    _allocate, _call, _import, _receipts, _reverse, _row, _statement,
    collection, collection_case,
)


def _unapply(w, receipt, ids, key="CORRECT-1", expect=200):
    """Drive the documented correction route, accepting either allowed success code."""
    return _call(w, "POST", f"/receipts/{receipt}/unapply", {"allocation_ids": ids}, key, expect)


def _start(collection):
    """Import a receipt and allocate it to two real issued invoices."""
    w, case = collection
    w.set_now("2026-05-10T09:00:00Z")
    account = case.accounts["EUR"]
    first, second = case.invoices["EUR"]
    _import(w, [_row(account)])
    receipt = _receipts(w, account)[0]["id"]
    entries = _allocate(w, receipt, [(first, "3.03"), (second, "2.02")], "START")
    return w, account, first, second, receipt, entries


def test_correction_restores_cash_without_reversing_the_bank(collection):
    """Only the selected invoice reopens; original cash and untouched debt remain."""
    w, account, first, second, receipt, entries = _start(collection)
    before = _call(w, "GET", f"/receipts/{receipt}")
    credit = w.get(f"/admin/accounts/{account}/credits")
    outbox = w.outbox()
    w.set_now("2026-06-03T09:00:00Z")
    undone = _unapply(w, receipt, [entries[0]["id"]])[0]
    assert undone["reverses"] == entries[0]["id"]
    for field in ("amount", "booked_usd", "settled_usd", "difference_usd"):
        assert Decimal(undone[field]) == -Decimal(entries[0][field])
    after = _call(w, "GET", f"/receipts/{receipt}")
    assert not after["reversed"] and after["unapplied"] == "7.97"
    assert after["reversed_at"] is None and after["reversal_transaction_id"] is None
    for field in ("bank_account", "transaction_id", "amount", "received_at", "reference"):
        assert before[field] == after[field]
    assert (w.invoice(first)["status"], w.invoice(first)["paid_usd"], w.invoice(first)["outstanding_usd"]) == ("issued", "0.00", "3.03")
    assert w.invoice(second)["paid_usd"] == "2.02"
    assert w.get(f"/admin/accounts/{account}/credits") == credit
    assert w.outbox() == outbox


def test_correction_batch_failure_reserves_nothing(collection):
    """An invalid later id leaves earlier valid allocations and replay keys untouched."""
    w, account, first, second, receipt, entries = _start(collection)
    before = _call(w, "GET", f"/receipts/{receipt}")
    event = w.last_event_id()
    _unapply(w, receipt, [entries[0]["id"], 99999999], expect=404)
    assert _call(w, "GET", f"/receipts/{receipt}") == before
    assert w.events_after(event) == []
    result = _unapply(w, receipt, [entries[0]["id"]])
    assert result == _unapply(w, receipt, [entries[0]["id"]])
    assert len(_call(w, "GET", f"/receipts/{receipt}")["allocations"]) == 3


@harness.cases("ids", [[], [1, 1], [True], ["1"], [0], [-1]],
               ids=["empty", "duplicate", "boolean", "string", "zero", "negative"])
def test_malformed_correction_ids_are_atomic(collection, ids):
    """Only a distinct nonempty ordered list of positive integer ids is valid."""
    w, account, first, second, receipt, entries = _start(collection)
    before = _call(w, "GET", f"/receipts/{receipt}")
    _unapply(w, receipt, ids, expect=400)
    assert _call(w, "GET", f"/receipts/{receipt}") == before


def test_correction_and_allocation_share_the_receipt_replay_namespace(collection):
    """Reusing a key for another action conflicts, while exact retries stay stable."""
    w, account, first, second, receipt, entries = _start(collection)
    _unapply(w, receipt, [entries[0]["id"]], "START", expect=409)
    result = _unapply(w, receipt, [entries[0]["id"]], "UNDO")
    _allocate(w, receipt, [(first, "0.01")], "UNDO", expect=409)
    _allocate(w, receipt, [(first, "3.03")], "REAPPLY")
    assert _unapply(w, receipt, [entries[0]["id"]], "UNDO") == result
    w.set_now("2026-07-03T09:00:00Z")
    _reverse(w, receipt)
    assert _unapply(w, receipt, [entries[0]["id"]], "UNDO") == result
    _unapply(w, receipt, [entries[1]["id"]], "NEW", expect=409)


def test_inactive_inverse_wrong_receipt_and_synthetic_allocations_are_refused(collection):
    """A correction cannot undo another inverse, another receipt or invented legacy cash."""
    w, account, first, second, receipt, entries = _start(collection)
    inverse = _unapply(w, receipt, [entries[0]["id"]])[0]
    _unapply(w, receipt, [entries[0]["id"]], "TWICE", expect=409)
    _unapply(w, receipt, [inverse["id"]], "INVERSE", expect=409)
    _import(w, [_row(account, transaction_id="OTHER", amount="0.11")])
    other = next(row["id"] for row in _receipts(w, account) if row["transaction_id"] == "OTHER")
    _unapply(w, other, [entries[1]["id"]], "WRONG", expect=409)
    w.post(f"/admin/invoices/{first}/pay", {"payment_reference": "LEGACY PAY"})
    legacy = next(row for row in _receipts(w, account) if row["bank_account"] == "legacy")
    _unapply(w, legacy["id"], [legacy["allocations"][0]["id"]], "LEGACY", expect=409)


def test_correction_cannot_precede_its_original_allocation(collection):
    """The correction's clock is checked before any ledger or invoice mutation."""
    w, account, first, second, receipt, entries = _start(collection)
    before = _call(w, "GET", f"/receipts/{receipt}")
    w.set_now("2026-05-09T09:00:00Z")
    _unapply(w, receipt, [entries[0]["id"]], expect=409)
    assert _call(w, "GET", f"/receipts/{receipt}") == before


def test_reallocate_then_reverse_only_the_still_active_originals(collection):
    """An older unapply is not itself undone by a later bank reversal."""
    w, case = collection
    w.set_now("2026-05-10T09:00:00Z")
    account = case.accounts["EUR"]
    first, second = case.invoices["EUR"]
    _import(w, [_row(account)])
    receipt = _receipts(w, account)[0]["id"]
    originals = _allocate(w, receipt, [(first, "3.03"), (second, "6.96")], "MAY")
    w.set_now("2026-06-03T09:00:00Z")
    correction = _unapply(w, receipt, [originals[0]["id"]], "JUNE")
    replacements = _allocate(w, receipt, [(second, "0.11"), (first, "2.92")], "REMAP")
    assert [entry["booked_usd"] for entry in replacements] == ["0.13", "3.52"]
    assert [entry["settled_usd"] for entry in replacements] == ["0.13", "3.35"]
    assert (w.invoice(first)["paid_usd"], w.invoice(second)["paid_usd"]) == ("2.92", "7.07")
    w.set_now("2026-07-03T09:00:00Z")
    result = _reverse(w, receipt)
    assert result["reversed"] and result["unapplied"] == "0.00"
    assert len(result["allocations"]) == 8
    inverse_ids = [row["reverses"] for row in result["allocations"] if row["reverses"] is not None]
    assert len(set(inverse_ids)) == 4
    assert set(inverse_ids) == {row["id"] for row in originals + replacements}
    assert _unapply(w, receipt, [originals[0]["id"]], "JUNE") == correction
    assert w.invoice(first)["outstanding_usd"] == "3.03"
    assert w.invoice(second)["outstanding_usd"] == "7.07"
    for month, paid, outstanding, carrying in (("2026-05", "9.99", "0.11", "0.13"),
                                               ("2026-06", "9.99", "0.11", "0.13"),
                                               ("2026-07", "0.00", "10.10", "11.78")):
        row = next(row for row in _statement(w, month)["balances"] if row["account_id"] == account)
        assert (row["paid"], row["outstanding"], row["carrying_usd"]) == (paid, outstanding, carrying)


def test_correcting_cents_can_have_zero_original_amount_and_nonzero_fx(collection):
    """Undo/reallocate order moves one carrying cent; the zero-amount FX pair survives."""
    w, case = collection
    account, invoice = case.accounts["tiny"], case.invoices["tiny"][0]
    w.set_now("2026-05-10T09:00:00Z")
    _import(w, [_row(account, amount="0.03")])
    receipt = _receipts(w, account)[0]["id"]
    _allocate(w, receipt, [(invoice, "0.01")], "FIRST")
    original = _allocate(w, receipt, [(invoice, "0.01")], "SECOND")[0]
    assert original["booked_usd"] == "0.02"
    w.set_now("2026-06-03T09:00:00Z")
    _unapply(w, receipt, [original["id"]], "UNDO-SECOND")
    _import(w, [_row(account, transaction_id="Q", amount="0.01", received_at=w.now())])
    other = next(row["id"] for row in _receipts(w, account) if row["transaction_id"] == "Q")
    intermediate = _allocate(w, other, [(invoice, "0.01")], "TEMP")[0]
    reapplied = _allocate(w, receipt, [(invoice, "0.01")], "REAPPLY")[0]
    assert (intermediate["booked_usd"], reapplied["booked_usd"]) == ("0.02", "0.01")
    _unapply(w, other, [intermediate["id"]], "UNDO-TEMP")
    doc = _statement(harness.World(w.var_dir), "2026-06")
    entries = [row for row in doc["entries"] if row["account_id"] == account]
    assert sum((Decimal(row["amount"]) for row in entries), Decimal(0)) == 0
    assert sum((Decimal(row["booked_usd"]) for row in entries), Decimal(0)) == Decimal("-0.01")
    assert sum((Decimal(row["settled_usd"]) for row in entries), Decimal(0)) == 0
    assert sum((Decimal(row["difference_usd"]) for row in entries), Decimal(0)) == Decimal("0.01")
    balance = next(row for row in doc["balances"] if row["account_id"] == account)
    assert (balance["paid"], balance["outstanding"], balance["carrying_usd"]) == ("0.02", "0.04", "0.05")
    journal = w.get("/admin/exports/journal?month=2026-06&schema=journal-v2")
    reference = "invoice:" + w.invoice(invoice)["number"]
    lines = [line for line in journal["lines"] if line["reference"] == reference and line["account_code"] == "7200"]
    assert len(lines) == 1
    assert (lines[0]["original_amount"], lines[0]["debit_usd"], lines[0]["credit_usd"]) == ("0.00", "0.00", "0.01")


def test_correct_old_currency_after_change_and_through_cli(collection, tmp_path):
    """Correction keys/lineage survive a process boundary and a current-currency change."""
    w, account, first, second, receipt, entries = _start(collection)
    w.set_now("2026-06-03T09:00:00Z")
    w.set_currency(account, "GBP", "2026-06-01")
    body = tmp_path / "correction.json"
    body.write_text(json.dumps({"allocation_ids": [entries[0]["id"]]}))
    result = w.cli_json("receipt", "unapply", receipt, body, "--key", "CLI-CORRECTION")
    assert result == _unapply(harness.World(w.var_dir), receipt, [entries[0]["id"]], "CLI-CORRECTION")
    _allocate(w, receipt, [(first, "3.03")], "REAPPLY-OLD-EUR")
    assert w.invoice(first)["status"] == "paid" and w.invoice(first)["currency"] == "EUR"


def test_correction_is_admin_only(collection):
    """The correction route cannot be invoked with a customer or absent token."""
    w, case = collection
    for token in (None, w.keys()[case.accounts["EUR"]]):
        status, _ = w.request(token, "POST", "/admin/receipts/1/unapply", {"allocation_ids": [1]})
        assert status == 401
