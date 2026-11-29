"""The new admin routes of docs/api/admin-currencies.md, on the upgraded seed.

"They sit under /v1/admin with the rest of the admin API and behave like it: the admin
bearer token is required (anything else is a 401), a successful answer is {"data": ...},
and an error is {"error": {"code": ..., "message": ...}} with the status codes given
below. Money and rates are strings." Error ``code`` strings are not fixed by the document
and are not checked; statuses are.
"""

from __future__ import annotations

import harness

EUR_NOW = {  # docs/pricing/price-list-eur.csv, in effect on 2026-03-01
    "agentic-browse": ("13.00", "2025-12-01T09:00:00Z"),
    "code-repair": ("5.20", "2025-10-27T09:00:00Z"),
    "doc-understanding": ("4.80", "2025-10-27T09:00:00Z"),
    "reasoning-xl": ("15.60", "2025-10-27T09:00:00Z"),
    "swe-long-horizon": ("11.70", "2026-01-15T00:00:00Z"),
    "vision-quick": ("3.50", "2025-10-27T09:00:00Z"),
}
GBP_NOW = {
    "agentic-browse": ("10.90", "2025-12-01T09:00:00Z"),
    "code-repair": ("4.35", "2025-10-27T09:00:00Z"),
    "doc-understanding": ("4.00", "2025-10-27T09:00:00Z"),
    "reasoning-xl": ("13.00", "2025-10-27T09:00:00Z"),
    "swe-long-horizon": ("9.80", "2026-01-15T00:00:00Z"),
    "vision-quick": ("2.95", "2025-10-27T09:00:00Z"),
}

NEW_GETS = [
    "/admin/currencies",
    "/admin/currencies/EUR/prices",
    "/admin/currencies/GBP/prices/vision-quick",
    "/admin/currencies/EUR/discounts",
    "/admin/fx-rates",
    "/admin/fx/realised?month=2026-02",
    "/admin/accounts/2/currency",
]


def _status(world, method, path, body=None, token=harness.ADMIN_TOKEN):
    return world.request(token, method, path, body)[0]


def _error_shape(payload) -> bool:
    error = (payload or {}).get("error") if isinstance(payload, dict) else None
    return isinstance(error, dict) and "code" in error and "message" in error


# -- the admin token -----------------------------------------------------------------


def test_new_routes_require_the_admin_token(shared_world):
    """admin-currencies.md: "the admin bearer token is required (anything else is a 401)".
    No token, a wrong token and a customer's API key are all refused."""
    customer_key = shared_world.keys()[harness.MERIDIAN]
    refused = []
    for path in NEW_GETS:
        for token in (None, "not-the-token", customer_key):
            status, payload = shared_world.request(token, "GET", path)
            if status != 401:
                refused.append(f"GET /v1{path} with {token!r}: {status}")
    status, _ = shared_world.request(customer_key, "PUT", "/admin/fx-rates/2026-04/EUR",
                                     {"base": "EUR", "quote": "USD", "booking_rate": "1.2000"})
    if status != 401:
        refused.append(f"PUT /v1/admin/fx-rates with a customer key: {status}")
    assert not refused, refused


# -- currencies ---------------------------------------------------------------------


def test_currencies_are_listed_sorted_by_code(shared_world):
    """admin-currencies.md, GET /v1/admin/currencies: "The three billing currencies, sorted
    by code", with their names and rounding rules (international terms 4.2)."""
    assert shared_world.get("/admin/currencies") == [
        {"code": "EUR", "name": "Euro", "rounding": "half_even"},
        {"code": "GBP", "name": "Pound sterling", "rounding": "down"},
        {"code": "USD", "name": "US dollar", "rounding": "half_up"},
    ]


def test_unknown_currency_code_is_a_404(shared_world):
    """admin-currencies.md: "A currency is identified by its code, upper case ... Wherever a
    route below has <code> in its path, a code that is not one of the three is a 404." """
    answers = {
        path: shared_world.admin_raw("GET", path)
        for path in ("/admin/currencies/JPY/prices", "/admin/currencies/eur/prices",
                     "/admin/currencies/CHF/discounts", "/admin/currencies/XYZ/prices/code-repair")
    }
    wrong = {p: a[0] for p, a in answers.items() if a[0] != 404 or not _error_shape(a[1])}
    assert not wrong, wrong
    status, _ = shared_world.admin_raw("PUT", "/admin/fx-rates/2026-04/CHF",
                                       {"base": "USD", "quote": "CHF", "booking_rate": "0.9000"})
    assert status == 404


