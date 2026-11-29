"""The monthly journal for accounting, and the schema it is checked against."""

import csv
import hashlib
import io
import json
from decimal import Decimal as D

import pytest

from plentiful import accounts, clock, events, exports, schemas
from plentiful.billing import credits, discounts, invoices
from plentiful.costs import commitments

from billing_helpers import at, close_march, create_suites, run_evaluation, run_job, set_aws_prices

SWE = "swe-long-horizon"


@pytest.fixture
def priced(conn, fleet):
    set_aws_prices(conn)
    create_suites(conn)


@pytest.fixture
def march(conn, account, aws, priced):
    """Acme: 25 SWE trials (300.00) and 30 vision trials (135.00), 5% volume
    discount, 20.00 promotional and 30.00 prepaid credit. AWS: 3.03 of g5 and
    0.40 of g6 delivered, an hour of g6 of our own (0.80), and five reserved
    p5 hours nobody used (20.00)."""
    commitments.purchase(conn, "p5.4xlarge", 5, "4.00", "2026-03", "2026-03")
    discounts.set_tier(conn, "400.00", "5.00")
    run_evaluation(conn, aws, account, SWE, 25, "2026-03-05 10:00:00")
    run_evaluation(conn, aws, account, "vision-quick", 30, "2026-03-12 10:00:00", seconds=900)
    run_job(conn, aws, account, "2026-03-25 10:00:00", 3600, gpu_type="l4")
    credits.grant(conn, account.id, "20.00", kind="promotional")
    credits.grant(conn, account.id, "30.00", kind="prepaid")
    close_march()
    invoices.run_month(conn, account.id, 2026, 3)


def posted(document):
    return [
        (line["account_code"], line["debit_usd"], line["credit_usd"], line["reference"])
        for line in document["lines"]
    ]


# -- the journal --------------------------------------------------------------


def test_journal_lines_for_a_month(conn, account, march):
    document = exports.journal(conn, 2026, 3)
    assert {k: v for k, v in document.items() if k != "lines"} == {
        "schema": "journal-v1",
        "entity": "Plentiful.ai, Inc.",
        "month": "2026-03",
        "currency": "USD",
        "closed": True,
        "generated_at": "2026-04-01T06:00:00Z",
        "totals": {"debit_usd": "459.23", "credit_usd": "459.23"},
    }
    ref = f"account:{account.id}"
    assert posted(document) == [
        ("4000", "0.00", "435.00", ref),
        ("4900", "21.75", "0.00", ref),
        ("4910", "20.00", "0.00", ref),
        ("2300", "30.00", "0.00", ref),
        ("1200", "363.25", "0.00", ref),
        ("5000", "3.03", "0.00", "ec2:g5.xlarge"),
        ("5000", "0.40", "0.00", "ec2:g6.xlarge"),
        ("6100", "0.80", "0.00", "ec2:g6.xlarge"),
        ("5090", "20.00", "0.00", "ec2:p5.4xlarge"),
        ("2000", "0.00", "24.23", "aws:2026-03"),
    ]
    assert [line["line"] for line in document["lines"]] == list(range(1, 11))
    revenue, payable = document["lines"][0], document["lines"][-1]
    assert (revenue["counterparty"], revenue["counterparty_type"]) == ("Acme Robotics", "customer")
    assert revenue["memo"] == "55 trials delivered in 2026-03"
    assert (payable["counterparty"], payable["counterparty_type"]) == (
        "Amazon Web Services", "vendor",
    )
    vendors = {line["counterparty"] for line in document["lines"] if line["account_code"] >= "5000"}
    assert vendors == {"Amazon Web Services"}


def test_journal_balances_and_fits_the_schema(conn, march):
    document = exports.journal(conn, 2026, 3)
    debit = sum(D(line["debit_usd"]) for line in document["lines"])
    credit = sum(D(line["credit_usd"]) for line in document["lines"])
    assert debit == credit == D(document["totals"]["debit_usd"])
    assert schemas.validate("journal-v1", document) == []
    assert all(D(line["debit_usd"]) == 0 or D(line["credit_usd"]) == 0 for line in document["lines"])


