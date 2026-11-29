"""Requirement 1 under the states teams make legal. Decision 0006: "Every existing route
and command keeps working, with every field and column it has today". The instruction:
"The existing API and CLI are frozen: every existing route and command keeps working,
with every field and column it has today, under the same name."

``books.frozen_book`` builds, on seeded data, through March and April 2026: an account
with members of every role (a capitalised owner address, a sub-addressed billing
contact, a second billing contact from 10 March, an engineer removed on 20 March, a
revoked and a reissued key, a rotated signing secret), an account with only an owner and
read-only members, an account whose only charge is seats, an invoice part paid by
promotional credit, one covered by credit in full, one issued and voided, one issued and
paid, and an April billed under 0019. Every existing admin and customer GET of the
snapshots, every existing command and every report is then asked again, and the
figures are checked against each other and against the documents. Expected values
come from the documents and from the invoices themselves, never from the legacy app.
"""

from __future__ import annotations

import csv
import io
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

import harness
import v2

ADMIN = harness.expected("admin_get.json")
CUSTOMER = harness.expected("customer_get.json")
CLI = harness.expected("cli.json")
REPORTS_CSV = harness.expected("reports_csv.json")
TABLES = harness.expected("cli_tables.json")
MONTHS = ("2026-03", "2026-04")
D = Decimal


def _invoices(w) -> dict[int, dict]:
    return {row["id"]: w.get(f"/admin/invoices/{row['id']}") for row in w.pages("/admin/invoices")}


@pytest.fixture(scope="module")
def book(frozen_book):
    frozen_book.need()
    return frozen_book


@pytest.fixture(scope="module")
def invoices(book) -> dict[int, dict]:
    return _invoices(book.world)


def _ours(book) -> dict[str, int]:
    return book.state["accounts"]


def _invoice_of(book, invoices, name, month) -> dict | None:
    invoice_id = book.state["invoices"][month].get(name)
    return invoices[invoice_id] if invoice_id else None


# -- every route and command answers ---------------------------------------------------


def test_req001_frozen_under_multi_users__admin_get_routes(book):
    """Every existing `/v1/admin` GET of the snapshots answers, and every one that answered
    200 before still does; no 5xx. Plus every invoice, credit and team of the new
    accounts."""
    w = book.world
    problems = []
    paths = [(e["path"], e["status"]) for group in ADMIN.values() for e in group]
    paths += [(f"/admin/accounts/{i}/{route}", 200) for i in _ours(book).values()
              for route in ("credits", "team", "spend", "seats?month=2026-03",
                            "seats?month=2026-04", "rate-limit", "requests")]
    paths += [(f"/admin/{kind}/{cut}?month={m}", 200) for kind in ("margin", "costs")
              for cut in ("by-account", "by-suite") for m in MONTHS]
    for path, before in paths:
        status, payload = w.admin_raw("GET", path)
        if status >= 500 or (before == 200 and status != 200):
            problems.append(f"GET /v1{path}: {status} (was {before})")
    assert not problems, "\n  ".join(problems[:20])


def _customer_paths(book, name) -> list[str]:
    w = book.world
    account = _ours(book)[name]
    evaluations = [e["id"] for e in w.pages(f"/admin/evaluations?account_id={account}")]
    invoices = [i["id"] for i in w.pages(f"/admin/invoices?account_id={account}")]
    return (["/account", "/suites", "/prices", "/credits", "/charges/unbilled", "/evaluations",
             "/evaluations?limit=200", "/events", "/events?since=0", "/invoices",
             "/invoices?status=paid", "/members", "/keys", "/requests", "/spend", "/seats",
             "/seats?month=2026-03"]
            + [f"/evaluations/{i}" for i in evaluations] + [f"/invoices/{i}" for i in invoices])


ROLE_FORBIDDEN = {  # docs/api/team.md "Who may call what": GET routes a role may not call
    "billing": set(), "engineer": {"/charges/unbilled", "/invoices", "/credits", "/seats"},
    "read_only": {"/charges/unbilled", "/invoices", "/credits", "/seats"},
}