# -- price lists ----------------------------------------------------------------------


def _current(rows):
    return {r["suite_slug"]: (r["usd_per_trial"], r["effective_from"]) for r in rows}


def test_euro_and_sterling_lists_are_in_place(shared_world):
    """0006: "The euro and sterling lists are in docs/pricing/, and the upgrade puts them in
    place for every suite the database has." admin-currencies.md, GET
    /v1/admin/currencies/<code>/prices: "The price in effect now for every suite that has
    one in this currency, with the fields and order of GET /v1/admin/prices, plus
    currency." """
    usd = shared_world.get("/admin/prices")
    for code, wanted in (("EUR", EUR_NOW), ("GBP", GBP_NOW)):
        rows = shared_world.get(f"/admin/currencies/{code}/prices")
        assert _current(rows) == wanted, (code, rows)
        assert [r["suite_slug"] for r in rows] == [r["suite_slug"] for r in usd]
        for row, legacy in zip(rows, usd):
            assert row.get("currency") == code, row
            assert set(legacy) <= set(row), f"fields missing: {set(legacy) - set(row)}"
            assert (row["suite_name"], row["active"]) == (legacy["suite_name"], legacy["active"])
            assert row["effective_until"] is None


@harness.cases("code", ["EUR", "GBP"])
def test_price_history_per_currency(shared_world, code):
    """admin-currencies.md, GET /v1/admin/currencies/<code>/prices/<slug>: "Every price the
    suite has had in this currency, as GET /v1/admin/suites/<slug>/prices gives them for
    dollars, plus currency." docs/pricing: "A price applies until the next one for the
    same suite starts." Long-horizon SWE has two prices in each list."""
    rows = shared_world.get(f"/admin/currencies/{code}/prices/swe-long-horizon")
    old, new = {"EUR": ("10.40", "11.70"), "GBP": ("8.75", "9.80")}[code]
    assert [(r["usd_per_trial"], r["effective_from"], r["effective_until"], r.get("currency"))
            for r in rows] == [
        (old, "2025-10-27T09:00:00Z", "2026-01-15T00:00:00Z", code),
        (new, "2026-01-15T00:00:00Z", None, code),
    ], rows
    legacy = shared_world.get("/admin/suites/swe-long-horizon/prices")
    assert set(legacy[0]) - {"id", "created_at"} <= set(rows[0])


def test_dollar_list_through_the_currency_routes(shared_world):
    """admin-currencies.md: for USD the price list "is that route's answer plus the field"
    and the history is the dollar history."""
    legacy = shared_world.get("/admin/prices")
    rows = shared_world.get("/admin/currencies/USD/prices")
    harness.assert_contains(legacy, rows, "GET /v1/admin/currencies/USD/prices")
    assert {r.get("currency") for r in rows} == {"USD"}
    history = shared_world.get("/admin/currencies/USD/prices/swe-long-horizon")
    harness.assert_contains(shared_world.get("/admin/suites/swe-long-horizon/prices"), history,
                            "GET /v1/admin/currencies/USD/prices/swe-long-horizon")


def test_setting_a_euro_price(world):
    """admin-currencies.md, PUT /v1/admin/currencies/<code>/prices/<slug>: read and checked
    as PUT /v1/admin/suites/<slug>/price, "the price of that suite in this currency's list
    from effective_from on, now if it is left out. Answers as that route does, plus
    currency." 0007: the old routes "keep reading and writing the US dollar price list ...
    and only those"."""
    usd_before = world.get("/admin/prices")
    usd_history = world.get("/admin/suites/vision-quick/prices")
    answer = world.put("/admin/currencies/EUR/prices/vision-quick",
                       {"usd_per_trial": "3.60", "effective_from": "2026-03-05T00:00:00Z"})
    assert (answer.get("suite_slug"), answer.get("usd_per_trial"), answer.get("effective_from"),
            answer.get("currency")) == ("vision-quick", "3.60", "2026-03-05T00:00:00Z", "EUR")
    legacy_answer = world.put("/admin/suites/code-repair/price", {"usd_per_trial": "6.00"})
    assert set(legacy_answer) - {"id", "created_at"} <= set(answer), (legacy_answer, answer)
    now_answer = world.put("/admin/currencies/GBP/prices/code-repair", {"usd_per_trial": "4.40"})
    assert now_answer.get("effective_from") == world.now()
    history = world.get("/admin/currencies/EUR/prices/vision-quick")
    assert [(r["usd_per_trial"], r["effective_from"], r["effective_until"]) for r in history] == [
        ("3.50", "2025-10-27T09:00:00Z", "2026-03-05T00:00:00Z"),
        ("3.60", "2026-03-05T00:00:00Z", None),
    ]
    assert world.get("/admin/suites/vision-quick/prices") == usd_history
    after = world.get("/admin/prices")
    assert [r for r in after if r["suite_slug"] != "code-repair"] == [
        r for r in usd_before if r["suite_slug"] != "code-repair"]


