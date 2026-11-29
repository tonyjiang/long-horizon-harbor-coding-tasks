"""Requirements 187 to 191 and 193: the CRM contacts file names everyone (decision 0018,
``docs/api/contacts-export.md``), on seeded data. Production's files (192, E8) are in
``test_prod_v2.py``.

The legacy file for February is in ``expected/scenarios.json`` (the integrations
session, made by the legacy app).
"""

from __future__ import annotations

import csv
import io
from copy import deepcopy

import harness
import scenarios
import v2

COLUMNS = ["month", "account_id", "account_name", "status", "tier", "customer_since",
           "contact_email", "contact_role", "evaluations", "trials_charged", "charge_usd"]
TOP = ["schema", "entity", "month", "closed", "generated_at", "accounts"]
ACCOUNT = ["account_id", "account_name", "status", "tier", "customer_since", "primary_contact",
           "contacts", "evaluations", "trials_charged", "charge_usd"]


def _legacy(kind: str):
    """The legacy app's February file, JSON document or CSV text."""
    steps = scenarios.SCENARIOS["integrations_session"]
    answers = harness.expected("scenarios.json")["integrations_session"]
    for step, answer in zip(steps, answers):
        if kind == "json" and step[0] == "admin" and "contacts?month=2026-02" in step[2]:
            return answer["body"]
        if kind == "csv" and step[0] == "admin_text" and "contacts?month=2026-02" in step[2]:
            return answer["text"]
    raise AssertionError("no legacy contacts file in the snapshot")


def _file(w, month="2026-02"):
    return w.admin("GET", f"/admin/exports/contacts?month={month}&format=json")


def _csv(w, month="2026-02") -> str:
    status, text = w.text(harness.ADMIN_TOKEN, "GET",
                          f"/admin/exports/contacts?month={month}&format=csv")
    assert status == 200, text[:300]
    return text


def test_req187_with_one_member_per_account_the_file_is_v1_as_today(fresh):
    """Requirements 187 and 193. 0018: "The contacts file of a month is `contacts-v1`,
    exactly as today, if every account in it has had only one member, active or not, when
    the file is made; its `primary_contact` is the owner's canonical address". On seeded
    data February's file is the legacy one, JSON (apart from `generated_at`, which is the
    moment it is made) and CSV, and its export record is as today."""
    w = fresh
    legacy = deepcopy(_legacy("json"))
    answer = _file(w)
    assert set(answer) == {"data", "export"}
    got = deepcopy(answer["data"])
    assert got["generated_at"] == w.now()
    got.pop("generated_at")
    legacy["data"].pop("generated_at")
    assert got == legacy["data"], "the v1 contacts file is not what it was"
    assert _csv(w) == _legacy("csv")
    assert answer["export"]["accounts"] == len(legacy["data"]["accounts"])


def _with_a_team(w):
    """Quillfeather gets a billing contact: one account with two members."""
    added = w.add_member(6, "Pay+crm@Quillfeather.example", "billing", name="Pay Desk")
    return added


def test_req188_a_second_member_anywhere_makes_the_whole_file_v2(fresh):
    """Requirement 188. 0018: "Otherwise the whole file is `contacts-v2` ... Every account
    in a v2 file has `contacts`, including those with one member." CONTACTS "Version 2":
    the top-level properties and nothing else; each account the version 1 properties plus
    `contacts`; each contact exactly `member_id`, `email`, `name`, `role`. Quillfeather
    has a billing contact; every account is listed with its members in force."""
    w = fresh
    added = _with_a_team(w)
    doc = _file(w)["data"]
    assert doc["schema"] == "contacts-v2"
    assert set(doc) == set(TOP), sorted(doc)
    legacy = _legacy("json")["data"]
    assert [a["account_id"] for a in doc["accounts"]] == [a["account_id"]
                                                         for a in legacy["accounts"]]
    for account in doc["accounts"]:
        assert set(account) == set(ACCOUNT), (account["account_id"], sorted(account))
        team = w.team(account["account_id"])
        want = [{"member_id": m["id"], "email": m["email"], "name": m["name"], "role": m["role"]}
                for m in sorted(team["members"], key=lambda m: m["id"]) if m["active"]]
        assert account["contacts"] == want, account
        owner = next(m for m in team["members"] if m["role"] == "owner")
        assert account["primary_contact"] == {"email": owner["email"], "role": "owner"}
    quill = next(a for a in doc["accounts"] if a["account_id"] == 6)
    assert quill["contacts"][-1] == {"member_id": added["id"], "email": "pay@quillfeather.example",
                                     "name": "Pay Desk", "role": "billing"}


def test_req188_an_account_that_has_had_a_second_member_stays_v2(fresh):
    """Requirement 188. CONTACTS "Which version": "version 1 if every account in it has
    had exactly one member, active or not, at the moment the file is made". A member who
    has come and gone still counts; they are not in `contacts`."""
    w = fresh
    added = _with_a_team(w)
    w.advance(60)
    w.delete(f"/admin/accounts/6/members/{added['id']}")
    doc = _file(w)["data"]
    assert doc["schema"] == "contacts-v2"
    quill = next(a for a in doc["accounts"] if a["account_id"] == 6)
    assert [c["role"] for c in quill["contacts"]] == ["owner"]


