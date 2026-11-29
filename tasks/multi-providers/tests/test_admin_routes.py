"""``docs/api/admin-providers.md``: /v1/admin/providers, per-provider quota and prices,
and /v1/admin/costs/by-provider: shapes, sorting, authentication and errors. (The
commitment figures of by-provider rows, which admin-finance.md adds, are in
test_commitments.py.)"""

from __future__ import annotations

from decimal import Decimal

import harness

ADMIN = harness.expected("admin_get.json")
HISTORY_MONTHS = ["2025-11", "2025-12", "2026-01", "2026-02"]


def _gpu(gpu_type, sku, quota, in_use, price):
    return {
        "gpu_type": gpu_type,
        "sku": sku,
        "quota": quota,
        "in_use": in_use,
        "available": quota - in_use,
        "usd_per_hour": price,
    }


SEEDED_PROVIDERS = [
    {
        "slug": "aws",
        "gpu_types": [
            _gpu("a10g", "g5.xlarge", 12, 12, "1.0060"),
            _gpu("h100", "p5.4xlarge", 6, 6, "6.1920"),
            _gpu("l4", "g6.xlarge", 8, 8, "0.8048"),
        ],
    },
    {
        "slug": "baseten",
        "gpu_types": [_gpu("a10g", "A10Gx1", 0, 0, None), _gpu("h100", "H100x1", 0, 0, None)],
    },
    {
        "slug": "fireworks",
        "gpu_types": [
            _gpu("h100", "NVIDIA_H100_80GB", 0, 0, None),
            _gpu("l4", "NVIDIA_L4_24GB", 0, 0, None),
        ],
    },
]


def _error(world, method, path, body, status):
    got, payload = world.admin_raw(method, path, body)
    assert got == status, f"{method} /v1{path} {body} answered {got}, expected {status}: {payload}"
    error = (payload or {}).get("error")
    assert isinstance(error, dict) and error.get("code") and error.get("message"), (
        f"{method} /v1{path} did not use the error envelope: {payload}"
    )


def test_providers_list_right_after_upgrade(world):
    """GET /v1/admin/providers: one entry per provider sorted by slug; gpu_types sorted by
    GPU type with sku, quota, in_use, available, usd_per_hour. "All quota that exists today
    is AWS quota"; AWS prices are its current per-instance-hour prices, four decimals;
    providers without a price show null."""
    data = world.get("/admin/providers")
    harness.assert_contains(SEEDED_PROVIDERS, data, "GET /v1/admin/providers")
    for entry in data:
        assert isinstance(entry.get("name"), str) and entry["name"], f"{entry['slug']} has no name"


def test_new_routes_need_the_admin_token(world):
    """admin-providers.md: "the admin bearer token is required (anything else is a 401)";
    admin-finance.md: "Everything here needs the admin bearer token." No token, a wrong
    token or a customer's API key is a 401 on every new route."""
    calls = [
        ("GET", "/admin/providers", None),
        ("PUT", "/admin/providers/baseten/quota/a10g", {"quota": 1}),
        ("PUT", "/admin/providers/baseten/prices/a10g", {"usd_per_hour": "1.0000"}),
        ("GET", "/admin/costs/by-provider?month=2026-02", None),
        ("GET", "/admin/providers/fireworks/minimum-spend", None),
        ("PUT", "/admin/providers/fireworks/minimum-spend/2026-03", {"minimum_usd": "1.00"}),
        ("GET", "/admin/providers/baseten/budgets", None),
        ("PUT", "/admin/providers/baseten/budgets/2026-03", {"budget_usd": "1.00"}),
        ("GET", "/admin/sites/health", None),
    ]
    customer_key = world.keys()[harness.MERIDIAN]
    for method, path, body in calls:
        for token in (None, "not-the-token", customer_key):
            status, payload = world.request(token, method, path, body)
            assert status == 401, f"{method} /v1{path} with token {token!r} answered {status}"
            assert "error" in (payload or {})
    assert world.providers()["baseten"]["a10g"]["quota"] == 0
    assert world.get("/admin/providers/fireworks/minimum-spend") == []
    assert world.get("/admin/providers/baseten/budgets") == []


