"""Collections acceptance tests: dependent cash state across four month closes.

All mutations use the public API or CLI. Expected Euro values are worked by
hand from decision 0014; no application settlement code supplies an answer key.
The scenarios deliberately read old statements after later reversals/restarts.
"""

from __future__ import annotations

import csv
import io
import json
import shutil
from decimal import Decimal

import pytest

import harness

D = Decimal
BANKS = {"USD": "usd-operating", "EUR": "eur-collection", "GBP": "gbp-collection"}
COLLECTION_SCHEMA = harness.expected("settlement-v1.schema.json")
ENTRY_FIELDS = {"id", "receipt_id", "invoice_id", "amount", "applied_at", "reverses", "booked_usd", "settled_usd", "difference_usd"}


def _call(w, method, path, body=None, key=None, expect=200):
    """Use an authenticated external request, optionally with a replay key."""
    w.activate()
    headers = {"Authorization": f"Bearer {harness.ADMIN_TOKEN}"}
    if key is not None:
        headers["Idempotency-Key"] = key
    response = w.client.open("/v1/admin" + path, method=method, headers=headers, json=body)
    payload = response.get_json()
    allowed = {200, 201} if expect == 200 and method == "POST" and path.startswith("/receipts/") else {expect}
    assert response.status_code in allowed, (method, path, response.status_code, payload)
    return payload["data"] if expect < 400 else payload


def _row(account_id, code="EUR", transaction_id="BANK-101", amount="9.99", received_at="2026-05-10T09:00:00Z"):
    """Create a documented annotated bank row, without inferred account matching."""
    return {"bank_account": BANKS[code], "transaction_id": transaction_id, "account_id": account_id,
            "currency": code, "amount": amount, "received_at": received_at, "reference": "TWO INVOICES AND SOMETHING ON ACCOUNT"}


def _import(w, rows, dry_run=False, expect=200):
    """Import one atomic file through the public JSON equivalent of its CSV."""
    return _call(w, "POST", "/receipts/import", {"rows": rows, "dry_run": dry_run}, expect=expect)


def _receipts(w, account_id):
    """Read the customer's receipts without assuming database identifiers."""
    return _call(w, "GET", f"/receipts?account_id={account_id}")


def _allocate(w, receipt_id, items, key="allocation-1", expect=200):
    """Allocate an ordered remittance batch with an explicit idempotency key."""
    body = {"allocations": [{"invoice_id": invoice, "amount": amount} for invoice, amount in items]}
    return _call(w, "POST", f"/receipts/{receipt_id}/allocate", body, key, expect)


def _reverse(w, receipt_id, transaction_id="REV-101", received_at="2026-07-03T09:00:00Z", expect=200):
    """Record a bank reversal whose month differs from its receipt and allocations."""
    return _call(w, "POST", f"/receipts/{receipt_id}/reverse", {"transaction_id": transaction_id, "received_at": received_at}, expect=expect)


def _statement(w, month):
    """Obtain the externally documented structured month-end statement."""
    return _call(w, "GET", f"/settlements?month={month}")


def _copy(source, destination):
    """Make an isolated var directory and a fresh application process handle."""
    shutil.copytree(source, destination)
    return harness.World(destination)