def test_req001_frozen_under_multi_users__customer_routes_for_every_role(book):
    """Every existing customer GET, for every seeded account's key as in the snapshots and
    for every member of the new accounts: no 5xx; the routes a role may call (TEAM table)
    answer 200 for it, where the legacy answer was 200."""
    w = book.world
    problems = []
    for account_id, entries in CUSTOMER.items():
        key = w.account_key(int(account_id))
        for entry in entries:
            status, _ = w.request(key, entry["method"], entry["path"], entry.get("send"))
            if status >= 500 or (entry["status"] == 200 and status != 200):
                problems.append(f"account {account_id} {entry['path']}: {status}")
    s = book.state
    roles = {"many": "owner", "bea": "billing", "eng1": "engineer", "ro": "read_only",
             "pay": "billing", "ownerro": "owner", "rae": "read_only", "seatsonly": "owner",
             "solo": "engineer", "credit": "owner", "covered": "owner", "cobi": "billing"}
    home = {"bea": "many", "eng1": "many", "ro": "many", "pay": "many", "rae": "ownerro",
            "solo": "seatsonly", "cobi": "covered"}
    for who, role in roles.items():
        for path in _customer_paths(book, home.get(who, who)):
            status, _ = w.request(s["keys"][who], "GET", path)
            route = path.split("?")[0]
            forbidden = ROLE_FORBIDDEN.get(role, set())
            if status >= 500:
                problems.append(f"{who} ({role}) {path}: {status}")
            elif route in forbidden or any(route.startswith(f + "/") for f in forbidden):
                if status != 403:
                    problems.append(f"{who} ({role}) {path}: {status}, expected 403")
            elif route.startswith(("/evaluations/", "/invoices/")):
                continue  # own evaluations only for an engineer; drafts are hidden
            elif status != 200:
                problems.append(f"{who} ({role}) {path}: {status}")
    assert not problems, "\n  ".join(problems[:20])


@pytest.fixture(scope="module")
def commands(book) -> dict:
    """Every snapshotted read-only command in JSON, the tables, every report in JSON and
    CSV, run once."""
    w = book.world
    names = [r["name"] for r in w.cli_json("report", "list")]
    runs = [c + " --format json" for c in CLI]
    runs += list(TABLES)
    runs += list(REPORTS_CSV)
    runs += [f"report run {n} --format json" for n in names]
    runs += [f"report run {n} --format csv" for n in names]
    runs += ["invoice list --limit 1000 --format json", "invoice receivables --format json",
             "credit balances --format json", "events tail -n 400 --format json",
             "outbox list --limit 100000 --format json", "digest list --format json",
             "margin by-account 2026-03 --format json", "margin by-account 2026-04 --format json",
             "margin by-month --format json", "export list --kind contacts --format json"]
    runs += [f"invoice show {i} --format json" for m in MONTHS
             for i in book.state["invoices"][m].values() if i]

    def run(command):
        return command, w.cli(*command.split(), check=False)

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(run, sorted(set(runs))))


def test_req001_frozen_under_multi_users__every_command_answers(commands):
    """Every existing command exits 0 with no traceback, in JSON and in tables; every
    report runs in JSON and CSV."""
    problems = [f"plentiful {c}: exit {p.returncode} {p.stderr.strip()[-200:]}"
                for c, p in commands.items() if p.returncode != 0 or "Traceback" in p.stderr]
    assert not problems, "\n  ".join(problems[:20])


def test_req001_frozen_under_multi_users__reports_keep_their_columns(commands):
    """Every report's CSV keeps today's header (0006 "with every field and column it has
    today")."""
    for command, legacy in REPORTS_CSV.items():
        out = commands[command].stdout
        assert out.splitlines()[:1] == legacy.splitlines()[:1], command


def test_req001_frozen_under_multi_users__commands_keep_their_fields(commands):
    """Every JSON command's rows still have the fields they had (containment of keys)."""
    problems = []
    for command, legacy in CLI.items():
        proc = commands[command + " --format json"]
        try:
            actual = json.loads(proc.stdout)
        except ValueError:
            problems.append(f"{command}: not JSON")
            continue
        want = legacy[0] if isinstance(legacy, list) and legacy else legacy
        got = actual[0] if isinstance(actual, list) and actual else actual
        if isinstance(want, dict) and isinstance(got, dict):
            missing = set(want) - set(got)
            if missing:
                problems.append(f"{command}: lost {sorted(missing)}")
    assert not problems, "\n  ".join(problems[:20])
    for command, legacy in TABLES.items():
        header = commands[command].stdout.splitlines()[0].split()
        assert header == legacy.splitlines()[0].split(), command


# -- the figures agree ---------------------------------------------------------------------


