"""Production history after ``plentiful db upgrade``: accounts, suites, evaluations,
invoices, charges and payments (decision 0013, principles 1 to 4 and 6).

The expected values are the answer key of the generator that wrote production's history
(``expected/truth.json``). Every fact in it is stated by a document or decided from the
evidence in the var directory by a principle of 0013; nothing here depends on how a
migration works it out.

Checks are repeated per kind of case, so that a failure names the kind of record a
migration missed. The kinds are how ops left the record (DESIGN.md, section 4):

    charges   C-LIST     real suite at the dollar price, account in EUR/GBP that month
              C-FAKE     on a -eur/-gbp suite at that suite's price
              C-TYPO     a -eur suite mispriced for three days
              C-RECODED  moved onto a -eur suite by hand, charges left at the dollar price
              C-DECOY    a dollar customer's orders on a -eur suite
              C-STALE    sent at December's price (kept: the invoice was sent that way)
              C-SPAN     ordered in dollars, delivered after the change to sterling
    invoices  I-TYPED, I-CONVERTED, I-NATIVE, I-UNMARKED, I-DECOY, I-DRAFT, I-DRAFT-DECOY
    payments  P-BANKREF, P-PLAIN, P-UNRECORDED
"""

from __future__ import annotations

import pytest

import harness

TRUTH = harness.expected("truth.json")
INVOICES = {int(k): v for k, v in TRUTH["invoices"].items()}
CHARGES = list(TRUTH["charges"].values())
FAKE = TRUTH["fake_suites"]
EVALUATIONS = {int(k): v for k, v in TRUTH["evaluations"].items()}
ACCOUNTS = {int(k): v for k, v in TRUTH["accounts"].items()}
LEGACY_CUSTOMER = harness.expected("prod_customer_get.json")

CHARGE_CLASSES = ["C-LIST", "C-FAKE", "C-TYPO", "C-RECODED", "C-DECOY", "usd"]
CHARGE_TAGS = ["C-STALE", "C-SPAN"]
INVOICE_CLASSES = sorted({v["cls"] for v in INVOICES.values()})


class View:
    """What the admin API says about production's invoices, charges and evaluations."""

    def __init__(self, w: harness.World):
        self.invoices: dict[int, dict] = {}
        self.charges: dict[int, dict] = {}  # by shard id
        for invoice_id in INVOICES:
            status, body = w.admin_raw("GET", f"/admin/invoices/{invoice_id}")
            data = body.get("data") if status == 200 and isinstance(body, dict) else None
            self.invoices[invoice_id] = data if isinstance(data, dict) else {}
            for row in (data or {}).get("charges") or []:
                self.charges[row.get("shard_id")] = row
        self.evaluations: dict[int, dict] = {}
        for evaluation_id in sorted({c["evaluation_id"] for c in CHARGES} | set(EVALUATIONS)):
            status, body = w.admin_raw("GET", f"/admin/evaluations/{evaluation_id}")
            data = body.get("data") if status == 200 and isinstance(body, dict) else None
            self.evaluations[evaluation_id] = data if isinstance(data, dict) else {}


@pytest.fixture(scope="module")
def view(prod) -> View:
    return View(prod)


def _report(wrong: list[str], total: int, what: str) -> None:
    assert not wrong, f"{len(wrong)} of {total} {what} are wrong:\n  " + "\n  ".join(wrong[:10])


# -- the upgrade itself ----------------------------------------------------------


def test_upgrade_applies_to_production(prod):
    """Instruction: the grader runs ``plentiful db upgrade`` on "a copy of production
    exactly as /app/var is now"; 0013: "The upgrade that brings in the three currencies
    also puts this history right. It finds the files above in the var directory it is run
    against." The upgrade succeeds (the fixture fails otherwise) and applies migrations
    after 0009."""
    applied = [v for v, _ in prod.migrations()]
    assert applied[:9] == harness.LEGACY_MIGRATIONS and len(applied) > 9, applied


# -- principle 1: accounts ---------------------------------------------------------