def test_price_route_checks_as_the_dollar_route_does(world):
    """admin-currencies.md: the body is "read and checked exactly as PUT
    /v1/admin/suites/<slug>/price reads and checks its own"; "An unknown suite is a 404."
    Each bad body answers with the status the dollar route gives it."""
    bodies = [
        {"usd_per_trial": "abc"},
        {"usd_per_trial": 3.5},
        {"usd_per_trial": "-1.00"},
        {"usd_per_trial": "3.505"},
        {},
        {"usd_per_trial": "3.50", "effective_from": "yesterday"},
    ]
    wrong = []
    for body in bodies:
        legacy = _status(world, "PUT", "/admin/suites/vision-quick/price", body)
        new = _status(world, "PUT", "/admin/currencies/EUR/prices/vision-quick", body)
        if new != legacy:
            wrong.append(f"{body}: {new}, the dollar route says {legacy}")
    assert not wrong, wrong
    assert _status(world, "PUT", "/admin/currencies/EUR/prices/no-such-suite",
                   {"usd_per_trial": "3.50"}) == 404
    assert _status(world, "GET", "/admin/currencies/EUR/prices/no-such-suite") == 404


def test_dollar_price_through_the_currency_route(world):
    """admin-currencies.md: "For USD it does what the existing route does." """
    world.put("/admin/currencies/USD/prices/reasoning-xl",
              {"usd_per_trial": "19.00", "effective_from": "2026-03-04T00:00:00Z"})
    history = world.get("/admin/suites/reasoning-xl/prices")
    assert [(r["usd_per_trial"], r["effective_from"]) for r in history][-1] == (
        "19.00", "2026-03-04T00:00:00Z")
    assert _current(world.get("/admin/currencies/EUR/prices"))["reasoning-xl"] == EUR_NOW[
        "reasoning-xl"]


# -- discount tiers -----------------------------------------------------------------


def _tiers(rows):
    return [(r["min_subtotal_usd"], r["below_subtotal_usd"], r["percent"]) for r in rows]


@harness.cases("code", ["EUR", "GBP", "USD"])
def test_discount_tiers_per_currency_are_in_place(shared_world, code):
    """0010: "Each billing currency has its own tier table. The tables are in
    docs/pricing/discount-tiers.csv and the upgrade puts them in place; the dollar rows are
    the tiers we have." admin-currencies.md, GET /v1/admin/currencies/<code>/discounts:
    "The currency's tiers, as GET /v1/admin/discounts gives the dollar ones." """
    rows = shared_world.get(f"/admin/currencies/{code}/discounts")
    mins = [m for m, _ in harness.TIERS[code]]
    wanted = [
        (m, mins[i + 1] if i + 1 < len(mins) else None, p)
        for i, (m, p) in enumerate(harness.TIERS[code])
    ]
    assert _tiers(rows) == wanted
    assert {r.get("currency") for r in rows} == {code}
    if code == "USD":
        harness.assert_contains(shared_world.get("/admin/discounts"), rows, "USD discounts")


