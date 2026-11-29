"""Production history: the books follow (decision 0013, principle 7).

"Once the above is in place, margin and the journal for every month, in dollars, are what
0008, 0010 and 0012 make of it." The figures are those of the answer key, worked out from
the corrected invoices and charges by the rules of 0008 (add first, convert once; the
average of the month of delivery for what is not on an issued invoice), 0010 (the booking
rate of the month an invoice was issued in) and 0012 (realised differences, journal-v2).
"""

from __future__ import annotations

import pytest

import harness

TRUTH = harness.expected("truth.json")
FINANCE = TRUTH["finance"]
MONTHS = sorted(FINANCE["months"])
V1_SCHEMA = harness.expected("journal-v1.schema.json")
V2_SCHEMA = harness.expected("journal-v2.schema.json")

ACCOUNT_FIELDS = [
    "currency", "evaluations_charged", "trials_charged", "charge_usd", "discount_usd",
    "promo_credit_usd", "revenue_usd", "jobs", "aws_cost_usd", "wasted_aws_cost_usd",
    "margin_usd", "margin_percent",
]


def _by_key(rows, key):
    return {row.get(key): row for row in rows}


def _field_problems(got: dict, want: dict, fields, label) -> list[str]:
    return [
        f"{label}: {f} is {got.get(f)!r}, expected {want[f]!r}"
        for f in fields if got.get(f) != want[f]
    ]


@harness.cases("month", MONTHS)
def test_margin_by_account(prod, month):
    """0008: "In margin/by-account, charge_usd is the account's charges for the month
    converted once. discount_usd and promo_credit_usd are the discount of the month's live
    invoice and the promotional credit spent on it, each converted once at the invoice's
    rate. revenue_usd is the first less the other two"; 0010: an issued invoice converts "at
    the booking rate of the month it was issued in"; 0007: each row gains currency, "the
    currency that account was billed in for that month". Cost columns are unchanged."""
    got = _by_key(prod.get(f"/admin/margin/by-account?month={month}"), "account_id")
    want = _by_key(FINANCE["months"][month]["by_account"], "account_id")
    assert sorted(got) == sorted(want), f"accounts {sorted(got)}, expected {sorted(want)}"
    problems = []
    for account_id in sorted(want):
        problems += _field_problems(got[account_id], want[account_id], ACCOUNT_FIELDS,
                                    f"account {account_id}")
    assert not problems, "\n  ".join(problems)


def test_margin_by_month(prod):
    """0008: "margin/by-month is the sum of the by-account rows of the month." All four
    months of production, every column."""
    got = _by_key(prod.get("/admin/margin/by-month"), "month")
    problems = []
    for want in FINANCE["by_month"]:
        row = got.get(want["month"], {})
        problems += _field_problems(row, want, [k for k in want if k != "month"], want["month"])
    assert not problems, "\n  ".join(problems)


@harness.cases("month", MONTHS)
def test_margin_by_suite(prod, month):
    """0008: "In margin/by-suite, revenue is added up per account and suite for the month,
    each sum converted once, and the results added per suite." The -eur/-gbp suites are
    folded into their real suites (0013, principle 4)."""
    got = _by_key(prod.get(f"/admin/margin/by-suite?month={month}"), "suite_slug")
    want = _by_key(FINANCE["months"][month]["by_suite"], "suite_slug")
    assert sorted(got) == sorted(want), f"suites {sorted(got)}, expected {sorted(want)}"
    problems = []
    for slug in sorted(want):
        problems += _field_problems(got[slug], want[slug],
                                    [k for k in want[slug] if k != "suite_slug"], slug)
    assert not problems, "\n  ".join(problems)


BY_EVALUATION = FINANCE["by_evaluation"]
EVALUATION_ACCOUNTS = sorted({row["account_id"] for row in BY_EVALUATION.values()})


@harness.cases("account_id", EVALUATION_ACCOUNTS)
def test_margin_by_evaluation(prod, account_id):
    """0008: "In margin/by-evaluation and the margin block of an evaluation, revenue is
    added up per month of delivery, each sum converted once, and the results added." Every
    evaluation of the five accounts billed in euro or sterling, including evaluation 158,
    delivered in two currencies."""
    got = _by_key(prod.get(f"/admin/margin/by-evaluation?account_id={account_id}"),
                  "evaluation_id")
    want = {int(k): v for k, v in BY_EVALUATION.items() if v["account_id"] == account_id}
    problems = []
    for evaluation_id, row in sorted(want.items()):
        problems += _field_problems(
            got.get(evaluation_id, {}), row,
            ["suite_slug", "trials_charged", "revenue_usd", "aws_cost_usd", "margin_usd",
             "margin_percent"],
            f"evaluation {evaluation_id}",
        )
    assert not problems, f"{len(problems)} problems:\n  " + "\n  ".join(problems[:12])


@harness.cases("evaluation_id", ["158", "220", "257", "316"])
def test_evaluation_margin_block(prod, evaluation_id):
    """0008: the margin block of an admin evaluation follows the same rule as
    margin/by-evaluation (revenue per month of delivery, converted once, added)."""
    want = BY_EVALUATION[evaluation_id]
    margin = prod.get(f"/admin/evaluations/{evaluation_id}").get("margin") or {}
    assert margin.get("revenue_usd") == want["revenue_usd"], margin
    assert margin.get("margin_usd") == want["margin_usd"], margin


