"""Admin routes for what we send customers' systems and how hard they may
call us: webhooks, daily digests, rate limit tiers, and the CRM's contacts
file.

Like ``finops`` this module carries its own ``ROUTE_TABLE``, merged into
``routes.ROUTES`` from ``routes.EXTRA_ROUTE_TABLES``, so every route here is
for operators: a customer who wants a webhook, or another one, asks us. The
customer's own ``POST /v1/events/ack`` is in the main route table.
"""

from __future__ import annotations

from datetime import date

from flask import Response, g, request

from .. import accounts, digest, exports, ratelimit, webhooks
from . import payloads, query
from .errors import ApiError
from .finops import _month
from .handlers import ok
from .serializers import serialize, serialize_many

# (endpoint, method, path, handler, fixed arguments)
ROUTE_TABLE = [
    ("admin.accounts.webhook", "PUT", "/admin/accounts/<int:account_id>/webhook",
     "admin_account_webhook_set", {}),
    ("admin.accounts.tier", "PUT", "/admin/accounts/<int:account_id>/tier",
     "admin_account_tier_set", {}),
    ("admin.webhooks.list", "GET", "/admin/webhooks/deliveries", "admin_webhook_list", {}),
    ("admin.webhooks.deliver", "POST", "/admin/webhooks/deliver", "admin_webhook_deliver", {}),
    ("admin.rate_limits.list", "GET", "/admin/rate-limits", "admin_rate_limit_list", {}),
    ("admin.rate_limits.set", "PUT", "/admin/rate-limits/<tier>", "admin_rate_limit_set", {}),
    ("admin.digests.list", "GET", "/admin/digests", "admin_digest_list", {}),
    ("admin.digests.send", "POST", "/admin/digests/send", "admin_digest_send", {}),
    ("admin.exports.contacts", "GET", "/admin/exports/contacts", "admin_export_contacts", {}),
]


# -- accounts -----------------------------------------------------------------


def admin_account_webhook_set(account_id: int):
    params = payloads.read("webhook_set")
    account = accounts.set_webhook_url(g.conn, account_id, params.get("url"))
    return ok(serialize("account_admin", account))


def admin_account_tier_set(account_id: int):
    params = payloads.read("tier_set")
    return ok(serialize("account_admin", accounts.set_tier(g.conn, account_id, params["tier"])))


# -- webhooks -----------------------------------------------------------------


def admin_webhook_list():
    status = request.args.get("status") or None
    if status is not None and status not in webhooks.STATUSES:
        raise ApiError(400, "invalid_filter", f"unknown status: {status!r}")
    account_id = query.int_arg(request.args, "account_id", None)
    limit = query.int_arg(request.args, "limit", 100, maximum=1000)
    rows = webhooks.deliveries(g.conn, account_id, status, limit)
    return ok(serialize_many("webhook_delivery", rows))


def admin_webhook_deliver():
    """Attempt every delivery that is due now."""
    return ok(serialize_many("webhook_delivery", webhooks.deliver_due(g.conn)))


# -- rate limits --------------------------------------------------------------


def admin_rate_limit_list():
    return ok(serialize_many("rate_limit_tier", ratelimit.tiers(g.conn)))


def admin_rate_limit_set(tier: str):
    params = payloads.read("tier_limits_set")
    entry = ratelimit.set_tier_limits(
        g.conn, tier, params["requests_per_minute"], params["burst"]
    )
    return ok(serialize("rate_limit_tier", entry))


# -- digests ------------------------------------------------------------------


def admin_digest_list():
    day = request.args.get("day") or None
    if day is not None:
        try:
            payloads.parse_date(day)
        except ValueError as exc:
            raise ApiError(400, "invalid_parameter", f"day {exc}") from None
    account_id = query.int_arg(request.args, "account_id", None)
    return ok(serialize_many("digest", digest.history(g.conn, day, account_id)))


def admin_digest_send():
    params = payloads.read("digest_send")
    day = date.fromisoformat(params["day"]) if "day" in params else None
    return ok(serialize_many("digest", digest.send(g.conn, day)))


# -- the CRM's contacts -------------------------------------------------------


def admin_export_contacts():
    raw = request.args.get("month")
    if not raw:
        raise ApiError(400, "invalid_parameter", "month is required")
    month = _month(raw)
    fmt = request.args.get("format", "json")
    if fmt not in exports.FORMATS:
        raise ApiError(400, "invalid_parameter", f"format must be one of {', '.join(exports.FORMATS)}")
    text, entry = exports.export_contacts(g.conn, *month, fmt)
    if fmt == "csv":
        return Response(text, mimetype="text/csv")
    return ok(exports.contacts(g.conn, *month), export=serialize("contact_export", entry))
