"""The route table. The key is the Flask endpoint name.

``handler`` names a function in one of ``HANDLER_MODULES``; ``auth`` names a mode in
``auth.MODES``; ``defaults`` are passed to the handler as fixed arguments.

Newer areas keep their routes beside their handlers. Each entry of
``EXTRA_ROUTE_TABLES`` is ``"module:TABLE"``: the table's rows are added to
``ROUTES`` and the module to ``HANDLER_MODULES``.

Routes with ``"auth": "account"`` are what customers see: their account, the
suite catalog and prices, their evaluations, and their invoices and credit.
Everything about GPUs, jobs, EC2, AWS cost and margin is under /admin.

``RATE_LIMITED`` names the customer routes that take a token from the API
key's bucket (see ``plentiful.ratelimit``): ordering and quoting.
"""

from __future__ import annotations

import importlib

from . import billing_handlers, breakdowns, handlers

HANDLER_MODULES = [handlers, billing_handlers]

EXTRA_ROUTE_TABLES = [
    "plentiful.api.finops:ROUTE_TABLE",
    "plentiful.api.integrations:ROUTE_TABLE",
]

PREFIX = "/v1"


def _route(method: str, path: str, auth: str, handler: str, **defaults) -> dict:
    route = {"method": method, "path": path, "auth": auth, "handler": handler}
    if defaults:
        route["defaults"] = defaults
    return route


ROUTES = {
    # -- customer --
    "account.show": _route("GET", "/account", "account", "account_show"),
    "suites.list": _route("GET", "/suites", "account", "suite_list"),
    "evaluations.submit": _route("POST", "/evaluations", "account", "evaluation_submit"),
    "evaluations.list": _route("GET", "/evaluations", "account", "evaluation_list"),
    "evaluations.show": _route(
        "GET", "/evaluations/<int:evaluation_id>", "account", "evaluation_show"
    ),
    "evaluations.cancel": _route(
        "POST", "/evaluations/<int:evaluation_id>/cancel", "account", "evaluation_cancel"
    ),
    "events.list": _route("GET", "/events", "account", "event_list"),
    "events.ack": _route("POST", "/events/ack", "account", "event_ack"),
    "prices.list": _route("GET", "/prices", "account", "price_list"),
    "evaluations.quote": _route("POST", "/evaluations/quote", "account", "evaluation_quote"),
    "charges.unbilled": _route("GET", "/charges/unbilled", "account", "unbilled_charges"),
    "invoices.list": _route("GET", "/invoices", "account", "invoice_list"),
    "invoices.show": _route("GET", "/invoices/<int:invoice_id>", "account", "invoice_show"),
    "credits.show": _route("GET", "/credits", "account", "credit_show"),
    # -- admin: accounts --
    "admin.accounts.create": _route("POST", "/admin/accounts", "admin", "admin_account_create"),
    "admin.accounts.list": _route("GET", "/admin/accounts", "admin", "admin_account_list"),
    "admin.accounts.suspend": _route(
        "POST",
        "/admin/accounts/<int:account_id>/suspend",
        "admin",
        "admin_account_set_status",
        status="suspended",
    ),
    "admin.accounts.reactivate": _route(
        "POST",
        "/admin/accounts/<int:account_id>/reactivate",
        "admin",
        "admin_account_set_status",
        status="active",
    ),
    # -- admin: suites and evaluations --
    "admin.suites.create": _route("POST", "/admin/suites", "admin", "admin_suite_create"),
    "admin.suites.list": _route("GET", "/admin/suites", "admin", "admin_suite_list"),
    "admin.suites.retire": _route(
        "POST", "/admin/suites/<slug>/retire", "admin", "admin_suite_set_active", active=False
    ),
    "admin.suites.restore": _route(
        "POST", "/admin/suites/<slug>/restore", "admin", "admin_suite_set_active", active=True
    ),
    "admin.evaluations.list": _route(
        "GET", "/admin/evaluations", "admin", "admin_evaluation_list"
    ),
    "admin.evaluations.show": _route(
        "GET", "/admin/evaluations/<int:evaluation_id>", "admin", "admin_evaluation_show"
    ),
    "admin.evaluations.cancel": _route(
        "POST", "/admin/evaluations/<int:evaluation_id>/cancel", "admin", "admin_evaluation_cancel"
    ),
    # -- admin: jobs --
    "admin.jobs.list": _route("GET", "/admin/jobs", "admin", "admin_job_list"),
    "admin.jobs.show": _route("GET", "/admin/jobs/<int:job_id>", "admin", "admin_job_show"),
    "admin.jobs.cancel": _route(
        "POST", "/admin/jobs/<int:job_id>/cancel", "admin", "admin_job_cancel"
    ),
    "admin.jobs.result": _route(
        "POST", "/admin/jobs/<int:job_id>/result", "admin", "admin_job_result"
    ),
    "admin.jobs.complete": _route(
        "POST", "/admin/jobs/<int:job_id>/complete", "admin", "admin_job_complete"
    ),
    "admin.jobs.fail": _route("POST", "/admin/jobs/<int:job_id>/fail", "admin", "admin_job_fail"),
    # -- admin: GPUs and EC2 --
    "admin.gpu_types.list": _route("GET", "/admin/gpu-types", "admin", "admin_gpu_type_list"),
    "admin.capacity.list": _route("GET", "/admin/capacity", "admin", "admin_capacity_list"),
    "admin.quota.list": _route("GET", "/admin/quota", "admin", "admin_quota_list"),
    "admin.quota.set": _route("PUT", "/admin/quota/<gpu_type>", "admin", "admin_quota_set"),
    "admin.usage.list": _route("GET", "/admin/usage", "admin", "admin_usage_list"),
    "admin.fleet.list": _route("GET", "/admin/fleet", "admin", "admin_fleet_list"),
    "admin.scheduler.tick": _route(
        "POST", "/admin/scheduler/tick", "admin", "admin_scheduler_tick"
    ),
    # -- admin: prices, discounts and credit --
    "admin.prices.list": _route("GET", "/admin/prices", "admin", "admin_price_list"),
    "admin.suites.price.set": _route(
        "PUT", "/admin/suites/<slug>/price", "admin", "admin_suite_price_set"
    ),
    "admin.suites.price.history": _route(
        "GET", "/admin/suites/<slug>/prices", "admin", "admin_suite_price_history"
    ),
    "admin.aws_prices.list": _route("GET", "/admin/aws-prices", "admin", "admin_aws_price_list"),
    "admin.aws_prices.set": _route(
        "PUT", "/admin/aws-prices/<instance_type>", "admin", "admin_aws_price_set"
    ),
    "admin.aws_prices.history": _route(
        "GET", "/admin/aws-prices/<instance_type>/history", "admin", "admin_aws_price_history"
    ),
    "admin.discounts.list": _route("GET", "/admin/discounts", "admin", "admin_discount_list"),
    "admin.discounts.set": _route("PUT", "/admin/discounts", "admin", "admin_discount_set"),
    "admin.discounts.remove": _route(
        "DELETE", "/admin/discounts/<min_subtotal_usd>", "admin", "admin_discount_remove"
    ),
    "admin.credits.balances": _route("GET", "/admin/credits", "admin", "admin_credit_balances"),
    "admin.credits.show": _route(
        "GET", "/admin/accounts/<int:account_id>/credits", "admin", "admin_credit_show"
    ),
    "admin.credits.grant": _route(
        "POST", "/admin/accounts/<int:account_id>/credits", "admin", "admin_credit_grant"
    ),
    # -- admin: invoices --
    "admin.invoices.list": _route("GET", "/admin/invoices", "admin", "admin_invoice_list"),
    "admin.invoices.run": _route("POST", "/admin/invoices/run", "admin", "admin_invoice_run"),
    "admin.invoices.show": _route(
        "GET", "/admin/invoices/<int:invoice_id>", "admin", "admin_invoice_show"
    ),
    "admin.invoices.issue": _route(
        "POST", "/admin/invoices/<int:invoice_id>/issue", "admin", "admin_invoice_issue"
    ),
    "admin.invoices.pay": _route(
        "POST", "/admin/invoices/<int:invoice_id>/pay", "admin", "admin_invoice_pay"
    ),
    "admin.invoices.void": _route(
        "POST", "/admin/invoices/<int:invoice_id>/void", "admin", "admin_invoice_void"
    ),
    "admin.receivables": _route("GET", "/admin/receivables", "admin", "admin_receivables"),
    # -- admin: AWS cost and margin (the breakdowns are added below) --
    "admin.costs.evaluation": _route(
        "GET", "/admin/costs/evaluations/<int:evaluation_id>", "admin", "admin_cost_evaluation"
    ),
    "admin.costs.uncosted": _route("GET", "/admin/costs/uncosted", "admin", "admin_cost_uncosted"),
}