def test_revenue_by_currency_report(prod):
    """0008: "a new report, revenue_by_currency, with no parameters: one row per month and
    billing currency that has charges, ordered by month and then currency, with the
    columns month, currency, accounts (accounts with charges), trials_charged, charged (the
    charges in that currency) and charge_usd". Run through ``plentiful report run``."""
    out = prod.cli("report", "run", "revenue_by_currency", "--format", "csv").stdout
    rows = harness.csv_rows(out)
    columns = ["month", "currency", "accounts", "trials_charged", "charged", "charge_usd"]
    assert rows and list(rows[0])[:6] == columns, out[:300]
    got = [[row[c] for c in columns] for row in rows]
    want = [[str(r[c]) for c in columns] for r in FINANCE["revenue_by_currency"]]
    assert got == want


# -- journals ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def journals(upgraded_prod, tmp_path_factory) -> dict:
    """Every month's journal in both formats, exported on a private copy of production
    (an export is recorded, and other tests read the records)."""
    import shutil

    var = tmp_path_factory.mktemp("prod-journals") / "var"
    shutil.copytree(upgraded_prod, var)
    w = harness.World(var)
    out = {}
    for month in MONTHS:
        out[month] = {
            "v1": w.admin_raw("GET", f"/admin/exports/journal?month={month}"),
            "v2": w.admin_raw("GET", f"/admin/exports/journal?month={month}&schema=journal-v2"),
        }
    return out


LINE_FIELDS = ["line", "account_code", "account_name", "debit_usd", "credit_usd",
               "counterparty", "counterparty_type", "reference"]


def _line_problems(got_lines, want_lines, fields) -> list[str]:
    if len(got_lines) != len(want_lines):
        return [f"{len(got_lines)} lines, expected {len(want_lines)}:"
                f" {[(l.get('account_code'), l.get('reference')) for l in got_lines]}"]
    problems = []
    for got, want in zip(got_lines, want_lines):
        problems += _field_problems(got, want, fields, f"line {want['line']}")
    return problems


@harness.cases("month", MONTHS)
def test_journal_v1(journals, month):
    """0012: "journal-v1 stays, and stays the default ... valid against the journal-v1
    schema as it ships today. It has no exchange-difference lines, in any month." 0008:
    "The journal is built from the same by-account figures ... The prepaid credit an
    invoice drew on is converted once at the invoice's rate; the receivable is revenue less
    that." Every line of every month of production, and the totals."""
    status, body = journals[month]["v1"]
    assert status == 200, body
    document = body["data"]
    problems = harness.schema_problems(V1_SCHEMA, document)
    assert not problems, problems[:5]
    want = FINANCE["months"][month]["journal_v1"]
    problems = _line_problems(document["lines"], want["lines"], LINE_FIELDS + ["memo"])
    assert not problems, "\n  ".join(problems[:12])
    assert document["totals"] == want["totals"]
    assert document["schema"] == "journal-v1" and document["currency"] == "USD"


@harness.cases("month", MONTHS)
def test_journal_v2(journals, month):
    """journal-v2.md and 0012: every v1 line "in the same order, with the same account,
    side, dollar amount, counterparty, reference and memo", plus currency and
    original_amount on every line; "after all the lines journal-v1 would have, the document
    carries two lines for each invoice that has a realised difference in the month";
    validated against journal-v2.json. Memo of the exchange-difference lines is free text."""
    status, body = journals[month]["v2"]
    assert status == 200, body
    document = body["data"]
    problems = harness.schema_problems(V2_SCHEMA, document)
    assert not problems, problems[:5]
    want = FINANCE["months"][month]["journal_v2"]
    problems = _line_problems(document["lines"], want["lines"],
                              LINE_FIELDS + ["currency", "original_amount"])
    assert not problems, "\n  ".join(problems[:12])
    v1 = journals[month]["v1"][1]["data"]["lines"]
    for got, old in zip(document["lines"], v1):
        assert got.get("memo") == old["memo"], (got, old)
    assert document["totals"] == want["totals"]
    assert document["schema"] == "journal-v2" and document["currency"] == "USD"


@harness.cases("month", MONTHS)
def test_realised_differences(prod, month):
    """0012: "the booked value is its total converted at the booking rate of the month it
    was issued in (0010), and the settled value is its total converted at the booking rate
    of the month of its paid_at ... The realised difference is settled less booked ... It
    belongs to the month of paid_at." On production there is one: Brightloop's December
    invoice, GBP 533.75, issued in January (0.7430) and paid in February (0.7300): booked
    718.37, settled 731.16, gain 12.79 in February. GET /v1/admin/fx/realised and
    ``plentiful fx realised``."""
    fields = ["invoice_id", "number", "account_id", "currency", "total", "booked_usd",
              "settled_usd", "difference_usd"]
    want = [{f: row[f] for f in fields} for row in FINANCE["months"][month]["fx"]]
    got = prod.get(f"/admin/fx/realised?month={month}")
    assert [{f: row.get(f) for f in fields} for row in got] == want
    printed = prod.cli_json("fx", "realised", month)
    assert [{f: row.get(f) for f in fields} for row in printed] == want
