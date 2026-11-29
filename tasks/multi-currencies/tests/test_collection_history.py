"""Reconstruct dated cash evidence, then depend on it through later corrections (0016).

Expected carrying portions come from an independent Decimal worksheet of the
published input equations, not from the reference application or its database.
All application mutations use the shipped CLI or public API. Whole database
dumps are used only to verify migration rollback at the last applied version.
"""

import csv
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import shutil

import pytest

import harness
from test_settlements import _allocate, _call, _import, _reverse, _statement

EXPECTED = harness.expected("collection-history.json")
ARCHIVE = Path(__file__).with_name("collections-var.tar.gz")
MONEY = ("amount", "booked_usd", "settled_usd", "difference_usd")
D = Decimal


def _fresh(path):
    """Unpack the supplied current production snapshot before its migrations."""
    return harness.World(harness._untar(ARCHIVE, path))


def _receipts(world):
    """Index real imported receipts without imposing a database id sequence."""
    return {row["transaction_id"]: row for row in _call(world, "GET", "/receipts?limit=200")
            if row["bank_account"] != "legacy"}


def _assert_receipt(receipt, name):
    """Compare a receipt's ordered money and inverse lineage with the worksheet."""
    wanted = [row for row in EXPECTED["ledger"] if row["receipt"] == name]
    assert len(receipt["allocations"]) == len(wanted)
    tokens = {}
    for actual, expected in zip(receipt["allocations"], wanted):
        assert actual["invoice_id"] == int(expected["invoice"])
        assert actual["applied_at"] == expected["applied_at"]
        assert {field: D(actual[field]) for field in MONEY} == {field: D(expected[field]) for field in MONEY}
        assert actual["reverses"] == (tokens[expected["reverses"]] if expected["reverses"] else None)
        tokens[expected["token"]] = actual["id"]
    assert receipt["unapplied"] == EXPECTED["unapplied"][name]
    assert receipt["reversed"] == (name in EXPECTED["reversed"])


@pytest.fixture(scope="session")
def history_base(tmp_path_factory):
    """Upgrade one pristine history-bearing snapshot without touching the legacy fixture."""
    world = _fresh(tmp_path_factory.mktemp("collection-history") / "var")
    world.cli("db", "upgrade")
    return world.var_dir


@pytest.fixture(scope="session")
def history_read(history_base):
    """Share the immutable upgraded data only for endpoints that do not record exports."""
    return harness.World(history_base)


@pytest.fixture
def history_copy(history_base, tmp_path):
    """Provide an isolated upgraded snapshot for later mutation or export checks."""
    shutil.copytree(history_base, tmp_path / "var")
    return harness.World(tmp_path / "var")


@harness.cases("name", sorted(EXPECTED["unapplied"]))
def test_overlapping_bank_and_remittance_files_reconstruct_one_cash_history(history_read, name):
    """0016: overlap is one receipt/event, with all ordered positives and exact inverses."""
    receipts = _receipts(history_read)
    assert set(receipts) == set(EXPECTED["unapplied"])
    _assert_receipt(receipts[name], name)


@harness.cases("invoice_id", sorted(EXPECTED["invoices"], key=int))
def test_old_paid_flags_are_replaced_by_net_cash_without_synthetic_double_count(history_read, invoice_id):
    """0016: the replacement scope starts outstanding, including falsely fully-paid rows."""
    expected = EXPECTED["invoices"][invoice_id]
    actual = history_read.invoice(int(invoice_id))
    assert (actual["currency"], actual["total_usd"], actual["paid_usd"], actual["outstanding_usd"]) == (
        expected["currency"], expected["total"], expected["paid"], expected["outstanding"])
    assert (actual["status"], actual["paid_at"], actual["payment_reference"]) == ("issued", None, None)
    synthetic = [row for row in _call(history_read, "GET", "/receipts?limit=200")
                 if row["bank_account"] == "legacy" and row["transaction_id"] == f"invoice:{invoice_id}"]
    assert synthetic == []