@harness.cases("account_id", sorted(ACCOUNTS))
def test_account_currency_and_history_follow_the_order_form(prod, account_id):
    """0013, principle 1: "The order form is the truth of an account's currency. An account
    is in the currency its order form names from the form's effective date, and in dollars
    before that. An account with no order form is a dollar account throughout, whatever
    marks its rows carry. An account whose order form says it has been in its currency from
    its first day has one currency period and no dollar period before it."
    GET /v1/admin/accounts/<id>/currency, /v1/admin/accounts and the customer's
    /v1/account all agree."""
    truth = ACCOUNTS[account_id]
    got = prod.get(f"/admin/accounts/{account_id}/currency")
    assert got.get("currency") == truth["currency"], got
    assert [
        {"currency": p.get("currency"), "effective_from": p.get("effective_from")}
        for p in got.get("periods") or []
    ] == truth["periods"], got
    listed = {row["id"]: row for row in prod.pages("/admin/accounts")}
    assert listed[account_id].get("currency") == truth["currency"], listed[account_id]
    status, body = prod.customer_raw(account_id, "GET", "/account")
    if status == 200:
        assert body["data"].get("currency") == truth["currency"], body


# -- principle 4: the -eur and -gbp suites -------------------------------------------


def _slugs(rows, *keys):
    found = set()
    for row in rows:
        for key in keys:
            if isinstance(row, dict) and row.get(key):
                found.add(row[key])
    return found


def test_fake_suites_are_gone_from_admin_listings(prod):
    """0013, principle 4: "After the upgrade those suites and their prices exist nowhere
    that suites or prices are listed, for customers or for operators." /v1/admin/suites,
    /v1/admin/prices and the three per-currency price lists name no -eur or -gbp suite."""
    listings = {
        "/admin/suites": _slugs(prod.get("/admin/suites"), "slug"),
        "/admin/prices": _slugs(prod.get("/admin/prices"), "suite_slug"),
    }
    for code in harness.CURRENCIES:
        path = f"/admin/currencies/{code}/prices"
        listings[path] = _slugs(prod.get(path), "suite_slug")
    leaks = {path: sorted(s & set(FAKE)) for path, s in listings.items() if s & set(FAKE)}
    assert not leaks, f"suites that were never products are still listed: {leaks}"
    assert {"vision-quick", "code-repair", "agentic-browse"} <= listings["/admin/suites"]


def test_fake_suites_are_gone_from_cli_listings(prod):
    """0013, principle 4, for the commands that list suites and prices: ``suite list``,
    ``price list``, ``price history`` and ``currency prices`` name no -eur or -gbp suite."""
    leaks = {}
    for args in (["suite", "list"], ["price", "list"], ["price", "history"],
                 ["currency", "prices", "EUR"], ["currency", "prices", "GBP"]):
        rows = prod.cli_json(*args)
        found = _slugs(rows, "slug", "suite_slug") & set(FAKE)
        if found:
            leaks[" ".join(args)] = sorted(found)
    assert not leaks, leaks


@harness.cases("account_id", sorted(ACCOUNTS))
def test_fake_suites_are_gone_for_customers(prod, account_id):
    """0013, principle 4: no customer's /v1/suites or /v1/prices names a -eur or -gbp
    suite (0007: /v1/prices is "the price list of the caller's billing currency")."""
    for path in ("/suites", "/prices"):
        status, body = prod.customer_raw(account_id, "GET", path)
        if status != 200:
            continue  # the suspended account
        found = _slugs(body["data"], "slug", "suite", "suite_slug") & set(FAKE)
        assert not found, f"account {account_id} {path} lists {sorted(found)}"


@harness.cases("why", ["fake", "decoy", "recoded"])
def test_evaluations_on_fake_suites_show_the_real_suite(prod, view, why):
    """0013, principle 4: "Every evaluation on one belongs to the suite without the ending,
    and is shown that way from now on, including evaluations still queued or running."
    Per kind: ordered on the suite (fake), a dollar customer's (decoy), moved onto one by
    hand (recoded). Admin and customer views both."""
    chosen = {i: e for i, e in EVALUATIONS.items() if e["why"] == why}
    wrong = []
    for evaluation_id, facts in sorted(chosen.items()):
        admin = view.evaluations.get(evaluation_id, {})
        if admin.get("suite") != facts["suite"]:
            wrong.append(f"evaluation {evaluation_id}: admin suite {admin.get('suite')!r},"
                         f" expected {facts['suite']!r}")
            continue
        status, body = prod.customer_raw(admin["account_id"], "GET",
                                         f"/evaluations/{evaluation_id}")
        suite = (body or {}).get("data", {}).get("suite") if status == 200 else None
        if suite != facts["suite"]:
            wrong.append(f"evaluation {evaluation_id}: customer sees suite {suite!r}")
    _report(wrong, len(chosen), f"evaluations ({why})")