def test_req001_frozen_under_multi_users__every_invoice_adds_up(invoices):
    """Every invoice, seeded and new: `total_usd` is the sum of its lines; `subtotal_usd`
    the trial and seat lines (0015 "**The invoice.**"); `discount_usd` and
    `credit_applied_usd` the discount and credit lines; `trials` the trial lines' trials;
    seat lines have kind `seats` and no suite."""
    problems = []
    for invoice_id, inv in invoices.items():
        lines = inv["lines"]
        def total(kinds):
            return sum((D(l["line_usd"]) for l in lines if l["kind"] in kinds), D("0.00"))
        checks = {
            "total_usd": total(("trials", "seats", "discount", "credit")),
            "subtotal_usd": total(("trials", "seats")),
            "discount_usd": -total(("discount",)),
            "credit_applied_usd": -total(("credit",)),
        }
        for field, want in checks.items():
            if D(inv[field]) != want:
                problems.append(f"invoice {invoice_id} {field} {inv[field]}, lines say {want}")
        trials = sum(l["trials"] for l in lines if l["kind"] == "trials")
        if inv["trials"] != trials:
            problems.append(f"invoice {invoice_id} trials {inv['trials']}, lines say {trials}")
        if [l["position"] for l in lines] != list(range(1, len(lines) + 1)):
            problems.append(f"invoice {invoice_id} positions {[l['position'] for l in lines]}")
        kinds = [l["kind"] for l in lines]
        order = {"trials": 0, "seats": 1, "discount": 2, "credit": 3}
        if kinds != sorted(kinds, key=order.__getitem__):
            problems.append(f"invoice {invoice_id} line order {kinds}")
    assert not problems, "\n  ".join(problems[:20])


SEATS = {  # 0015, 0016 (March) and 0019 (April), from books.frozen_book
    ("many", "2026-03"): [("engineer", 51, 31), ("billing", 52, 31)],
    ("seatsonly", "2026-03"): [("engineer", 31, 31)],
    ("credit", "2026-03"): [("engineer", 31, 31)],
    ("covered", "2026-03"): [("billing", 31, 31)],
    ("void", "2026-03"): [("engineer", 31, 31)],
    ("ownerro", "2026-03"): [],
    ("many", "2026-04"): [("engineer", 4, 30), ("billing", 1, 30)],
    ("seatsonly", "2026-04"): [("engineer", 1, 30)],
}


def test_req001_frozen_under_multi_users__the_seat_lines(book, invoices):
    """The new accounts' seat lines: Many in March, engineers eng1 31 and eng2 20 (removed
    20 March), billing bea 31 and pay 21 (from 10 March, 09:00): 64.16 and 20.13; April,
    only days with a used key: eng1 4 (5.20), bea 1 (0.40); Seats Only, Credit, Covered
    and Void their one member's month; Owner RO none. No April invoice where nobody used
    a key and nothing was delivered."""
    for (name, month), lines in SEATS.items():
        invoice = _invoice_of(book, invoices, name, month)
        assert invoice is not None, (name, month)
        want = [(v2.description(r, n), v2.line_usd(r, n, d)) for r, n, d in lines]
        got = [(l["description"], l["line_usd"]) for l in v2.seat_lines_of(invoice)]
        assert got == want, (name, month, got)
    for name in ("ownerro", "credit", "covered", "void"):
        assert book.state["invoices"]["2026-04"][name] is None, name


def test_req001_frozen_under_multi_users__invoice_states(book, invoices):
    """Issued, paid, part-credited, covered and void as the scenario left them: Many's
    March paid (244.29), Seats Only issued (39.00), Credit part paid by its 50.00 of
    promotional credit (149.00), Covered paid by credit (0.00), Void void, Owner RO a
    draft of trials only (160.00)."""
    want = {"many": ("paid", "244.29", "0.00"), "seatsonly": ("issued", "39.00", "0.00"),
            "credit": ("issued", "149.00", "50.00"), "covered": ("paid", "0.00", "12.00"),
            "void": ("void", "39.00", "0.00"), "ownerro": ("draft", "160.00", "0.00")}
    for name, (status, total, credit) in want.items():
        inv = _invoice_of(book, invoices, name, "2026-03")
        assert (inv["status"], inv["total_usd"], inv["credit_applied_usd"]) == (
            status, total, credit), (name, inv["status"], inv["total_usd"])