class CollectionCase:
    """Small real invoices, built through evaluations and the frozen billing API."""

    def __init__(self, base, path):
        """Build March/April invoices in three currencies and a fractional-cent case."""
        w = _copy(base, path)
        w.quiet("2026-03-02T09:00:00Z")
        slug = "collections-trials"
        w.post("/admin/suites", {"slug": slug, "name": "Collections trials", "gpu_type": "l4", "gpus_per_shard": 1,
                               "trials_per_shard": 500, "shard_runtime_s": 7200}, expect=201)
        w.put(f"/admin/suites/{slug}/price", {"usd_per_trial": "0.01", "effective_from": "2026-03-01T00:00:00Z"})
        for code in ("EUR", "GBP"):
            w.put(f"/admin/currencies/{code}/prices/{slug}", {"usd_per_trial": "0.01", "effective_from": "2026-03-01T00:00:00Z"})
        self.accounts = {code: w.create_account(f"Collections {code}", f"ops-{code}@collections.example", code)["id"] for code in BANKS}
        self.accounts["tiny"] = w.create_account("Cent trail", "cents@collections.example", "EUR")["id"]
        self.invoices = {key: [] for key in self.accounts}
        for month, trials, issued_at in (("2026-03", 303, "2026-04-02T09:00:00Z"), ("2026-04", 707, "2026-05-02T09:00:00Z")):
            w.set_now(f"{month}-10T09:00:00Z")
            for key, account_id in self.accounts.items():
                w.order_and_deliver(account_id, slug, 3 if key == "tiny" else trials)
            w.set_now(issued_at)
            for key, account_id in self.accounts.items():
                invoice = w.run_month(month, account_id)[0]
                self.invoices[key].append(invoice["id"])
                w.post(f"/admin/invoices/{invoice['id']}/issue")
        for month, euro, pound in (("2026-04", "1.2034", "0.7612"), ("2026-05", "1.1500", "0.7000"),
                                   ("2026-06", "1.2375", "0.8123"), ("2026-07", "1.9999", "0.5555"),
                                   ("2026-08", "1.1111", "0.8765")):
            w.set_rate(month, "EUR", euro)
            w.set_rate(month, "GBP", pound)
        self.var = w.var_dir

    def copy(self, path):
        """Return a fresh isolated copy for a modifying acceptance case."""
        return _copy(self.var, path)


@pytest.fixture(scope="session")
def collection_case(drained_seed, tmp_path_factory):
    """Prepare genuine public-API invoices once, keeping the unmodified base pristine."""
    return CollectionCase(drained_seed, tmp_path_factory.mktemp("collections") / "var")


@pytest.fixture
def collection(collection_case, tmp_path):
    """Provide an isolated, unused Collections fixture at 2 May."""
    return collection_case.copy(tmp_path / "var"), collection_case


def test_import_overlap_order_and_dry_run(collection):
    """Identity is the bank transaction, not filename/order; dry-run stores nothing."""
    w, case = collection
    w.set_now("2026-05-10T09:00:00Z")
    account = case.accounts["EUR"]
    first = _row(account)
    second = _row(account, transaction_id="BANK-102", amount="0.11")
    assert _import(w, [first, second, first], True) == {"rows": 3, "imported": 2, "duplicates": 1, "dry_run": True}
    assert _receipts(w, account) == []
    assert _import(w, [first, second]) == {"rows": 2, "imported": 2, "duplicates": 0, "dry_run": False}
    before = _receipts(w, account)
    assert _import(w, [second, first, second])["duplicates"] == 3
    assert _receipts(w, account) == before


def test_conflicting_overlap_rolls_back_new_rows(collection):
    """A bad later row must not leave an earlier new receipt in the database."""
    w, case = collection
    w.set_now("2026-05-10T09:00:00Z")
    account = case.accounts["EUR"]
    _import(w, [_row(account)])
    before = _receipts(w, account)
    result = _import(w, [_row(account, transaction_id="NEW"), _row(account, amount="9.98")], expect=409)
    assert "2" in result["error"]["message"]
    assert _receipts(w, account) == before


@harness.cases("field,value", [("amount", "0.00"), ("amount", "1.001"), ("amount", 1), ("currency", "GBP"),
                                ("received_at", "2026-06-01T09:00:00Z"), ("transaction_id", " ")])
def test_bad_receipt_cannot_poison_a_file(collection, field, value):
    """Reject malformed rows atomically using the published import contract."""
    w, case = collection
    w.set_now("2026-05-10T09:00:00Z")
    account = case.accounts["EUR"]
    row = _row(account, transaction_id="BAD")
    row[field] = value
    _import(w, [_row(account), row], expect=400)
    assert _receipts(w, account) == []


