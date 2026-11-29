"""Independent close worksheets and dependent repair/reclose acceptance sequences.

All mutations use the public API/CLI. Expected exposure amounts use Decimal
equations and public inputs, never an application close implementation.
"""

import hashlib
import json
from decimal import Decimal
import shutil
import subprocess

import harness
from test_settlements import (
    _allocate, _call, _import, _receipts, _reverse, _row, _statement,
    collection, collection_case,
)

D = Decimal
ZERO = D("0.00")
SCHEMA = harness.expected("close-pack-v1.schema.json")


def _digest(document):
    """Compute the published wire digest independently of application code."""
    raw = json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _close(w, action, month, digest=None, key=None, expect=200):
    """Drive a close operation without prescribing an internal storage design."""
    body = {"month": month}
    if action != "preview":
        body["expected_digest"] = digest
    w.activate()
    headers = {"Authorization": f"Bearer {harness.ADMIN_TOKEN}"}
    if key is not None:
        headers["Idempotency-Key"] = key
    response = w.client.post("/v1/admin/closing/" + action, json=body, headers=headers)
    allowed = {200, 201} if expect == 200 else {expect}
    assert response.status_code in allowed, (action, response.status_code, response.get_json())
    return response.get_json()["data"] if expect < 400 else response.get_json()


def _commit(w, month, key=None):
    """Commit exactly the candidate returned by the public preview endpoint."""
    pack = _close(w, "preview", month)
    actual = _close(w, "commit", month, pack["digest"], key or "CLOSE-" + month)
    assert actual == pack
    return pack


def _get(w, month, revision=None, expect=200):
    """Read an active or selected historical close through its public endpoint."""
    query = "" if revision is None else "?revision=" + str(revision)
    return _call(w, "GET", "/closing/" + month + query, expect=expect)


def _unchanged_domain(w):
    """Read all persisted domain rows while allowing the mandatory HTTP access log."""
    return {name: values for name, values in w.data_dump().items() if name != "api_request_log"}


def _assert_pack(w, pack, previous=None):
    """Validate wire schemas, canonical digests and exact balanced reversal lineage."""
    assert not harness.schema_problems(SCHEMA, pack)
    assert not harness.schema_problems(harness.expected("settlement-v1.schema.json"), pack["statement"])
    assert pack["digest"] == _digest({key: value for key, value in pack.items() if key != "digest"})
    assert pack["source_digest"] == _digest({key: pack[key] for key in ("journal", "statement", "exposures")})
    assert pack["statement"] == _statement(w, pack["month"])
    journal = w.get(f"/admin/exports/journal?month={pack['month']}&schema=journal-v2")
    # The next calendar month's midnight is the only normalized journal field.
    year, month = map(int, pack["month"].split("-"))
    expected_end = f"{year + (month == 12):04d}-{1 if month == 12 else month + 1:02d}-01T00:00:00Z"
    journal["generated_at"] = expected_end
    assert pack["journal"] == journal
    assert pack["previous_digest"] == (previous["digest"] if previous else None)
    reversals = [line for line in pack["postings"] if line["kind"] == "reverse"]
    expected = [] if previous is None else [
        {**line, "kind": "reverse", "debit_usd": line["credit_usd"],
         "credit_usd": line["debit_usd"], "source_digest": previous["digest"]}
        for line in previous["postings"] if line["kind"] == "revalue"
    ]
    assert reversals == expected
    assert pack["postings"][:len(expected)] == expected
    current = [line for line in pack["postings"] if line["kind"] == "revalue"]
    wanted = []
    for exposure in pack["exposures"]:
        adjustment = D(exposure["adjustment_usd"])
        assert adjustment == D(exposure["closing_usd"]) - D(exposure["carrying_usd"])
        if not adjustment:
            continue
        debit = (adjustment > 0) == (exposure["kind"] == "invoice")
        balance = "1100" if exposure["kind"] == "invoice" else "2200"
        for account, side in ((balance, debit), ("7201", not debit)):
            wanted.append({"kind": "revalue", "exposure": f"{exposure['kind']}:{exposure['id']}",
                           "account_code": account, "debit_usd": f"{abs(adjustment):.2f}" if side else "0.00",
                           "credit_usd": "0.00" if side else f"{abs(adjustment):.2f}", "source_digest": None})
    assert current == wanted
    debit = sum((D(line["debit_usd"]) for line in pack["postings"]), ZERO)
    credit = sum((D(line["credit_usd"]) for line in pack["postings"]), ZERO)
    assert debit == credit
    assert pack["totals"] == {"debit_usd": f"{debit:.2f}", "credit_usd": f"{credit:.2f}"}