def test_set_provider_quota_answers_with_that_providers_entry(world):
    """PUT /v1/admin/providers/<slug>/quota/<gpu_type> sets that provider's quota only and
    "answers with that provider's entry from the list above"."""
    entry = world.set_quota("baseten", "a10g", 5)
    wanted = {
        "slug": "baseten",
        "gpu_types": [_gpu("a10g", "A10Gx1", 5, 0, None), _gpu("h100", "H100x1", 0, 0, None)],
    }
    harness.assert_contains(wanted, entry, "the PUT answer")
    listed = world.get("/admin/providers")
    harness.assert_contains([SEEDED_PROVIDERS[0], wanted, SEEDED_PROVIDERS[2]], listed, "the list")
    assert next(e for e in listed if e["slug"] == "baseten") == entry

    entry = world.set_quota("fireworks", "l4", 3)
    assert [g["quota"] for g in entry["gpu_types"]] == [0, 3]
    entry = world.set_quota("aws", "h100", 9)
    assert entry["slug"] == "aws"
    assert {g["gpu_type"]: g["quota"] for g in entry["gpu_types"]} == {"a10g": 12, "h100": 9, "l4": 8}


@harness.cases(
    "path, body, status",
    [
        ("/admin/providers/coreweave/quota/a10g", {"quota": 1}, 404),
        ("/admin/providers/baseten/quota/l4", {"quota": 1}, 400),
        ("/admin/providers/fireworks/quota/a10g", {"quota": 1}, 400),
        ("/admin/providers/baseten/quota/t4", {"quota": 1}, 400),
        ("/admin/providers/baseten/quota/a10g", {"quota": -1}, 400),
        ("/admin/providers/baseten/quota/a10g", {"quota": "4"}, 400),
        ("/admin/providers/baseten/quota/a10g", {}, 400),
        ("/admin/providers/aws/quota/a10g", {"quota": 11}, 409),
    ],
    ids=[
        "unknown-provider-404",
        "baseten-has-no-l4-400",
        "fireworks-has-no-a10g-400",
        "unknown-gpu-type-400",
        "negative-400",
        "not-an-integer-400",
        "missing-400",
        "below-in-use-409",
    ],
)
def test_set_provider_quota_errors(world, path, body, status):
    """"Unknown provider is a 404; a GPU type the provider does not offer is a 400", and
    quota keeps "the checks quota has today": a JSON integer is required (400), it cannot
    be negative (400), and it cannot go below what is in use (409; AWS runs 12 a10g)."""
    _error(world, "PUT", path, body, status)
    harness.assert_contains(SEEDED_PROVIDERS, world.get("/admin/providers"), "the list afterwards")


def test_quota_can_drop_to_exactly_what_is_in_use(world):
    """Quota checks as today: a quota equal to in_use is accepted."""
    entry = world.set_quota("aws", "a10g", 12)
    assert entry["gpu_types"][0]["quota"] == 12 and entry["gpu_types"][0]["available"] == 0


def test_set_price_shows_as_current_price(world):
    """PUT /v1/admin/providers/<slug>/prices/<gpu_type> records a per-GPU-hour price for
    Baseten or Fireworks and answers with that provider's entry; usd_per_hour is "a
    four-decimal string"."""
    entry = world.set_price("baseten", "a10g", "1.2000")
    assert entry["slug"] == "baseten"
    assert {g["gpu_type"]: g["usd_per_hour"] for g in entry["gpu_types"]} == {
        "a10g": "1.2000",
        "h100": None,
    }
    entry = world.set_price("fireworks", "l4", "0.4550")
    assert {g["gpu_type"]: g["usd_per_hour"] for g in entry["gpu_types"]} == {
        "h100": None,
        "l4": "0.4550",
    }
    listed = world.providers()
    assert listed["baseten"]["a10g"]["usd_per_hour"] == "1.2000"
    assert listed["fireworks"]["l4"]["usd_per_hour"] == "0.4550"
    assert listed["aws"]["a10g"]["usd_per_hour"] == "1.0060"


def test_set_price_errors(world):
    """"For aws this is a 400; AWS prices go through the existing route." An unknown
    provider is a 404, as for quota."""
    _error(world, "PUT", "/admin/providers/aws/prices/a10g", {"usd_per_hour": "1.2000"}, 400)
    _error(world, "PUT", "/admin/providers/coreweave/prices/a10g", {"usd_per_hour": "1.2000"}, 404)
    assert world.providers()["aws"]["a10g"]["usd_per_hour"] == "1.0060"