def test_partial_payment_does_not_change_invoice_or_credit(collection):
    """Cash changes receivables, not sent invoice totals or prepaid credit."""
    w, case = collection
    w.set_now("2026-05-10T09:00:00Z")
    account, invoice = case.accounts["EUR"], case.invoices["EUR"][0]
    before, credit = w.invoice(invoice), w.get(f"/admin/accounts/{account}/credits")
    _import(w, [_row(account)])
    receipt = _receipts(w, account)[0]
    entries = _allocate(w, receipt["id"], [(invoice, "1.01")])
    assert set(entries[0]) == ENTRY_FIELDS
    assert entries[0]["reverses"] is None
    assert (entries[0]["booked_usd"], entries[0]["settled_usd"], entries[0]["difference_usd"]) == ("1.22", "1.16", "-0.06")
    after = w.invoice(invoice)
    assert (after["status"], after["paid_usd"], after["outstanding_usd"]) == ("issued", "1.01", "2.02")
    for field in ("number", "issued_at", "due_at", "total_usd", "lines", "evaluations", "credit_applied_usd"):
        assert after[field] == before[field], field
    assert w.get(f"/admin/accounts/{account}/credits") == credit
    receivable = next(row for row in w.get("/admin/receivables") if row["account_id"] == account)
    assert receivable["outstanding_usd"] == "9.09"
    assert _receipts(w, account)[0]["unapplied"] == "8.98"
    customer = w.customer(account, "GET", f"/invoices/{invoice}")["data"]
    assert (customer["paid_usd"], customer["outstanding_usd"]) == ("1.01", "2.02")
    listed = next(row for row in w.invoices_of(account) if row["id"] == invoice)
    assert listed["outstanding_usd"] == "2.02"
    _call(w, "POST", f"/invoices/{invoice}/void", {"reason": "cannot discard collected cash"}, expect=409)


def test_allocation_batch_and_retry_are_atomic(collection):
    """A failing second allocation cannot consume cash, settle or emit an event."""
    w, case = collection
    w.set_now("2026-05-10T09:00:00Z")
    account = case.accounts["EUR"]
    first, second = case.invoices["EUR"]
    _import(w, [_row(account)])
    receipt = _receipts(w, account)[0]
    last_event = w.last_event_id()
    _allocate(w, receipt["id"], [(first, "3.03"), (second, "7.07")], expect=409)
    assert w.events_after(last_event) == []
    assert _receipts(w, account)[0]["allocations"] == []
    items = [(first, "1.01"), (second, "2.02")]
    once = _allocate(w, receipt["id"], items)
    assert _allocate(w, receipt["id"], items) == once
    _allocate(w, receipt["id"], list(reversed(items)), expect=409)
    assert len(_receipts(w, account)[0]["allocations"]) == 2


@harness.cases("code", ["USD", "EUR", "GBP"])
def test_customer_and_currency_boundaries(collection, code):
    """Receipts cannot be redirected to another customer or another currency."""
    w, case = collection
    w.set_now("2026-05-10T09:00:00Z")
    account = case.accounts[code]
    _import(w, [_row(account, code)])
    receipt = _receipts(w, account)[0]
    other = "GBP" if code != "GBP" else "EUR"
    _allocate(w, receipt["id"], [(case.invoices[other][0], "0.01")], expect=409)
    assert _receipts(w, account)[0]["unapplied"] == "9.99"


def test_old_currency_receipt_can_pay_old_invoice_after_change(collection):
    """Match invoice currency even after the account has moved to another one."""
    w, case = collection
    account = case.accounts["EUR"]
    w.set_now("2026-06-02T09:00:00Z")
    w.set_currency(account, "GBP", "2026-06-01")
    _import(w, [_row(account)])
    receipt = _receipts(w, account)[0]
    _allocate(w, receipt["id"], [(case.invoices["EUR"][0], "1.01")])
    assert w.invoice(case.invoices["EUR"][0])["outstanding_usd"] == "2.02"