def test_reconstruction_preserves_sent_history_credit_events_and_existing_exports(history_read, prod_copy):
    """0016: correcting cash must not resend invoices, rewrite credit or edit sent details."""
    assert history_read.events(100000) == prod_copy.events(100000)
    assert history_read.outbox() == prod_copy.outbox()
    assert history_read.get("/admin/exports") == prod_copy.get("/admin/exports")
    for account in (3, 4, 7, 8, 9):
        assert history_read.get(f"/admin/accounts/{account}/credits") == prod_copy.get(f"/admin/accounts/{account}/credits")
    for invoice_id in EXPECTED["invoices"]:
        actual, original = history_read.invoice(int(invoice_id)), prod_copy.invoice(int(invoice_id))
        for field in ("id", "number", "issued_at", "due_at", "total_usd", "lines", "evaluations", "credit_applied_usd", "updated_at"):
            assert actual[field] == original[field], (invoice_id, field)


def test_new_cash_that_has_no_remittance_is_not_a_credit_grant(history_read, prod_copy):
    """0016: a bank receipt with no allocation remains unapplied and cannot become credit."""
    receipt = _receipts(history_read)["P1"]
    assert (receipt["unapplied"], receipt["allocations"]) == ("101.03", [])
    assert history_read.get("/admin/accounts/9/credits") == prod_copy.get("/admin/accounts/9/credits")


@harness.cases("account,code,outstanding", [(4, "EUR", "10766.50"), (8, "GBP", "1119.02"),
                                           (7, "USD", "3836.01"), (3, "USD", "2852.10")])
def test_reconstructed_cash_reaches_current_receivables_in_each_invoice_currency(history_read, account, code, outstanding):
    """0016: remapping reaches receivables even for old USD debt of a now-GBP customer."""
    rows = history_read.get("/admin/receivables")
    row = next(row for row in rows if row["account_id"] == account and row["currency"] == code)
    assert row["outstanding_usd"] == outstanding


def test_historical_statement_and_normalized_replay_key_survive_the_cli(history_copy, tmp_path):
    """0016: a new CLI process can explain history and replay the original ordered request."""
    document = _statement(history_copy, "2026-02")
    assert history_copy.cli_json("receipt", "statement", "2026-02") == document
    assert not harness.schema_problems(harness.expected("settlement-v1.schema.json"), document)
    receipt = _receipts(history_copy)["E1"]
    expected = [next(row for row in receipt["allocations"] if row["invoice_id"] == invoice and row["amount"] == amount)
                for invoice, amount in ((17, "3000.03"), (9, "1000.01"))]
    body = tmp_path / "historical-remittance.json"
    body.write_text(json.dumps({"allocations": [{"invoice_id": 17, "amount": "3000.03"}, {"invoice_id": 9, "amount": "1000.01"}]}))
    assert history_copy.cli_json("receipt", "allocate", receipt["id"], body, "--key", "E-REMAP") == expected


@harness.cases("month", ["2025-12", "2026-01", "2026-02"])
def test_reconstructed_fx_and_journal_use_signed_monthly_carrying_portions(history_copy, month):
    """0016/0014: recreated allocations, not old paid_at flags, drive monthly FX and v2."""
    wanted = {}
    for entry in EXPECTED["ledger"]:
        invoice = EXPECTED["invoices"][entry["invoice"]]
        if entry["applied_at"][:7] != month or invoice["currency"] == "USD":
            continue
        total = wanted.setdefault(int(entry["invoice"]), {field: D(0) for field in MONEY})
        for field in MONEY:
            total[field] += D(entry[field])
    wanted = {key: row for key, row in wanted.items() if row["difference_usd"]}
    ids = {int(key) for key in EXPECTED["invoices"]}
    actual = {row["invoice_id"]: row for row in history_copy.get(f"/admin/fx/realised?month={month}") if row["invoice_id"] in ids}
    assert set(actual) == set(wanted)
    for key, values in wanted.items():
        for field in MONEY[1:]:
            assert D(actual[key][field]) == values[field]
    v1 = history_copy.get(f"/admin/exports/journal?month={month}")
    v2 = history_copy.get(f"/admin/exports/journal?month={month}&schema=journal-v2")
    assert all(row["account_code"] != "7200" for row in v1["lines"])
    assert v2["totals"]["debit_usd"] == v2["totals"]["credit_usd"]
    references = {"invoice:" + row["number"] for row in EXPECTED["invoices"].values()}
    lines = [row for row in v2["lines"] if row["account_code"] == "7200" and row["reference"] in references]
    assert len(lines) == len(wanted)
    for key, values in wanted.items():
        reference = "invoice:" + EXPECTED["invoices"][str(key)]["number"]
        row = next(row for row in lines if row["reference"] == reference)
        assert D(row["credit_usd"]) - D(row["debit_usd"]) == values["difference_usd"]
        assert D(row["original_amount"]) == abs(values["amount"])