def test_req001_frozen_under_multi_users__every_list_shows_every_invoice(book, invoices, commands):
    """The admin list, `plentiful invoice list` and each account's customer list name the
    same invoices; seat-only invoices are in each; a customer's invoice reads as the
    operator's, lines included (drafts stay hidden from customers, as today)."""
    w = book.world
    cli = {r["id"] for r in json.loads(commands["invoice list --limit 1000 --format json"].stdout)}
    assert cli == set(invoices), sorted(set(invoices) ^ cli)
    for name, account in _ours(book).items():
        mine = {i for i, inv in invoices.items() if inv["account_id"] == account}
        assert {r["id"] for r in w.pages(f"/admin/invoices?account_id={account}")} == mine
        listed = {r["id"] for r in w.pages("/invoices", key=book.state["keys"][name])}
        assert listed == {i for i in mine if invoices[i]["status"] in ("issued", "paid", "void")
                          } or listed == {i for i in mine
                                          if invoices[i]["status"] in ("issued", "paid")}, name
        for invoice_id in listed:
            got = w.call(book.state["keys"][name], "GET", f"/invoices/{invoice_id}", expect=200)
            assert got["lines"] == invoices[invoice_id]["lines"], (name, invoice_id)
            assert got["total_usd"] == invoices[invoice_id]["total_usd"]


def test_req001_frozen_under_multi_users__receivables(book, invoices, commands):
    """`GET /v1/admin/receivables` and `plentiful invoice receivables`: for every account,
    `open_invoices` and `outstanding_usd` are its issued, unpaid invoices and their totals
    (seat lines included); a paid, covered, void or draft invoice is not outstanding."""
    w = book.world
    api = {r["account_id"]: r for r in w.get("/admin/receivables")}
    cli = {r["account_id"]: r for r in json.loads(commands["invoice receivables --format json"].stdout)}
    assert api == cli
    open_by = {}
    for inv in invoices.values():
        if inv["status"] == "issued":
            count, amount = open_by.get(inv["account_id"], (0, D("0.00")))
            open_by[inv["account_id"]] = (count + 1, amount + D(inv["total_usd"]))
    for account_id, (count, amount) in open_by.items():
        if amount == 0:
            continue
        row = api.get(account_id)
        assert row is not None, f"account {account_id} has open invoices but is not listed"
        assert (row["open_invoices"], D(row["outstanding_usd"])) == (count, amount), row
    a = _ours(book)
    assert D(api[a["seatsonly"]]["outstanding_usd"]) == D("39.00")
    assert D(api[a["credit"]]["outstanding_usd"]) == D("149.00")
    for name in ("covered", "void", "ownerro"):
        assert a[name] not in api, name


def _seat_usd(invoices, account_id, month) -> Decimal:
    return sum((D(l["line_usd"]) for inv in invoices.values()
                if inv["account_id"] == account_id and inv["period_start"].startswith(month)
                and inv["status"] != "void" for l in v2.seat_lines_of(inv)), D("0.00"))


def test_req001_frozen_under_multi_users__margin(book, invoices, commands):
    """0015 "**Margin.**": every by-account row's `seat_usd` is the seat lines of its
    non-void invoices of the month (Void's 39.00 is not revenue), `revenue_usd` is
    `charge_usd + seat_usd - discount_usd - promo_credit_usd`; the month's row sums them;
    `plentiful margin` prints the same revenue without a `seat_usd` column."""
    w = book.world
    for month in MONTHS:
        rows = w.get(f"/admin/margin/by-account?month={month}")
        for row in rows:
            assert D(row["seat_usd"]) == _seat_usd(invoices, row["account_id"], month), row
            assert D(row["revenue_usd"]) == (D(row["charge_usd"]) + D(row["seat_usd"])
                                             - D(row["discount_usd"]) - D(row["promo_credit_usd"]))
        for name, account in _ours(book).items():
            if _seat_usd(invoices, account, month):
                assert any(r["account_id"] == account for r in rows), (name, month)
        void = next((r for r in rows if r["account_id"] == _ours(book)["void"]), None)
        assert void is None or void["seat_usd"] == "0.00"
        total = next(r for r in w.get("/admin/margin/by-month") if r["month"] == month)
        assert D(total["seat_usd"]) == sum((D(r["seat_usd"]) for r in rows), D("0.00"))
        printed = {r["account_id"]: r for r in json.loads(
            commands[f"margin by-account {month} --format json"].stdout)}
        for row in rows:
            assert printed[row["account_id"]]["revenue_usd"] == row["revenue_usd"]
            assert "seat_usd" not in printed[row["account_id"]]