RATE_LIMITED = {"evaluations.submit", "evaluations.quote"}

# GET /admin/costs/by-account, /admin/margin/by-month and so on: one per breakdown.
for _name in breakdowns.BREAKDOWNS:
    ROUTES[f"admin.{_name}"] = _route(
        "GET",
        "/admin/" + _name.replace(".", "/").replace("_", "-"),
        "admin",
        "admin_breakdown",
        name=_name,
    )

for _spec in EXTRA_ROUTE_TABLES:
    _module = importlib.import_module(_spec.partition(":")[0])
    HANDLER_MODULES.append(_module)
    for _endpoint, _method, _path, _handler, _defaults in getattr(_module, _spec.partition(":")[2]):
        if _endpoint in ROUTES:
            raise RuntimeError(f"{_spec} defines {_endpoint}, which already exists")
        # Everything that arrives this way is for operators.
        ROUTES[_endpoint] = _route(_method, _path, "admin", _handler, **_defaults)


def resolve(handler: str):
    for module in HANDLER_MODULES:
        if hasattr(module, handler):
            return getattr(module, handler)
    raise LookupError(f"no handler called {handler}")


def register(app) -> None:
    for endpoint, route in ROUTES.items():
        app.add_url_rule(
            PREFIX + route["path"],
            endpoint=endpoint,
            view_func=resolve(route["handler"]),
            methods=[route["method"]],
            defaults=route.get("defaults"),
        )