def _start(collection):
    """Build real, partly applied EUR and GBP cash with nontrivial carrying cents."""
    w, case = collection
    w.set_now("2026-05-10T09:00:00Z")
    receipts, entries = {}, {}
    for code, amounts in (("EUR", ("3.03", "2.02")), ("GBP", ("1.01", "0.02"))):
        _import(w, [_row(case.accounts[code], code, "CLOSE-" + code)])
        receipt = _receipts(w, case.accounts[code])[0]["id"]
        receipts[code] = receipt
        entries[code] = _allocate(w, receipt, list(zip(case.invoices[code], amounts)), "FIRST-" + code)
    w.set_now("2026-06-02T09:00:00Z")
    return w, case, receipts, entries


def test_preview_is_deterministic_read_only_and_clock_independent(collection):
    """Preview creates no domain rows, and advancing only now cannot stale its digest."""
    w, case, receipts, entries = _start(collection)
    before = _unchanged_domain(w)
    pack = _close(w, "preview", "2026-05")
    assert _close(w, "preview", "2026-05") == pack
    assert _unchanged_domain(w) == before
    w.set_now("2026-06-20T09:00:00Z")
    assert _close(w, "preview", "2026-05") == pack
    assert _close(w, "commit", "2026-05", pack["digest"], "FIRST") == pack
    assert _get(w, "2026-05") == pack
    _assert_pack(w, pack)


@harness.cases("code", ["EUR", "GBP"])
def test_close_exposures_use_remaining_cents_and_quote_direction(collection, code):
    """Independent original-amount/carrying worksheet distinguishes booking from average."""
    w, case, receipts, entries = _start(collection)
    w.set_rate("2026-05", code, "1.1500" if code == "EUR" else "0.7000", "9.9999")
    pack = _commit(w, "2026-05")
    selected = {(row["kind"], row["id"]): row for row in pack["exposures"] if row["account_id"] == case.accounts[code]}
    invoices = case.invoices[code]
    wanted = ({("invoice", invoices[1]): ("5.05", "5.81", "5.81"),
               ("receipt", receipts[code]): ("4.94", "5.69", "5.68")} if code == "EUR" else
              {("invoice", invoices[0]): ("2.02", "2.65", "2.89"),
               ("invoice", invoices[1]): ("7.05", "10.07", "10.07"),
               ("receipt", receipts[code]): ("8.96", "12.80", "12.80")})
    assert set(selected) == set(wanted)
    for key, amounts in wanted.items():
        assert tuple(selected[key][field] for field in ("original_amount", "carrying_usd", "closing_usd")) == amounts
    _assert_pack(w, pack)