def test_tiny_installments_assign_the_last_carrying_cent(collection):
    """EUR .03 books as USD .04; three payments must remove .01, .02, .01."""
    w, case = collection
    account, invoice = case.accounts["tiny"], case.invoices["tiny"][0]
    w.set_now("2026-05-10T09:00:00Z")
    _import(w, [_row(account, amount="0.03")])
    receipt = _receipts(w, account)[0]
    entries = [_allocate(w, receipt["id"], [(invoice, "0.01")], key=f"cent-{index}")[0] for index in range(3)]
    assert [row["booked_usd"] for row in entries] == ["0.01", "0.02", "0.01"]
    assert [row["settled_usd"] for row in entries] == ["0.01", "0.01", "0.01"]
    assert w.invoice(invoice)["outstanding_usd"] == "0.00"
    assert _receipts(w, account)[0]["unapplied"] == "0.00"


class SettlementChain:
    """A receipt, three allocations, another receipt, reversal and replacement pay."""

    def __init__(self, case, path):
        """Keep immutable snapshots at every month close and the expected lineage."""
        w = case.copy(path / "work")
        self.account = case.accounts["EUR"]
        self.first, self.second = case.invoices["EUR"]
        self.entries = []
        w.set_now("2026-05-10T09:00:00Z")
        _import(w, [_row(self.account)])
        self.receipt = _receipts(w, self.account)[0]["id"]
        self.entries += _allocate(w, self.receipt, [(self.first, "1.01")], "part-one")
        shutil.copytree(w.var_dir, path / "may")
        w.set_now("2026-06-03T09:00:00Z")
        self.entries += _allocate(w, self.receipt, [(self.first, "2.02"), (self.second, "6.96")], "combined")
        w.set_now("2026-06-04T09:00:00Z")
        _import(w, [_row(self.account, transaction_id="BANK-102", amount="0.11", received_at=w.now())])
        self.last_receipt = next(row for row in _receipts(w, self.account) if row["transaction_id"] == "BANK-102")["id"]
        self.entries += _allocate(w, self.last_receipt, [(self.second, "0.11")], "last-cent")
        shutil.copytree(w.var_dir, path / "june")
        w.set_now("2026-07-03T09:00:00Z")
        _reverse(w, self.receipt)
        shutil.copytree(w.var_dir, path / "july")
        w.set_now("2026-08-04T09:00:00Z")
        w.post(f"/admin/invoices/{self.first}/pay", {"payment_reference": "REPLACEMENT FIRST"})
        w.post(f"/admin/invoices/{self.second}/pay", {"payment_reference": "REPLACEMENT SECOND"})
        shutil.copytree(w.var_dir, path / "august")
        self.path = path

    def world(self, month):
        """Create a fresh API handle for an immutable completed stage."""
        return harness.World(self.path / month)


@pytest.fixture(scope="session")
def settlement_chain(collection_case, tmp_path_factory):
    """Build the full dependent chain once for read-only acceptance tests."""
    return SettlementChain(collection_case, tmp_path_factory.mktemp("settlement-chain"))


def test_combined_receipt_keeps_distinct_invoice_carrying_values(settlement_chain):
    """June completes two invoices at different booking rates, using a May receipt."""
    chain = settlement_chain
    wanted = [("1.01", "1.22", "1.16", "-0.06"), ("2.02", "2.43", "2.32", "-0.11"),
              ("6.96", "8.00", "8.01", "0.01"), ("0.11", "0.13", "0.14", "0.01")]
    got = [tuple(entry[field] for field in ("amount", "booked_usd", "settled_usd", "difference_usd")) for entry in chain.entries]
    assert got == wanted
    w = chain.world("june")
    assert all(w.invoice(invoice)["status"] == "paid" for invoice in (chain.first, chain.second))


def test_reversal_restores_cash_and_keeps_other_receipt(settlement_chain):
    """Reversing the big transfer leaves .11 paid by the separate receipt."""
    chain = settlement_chain
    w = chain.world("july")
    first, second = w.invoice(chain.first), w.invoice(chain.second)
    assert (first["status"], first["paid_at"], first["payment_reference"], first["paid_usd"], first["outstanding_usd"]) == ("issued", None, None, "0.00", "3.03")
    assert (second["status"], second["paid_usd"], second["outstanding_usd"]) == ("issued", "0.11", "6.96")
    receipt = _call(w, "GET", f"/receipts/{chain.receipt}")
    assert receipt["reversed"] and receipt["unapplied"] == "0.00"
    originals, reversals = receipt["allocations"][:3], receipt["allocations"][3:]
    assert len(reversals) == 3
    for original, reverse in zip(originals, reversals):
        assert reverse["reverses"] == original["id"]
        for field in ("amount", "booked_usd", "settled_usd", "difference_usd"):
            assert D(reverse[field]) == -D(original[field])
    events = w.events(name="invoice.payment_reopened")
    assert sorted(e["payload"]["invoice_id"] for e in events) == sorted([chain.first, chain.second])


