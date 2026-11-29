"""Authentication. Each route names its mode in the route table.

Looking a key up costs a query on every customer request, so the account a
key belongs to is remembered in-process for ``auth_cache_ttl_s`` seconds of
the app's clock (five minutes unless set otherwise). The account row itself
is read fresh each time, so a suspension takes effect on the next request;
a key changed in the database is picked up when its entry expires. Entries
are kept per database, so processes that serve several data directories, as
the tests do, never mix them up.
"""

from __future__ import annotations

import hmac
from datetime import timedelta

from flask import g, request

from .. import accounts, clock, config
from . import settings
from .errors import ApiError

# (database path, API key) -> (account id, valid until)
_accounts_by_key: dict[tuple[str, str], tuple[int, object]] = {}


def bearer_token() -> str:
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError(401, "unauthorized", "missing or malformed Authorization header")
    return token.strip()


def forget() -> None:
    """Drop every remembered key. For tests and for operators in a shell."""
    _accounts_by_key.clear()


def account_for_key(conn, api_key: str) -> accounts.Account | None:
    """The key's account, from the cache while the entry is fresh."""
    slot = (str(config.load().db_path), api_key)
    now = clock.now()
    cached = _accounts_by_key.get(slot)
    if cached is not None and now < cached[1]:
        try:
            return accounts.get(conn, cached[0])
        except accounts.AccountNotFound:
            pass
    _accounts_by_key.pop(slot, None)
    account = accounts.get_by_api_key(conn, api_key)
    if account is not None:
        ttl = timedelta(seconds=settings.load().auth_cache_ttl_s)
        _accounts_by_key[slot] = (account.id, now + ttl)
    return account


def require_account() -> None:
    token = bearer_token()
    account = account_for_key(g.conn, token)
    if account is None:
        raise ApiError(401, "unauthorized", "unknown API key")
    g.account = account
    g.api_key = token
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