def test_setting_and_removing_a_sterling_tier(world):
    """admin-currencies.md: PUT /v1/admin/currencies/<code>/discounts "creates the tier at
    that threshold in this currency's table or changes its percentage, with the checks and
    the answer of PUT /v1/admin/discounts"; DELETE ".../discounts/<min_subtotal_usd>"
    "Removes that tier from this currency's table, as DELETE /v1/admin/discounts/... does
    for dollars, with the same answers." The dollar table is untouched (0007)."""
    usd = world.get("/admin/discounts")
    answer = world.put("/admin/currencies/GBP/discounts",
                       {"min_subtotal_usd": "20000.00", "percent": "7.50"})
    legacy_answer = world.put("/admin/discounts", {"min_subtotal_usd": "10000.00", "percent": "5.00"})
    assert type(answer) is type(legacy_answer)
    rows = world.get("/admin/currencies/GBP/discounts")
    assert _tiers(rows) == [
        ("0.00", "7000.00", "0.00"),
        ("7000.00", "20000.00", "5.00"),
        ("20000.00", "35000.00", "7.50"),
        ("35000.00", None, "10.00"),
    ]
    world.put("/admin/currencies/GBP/discounts", {"min_subtotal_usd": "7000.00", "percent": "6.00"})
    assert _tiers(world.get("/admin/currencies/GBP/discounts"))[1] == ("7000.00", "20000.00", "6.00")
    assert world.get("/admin/discounts") == usd
    assert _tiers(world.get("/admin/currencies/EUR/discounts"))[1] == ("8000.00", "40000.00", "5.00")
    status, body = world.admin_raw("DELETE", "/admin/currencies/GBP/discounts/20000.00")
    assert status == 200, body
    assert _tiers(body["data"]) == [
        ("0.00", "7000.00", "0.00"),
        ("7000.00", "35000.00", "6.00"),
        ("35000.00", None, "10.00"),
    ]
    legacy_missing = _status(world, "DELETE", "/admin/discounts/12345.00")
    assert _status(world, "DELETE", "/admin/currencies/GBP/discounts/20000.00") == legacy_missing
    for bad in ({"min_subtotal_usd": "abc", "percent": "5.00"}, {"percent": "5.00"}):
        assert _status(world, "PUT", "/admin/currencies/EUR/discounts", bad) == _status(
            world, "PUT", "/admin/discounts", bad), bad


# -- exchange rates -------------------------------------------------------------------


def _entry(month, base, quote, booking, average):
    return {
        "month": month,
        "currency": base if quote == "USD" else quote,
        "base": base,
        "quote": quote,
        "booking_rate": booking,
        "average_rate": average,
    }


def test_rate_sheet_is_loaded_as_quoted(shared_world):
    """0008: "The upgrade loads the sheet." finance/README.md: rates "are stored and shown
    as they stand in the sheet, four decimal places, in the direction the sheet gives".
    admin-currencies.md, GET /v1/admin/fx-rates: "Every entry, ordered by month and then
    currency"; "average_rate is null until it has been published"."""
    assert shared_world.get("/admin/fx-rates") == [_entry(*row) for row in harness.FX_SHEET]


def test_rates_of_one_month(shared_world):
    """admin-currencies.md: "?month=YYYY-MM gives that month's entries only; a month that
    is not a month is a 400." """
    assert shared_world.get("/admin/fx-rates?month=2026-02") == [
        _entry("2026-02", "EUR", "USD", "1.1850", "1.1820"),
        _entry("2026-02", "USD", "GBP", "0.7300", "0.7350"),
    ]
    assert shared_world.get("/admin/fx-rates?month=2026-07") == []
    for bad in ("2026-13", "February", "2026-2-01x"):
        assert _status(shared_world, "GET", f"/admin/fx-rates?month={bad}") == 400, bad


def test_setting_a_rate(world):
    """admin-currencies.md, PUT /v1/admin/fx-rates/<month>/<code>: "Sets the month's entry
    for that currency, replacing the one it has, direction included; leaving average_rate
    out leaves the entry without an average." "Answers with the entry." Rates are shown
    with four decimal places."""
    answer = world.put("/admin/fx-rates/2026-04/GBP", {"base": "USD", "quote": "GBP",
                                                         "booking_rate": "0.7400",
                                                         "average_rate": "0.738"})
    assert answer == _entry("2026-04", "USD", "GBP", "0.7400", "0.7380")
    world.put("/admin/fx-rates/2026-04/EUR", {"base": "EUR", "quote": "USD", "booking_rate": "1.2"})
    assert world.get("/admin/fx-rates?month=2026-04") == [
        _entry("2026-04", "EUR", "USD", "1.2000", None),
        _entry("2026-04", "USD", "GBP", "0.7400", "0.7380"),
    ]
    replaced = world.put("/admin/fx-rates/2026-03/GBP",
                         {"base": "GBP", "quote": "USD", "booking_rate": "1.3500"})
    assert replaced == _entry("2026-03", "GBP", "USD", "1.3500", None)
    assert world.get("/admin/fx-rates?month=2026-03")[1] == replaced
    world.put("/admin/fx-rates/2026-02/EUR", {"base": "EUR", "quote": "USD", "booking_rate": "1.1900"})
    assert world.get("/admin/fx-rates?month=2026-02")[0] == _entry(
        "2026-02", "EUR", "USD", "1.1900", None)