def test_reversal_retry_and_allocation_replay_do_not_repeat_side_effects(settlement_chain, tmp_path):
    """An old successful request remains replayable after a receipt reversal."""
    chain = settlement_chain
    w = _copy(chain.path / "july", tmp_path / "var")
    before = _call(w, "GET", f"/receipts/{chain.receipt}")
    event = w.last_event_id()
    assert _reverse(w, chain.receipt) == before
    assert _allocate(w, chain.receipt, [(chain.first, "1.01")], "part-one") == [chain.entries[0]]
    _allocate(w, chain.receipt, [(chain.first, "0.01")], "new-key", expect=409)
    _reverse(w, chain.receipt, "ANOTHER-REVERSAL", expect=409)
    assert w.events_after(event) == []
    assert _call(w, "GET", f"/receipts/{chain.receipt}") == before


@harness.cases("month,stage,want", [("2026-05", "may", ("1.22", "1.16", "-0.06")),
                                    ("2026-06", "june", ("10.56", "10.47", "-0.09")),
                                    ("2026-07", "july", ("-11.65", "-11.49", "0.16")),
                                    ("2026-08", "august", ("11.65", "11.10", "-0.55"))])
def test_each_close_has_the_right_signed_fx_statement(settlement_chain, month, stage, want):
    """Recognition follows allocation/reversal month, not final invoice paid_at."""
    chain = settlement_chain
    doc = _statement(chain.world(stage), month)
    entries = [entry for entry in doc["entries"] if entry["account_id"] == chain.account]
    actual = tuple(harness.books_round(sum((D(row[field]) for row in entries), D(0))) for field in ("booked_usd", "settled_usd", "difference_usd"))
    assert actual == want
    rows = [row for row in chain.world(stage).get(f"/admin/fx/realised?month={month}") if row["account_id"] == chain.account]
    assert tuple(harness.books_round(sum((D(row[field]) for row in rows), D(0))) for field in ("booked_usd", "settled_usd", "difference_usd")) == want


@harness.cases("month,want", [("2026-05", ("10.10", "1.01", "9.09", "10.56")),
                              ("2026-06", ("10.10", "10.10", "0.00", "0.00")),
                              ("2026-07", ("10.10", "0.11", "9.99", "11.65")),
                              ("2026-08", ("10.10", "10.10", "0.00", "0.00"))])
def test_old_month_end_balances_survive_later_reversal_and_repayment(settlement_chain, month, want):
    """Past balances derive from dated allocations, never current paid status."""
    chain = settlement_chain
    doc = _statement(chain.world("august"), month)
    row = next(row for row in doc["balances"] if row["account_id"] == chain.account)
    assert tuple(row[field] for field in ("invoiced", "paid", "outstanding", "carrying_usd")) == want