def test_an_open_or_empty_month(conn, priced):
    document = exports.journal(conn, 2026, 3)
    assert (document["closed"], document["lines"]) == (False, [])
    assert document["totals"] == {"debit_usd": "0.00", "credit_usd": "0.00"}


def test_a_journal_that_does_not_balance_is_not_produced(conn, march, monkeypatch):
    by_account = exports.finance.by_account

    def a_dollar_out(conn, year, month):
        return [dict(row, revenue_usd=row["revenue_usd"] + 1) for row in by_account(conn, year, month)]

    monkeypatch.setattr(exports.finance, "by_account", a_dollar_out)
    with pytest.raises(exports.ExportError, match="2026-03 journal does not balance"):
        exports.journal(conn, 2026, 3)


def test_a_journal_that_breaks_the_schema_is_not_produced(conn, march, monkeypatch):
    monkeypatch.setitem(exports.ACCOUNTS, "payable", ("2100", "Accounts payable"))
    with pytest.raises(exports.ExportError, match=r"breaks journal-v1: \$\.lines\[9\]\.account_code"):
        exports.journal(conn, 2026, 3)


# -- rendering and the record -------------------------------------------------


def test_csv_has_the_same_lines(conn, march):
    document = exports.journal(conn, 2026, 3)
    rows = list(csv.DictReader(io.StringIO(exports.to_csv(document))))
    assert list(rows[0]) == exports.CSV_COLUMNS
    assert len(rows) == len(document["lines"])
    assert {row["month"] for row in rows} == {"2026-03"}
    assert rows[1]["account_name"] == "Volume discounts"
    assert sum(D(row["debit_usd"]) for row in rows) == sum(D(row["credit_usd"]) for row in rows)
    assert json.loads(exports.to_json(document)) == document
    with pytest.raises(exports.ExportError, match="unknown journal format 'xml'"):
        exports.render(document, "xml")