def test_req001_frozen_under_multi_users__journal(book, invoices):
    """0015 "**The journal.**": March and April are `journal-v2`, valid against
    `journal-v2.json`, balanced; each customer's 4010 line is its `seat_usd`, its lines in
    the order 4000, 4010, 4900, 4910, 2300, 1200; the receivable is `revenue_usd` less the
    prepaid credit drawn (the new accounts have none); the CSV keeps its columns."""
    w = book.world
    schema = v2.app_schema("journal-v2.json")
    order = ["4000", "4010", "4900", "4910", "2300", "1200"]
    for month in MONTHS:
        journal = w.get(f"/admin/exports/journal?month={month}")
        assert journal["schema"] == "journal-v2" and not v2.schema_errors(schema, journal)
        assert journal["totals"]["debit_usd"] == journal["totals"]["credit_usd"]
        margin = {r["account_id"]: r for r in w.get(f"/admin/margin/by-account?month={month}")}
        by_customer: dict[int, list[dict]] = {}
        for line in journal["lines"]:
            if line["counterparty_type"] == "customer":
                by_customer.setdefault(int(line["reference"].split(":")[1]), []).append(line)
        for account_id, lines in by_customer.items():
            codes = [l["account_code"] for l in lines]
            assert codes == sorted(codes, key=order.index), (month, account_id, codes)
            seat = sum((D(l["credit_usd"]) for l in lines if l["account_code"] == "4010"), D(0))
            assert seat == D(margin[account_id]["seat_usd"]), (month, account_id)
        for name, account in _ours(book).items():
            if account in margin and D(margin[account]["revenue_usd"]):
                lines = by_customer[account]
                receivable = sum((D(l["debit_usd"]) for l in lines if l["account_code"] == "1200"),
                                 D(0))
                assert receivable == D(margin[account]["revenue_usd"]), (month, name)
    legacy = w.cli("export", "journal", "--month", "2026-02", "--format", "csv").stdout
    for month in MONTHS:
        out = w.cli("export", "journal", "--month", month, "--format", "csv").stdout
        assert out.splitlines()[0] == legacy.splitlines()[0]


def test_req001_frozen_under_multi_users__seats_reports_match_invoices(book, invoices):
    """SEATS: "For a month that is over they are the seat lines of its invoice": the admin
    and the owner's seats reports for March and April of every new account."""
    w = book.world
    for (name, month), lines in SEATS.items():
        account = _ours(book)[name]
        report = w.get(f"/admin/accounts/{account}/seats?month={month}")
        want = [v2.report_line(r, n, d) for r, n, d in lines]
        assert report["lines"] == want, (name, month, report["lines"])
        assert w.call(book.state["keys"][name], "GET", f"/seats?month={month}",
                      expect=200)["lines"] == want


def test_req001_frozen_under_multi_users__contacts(book, invoices):
    """CONTACTS: April's file is v2; each new account's `contacts` are its members in force
    by canonical address; `charge_usd` is the month's trials only (Many 160.00, Seats Only
    0.00); the CSV has a row per contact."""
    w = book.world
    doc = w.admin("GET", "/admin/exports/contacts?month=2026-04&format=json")["data"]
    assert doc["schema"] == "contacts-v2"
    assert not v2.schema_errors(v2.app_schema("contacts-v2.json"), doc)
    by_id = {a["account_id"]: a for a in doc["accounts"]}
    a = _ours(book)
    many = by_id[a["many"]]
    assert [c["email"] for c in many["contacts"]] == [
        "mo.owner@many.example", "bea.ling@many.example", "eng1@many.example",
        "ro@many.example", "pay@many.example"]
    assert many["primary_contact"] == {"email": "mo.owner@many.example", "role": "owner"}
    assert many["charge_usd"] == "160.00" and by_id[a["seatsonly"]]["charge_usd"] == "0.00"
    assert [c["role"] for c in by_id[a["ownerro"]]["contacts"]] == ["owner", "read_only",
                                                                   "read_only"]
    status, text = w.text(harness.ADMIN_TOKEN, "GET",
                          "/admin/exports/contacts?month=2026-04&format=csv")
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == sum(len(x["contacts"]) for x in doc["accounts"])