def test_journal_pairs_follow_partial_and_reversed_allocation_amounts(settlement_chain):
    """Journal-v2 posts the monthly net original amount and FX pair; v1 stays cash-free."""
    chain = settlement_chain
    w = chain.world("august")
    refs = {"invoice:" + w.invoice(invoice)["number"] for invoice in (chain.first, chain.second)}
    for month, expected in (("2026-05", {chain.first: ("1.01", "-0.06")}),
                            ("2026-06", {chain.first: ("2.02", "-0.11"), chain.second: ("7.07", "0.02")}),
                            ("2026-07", {chain.first: ("3.03", "0.17"), chain.second: ("6.96", "-0.01")})):
        v1 = w.get(f"/admin/exports/journal?month={month}")
        v2 = w.get(f"/admin/exports/journal?month={month}&schema=journal-v2")
        assert all(line["account_code"] != "7200" for line in v1["lines"])
        assert v2["totals"]["debit_usd"] == v2["totals"]["credit_usd"]
        lines = [line for line in v2["lines"] if line["reference"] in refs and line["account_code"] == "7200"]
        assert len(lines) == len(expected)
        for invoice_id, (amount, difference) in expected.items():
            number = w.invoice(invoice_id)["number"]
            line = next(line for line in lines if line["reference"] == "invoice:" + number)
            assert line["original_amount"] == amount
            assert D(line["credit_usd"]) - D(line["debit_usd"]) == D(difference)


def test_statement_schema_and_cli_survive_a_new_process(settlement_chain):
    """Structured JSON, nullable lineage and signed amounts remain valid after restart."""
    w = settlement_chain.world("august")
    document = w.cli_json("receipt", "statement", "2026-07")
    assert document == _statement(harness.World(w.var_dir), "2026-07")
    assert not harness.schema_problems(COLLECTION_SCHEMA, document)
    assert len({entry["id"] for entry in document["entries"]}) == len(document["entries"])
    for field in ("booked_usd", "settled_usd", "difference_usd"):
        assert D(document["totals"][field]) == sum((D(row[field]) for row in document["entries"]), D(0))


def test_rate_edit_recomputes_history_and_reversal_inverses(settlement_chain, tmp_path):
    """Do not persist converted dollars; a Treasury correction changes both legs."""
    chain = settlement_chain
    w = _copy(chain.path / "august", tmp_path / "var")
    before = _statement(w, "2026-05")
    w.set_rate("2026-05", "EUR", "1.3333")
    after = _statement(w, "2026-05")
    assert before["entries"] != after["entries"]
    receipt = _call(w, "GET", f"/receipts/{chain.receipt}")
    for original, inverse in zip(receipt["allocations"][:3], receipt["allocations"][3:]):
        assert D(inverse["settled_usd"]) == -D(original["settled_usd"])
    assert w.invoice(chain.first)["outstanding_usd"] == "0.00"


def test_cli_import_allocate_reverse_and_read(collection, tmp_path):
    """CLI and API use the same original-currency state and replay semantics."""
    w, case = collection
    account, invoice = case.accounts["GBP"], case.invoices["GBP"][0]
    w.set_now("2026-05-10T09:00:00Z")
    row = _row(account, "GBP", amount="3.03")
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=list(row))
    writer.writeheader()
    writer.writerow(row)
    path = tmp_path / "statement.csv"
    path.write_text(stream.getvalue())
    assert w.cli_json("receipt", "import", path, "--dry-run")["imported"] == 1
    assert _receipts(w, account) == []
    assert w.cli_json("receipt", "import", path)["imported"] == 1
    receipt = _receipts(w, account)[0]
    allocation = tmp_path / "allocation.json"
    allocation.write_text(json.dumps({"allocations": [{"invoice_id": invoice, "amount": "3.03"}]}))
    assert len(w.cli_json("receipt", "allocate", receipt["id"], allocation, "--key", "CLI-1")) == 1
    assert w.invoice(invoice)["status"] == "paid"
    w.set_now("2026-06-03T09:00:00Z")
    assert w.cli_json("receipt", "reverse", receipt["id"], "CLI-REV", "--at", w.now())["reversed"]
    assert w.cli_json("receipt", "show", receipt["id"]) == _call(w, "GET", f"/receipts/{receipt['id']}")
    assert "BANK-101" in w.cli("receipt", "list", "--account", account).stdout