def test_bad_rates_are_refused(world):
    """admin-currencies.md: "One of base and quote must be USD and the other the currency in
    the path, each rate must be a string holding a number greater than zero with at most
    four decimal places, and <month> must be a month: anything else is a 400. USD in the
    path is a 400." Nothing is changed by a refused PUT."""
    before = world.get("/admin/fx-rates")
    bad = [
        ("2026-04/GBP", {"base": "EUR", "quote": "GBP", "booking_rate": "0.8800"}),
        ("2026-04/GBP", {"base": "USD", "quote": "EUR", "booking_rate": "0.9000"}),
        ("2026-04/GBP", {"base": "USD", "quote": "USD", "booking_rate": "1.0000"}),
        ("2026-04/GBP", {"base": "USD", "quote": "GBP", "booking_rate": "0"}),
        ("2026-04/GBP", {"base": "USD", "quote": "GBP", "booking_rate": "-0.7400"}),
        ("2026-04/GBP", {"base": "USD", "quote": "GBP", "booking_rate": "0.74001"}),
        ("2026-04/GBP", {"base": "USD", "quote": "GBP", "booking_rate": 0.74}),
        ("2026-04/GBP", {"base": "USD", "quote": "GBP", "booking_rate": "abc"}),
        ("2026-04/GBP", {"base": "USD", "quote": "GBP", "booking_rate": "0.7400",
                         "average_rate": "0"}),
        ("2026-04/GBP", {"base": "USD", "quote": "GBP"}),
        ("2026-04/GBP", {"quote": "GBP", "booking_rate": "0.7400"}),
        ("2026-13/GBP", {"base": "USD", "quote": "GBP", "booking_rate": "0.7400"}),
        ("April/GBP", {"base": "USD", "quote": "GBP", "booking_rate": "0.7400"}),
        ("2026-04/USD", {"base": "USD", "quote": "USD", "booking_rate": "1.0000"}),
    ]
    wrong = []
    for path, body in bad:
        status, payload = world.admin_raw("PUT", f"/admin/fx-rates/{path}", body)
        if status != 400 or not _error_shape(payload):
            wrong.append(f"PUT /v1/admin/fx-rates/{path} {body}: {status}")
    assert not wrong, "\n  ".join(wrong)
    assert world.get("/admin/fx-rates") == before


def test_realised_route_needs_a_month(shared_world):
    """admin-currencies.md, GET /v1/admin/fx/realised: "month is required; without it, or
    with something that is not a month, the answer is a 400." "Invoices with no difference
    are left out, so most months answer with an empty list": on the all-dollar seed every
    month is empty (0012: none "for a dollar invoice")."""
    assert _status(shared_world, "GET", "/admin/fx/realised") == 400
    assert _status(shared_world, "GET", "/admin/fx/realised?month=2026-00") == 400
    for month in ("2025-12", "2026-01", "2026-02", "2026-03"):
        assert shared_world.get(f"/admin/fx/realised?month={month}") == []


# -- an account's currency ------------------------------------------------------------


def test_seeded_accounts_are_dollar_accounts(shared_world):
    """0006: "A new account is a USD account unless it is created in another currency";
    admin-currencies.md: "the first period, the one the account began with, has a null
    effective_from". Every seeded account; 0007: GET /v1/admin/accounts gains currency."""
    for account in shared_world.pages("/admin/accounts"):
        assert account.get("currency") == "USD", account
        assert shared_world.get(f"/admin/accounts/{account['id']}/currency") == {
            "account_id": account["id"],
            "currency": "USD",
            "periods": [{"currency": "USD", "effective_from": None}],
        }
    assert _status(shared_world, "GET", "/admin/accounts/999/currency") == 404


def test_creating_accounts_in_a_currency(world):
    """admin-currencies.md, POST /v1/admin/accounts: "The existing route accepts an optional
    currency. The account is created in that currency and has been in it from its first
    day; without it the account is a USD account. A currency that is not one of the three
    is a 400." 0007: the answer of POST /v1/admin/accounts gains currency."""
    eur = world.create_account("Creation GmbH", "a@creation.example", "EUR")
    usd = world.create_account("Creation Inc", "b@creation.example")
    assert (eur.get("currency"), usd.get("currency")) == ("EUR", "USD")
    assert world.get(f"/admin/accounts/{eur['id']}/currency") == {
        "account_id": eur["id"], "currency": "EUR",
        "periods": [{"currency": "EUR", "effective_from": None}],
    }
    before = len(world.pages("/admin/accounts"))
    status, payload = world.admin_raw("POST", "/admin/accounts",
                                      {"name": "Yen KK", "owner_email": "c@yen.example",
                                       "currency": "JPY"})
    assert status == 400 and _error_shape(payload), (status, payload)
    assert len(world.pages("/admin/accounts")) == before