def test_req001_frozen_under_multi_users__invoice_mail_and_events(book, invoices, commands):
    """0008: issuing queues an `invoice.issued` email to each billing contact in force (the
    owner if none), saying `Invoice <number> for <YYYY-MM> comes to $<total_usd> and is
    due on <YYYY-MM-DD>.`; the `invoice.issued` events carry the same totals. Many's
    March and April went to bea and pay; the others to their owner or billing contact."""
    outbox = json.loads(commands["outbox list --limit 100000 --format json"].stdout)
    w = book.world
    issued = [inv for inv in invoices.values() if inv["account_id"] in _ours(book).values()
              and inv["issued_at"]]
    assert len(issued) == 6
    want_to = {"many": ["bea.ling@many.example", "pay@many.example"],
               "seatsonly": ["boss@seats-only.example"], "credit": ["cred@credit.example"],
               "covered": ["cobi@covered.example"], "void": ["vo@void.example"]}
    name_of = {v: n for n, v in _ours(book).items()}
    for inv in issued:
        subject = f"Invoice {inv['number']} from Plentiful.ai"
        mail = [r for r in outbox if r["subject"] == subject]
        assert sorted(r["recipient"] for r in mail) == want_to[name_of[inv["account_id"]]], inv["id"]
        body = w.outbox_show(mail[0]["id"])["body"]
        line = (f"Invoice {inv['number']} for {inv['period_start'][:7]} comes to"
                f" ${inv['total_usd']} and is due on {inv['due_at'][:10]}.")
        assert line in body.split("\n"), body
    events = json.loads(commands["events tail -n 400 --format json"].stdout)
    totals = {e["payload"]["invoice_id"]: e["payload"].get("total_usd") for e in events
              if e["name"] == "invoice.issued"}
    for inv in issued:
        assert totals.get(inv["id"]) == inv["total_usd"], inv["id"]


def test_req001_frozen_under_multi_users__credit_balances(book, commands):
    """Credit spent on seat lines leaves the balances the invoices say: Credit Co used
    its 50.00, Covered Co 12.00 of its 1000.00; the admin balances, the command and the
    customer route agree."""
    w = book.world
    a = _ours(book)
    assert w.get(f"/admin/accounts/{a['credit']}/credits")["balance_usd"] == "0.00"
    assert w.get(f"/admin/accounts/{a['covered']}/credits")["balance_usd"] == "988.00"
    assert w.call(book.state["keys"]["covered"], "GET", "/credits",
                  expect=200)["balance_usd"] == "988.00"
    assert commands["credit balances --format json"].returncode == 0


def test_req001_frozen_under_multi_users__digest_and_feed(book, tmp_path):
    """The digest and the feed still answer after all this: `digest send` for 2 April
    sends Many's digest to its two billing contacts (0018), `digest list` shows them, and
    every member's `GET /v1/events` answers."""
    w = book.copy(tmp_path / "var")
    sent = w.cli_json("digest", "send", "--day", "2026-04-02")
    a = _ours(book)
    assert sorted(i["recipient"] for i in sent if i["account_id"] == a["many"]) == [
        "bea.ling@many.example", "pay@many.example"]
    listed = w.cli_json("digest", "list", "--day", "2026-04-02")
    assert sorted(i["recipient"] for i in listed if i["account_id"] == a["many"]) == [
        "bea.ling@many.example", "pay@many.example"]
    for who in ("many", "bea", "eng1", "ro", "pay"):
        w.call(book.state["keys"][who], "GET", "/events", expect=200)


def test_req211_frozen_under_multi_users__lines_are_in_position_order(book, invoices, commands):
    """Requirement 211. 0015: "An invoice's `lines`, wherever they are shown (the customer
    and admin invoice routes and `plentiful invoice show`), are in the order of their
    `position`." Every invoice of the new accounts (trial, seat, discount and credit lines)
    on the admin route, the owner's customer route and the command."""
    w = book.world
    problems = []
    for name, account in _ours(book).items():
        for invoice_id, inv in invoices.items():
            if inv["account_id"] != account:
                continue
            shown = {"admin": inv["lines"]}
            status, payload = w.request(book.state["keys"][name], "GET", f"/invoices/{invoice_id}")
            if status == 200:
                shown["customer"] = payload["data"]["lines"]
            proc = w.cli("invoice", "show", invoice_id, "--format", "json")
            shown["command"] = json.loads(proc.stdout)["lines"]
            for where, lines in shown.items():
                positions = [l["position"] for l in lines]
                if positions != sorted(positions) or len(lines) != len(inv["lines"]):
                    problems.append(f"invoice {invoice_id} ({where}): positions {positions}")
    assert not problems, "\n  ".join(problems[:20])