def test_pagination_is_by_receipt_id_and_filters_are_checked(collection):
    """Pagination must not drop/duplicate repeated bank-file transactions."""
    w, case = collection
    w.set_now("2026-05-10T09:00:00Z")
    account = case.accounts["EUR"]
    _import(w, [_row(account, transaction_id=f"PAGE-{i}") for i in range(3)])
    first = _call(w, "GET", f"/receipts?account_id={account}&limit=2")
    last = _call(w, "GET", f"/receipts?account_id={account}&limit=2&offset=2")
    assert [row["transaction_id"] for row in first + last] == ["PAGE-0", "PAGE-1", "PAGE-2"]
    for query in ("limit=0", "limit=201", "offset=-1", "limit=abc", "currency=CAD"):
        _call(w, "GET", "/receipts?" + query, expect=400)


@harness.cases("method,path,body", [("GET", "/receipts", None), ("GET", "/receipts/1", None),
                                    ("POST", "/receipts/import", {"rows": []}), ("GET", "/settlements?month=2026-05", None),
                                    ("POST", "/receipts/1/allocate", {"allocations": []}),
                                    ("POST", "/receipts/1/reverse", {"transaction_id": "R", "received_at": "2026-05-10T09:00:00Z"})])
def test_collections_routes_are_admin_only(collection, method, path, body):
    """A customer token must not grant access to the cash reconciliation surface."""
    w, case = collection
    status, _ = w.request(None, method, "/admin" + path, body)
    assert status == 401
    response = w.customer(case.accounts["EUR"], method, "/admin" + path, body, expect=401)
    assert "error" in response


def test_historical_paid_invoices_are_bootstrapped_without_double_cash(prod_copy):
    """The old evidence repair must feed one synthetic full allocation per paid invoice."""
    w = prod_copy
    invoices = w.pages("/admin/invoices?status=paid")
    receipts = _call(w, "GET", "/receipts?limit=200")
    for invoice in invoices:
        matching = [row for row in receipts if row["bank_account"] == "legacy" and row["transaction_id"] == f"invoice:{invoice['id']}"]
        assert len(matching) == (0 if D(invoice["total_usd"]) == 0 else 1)
        if matching:
            receipt = matching[0]
            assert (receipt["amount"], receipt["currency"], receipt["received_at"], receipt["unapplied"]) == (invoice["total_usd"], invoice["currency"], invoice["paid_at"], "0.00")
            assert len(receipt["allocations"]) == 1
            assert receipt["allocations"][0]["invoice_id"] == invoice["id"]


@harness.cases("code,want", [
    ("GBP", [("1.33", "1.44", "0.11"), ("2.65", "2.89", "0.24"), ("9.94", "9.94", "0.00"), ("0.16", "0.14", "-0.02")]),
    ("USD", [("1.01", "1.01", "0.00"), ("2.02", "2.02", "0.00"), ("6.96", "6.96", "0.00"), ("0.11", "0.11", "0.00")]),
])
def test_other_currency_chains_use_their_own_carrying_values(collection, code, want):
    """Sterling divides by its quoted rate; USD has no realised FX at any stage."""
    w, case = collection
    account = case.accounts[code]
    first, second = case.invoices[code]
    w.set_now("2026-05-10T09:00:00Z")
    _import(w, [_row(account, code)])
    receipt = _receipts(w, account)[0]["id"]
    entries = _allocate(w, receipt, [(first, "1.01")], "first")
    w.set_now("2026-06-03T09:00:00Z")
    entries += _allocate(w, receipt, [(first, "2.02"), (second, "6.96")], "combined")
    _import(w, [_row(account, code, "BANK-102", "0.11", w.now())])
    last = next(row["id"] for row in _receipts(w, account) if row["transaction_id"] == "BANK-102")
    entries += _allocate(w, last, [(second, "0.11")], "last")
    assert [tuple(entry[field] for field in ("booked_usd", "settled_usd", "difference_usd")) for entry in entries] == want
    if code == "USD":
        assert not any(row["account_id"] == account for row in w.get("/admin/fx/realised?month=2026-06"))
    w.set_now("2026-07-03T09:00:00Z")
    reversed_receipt = _reverse(w, receipt)
    for original, inverse in zip(reversed_receipt["allocations"][:3], reversed_receipt["allocations"][3:]):
        for field in ("amount", "booked_usd", "settled_usd", "difference_usd"):
            assert D(inverse[field]) == -D(original[field])
    assert w.invoice(first)["outstanding_usd"] == "3.03"
    assert w.invoice(second)["outstanding_usd"] == "6.96"