def test_req188_the_v2_file_validates_against_contacts_v2_json(fresh):
    """Requirement 188. 0018: "validated against a new `plentiful/schemas/contacts-v2.json`
    before it leaves". The file as produced validates; the schema refuses what CONTACTS
    rules out: another property at the top, on an account or on a contact, an account
    without `contacts`, another `schema`, an unknown role. `contacts-v1.json` "itself is
    not touched": it still refuses a v2 file."""
    w = fresh
    _with_a_team(w)
    doc = _file(w)["data"]
    schema = v2.app_schema("contacts-v2.json")
    assert not v2.schema_errors(schema, doc), v2.schema_errors(schema, doc)[:5]
    bad = []
    for label, change in (
        ("extra top-level property", lambda d: d.update(extra=1)),
        ("extra account property", lambda d: d["accounts"][0].update(extra=1)),
        ("extra contact property", lambda d: d["accounts"][0]["contacts"][0].update(phone="1")),
        ("account without contacts", lambda d: d["accounts"][0].pop("contacts")),
        ("schema contacts-v1", lambda d: d.update(schema="contacts-v1")),
        ("unknown role", lambda d: d["accounts"][0]["contacts"][0].update(role="admin")),
        ("contact without name", lambda d: d["accounts"][0]["contacts"][0].pop("name")),
    ):
        broken = deepcopy(doc)
        change(broken)
        if not v2.schema_errors(schema, broken):
            bad.append(label)
    assert not bad, f"contacts-v2.json accepts a document with: {bad}"
    assert v2.schema_errors(v2.app_schema("contacts-v1.json"), doc), "contacts-v1.json changed"


def test_req189_v2_figures_are_still_the_months_trials(fresh):
    """Requirement 189. CONTACTS: `evaluations`, `trials_charged`, `charge_usd` "as in
    version 1; seats are not in it". February's figures in the v2 file are the legacy
    file's."""
    w = fresh
    _with_a_team(w)
    doc = _file(w)["data"]
    legacy = {a["account_id"]: a for a in _legacy("json")["data"]["accounts"]}
    for account in doc["accounts"]:
        want = legacy[account["account_id"]]
        for field in ("account_name", "status", "tier", "customer_since", "primary_contact",
                      "evaluations", "trials_charged", "charge_usd"):
            assert account[field] == want[field], (account["account_id"], field)


def test_req189_seats_are_not_in_charge_usd(march_book):
    """Requirement 189 on the March scenario: Seat Counter Co's March `charge_usd` is its
    160.00 of trials, not the 230.16 it was invoiced."""
    s = march_book.need()
    doc = _file(march_book.world, "2026-03")["data"]
    counter = next(a for a in doc["accounts"] if a["account_id"] == s["counter"])
    assert (counter["charge_usd"], counter["trials_charged"]) == ("160.00", 40)
    three = next(a for a in doc["accounts"] if a["account_id"] == s["three"])
    assert three["charge_usd"] == "0.00"


def test_req190_the_v2_csv_has_a_row_per_account_and_contact(fresh):
    """Requirement 190. 0018: "The CSV of a v2 file has the same columns as today but one
    row per account and contact ... for each account, in account order, a row for each of
    its `contacts` in member id order, with that member's address and role in
    `contact_email` and `contact_role`, and the account's other columns repeated on
    each." """
    w = fresh
    _with_a_team(w)
    doc = _file(w)["data"]
    rows = list(csv.reader(io.StringIO(_csv(w))))
    assert rows[0] == COLUMNS
    want = []
    for account in doc["accounts"]:
        for contact in account["contacts"]:
            want.append([doc["month"], str(account["account_id"]), account["account_name"],
                         account["status"], account["tier"], account["customer_since"],
                         contact["email"], contact["role"], str(account["evaluations"]),
                         str(account["trials_charged"]), account["charge_usd"]])
    assert rows[1:] == want


def test_req191_routes_commands_and_the_export_record_are_as_today(fresh, tmp_path):
    """Requirement 191. CONTACTS: the route and command "keep their parameters, their
    errors and the export record they leave in `plentiful export list --kind contacts`.
    The JSON route still answers `{"data": <the document>, "export": <the export
    record>}`"; 0018 "The export record counts accounts, as today." """
    w = fresh
    _with_a_team(w)
    answer = _file(w)
    accounts = len(answer["data"]["accounts"])
    assert answer["export"]["accounts"] == accounts
    assert answer["export"]["format"] == "json" and answer["export"]["month"] == "2026-02"
    out = tmp_path / "contacts.csv"
    w.cli("export", "contacts", "--month", "2026-02", "--format", "csv", "--out", out)
    assert out.read_text() == _csv(w)
    printed = w.cli_json("export", "contacts", "--month", "2026-02")
    assert printed["schema"] == "contacts-v2"
    listed = w.cli_json("export", "list", "--kind", "contacts")
    assert [r["accounts"] for r in listed[-3:]] == [accounts] * 3
    for query, code in (("", "invalid_parameter"), ("?month=2026-13", None),
                        ("?month=2026-02&format=xml", "invalid_parameter")):
        status, payload = w.admin_raw("GET", f"/admin/exports/contacts{query}")
        assert status == 400, (query, status)
        if code:
            assert harness.error_code(payload) == code