def test_correction_reversal_and_four_closes_keep_their_period_state(collection):
    """Early cents feed later inverse/revaluation pairs without rewriting signed-off periods."""
    w, case, receipts, entries = _start(collection)
    april = _commit(w, "2026-04")
    may = _commit(w, "2026-05")
    _assert_pack(w, may, april)
    w.set_now("2026-06-03T09:00:00Z")
    _call(w, "POST", f"/receipts/{receipts['EUR']}/unapply", {"allocation_ids": [entries['EUR'][0]["id"]]}, "JUNE-UNDO")
    w.set_now("2026-07-02T09:00:00Z")
    june = _commit(w, "2026-06")
    _assert_pack(w, june, may)
    expected = {("invoice", case.invoices["EUR"][0]): ("3.03", "3.65", "3.75"),
                ("invoice", case.invoices["EUR"][1]): ("5.05", "5.81", "6.25"),
                ("receipt", receipts["EUR"]): ("7.97", "9.17", "9.86")}
    actual = {(row["kind"], row["id"]): row for row in june["exposures"]}
    for key, values in expected.items():
        assert tuple(actual[key][field] for field in ("original_amount", "carrying_usd", "closing_usd")) == values
    w.set_now("2026-07-03T09:00:00Z")
    _reverse(w, receipts["GBP"], "JULY-REV", "2026-07-03T09:00:00Z")
    w.set_now("2026-08-02T09:00:00Z")
    july = _commit(w, "2026-07")
    _assert_pack(w, july, june)
    assert not any(row["kind"] == "receipt" and row["id"] == receipts["GBP"] for row in july["exposures"])
    for pack in (april, may, june, july):
        assert _get(w, pack["month"]) == pack
    # A later reversal must not erase the earlier month's unapplied receipt.
    assert any(row["kind"] == "receipt" and row["id"] == receipts["GBP"] for row in june["exposures"])


def test_stale_preview_is_atomic_and_its_key_can_be_used_after_repair(collection):
    """A rate edit between preview and commit must not consume a key or revision."""
    w, case, receipts, entries = _start(collection)
    old = _close(w, "preview", "2026-05")
    w.set_rate("2026-05", "EUR", "1.3000")
    before = _unchanged_domain(w)
    _close(w, "commit", "2026-05", old["digest"], "REUSE-AFTER-FAIL", 409)
    assert _unchanged_domain(w) == before
    fresh = _close(w, "preview", "2026-05")
    assert fresh["revision"] == 1 and fresh["digest"] != old["digest"]
    assert _close(w, "commit", "2026-05", fresh["digest"], "REUSE-AFTER-FAIL") == fresh


def test_earliest_stale_predecessor_blocks_advancing_and_reopen_cascades(collection):
    """Changing April averages must block July even when June's own source is unchanged."""
    w, case, receipts, entries = _start(collection)
    w.set_now("2026-04-10T09:00:00Z")
    unissued = w.create_account("Close unissued", "unissued@close.example", "EUR")["id"]
    w.order_and_deliver(unissued, "collections-trials", 101)
    w.set_now("2026-08-02T09:00:00Z")
    old = [_commit(w, month) for month in ("2026-04", "2026-05", "2026-06")]
    before_june = old[-1]["source_digest"]
    w.set_rate("2026-04", "EUR", "1.2034", "9.8765")
    _close(w, "preview", "2026-07", expect=409)
    assert _get(w, "2026-04") == old[0]
    result = _close(w, "reopen", "2026-04", old[0]["digest"], "REOPEN-ROOT")
    assert result == {"month": "2026-04", "invalidated": [pack["digest"] for pack in old]}
    _close(w, "preview", "2026-05", expect=409)
    rebuilt = []
    for month in ("2026-04", "2026-05", "2026-06"):
        new = _commit(w, month, "REBUILT-" + month)
        assert new["revision"] == 2
        _assert_pack(w, new, rebuilt[-1] if rebuilt else None)
        rebuilt.append(new)
    assert rebuilt[-1]["source_digest"] == before_june
    assert rebuilt[-1]["digest"] != old[-1]["digest"]
    _commit(w, "2026-07")
    for pack in old:
        assert _get(w, pack["month"], 1) == pack
        assert _close(w, "commit", pack["month"], pack["digest"], "CLOSE-" + pack["month"]) == pack
    assert _close(w, "reopen", "2026-04", old[0]["digest"], "REOPEN-ROOT") == result