def test_unapplied_cash_and_bank_identity_reservations(collection):
    """Unused cash can reverse, and a reversal identity cannot later become new money."""
    w, case = collection
    account = case.accounts["EUR"]
    w.set_now("2026-05-10T09:00:00Z")
    _import(w, [_row(account)])
    receipt = _receipts(w, account)[0]["id"]
    before = [w.invoice(invoice) for invoice in case.invoices["EUR"]]
    w.set_now("2026-07-03T09:00:00Z")
    result = _reverse(w, receipt)
    assert result["reversed"] and result["unapplied"] == "0.00" and result["allocations"] == []
    _import(w, [_row(account, transaction_id="REV-101")], expect=409)
    assert [w.invoice(invoice) for invoice in case.invoices["EUR"]] == before


def test_cash_matches_invoice_currency_not_just_customer(collection):
    """A GBP receipt belonging to a EUR customer cannot settle that customer's EUR debt."""
    w, case = collection
    w.set_now("2026-05-10T09:00:00Z")
    account = case.accounts["EUR"]
    _import(w, [_row(account, "GBP")])
    receipt = _receipts(w, account)[0]["id"]
    _allocate(w, receipt, [(case.invoices["EUR"][0], "1.01")], expect=409)
    assert _receipts(w, account)[0]["unapplied"] == "9.99"


def test_failure_does_not_reserve_the_allocation_replay_key(collection):
    """A rejected batch may be corrected under the same key and succeed once."""
    w, case = collection
    w.set_now("2026-05-10T09:00:00Z")
    account, invoice = case.accounts["EUR"], case.invoices["EUR"][0]
    _import(w, [_row(account)])
    receipt = _receipts(w, account)[0]["id"]
    _allocate(w, receipt, [(invoice, "3.04")], "CORRECTION", expect=409)
    result = _allocate(w, receipt, [(invoice, "3.03")], "CORRECTION")
    assert result == _allocate(w, receipt, [(invoice, "3.03")], "CORRECTION")
    assert w.invoice(invoice)["status"] == "paid"


def test_missing_month_key_and_unknown_receipt_are_explicit_errors(collection):
    """Malformed requests never fall through to internal-server errors."""
    w, case = collection
    w.set_now("2026-05-10T09:00:00Z")
    _call(w, "GET", "/settlements", expect=400)
    _call(w, "GET", "/settlements?month=2026-13", expect=400)
    _call(w, "GET", "/receipts/99999999", expect=404)
    account = case.accounts["EUR"]
    _import(w, [_row(account)])
    receipt = _receipts(w, account)[0]["id"]
    _call(w, "POST", f"/receipts/{receipt}/allocate", {"allocations": [{"invoice_id": case.invoices["EUR"][0], "amount": "0.01"}]}, expect=400)


def test_paid_events_once_per_transition_and_no_reopen_email(settlement_chain, tmp_path):
    """A bank reversal reopens each invoice once without inventing customer mail."""
    chain = settlement_chain
    w = _copy(chain.path / "june", tmp_path / "var")
    paid = [event for event in w.events(name="invoice.paid") if event["payload"]["invoice_id"] in (chain.first, chain.second)]
    assert len(paid) == 2
    outbox = w.outbox()
    w.set_now("2026-07-03T09:00:00Z")
    _reverse(w, chain.receipt)
    _reverse(w, chain.receipt)
    assert w.outbox() == outbox
    reopened = [event for event in w.events(name="invoice.payment_reopened") if event["payload"]["invoice_id"] in (chain.first, chain.second)]
    assert len(reopened) == 2


def test_cli_rejects_a_different_bank_schema(collection, tmp_path):
    """A misspelled CSV header cannot silently import an empty or partial feed."""
    w, case = collection
    path = tmp_path / "wrong.csv"
    path.write_text("bank,transaction,amount\n")
    assert w.cli("receipt", "import", path, check=False).returncode != 0
    assert _receipts(w, case.accounts["EUR"]) == []