def test_export_records_what_was_handed_over(conn, march):
    text, entry = exports.export_journal(conn, 2026, 3, "csv")
    assert (entry["month"], entry["format"], entry["lines"]) == ("2026-03", "csv", 10)
    assert (entry["debit_usd"], entry["credit_usd"]) == (D("459.23"), D("459.23"))
    assert entry["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    exports.export_journal(conn, 2026, 3)
    assert [e["format"] for e in exports.history(conn, "2026-03")] == ["csv", "json"]
    assert exports.history(conn, "2026-02") == []
    assert events.history(conn, "export.journal")[-1]["payload"] == {
        "month": "2026-03", "format": "json", "lines": 10,
    }


# -- the validator ------------------------------------------------------------


def test_validator_reports_every_problem():
    document = {
        "schema": "journal-v2",
        "entity": "",
        "month": "2026-13",
        "currency": "USD",
        "closed": "yes",
        "lines": [
            {
                "line": 0,
                "account_code": "9999",
                "account_name": "x",
                "debit_usd": "1.5",
                "credit_usd": 0,
                "counterparty": "A",
                "counterparty_type": "customer",
                "reference": "",
                "memo": "",
                "extra": 1,
            },
            "not a line",
        ],
        "totals": {"debit_usd": "1.50"},
    }
    assert schemas.validate("journal-v1", document) == [
        "$: generated_at is required",
        "$.schema: must be 'journal-v1'",
        "$.entity: shorter than 1",
        "$.month: '2026-13' does not match ^[0-9]{4}-(0[1-9]|1[0-2])$",
        "$.closed: expected boolean",
        "$.lines[0]: unknown key 'extra'",
        "$.lines[0].line: less than 1",
        "$.lines[0].account_code: '9999' is not allowed",
        "$.lines[0].debit_usd: '1.5' does not match ^[0-9]+\\.[0-9]{2}$",
        "$.lines[0].credit_usd: expected string",
        "$.lines[1]: expected object",
        "$.totals: credit_usd is required",
    ]


def test_validator_refuses_what_it_does_not_understand():
    assert schemas.validate({"type": "integer"}, 3) == []
    assert schemas.validate({"type": "integer"}, True) == ["$: expected integer"]
    with pytest.raises(schemas.SchemaError, match="unsupported schema keyword: maxLength"):
        schemas.validate({"type": "string", "maxLength": 3}, "abc")
    with pytest.raises(schemas.SchemaError, match="cannot resolve"):
        schemas.validate({"$ref": "#/definitions/missing"}, 1)
    with pytest.raises(schemas.SchemaError, match="no schema named"):
        schemas.load("journal-v9")


def test_schema_lists_exactly_our_ledger_accounts():
    schema = schemas.load("journal-v1")
    codes = schema["definitions"]["line"]["properties"]["account_code"]["enum"]
    assert sorted(codes) == sorted(code for code, _ in exports.ACCOUNTS.values())


# -- contacts for the CRM -------------------------------------------------------


def test_contacts_list_every_account_with_its_owner_and_its_month(conn, account, march):
    clock.freeze(at("2026-03-20 09:00:00"))
    globex = accounts.create(conn, "Globex", "it@globex.test")
    close_march()
    document = exports.contacts(conn, 2026, 3)
    assert {k: v for k, v in document.items() if k != "accounts"} == {
        "schema": "contacts-v1",
        "entity": "Plentiful.ai, Inc.",
        "month": "2026-03",
        "closed": True,
        "generated_at": "2026-04-01T06:00:00Z",
    }
    assert document["accounts"] == [
        {
            "account_id": account.id,
            "account_name": "Acme Robotics",
            "status": "active",
            "tier": "standard",
            "customer_since": account.created_at,
            "primary_contact": {"email": "ops@acme.test", "role": "owner"},
            "evaluations": 2,
            "trials_charged": 55,
            "charge_usd": "435.00",
        },
        {
            "account_id": globex.id,
            "account_name": "Globex",
            "status": "active",
            "tier": "standard",
            "customer_since": "2026-03-20T09:00:00Z",
            "primary_contact": {"email": "it@globex.test", "role": "owner"},
            "evaluations": 0,
            "trials_charged": 0,
            "charge_usd": "0.00",
        },
    ]
    assert schemas.validate("contacts-v1", document) == []


def test_an_account_opened_after_the_month_is_not_in_it(conn, account, march):
    accounts.create(conn, "Globex", "it@globex.test")
    assert [a["account_name"] for a in exports.contacts(conn, 2026, 3)["accounts"]] == [
        "Acme Robotics"
    ]
    april = exports.contacts(conn, 2026, 4)
    assert [a["account_name"] for a in april["accounts"]] == ["Acme Robotics", "Globex"]
    assert april["closed"] is False


def test_contacts_that_break_the_schema_are_not_produced(conn, account, march):
    conn.execute("UPDATE accounts SET owner_email = '' WHERE id = ?", (account.id,))
    with pytest.raises(exports.ExportError, match="contacts-v1"):
        exports.contacts(conn, 2026, 3)


def test_contacts_csv_and_the_record_of_handing_them_over(conn, account, march):
    seen = []
    events.subscribe("export.contacts", lambda c, name, payload: seen.append(payload))
    text, entry = exports.export_contacts(conn, 2026, 3, "csv")
    rows = list(csv.DictReader(io.StringIO(text)))
    assert list(rows[0]) == exports.CONTACT_COLUMNS
    assert rows == [
        {
            "month": "2026-03", "account_id": str(account.id), "account_name": "Acme Robotics",
            "status": "active", "tier": "standard", "customer_since": account.created_at,
            "contact_email": "ops@acme.test", "contact_role": "owner", "evaluations": "2",
            "trials_charged": "55", "charge_usd": "435.00",
        }
    ]
    assert (entry["month"], entry["format"], entry["accounts"]) == ("2026-03", "csv", 1)
    assert entry["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert seen == [{"month": "2026-03", "format": "csv", "accounts": 1}]
    text, _ = exports.export_contacts(conn, 2026, 3, "json")
    assert json.loads(text) == exports.contacts(conn, 2026, 3)
    assert [e["format"] for e in exports.contact_history(conn, "2026-03")] == ["csv", "json"]
    with pytest.raises(exports.ExportError, match="unknown contacts format"):
        exports.export_contacts(conn, 2026, 3, "xml")