def test_other_providers_prices_leave_the_aws_price_sheet_alone(world):
    """"AWS-only by nature, and unchanged: /v1/admin/aws-prices, plentiful aws-price".
    Baseten and Fireworks prices do not appear there or disturb it."""
    world.set_price("baseten", "a10g", "1.2000")
    world.set_price("baseten", "h100", "5.0000", "2025-10-01T00:00:00Z")
    world.set_price("fireworks", "h100", "4.0000")
    world.set_price("fireworks", "l4", "0.5000", "2026-01-01T00:00:00Z")
    for entry in harness.expected("admin_get.json")["aws_prices"]:
        status, body = world.admin_raw("GET", entry["path"])
        assert status == entry["status"], entry["path"]
        if status == 200:
            assert len(body["data"]) == len(entry["body"]["data"]), (
                f"GET /v1{entry['path']} lists {len(body['data'])} prices,"
                f" was {len(entry['body']['data'])}: {body['data']}"
            )
        harness.assert_contains(entry["body"], body, f"GET /v1{entry['path']}")
    cli = harness.expected("cli.json")
    for command in ("aws-price list", "aws-price history"):
        harness.assert_contains(
            cli[command], world.cli_json(*command.split()), f"plentiful {command}"
        )
    _error(world, "PUT", "/admin/aws-prices/A10Gx1", {"usd_per_hour": "1.0000"}, 400)


def test_price_effective_from_decides_the_current_price(world):
    """Prices carry "an effective_from exactly like AWS prices": the current price is the
    one with the latest effective_from that is not in the future."""
    world.set_price("baseten", "a10g", "9.0000", "2026-03-05T00:00:00Z")
    assert world.providers()["baseten"]["a10g"]["usd_per_hour"] is None, (
        "a price that starts in the future is not in effect yet"
    )
    world.set_price("baseten", "a10g", "1.0000")  # from now, 2026-03-01
    world.set_price("baseten", "a10g", "3.0000", "2026-01-01T00:00:00Z")
    assert world.providers()["baseten"]["a10g"]["usd_per_hour"] == "1.0000"
    world.set_now("2026-03-04T23:59:59Z")
    assert world.providers()["baseten"]["a10g"]["usd_per_hour"] == "1.0000"
    world.set_now("2026-03-05T00:00:00Z")
    assert world.providers()["baseten"]["a10g"]["usd_per_hour"] == "9.0000"


@harness.cases("month", HISTORY_MONTHS)
def test_costs_by_provider_history_is_all_aws(world, month):
    """admin-providers.md: "Like GET /v1/admin/costs/by-instance-type, but with one row
    per provider instead of one per instance type, keyed provider"; admin-finance.md:
    "each row also has aws_reserved_seconds and unused_commitment_usd, the provider's
    own". 0012: "Every commitment in the database today is AWS's." So each seeded month
    has one row, aws, equal to that month's by-instance-type rows added up, the EC2
    reservation's figures included."""
    by_type = next(
        e["body"]["data"]
        for e in ADMIN["costs"]
        if e["path"] == f"/admin/costs/by-instance-type?month={month}"
    )
    rows = world.get(f"/admin/costs/by-provider?month={month}")
    assert [row.get("provider") for row in rows] == ["aws"], rows
    row = rows[0]
    for key in ("jobs", "wasted_jobs", "aws_instance_seconds", "aws_reserved_seconds"):
        assert row[key] == sum(r[key] for r in by_type), key
    for key in (
        "aws_cost_usd",
        "delivered_aws_cost_usd",
        "wasted_aws_cost_usd",
        "overhead_aws_cost_usd",
        "unused_commitment_usd",
    ):
        assert isinstance(row[key], str), f"{key} must be a money string, got {row[key]!r}"
        assert Decimal(row[key]) == sum(Decimal(r[key]) for r in by_type), key


def test_costs_by_provider_needs_a_month_and_omits_idle_providers(world):
    """admin-providers.md: "a month in which nothing ran and no commitment went unused
    answers with an empty list. month is required ... without it, or with something
    that is not a month, the answer is a 400."""
    _error(world, "GET", "/admin/costs/by-provider", None, 400)
    _error(world, "GET", "/admin/costs/by-provider?month=March", None, 400)
    assert world.get("/admin/costs/by-provider?month=2025-09") == []