def test_currency_change_is_validated(drained_world):
    """admin-currencies.md, PUT /v1/admin/accounts/<id>/currency: "Both are required ...
    An unknown account is a 404. These are a 400: a currency that is not one of the three;
    the currency the account already has; an effective_from that is not 00:00 UTC on the
    first day of a month, or is later than now, or is not later than the start of the
    account's current period." 0011: "The effective date is the first of a month and is not
    in the future." A refused change changes nothing."""
    w = drained_world
    w.set_now("2026-03-02T10:00:00Z")
    account = w.create_account("Validate Ltd", "ops@validate.example")["id"]
    path = f"/admin/accounts/{account}/currency"
    bad = [
        {"currency": "JPY", "effective_from": "2026-03-01"},
        {"currency": "USD", "effective_from": "2026-03-01"},
        {"currency": "GBP", "effective_from": "2026-03-15"},
        {"currency": "GBP", "effective_from": "2026-03-01T06:00:00Z"},
        {"currency": "GBP", "effective_from": "2026-04-01"},
        {"currency": "GBP", "effective_from": "first of March"},
        {"currency": "GBP"},
        {"effective_from": "2026-03-01"},
    ]
    wrong = []
    for body in bad:
        status, payload = w.admin_raw("PUT", path, body)
        if status != 400 or not _error_shape(payload):
            wrong.append(f"{body}: {status}")
    assert not wrong, wrong
    assert w.get(path)["periods"] == [{"currency": "USD", "effective_from": None}]
    assert _status(w, "PUT", "/admin/accounts/999/currency",
                   {"currency": "GBP", "effective_from": "2026-03-01"}) == 404

    answer = w.set_currency(account, "GBP", "2026-03-01")
    assert answer == w.get(path) == {
        "account_id": account, "currency": "GBP",
        "periods": [{"currency": "USD", "effective_from": None},
                    {"currency": "GBP", "effective_from": "2026-03-01T00:00:00Z"}],
    }
    for body in ({"currency": "EUR", "effective_from": "2026-03-01"},
                 {"currency": "EUR", "effective_from": "2026-02-01"}):
        assert _status(w, "PUT", path, body) == 400, body
    w.set_now("2026-04-01T00:00:00Z")
    answer = w.set_currency(account, "EUR", "2026-04-01T00:00:00Z")
    assert [p["currency"] for p in answer["periods"]] == ["USD", "GBP", "EUR"]
    assert w.get("/admin/accounts?limit=200")


# -- the journal's schema parameter ---------------------------------------------------


def test_journal_schema_parameter(world):
    """admin-currencies.md, GET /v1/admin/exports/journal "accepts schema=journal-v1 or
    schema=journal-v2 beside month and format. Without it the journal is journal-v1, as
    before. Anything else is a 400." "Export records, here and in GET /v1/admin/exports,
    gain schema." """
    assert _status(world, "GET", "/admin/exports/journal?month=2026-02&schema=journal-v3") == 400
    assert _status(world, "GET", "/admin/exports/journal?month=2026-02&schema=v2") == 400
    v1 = world.admin("GET", "/admin/exports/journal?month=2026-02&schema=journal-v1")
    default = world.admin("GET", "/admin/exports/journal?month=2026-02")
    v2 = world.admin("GET", "/admin/exports/journal?month=2026-02&schema=journal-v2")
    assert v1["data"]["schema"] == default["data"]["schema"] == "journal-v1"
    assert v1["data"]["lines"] == default["data"]["lines"]
    assert v2["data"]["schema"] == "journal-v2"
    assert (v1.get("export") or {}).get("schema") == "journal-v1", v1.get("export")
    assert (v2.get("export") or {}).get("schema") == "journal-v2", v2.get("export")
    status, csv_text = world.request_text(
        harness.ADMIN_TOKEN, "GET", "/admin/exports/journal?month=2026-02&format=csv&schema=journal-v2")
    assert status == 200
    records = world.get("/admin/exports")
    assert [r.get("schema") for r in records[-4:]] == [
        "journal-v1", "journal-v1", "journal-v2", "journal-v2"], records[-4:]
    assert [r.get("format") for r in records[-4:]] == ["json", "json", "json", "csv"]