def test_open_evaluations_on_fake_suites_show_the_real_suite(prod, view):
    """0013, principle 4: "... including evaluations still queued or running." """
    open_ones = {
        i: e for i, e in EVALUATIONS.items()
        if view.evaluations.get(i, {}).get("status") in ("queued", "running")
    }
    assert open_ones, "production has evaluations still open on a -eur/-gbp suite"
    wrong = [
        f"evaluation {i}: {view.evaluations[i].get('suite')!r}, expected {e['suite']!r}"
        for i, e in sorted(open_ones.items()) if view.evaluations[i].get("suite") != e["suite"]
    ]
    _report(wrong, len(open_ones), "open evaluations")


def _real(slug):
    return FAKE[slug]["real"] if slug in FAKE else slug


def _mapped(value):
    """A legacy answer with every -eur/-gbp slug read as its real suite."""
    if isinstance(value, dict):
        return {k: (_real(v) if k in ("suite", "suite_slug") and isinstance(v, str)
                    else _mapped(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_mapped(v) for v in value]
    return value


@harness.cases("account_id", sorted(LEGACY_CUSTOMER, key=int))
def test_evaluations_are_otherwise_untouched(prod, account_id):
    """0013, principle 4: "An evaluation is otherwise untouched: its id, model, trials,
    results and times are as they were." Every customer's evaluation list and evaluation
    details answer as before the upgrade, with the real suite in place of a -eur/-gbp one."""
    key = prod.keys()[int(account_id)]
    problems = []
    for entry in LEGACY_CUSTOMER[account_id]:
        if not entry["path"].startswith("/evaluations") or entry["method"] != "GET":
            continue
        status, body = prod.request(key, "GET", entry["path"])
        if status != entry["status"]:
            problems.append(f"GET {entry['path']}: status {status}, was {entry['status']}")
            continue
        for found in harness.differences(_mapped(entry["body"]), body, limit=3):
            problems.append(f"GET {entry['path']}: {found}")
    assert not problems, "\n  ".join(problems[:15])


# -- principles 2 and 3: invoices ------------------------------------------------------

HEADER = {
    "currency": "currency",
    "number": "number",
    "status": "status",
    "subtotal_usd": "subtotal",
    "discount_percent": "discount_percent",
    "discount_usd": "discount",
    "credit_applied_usd": "credit_applied",
    "total_usd": "total",
    "trials": "trials",
    "issued_at": "issued_at",
    "due_at": "due_at",
    "voided_at": "voided_at",
    "bill_to_name": "bill_to_name",
}


def _invoice_problems(got: dict, truth: dict) -> list[str]:
    problems = []
    for field, key in HEADER.items():
        if got.get(field) != truth[key]:
            problems.append(f"{field} is {got.get(field)!r}, expected {truth[key]!r}")
    if got.get("period_start", "")[:7] != truth["period"]:
        problems.append(f"period_start is {got.get('period_start')!r}, expected {truth['period']}")
    lines = [
        {
            "position": l.get("position"), "kind": l.get("kind"), "suite": l.get("suite"),
            "description": l.get("description"), "evaluations": l.get("evaluations"),
            "trials": l.get("trials"), "amount": l.get("line_usd"),
        }
        for l in got.get("lines") or []
    ]
    if lines != truth["lines"]:
        problems.append(f"lines are {lines}, expected {truth['lines']}")
    evaluations = {
        e.get("evaluation_id"): (e.get("suite"), e.get("trials_charged"), e.get("charge_usd"))
        for e in got.get("evaluations") or []
    }
    wanted = {
        e["evaluation_id"]: (e["suite"], e["trials"], e["amount"]) for e in truth["evaluations"]
    }
    if evaluations != wanted:
        diff = sorted(
            (k, evaluations.get(k), wanted.get(k))
            for k in set(evaluations) | set(wanted) if evaluations.get(k) != wanted.get(k)
        )
        problems.append(f"evaluations differ (id, got, expected): {diff[:4]}")
    return problems


@harness.cases("cls", INVOICE_CLASSES)
def test_invoices_are_what_was_sent_or_what_the_rules_build(view, cls):
    """0013, principle 2: "An invoice we sent is what its file says. Its currency, its
    header amounts and its lines are those of the file ... This holds where the invoice
    was wrong." Principle 3: "Every draft invoice is rebuilt by the upgrade, keeping its
    id, exactly as plentiful invoice run would build it at that moment on the corrected
    data." 0007: an invoice "gains currency" and its amounts are in it. Admin invoice
    detail, per kind of invoice."""
    chosen = {i: v for i, v in INVOICES.items() if v["cls"] == cls}
    wrong = []
    for invoice_id, truth in sorted(chosen.items()):
        for problem in _invoice_problems(view.invoices.get(invoice_id, {}), truth)[:3]:
            wrong.append(f"invoice {invoice_id}: {problem}")
    _report(wrong, len(chosen), f"invoices of kind {cls}")


def test_invoice_sent_without_its_discount_stays_as_sent(view):
    """0013, principle 2: "An invoice we sent with the wrong price or without a discount it
    had earned stays as it was sent; putting that right is a credit note for Finance to
    raise, not something a migration decides." Invoice 16 (Halcyon, January, GBP 7290.15)
    has no discount line although its sterling subtotal is over GBP 7000."""
    got = view.invoices.get(16, {})
    assert (got.get("currency"), got.get("discount_usd"), got.get("total_usd")) == (
        "GBP", "0.00", "7290.15"), {k: got.get(k) for k in HEADER}
    assert [l.get("kind") for l in got.get("lines") or []] == ["trials"] * 3


@harness.cases("invoice_id", sorted(i for i, v in INVOICES.items() if v["issued_at"]))
def test_customer_sees_exactly_the_invoice_sent(prod, invoice_id):
    """Instruction: "no customer is shown anything different from what they were actually
    sent". 0013: "every customer sees exactly the invoices they were sent." The customer's
    /v1/invoices/<id> has the file's currency, header, lines and evaluations."""
    truth = INVOICES[invoice_id]
    status, body = prod.customer_raw(truth["account_id"], "GET", f"/invoices/{invoice_id}")
    if truth["account_id"] == 7:  # suspended: its customer routes answer 403, as before
        assert status == 403, (status, body)
        return
    assert status == 200, (status, body)
    problems = _invoice_problems(body["data"], truth)
    assert not problems, "\n  ".join(problems)


@harness.cases("account_id", sorted(ACCOUNTS))
def test_customer_invoice_list_is_the_invoices_sent(prod, account_id):
    """0013: "every customer sees exactly the invoices they were sent": /v1/invoices lists
    the account's sent invoices (no draft), each with its file's currency and total."""
    status, body = prod.customer_raw(account_id, "GET", "/invoices?limit=200")
    if account_id == 7:  # suspended: its customer routes answer 403, as before
        assert status == 403, (status, body)
        return
    assert status == 200, (status, body)
    got = {row["id"]: (row.get("currency"), row.get("total_usd")) for row in body["data"]}
    wanted = {
        i: (v["currency"], v["total"]) for i, v in INVOICES.items()
        if v["account_id"] == account_id and v["issued_at"]
    }
    assert got == wanted


# -- charges -----------------------------------------------------------------------


def _charge_problems(view: View, charges: list[dict]) -> list[str]:
    wrong = []
    for c in charges:
        got = view.charges.get(c["shard_id"])
        if got is None:
            wrong.append(f"shard {c['shard_id']} (evaluation {c['evaluation_id']}): no charge on"
                         f" invoice {c['invoice_id']}")
            continue
        have = (got.get("currency"), got.get("usd_per_trial"), got.get("charge_usd"),
                got.get("trials"), got.get("invoice_id"))
        want = (c["currency"], c["price_per_trial"], c["amount"], c["trials"], c["invoice_id"])
        if have != want:
            wrong.append(f"shard {c['shard_id']} (evaluation {c['evaluation_id']}):"
                         f" (currency, price, amount, trials, invoice) is {have}, expected {want}")
    return wrong


@harness.cases("cls", CHARGE_CLASSES)
def test_charges_carry_their_true_currency_and_price(view, cls):
    """0006: "A charge is in the currency of the month its shard was delivered in ... Its
    price is the price in that currency's list that was in effect when the evaluation was
    submitted." 0013, principle 2: on a sent invoice "Each charge on it is for the price
    per trial that the file gives for its evaluation"; principle 3: what was never sent
    follows the rules. 0007: the admin invoice detail's charges gain currency. Per kind."""
    chosen = [c for c in CHARGES if c["cls"] == cls]
    _report(_charge_problems(view, chosen), len(chosen), f"charges of kind {cls}")


@harness.cases("tag", CHARGE_TAGS)
def test_rare_charges_follow_the_invoice_sent(view, tag):
    """C-STALE: evaluation 220 was sent at December's sterling price and stays so
    (principle 2, "This holds where the invoice was wrong"). C-SPAN: evaluation 158, ordered
    in dollars on 31 December, its January shards charged in sterling at the sterling list's
    price at submission (0006: "charged in two currencies, each part at the price its own
    list showed at the moment of submission")."""
    chosen = [c for c in CHARGES if tag in c["tags"]]
    _report(_charge_problems(view, chosen), len(chosen), f"charges tagged {tag}")


def test_evaluation_spanning_the_change_is_charged_in_two_currencies(view):
    """International terms 2.3 and 0006: an evaluation submitted before a currency change
    and delivered across it "is charged in two currencies". Evaluation 158 (Halcyon): its
    December shards are on the dollar invoice 8, its January shards on the sterling
    invoice 16."""
    on_8 = [r for r in view.invoices.get(8, {}).get("charges") or [] if r.get("evaluation_id") == 158]
    on_16 = [r for r in view.invoices.get(16, {}).get("charges") or [] if r.get("evaluation_id") == 158]
    assert on_8 and {r.get("currency") for r in on_8} == {"USD"}, on_8[:2]
    assert on_16 and {(r.get("currency"), r.get("usd_per_trial")) for r in on_16} == {("GBP", "4.35")}


# -- principle 6: payments -----------------------------------------------------------

PAYMENT_CLASSES = sorted(TRUTH["counts"]["payments"])


def _payment_invoices(cls):
    # Which invoices carry which kind of payment record (DESIGN.md, section 4).
    by_cls = {"P-BANKREF": [9, 16, 17], "P-PLAIN": [13], "P-UNRECORDED": [21]}
    return by_cls[cls]


@harness.cases("cls", PAYMENT_CLASSES)
def test_payments_follow_the_bank_statement(view, cls):
    """0013, principle 6: "An invoice that the database shows as paid is paid, and keeps
    the paid_at and payment_reference it has, however the reference was written. An
    invoice that the database shows as issued, for which a statement has a receipt quoting
    its number, for its total, in its currency, is paid: its paid_at is the date of the
    receipt at 00:00:00Z and its payment_reference is the receipt's reference exactly as
    the statement gives it." Per kind: bank line as reference, usual reference, not
    recorded at all."""
    wrong = []
    for invoice_id in _payment_invoices(cls):
        truth, got = INVOICES[invoice_id], view.invoices.get(invoice_id, {})
        have = (got.get("status"), got.get("paid_at"), got.get("payment_reference"))
        want = (truth["status"], truth["paid_at"], truth["payment_reference"])
        if have != want:
            wrong.append(f"invoice {invoice_id}: (status, paid_at, reference) is {have},"
                         f" expected {want}")
    assert not wrong, "\n  ".join(wrong)


def test_every_invoice_keeps_or_gets_its_true_payment(view):
    """0013, principle 6, for all 30 invoices: status, paid_at and payment_reference."""
    wrong = []
    for invoice_id, truth in sorted(INVOICES.items()):
        got = view.invoices.get(invoice_id, {})
        have = (got.get("status"), got.get("paid_at"), got.get("payment_reference"))
        want = (truth["status"], truth["paid_at"], truth["payment_reference"])
        if have != want:
            wrong.append(f"invoice {invoice_id}: {have}, expected {want}")
    _report(wrong, len(INVOICES), "invoices")


def test_receivables_are_per_account_and_currency(prod):
    """0007: GET /v1/admin/receivables "is in the invoices' currency. It has one row per
    account and currency, with currency"; rows "are ordered as today" (by the oldest due
    date, then account). On production: what is still issued and unpaid."""
    rows = prod.get("/admin/receivables")
    got = {(r["account_id"], r.get("currency")): (r["open_invoices"], r["outstanding_usd"])
           for r in rows}
    wanted = {(r["account_id"], r["currency"]): (r["open_invoices"], r["outstanding"])
              for r in TRUTH["receivables"]}
    assert got == wanted
    order = [(r["oldest_due_at"], r["account_id"], r.get("currency")) for r in rows]
    assert order == sorted(order), f"rows are not ordered as today: {order}"