def test_close_chain_and_replay_survive_var_copy_and_cli_processes(collection, tmp_path):
    """Persist immutable revisions and globally scoped keys through actual process changes."""
    w, case, receipts, entries = _start(collection)
    may = _commit(w, "2026-05")
    w.set_now("2026-07-02T09:00:00Z")
    june = w.cli_json("close", "preview", "2026-06")
    assert w.cli_json("close", "commit", "2026-06", "--digest", june["digest"], "--key", "CLI-COMMIT") == june
    shutil.copytree(w.var_dir, tmp_path / "copied-var")
    copied = harness.World(tmp_path / "copied-var")
    assert copied.cli_json("close", "show", "2026-06") == june
    result = copied.cli_json("close", "reopen", "2026-05", "--digest", may["digest"], "--key", "CLI-REOPEN")
    assert result["invalidated"] == [may["digest"], june["digest"]]
    assert copied.cli_json("close", "show", "2026-06", "--revision", "1") == june
    assert copied.cli_json("close", "commit", "2026-06", "--digest", june["digest"], "--key", "CLI-COMMIT") == june
    assert copied.cli("close", "show", "2026-06", check=False).returncode != 0
    _get(copied, "2026-06", expect=404)
    _close(copied, "preview", "2026-06", expect=409)


@harness.cases("month", [None, True, "2026-00", "2026-13", "2026-5", "2026-05-01", "2026-05T00:00:00Z"])
def test_close_rejects_malformed_month_without_domain_changes(collection, month):
    """The strict month contract rejects timestamps and coercions, reserving no state."""
    w, case = collection
    before = _unchanged_domain(w)
    _close(w, "preview", month, expect=400)
    assert _unchanged_domain(w) == before


@harness.cases("query", ["0", "-1", "abc", "1.0"])
def test_historical_revision_validation(collection, query):
    """Invalid historical selectors are malformed, rather than missing revisions."""
    w, case = collection
    _get(w, "2026-05", query, 400)


def test_closed_open_gap_and_unknown_pack_statuses(collection):
    """Completed boundaries and contiguous months control progression independently of clock age."""
    w, case, receipts, entries = _start(collection)
    _close(w, "preview", "2026-06", expect=409)
    _get(w, "2026-05", expect=404)
    may = _commit(w, "2026-05")
    w.set_now("2026-08-01T00:00:00Z")
    _close(w, "preview", "2026-05", expect=409)
    _close(w, "preview", "2026-07", expect=409)
    _get(w, "2026-05", 2, 404)
    _close(w, "reopen", "2026-05", "0" * 64, "WRONG", 409)
    assert _get(w, "2026-05") == may


def test_close_replay_namespace_conflicts_across_actions_and_months(collection):
    """The same key cannot silently become a reopen or a later month's commit."""
    w, case, receipts, entries = _start(collection)
    may = _commit(w, "2026-05", "GLOBAL")
    _close(w, "reopen", "2026-05", may["digest"], "GLOBAL", 409)
    w.set_now("2026-07-02T09:00:00Z")
    june = _close(w, "preview", "2026-06")
    _close(w, "commit", "2026-06", june["digest"], "GLOBAL", 409)
    assert _close(w, "commit", "2026-06", june["digest"], "FRESH") == june


@harness.cases("change", ["receipt", "allocation"])
def test_cash_change_after_preview_cannot_commit_the_old_snapshot(collection, change):
    """Real backdated cash changes invalidate the source, not merely a rate-table edit."""
    w, case, receipts, entries = _start(collection)
    old = _close(w, "preview", "2026-05")
    w.set_now("2026-05-20T09:00:00Z")
    if change == "receipt":
        _import(w, [_row(case.accounts["EUR"], transaction_id="LATE-FEED", amount="0.23")])
    else:
        _allocate(w, receipts["EUR"], [(case.invoices["EUR"][1], "0.01")], "LATE-ALLOCATION")
    w.set_now("2026-06-02T09:00:00Z")
    _close(w, "commit", "2026-05", old["digest"], "STALE-CASH", 409)
    new = _close(w, "preview", "2026-05")
    assert new["digest"] != old["digest"] and new["revision"] == 1
    assert _close(w, "commit", "2026-05", new["digest"], "STALE-CASH") == new