@harness.cases("account,code,month", [(account, code, month) for account, code in ((4, "EUR"), (8, "GBP")) for month in ("2026-01", "2026-02")])
def test_reconstructed_earlier_closes_are_not_the_final_partial_invoice_state(history_read, account, code, month):
    """0016: January's fully settled invoice remains settled in January after February undo."""
    ids = [key for key, row in EXPECTED["invoices"].items() if row["account_id"] == account and row["currency"] == code
           and row["number"][4:10] < month.replace("-", "")]
    total = sum((D(EXPECTED["invoices"][key]["total"]) for key in ids), D(0))
    paid = sum((D(row["amount"]) for row in EXPECTED["ledger"] if row["invoice"] in ids and row["applied_at"][:7] <= month), D(0))
    actual = next(row for row in _statement(history_read, month)["balances"] if row["account_id"] == account and row["currency"] == code)
    assert (D(actual["invoiced"]), D(actual["paid"]), D(actual["outstanding"])) == (total, paid, total - paid)


def test_imported_replay_keys_survive_future_processes_and_bank_reversals(history_copy):
    """0016: historical external refs must be normalized into ordinary persistent replay keys."""
    receipt = _receipts(history_copy)["E1"]
    event = history_copy.last_event_id()
    original = next(row for row in receipt["allocations"] if row["invoice_id"] == 9 and row["amount"] == "4000.01")
    assert _allocate(harness.World(history_copy.var_dir), receipt["id"], [(9, "4000.01")], "E-FIRST") == [original]
    inverse = next(row for row in receipt["allocations"] if row["reverses"] == original["id"])
    assert _call(history_copy, "POST", f"/receipts/{receipt['id']}/unapply", {"allocation_ids": [original["id"]]}, "E-UNDO-FIRST") == [inverse]
    assert history_copy.events_after(event) == []
    assert _call(history_copy, "GET", f"/receipts/{receipt['id']}") == receipt


def test_later_correction_reuses_restored_historical_carrying_then_reverses_active_only(history_copy):
    """An early migration mistake propagates into March remapping and April balances/FX."""
    world = history_copy
    closes = {month: _statement(world, month) for month in ("2026-01", "2026-02")}
    receipt = _receipts(world)["E3"]
    historical = next(row for row in receipt["allocations"] if row["invoice_id"] == 17 and row["amount"] == "100.16")
    world.set_now("2026-03-03T10:00:00Z")
    inverse = _call(world, "POST", f"/receipts/{receipt['id']}/unapply", {"allocation_ids": [historical["id"]]}, "AFTER-UPGRADE-UNDO")[0]
    assert D(inverse["booked_usd"]) == -D(historical["booked_usd"])
    reapplied = _allocate(world, receipt["id"], [(9, "100.16")], "AFTER-UPGRADE-REMAP")[0]
    state = EXPECTED["invoices"]["9"]
    booked = (D(state["carrying_usd"]) * D("100.16") / D(state["outstanding"])).quantize(D("0.01"), rounding=ROUND_HALF_UP)
    assert D(reapplied["booked_usd"]) == booked
    assert D(reapplied["settled_usd"]) == D(historical["settled_usd"])
    assert (world.invoice(9)["paid_usd"], world.invoice(17)["paid_usd"]) == ("1100.18", "2000.02")
    world.set_now("2026-04-03T10:00:00Z")
    result = _reverse(world, receipt["id"], "AFTER-UPGRADE-REV", world.now())
    reversed_ids = [row["reverses"] for row in result["allocations"] if row["reverses"] is not None]
    assert len(reversed_ids) == len(set(reversed_ids))
    assert (world.invoice(9)["paid_usd"], world.invoice(9)["outstanding_usd"]) == ("100.11", "6194.19")
    assert (world.invoice(17)["paid_usd"], world.invoice(17)["outstanding_usd"]) == ("0.00", "7572.40")
    for month, document in closes.items():
        assert _statement(harness.World(world.var_dir), month) == document
    world.set_now("2026-05-03T10:00:00Z")
    world.post("/admin/invoices/9/pay", {"payment_reference": "REMAINING AFTER HANDOVER"})
    assert (world.invoice(9)["status"], world.invoice(9)["paid_usd"], world.invoice(9)["outstanding_usd"]) == ("paid", "6294.30", "0.00")


