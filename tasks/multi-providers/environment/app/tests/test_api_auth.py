import pytest

from plentiful import accounts
from plentiful.api import routes

from api_support import ADMIN, auth, client, error_code, other  # noqa: F401


def test_account_route_returns_the_callers_account(client, account):
    response = client.get("/v1/account", headers=auth(account))
    assert response.status_code == 200
    data = response.get_json()["data"]
    assert data["name"] == "Acme Robotics"
    assert data["owner_email"] == "ops@acme.test"
    assert "api_key" not in data


def test_missing_authorization_header_is_401(client, account):
    response = client.get("/v1/account")
    assert response.status_code == 401
    assert error_code(response) == "unauthorized"


@pytest.mark.parametrize("header", ["Basic abc", "Bearer", "Bearer   ", "pk_live_nope"])
def test_malformed_authorization_header_is_401(client, account, header):
    response = client.get("/v1/account", headers={"Authorization": header})
    assert response.status_code == 401


def test_unknown_api_key_is_401(client, account):
    response = client.get("/v1/account", headers={"Authorization": "Bearer pk_live_nope"})
    assert response.status_code == 401
    assert response.get_json()["error"]["message"] == "unknown API key"


def test_suspended_account_is_403_everywhere(client, conn, account, fleet):
    accounts.set_status(conn, account.id, "suspended")
    for method, path in [
        ("GET", "/v1/account"),
        ("GET", "/v1/suites"),
        ("GET", "/v1/evaluations"),
        ("POST", "/v1/evaluations"),
        ("GET", "/v1/events"),
    ]:
        response = client.open(path, method=method, headers=auth(account), json={})
        assert response.status_code == 403
        assert error_code(response) == "account_suspended"


def test_reactivated_account_can_call_again(client, account):
    client.post(f"/v1/admin/accounts/{account.id}/suspend", headers=ADMIN)
    assert client.get("/v1/account", headers=auth(account)).status_code == 403
    client.post(f"/v1/admin/accounts/{account.id}/reactivate", headers=ADMIN)
    assert client.get("/v1/account", headers=auth(account)).status_code == 200


def test_admin_route_rejects_customer_key(client, account):
    response = client.get("/v1/admin/accounts", headers=auth(account))
    assert response.status_code == 401
    assert error_code(response) == "unauthorized"


def test_admin_route_requires_a_token(client):
    assert client.get("/v1/admin/accounts").status_code == 401
    assert client.get("/v1/admin/accounts", headers=ADMIN).status_code == 200


def test_admin_routes_are_closed_when_no_token_is_configured(client, monkeypatch):
    monkeypatch.delenv("PLENTIFUL_ADMIN_TOKEN")
    response = client.get("/v1/admin/accounts", headers=ADMIN)
    assert response.status_code == 403
    assert error_code(response) == "admin_disabled"


def test_admin_token_does_not_open_customer_routes(client, account):
    assert client.get("/v1/evaluations", headers=ADMIN).status_code == 401


def test_every_route_names_a_known_handler_and_auth_mode(client):
    from plentiful.api import auth as auth_mod

    for endpoint, route in routes.ROUTES.items():
        assert callable(routes.resolve(route["handler"])), endpoint
        assert route["auth"] in auth_mod.MODES, endpoint
        is_admin_path = route["path"].startswith("/admin/")
        assert (route["auth"] == "admin") == is_admin_path, endpoint


@pytest.mark.parametrize(
    "path", ["/v1/jobs", "/v1/jobs/1", "/v1/capacity", "/v1/gpu-types", "/v1/usage"]
)
def test_gpu_routes_are_gone_from_the_customer_api(client, account, path):
    response = client.get(path, headers=auth(account))
    assert response.status_code == 404
    assert error_code(response) == "not_found"
    assert client.get("/v1/admin" + path[3:], headers=auth(account)).status_code == 401


def test_customer_routes_are_exactly_these(client):
    customer = sorted(
        (route["method"], route["path"])
        for route in routes.ROUTES.values()
        if route["auth"] == "account"
    )
    assert customer == [
        ("GET", "/account"),
        ("GET", "/charges/unbilled"),
        ("GET", "/credits"),
        ("GET", "/evaluations"),
        ("GET", "/evaluations/<int:evaluation_id>"),
        ("GET", "/events"),
        ("GET", "/invoices"),
        ("GET", "/invoices/<int:invoice_id>"),
        ("GET", "/prices"),
        ("GET", "/suites"),
        ("POST", "/evaluations"),
        ("POST", "/evaluations/<int:evaluation_id>/cancel"),
        ("POST", "/evaluations/quote"),
    ]


def test_unknown_route_uses_the_error_envelope(client):
    response = client.get("/v1/nope")
    assert response.status_code == 404
    assert response.get_json() == {
        "error": {"code": "not_found", "message": response.get_json()["error"]["message"]}
    }


def test_wrong_method_uses_the_error_envelope(client, account):
    response = client.delete("/v1/account", headers=auth(account))
    assert response.status_code == 405
    assert error_code(response) == "method_not_allowed"


def test_unexpected_error_is_a_500_envelope(client, account, monkeypatch):
    from plentiful.api import handlers

    def boom(*args, **kwargs):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(handlers.suites, "list_all", boom)
    response = client.get("/v1/suites", headers=auth(account))
    assert response.status_code == 500
    assert response.get_json() == {
        "error": {"code": "internal_error", "message": "internal server error"}
    }


def test_request_log_records_each_request(client, conn, account):
    client.get("/v1/account", headers=auth(account))
    client.get("/v1/account")
    client.get("/v1/admin/quota", headers=ADMIN)
    client.get("/v1/evaluations/999", headers=auth(account))
    rows = conn.execute("SELECT * FROM api_request_log ORDER BY id").fetchall()
    assert [(r["method"], r["path"], r["account_id"], r["actor"], r["status"]) for r in rows] == [
        ("GET", "/v1/account", account.id, "account", 200),
        ("GET", "/v1/account", None, "anonymous", 401),
        ("GET", "/v1/admin/quota", None, "admin", 200),
        ("GET", "/v1/evaluations/999", account.id, "account", 404),
    ]
    assert all(r["duration_ms"] >= 0 for r in rows)
    assert rows[0]["created_at"] == "2026-03-02T09:00:00Z"


def test_request_log_names_the_suspended_account(client, conn, account):
    accounts.set_status(conn, account.id, "suspended")
    client.get("/v1/account", headers=auth(account))
    row = conn.execute("SELECT * FROM api_request_log").fetchone()
    assert (row["account_id"], row["status"]) == (account.id, 403)
