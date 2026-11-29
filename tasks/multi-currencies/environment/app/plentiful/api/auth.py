"""Authentication. Each route names its mode in the route table."""

from __future__ import annotations

import hmac

from flask import g, request

from .. import accounts
from . import settings
from .errors import ApiError


def bearer_token() -> str:
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError(401, "unauthorized", "missing or malformed Authorization header")
    return token.strip()


def require_account() -> None:
    account = accounts.get_by_api_key(g.conn, bearer_token())
    if account is None:
        raise ApiError(401, "unauthorized", "unknown API key")
    g.account = account
    g.actor = "account"
    if not account.is_active:
        raise ApiError(403, "account_suspended", f"account {account.name!r} is suspended")


def require_admin() -> None:
    expected = settings.load().admin_token
    if expected is None:
        raise ApiError(403, "admin_disabled", "PLENTIFUL_ADMIN_TOKEN is not set")
    if not hmac.compare_digest(bearer_token().encode(), expected.encode()):
        raise ApiError(401, "unauthorized", "bad admin token")
    g.actor = "admin"


MODES = {
    "account": require_account,
    "admin": require_admin,
}