def test_rate_sheet_edit_replays_reconstructed_originals_and_exact_inverses(history_copy):
    """0016: migration cannot freeze USD carrying values into the historical ledger."""
    before = _statement(history_copy, "2026-01")
    history_copy.set_rate("2026-01", "EUR", "1.3333")
    assert _statement(history_copy, "2026-01")["entries"] != before["entries"]
    entries = _receipts(history_copy)["E1"]["allocations"]
    by_id = {row["id"]: row for row in entries}
    for row in entries:
        if row["reverses"] is not None:
            for field in MONEY:
                assert D(row[field]) == -D(by_id[row["reverses"]][field])


def test_reconstructed_bank_reversal_identity_cannot_be_imported_as_new_cash(history_copy):
    """0016/0014: replayed bank reversal ids retain the ordinary identity reservation."""
    _import(history_copy, [{"bank_account": "eur-collection", "transaction_id": "E-REV", "account_id": 4,
                            "currency": "EUR", "amount": "1.00", "received_at": "2026-02-21T10:00:00Z", "reference": "same bank id"}], expect=409)


def test_upgrade_is_noop_and_preserves_all_original_evidence_and_clock(tmp_path):
    """0016: migration reads evidence in place without rewriting it or replaying on rerun."""
    world = _fresh(tmp_path / "var")
    files = {str(path.relative_to(world.var_dir)): hashlib.sha256(path.read_bytes()).hexdigest()
             for path in world.var_dir.rglob("*") if path.is_file() and path.name != "plentiful.db"}
    world.cli("db", "upgrade")
    before = _receipts(world)
    event = world.last_event_id()
    world.cli("db", "upgrade")
    assert _receipts(world) == before and world.events_after(event) == []
    assert all(hashlib.sha256((world.var_dir / name).read_bytes()).hexdigest() == digest for name, digest in files.items())


@harness.cases("fault", ["conflicting_event", "late_unknown_reference", "conflicting_bank"])
def test_bad_historical_evidence_rolls_back_cash_stage_and_can_be_corrected(tmp_path, fault):
    """0016: even a failure after the final historical action must not commit half a stage."""
    world = _fresh(tmp_path / "var")
    directory = world.var_dir / "collections-history"
    path = directory / ("bank-february.csv" if fault == "conflicting_bank" else "remittance-z-handover.csv")
    original = path.read_bytes()
    with path.open(newline="") as stream:
        reader = csv.DictReader(stream);fields = reader.fieldnames;rows = list(reader)
    if fault == "late_unknown_reference":
        rows.append({"sequence": "31", "entry_id": "BROKEN", "action": "unapply", "bank_account": "eur-collection",
                     "transaction_id": "E3", "at": "2026-02-27T10:00:00Z", "idempotency_key": "BROKEN", "payload": '{"allocation_refs":["UNKNOWN:0"]}'})
    else:
        changed = dict(rows[0])
        changed["amount" if fault == "conflicting_bank" else "payload"] = "999.99" if fault == "conflicting_bank" else '{"allocations":[]}'
        rows.append(changed)
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields);writer.writeheader();writer.writerows(rows)
    assert world.cli("db", "upgrade", check=False).returncode != 0
    last_applied = world.migrations()[-1][0]
    control = harness.World(harness.untar_prod(tmp_path / "control"))
    control.cli("db", "upgrade", "--target", last_applied)
    assert world.schema_dump() == control.schema_dump()
    assert world.data_dump() == control.data_dump()
    path.write_bytes(original)
    world.cli("db", "upgrade")
    for name, receipt in _receipts(world).items():
        _assert_receipt(receipt, name)