def test_close_operations_preserve_existing_books_and_operator_side_effects(collection):
    """Signing off and reopening is separate from cash, realised FX and legacy export history."""
    w, case, receipts, entries = _start(collection)
    before_events = w.events(100000)
    before_outbox = w.outbox()
    before_exports = w.get("/admin/exports")
    before_statement = _statement(w, "2026-05")
    before_invoices = [w.invoice(invoice) for code in ("EUR", "GBP") for invoice in case.invoices[code]]
    pack = _commit(w, "2026-05")
    _close(w, "reopen", "2026-05", pack["digest"], "SIDE-EFFECT-FREE")
    assert w.events(100000) == before_events
    assert w.outbox() == before_outbox
    assert w.get("/admin/exports") == before_exports
    assert _statement(w, "2026-05") == before_statement
    assert [w.invoice(invoice) for code in ("EUR", "GBP") for invoice in case.invoices[code]] == before_invoices


@harness.cases("same_key", [False, True])
def test_concurrent_cli_commits_are_serialized_and_preserve_replay(collection, same_key):
    """Two real writer processes produce one revision and linearizable replay outcomes."""
    w, case, receipts, entries = _start(collection)
    pack = _close(w, "preview", "2026-05")
    keys = ["RACE-A", "RACE-A" if same_key else "RACE-B"]
    processes = [subprocess.Popen(
        [*harness.plentiful_command(), "close", "commit", "2026-05", "--digest", pack["digest"],
         "--key", key, "--format", "json"], env=w.env(), cwd=w.var_dir,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) for key in keys]
    outputs = [process.communicate(timeout=120) for process in processes]
    succeeded = [index for index, process in enumerate(processes) if process.returncode == 0]
    assert len(succeeded) == (2 if same_key else 1), outputs
    for index in succeeded:
        assert json.loads(outputs[index][0]) == pack
    assert _get(w, "2026-05") == pack
    _get(w, "2026-05", 2, 404)
    if not same_key:
        failed_key = keys[1 - succeeded[0]]
        w.set_now("2026-07-02T09:00:00Z")
        assert _commit(w, "2026-06", failed_key)["revision"] == 1


@harness.cases("key", [None, "", " ", "X" * 256], ids=["missing", "empty", "whitespace", "too-long"])
def test_close_keys_are_required_and_bounded(collection, key):
    """Missing and malformed keys leave both the revision and candidate unchanged."""
    w, case, receipts, entries = _start(collection)
    pack = _close(w, "preview", "2026-05")
    _close(w, "commit", "2026-05", pack["digest"], key, 400)
    assert _close(w, "preview", "2026-05") == pack


def test_customer_tokens_cannot_read_or_change_closes(collection):
    """Snapshots and their mutations are operator-only, like the books they contain."""
    w, case, receipts, entries = _start(collection)
    # Use the account DTO's real API key, rather than assuming auth internals.
    account = next(row for row in w.get("/admin/accounts") if row["id"] == case.accounts["EUR"])
    headers = {"Authorization": "Bearer " + account["api_key"]}
    for method, path, body in (("GET", "/2026-05", None), ("POST", "/preview", {"month": "2026-05"}),
                               ("POST", "/commit", {"month": "2026-05", "expected_digest": "0" * 64}),
                               ("POST", "/reopen", {"month": "2026-05", "expected_digest": "0" * 64})):
        response = w.client.open("/v1/admin/closing" + path, method=method, headers=headers, json=body)
        assert response.status_code == 401
