"""Handlers for billing, AWS cost and margin. Named in the route table like the rest.

Customer handlers show the revenue side only: prices, quotes, charges, credit
and invoices that have been issued. What an evaluation cost us on AWS and the
margin on it are served by the ``admin_*`` handlers and by nothing else.
"""

from __future__ import annotations

from decimal import Decimal

from flask import g, request

from .. import accounts, evaluations, money, suites
from ..billing import InvoiceNotFound, charges, credits, discounts, invoices, prices
from ..costs import aws_prices, breakdown, job_costs
from . import breakdowns, payloads, query
from .errors import ApiError
from .handlers import ok, timestamp_arg
from .serializers import record, records, serialize, serialize_many


def _month_arg() -> tuple[int, int]:
    try:
        return payloads.parse_month(request.args.get("month"))
    except ValueError as exc:
        raise ApiError(400, "invalid_parameter", f"month {exc}") from None


def _invoice_detail(kind: str, invoice: dict) -> dict:
    data = serialize(kind, invoice)
    data["lines"] = serialize_many("invoice_line", invoice["lines"])
    data["evaluations"] = serialize_many(
        "invoice_evaluation", charges.by_evaluation(g.conn, invoice_id=invoice["id"])
    )
    return data


# -- customer ---------------------------------------------------------------


def price_list():
    current = [p for p in prices.price_list(g.conn) if p["active"]]
    return ok(serialize_many("price", current))


def evaluation_quote():
    params = payloads.read("quote")
    suite = suites.get(g.conn, params["suite"])
    if not suite.active:
        raise evaluations.EvaluationError(f"suite {suite.slug!r} is retired")
    if not 1 <= params["trials"] <= evaluations.MAX_TRIALS:
        raise evaluations.EvaluationError(
            f"trials must be between 1 and {evaluations.MAX_TRIALS}"
        )
    quote = {
        "suite": suite.slug,
        "trials": params["trials"],
        "usd_per_trial": prices.price_at(g.conn, suite.slug)["usd_per_trial"],
        "charge_usd": prices.quote(g.conn, suite.slug, params["trials"]),
    }
    return ok(serialize("quote", quote))


def _unbilled(account_id: int) -> list[dict]:
    """Charges per suite that are on no invoice the customer can see.

    A charge on a draft invoice still counts: the customer has not been sent
    that invoice, so to them the trials are not billed yet.
    """
    money.register(g.conn)
    rows = g.conn.execute(
        """
        SELECT e.suite_slug,
               COUNT(DISTINCT e.id) AS evaluations,
               SUM(tc.trials) AS trials_charged,
               usd_sum(tc.charge_usd) AS charge_usd
          FROM trial_charges tc
          JOIN evaluation_shards s ON s.id = tc.shard_id
          JOIN evaluations e ON e.id = s.evaluation_id
          LEFT JOIN invoices i ON i.id = tc.invoice_id
         WHERE e.account_id = ? AND (i.id IS NULL OR i.status = 'draft')
         GROUP BY e.suite_slug
         ORDER BY e.suite_slug
        """,
        (account_id,),
    ).fetchall()
    return money.records(rows)


def unbilled_charges():
    charges.charge_trials(g.conn, g.account.id)
    lines = _unbilled(g.account.id)
    total = sum((line["charge_usd"] for line in lines), money.ZERO)
    return ok(serialize_many("unbilled", lines), total_usd=money.text(total))


def _own_invoice(invoice_id: int) -> dict:
    """An issued invoice of the caller's. Drafts and other accounts' do not exist."""
    invoice = invoices.get(g.conn, invoice_id)
    if invoice["account_id"] != g.account.id or invoice["issued_at"] is None:
        raise InvoiceNotFound(f"no invoice with id {invoice_id}")
    return invoice


def invoice_list():
    rows, pagination = query.select(
        g.conn,
        "invoices",
        request.args,
        where=["account_id = ?", "issued_at IS NOT NULL"],
        params=[g.account.id],
    )
    return ok(serialize_many("invoice", money.records(rows)), pagination=pagination)


def invoice_show(invoice_id: int):
    return ok(_invoice_detail("invoice", _own_invoice(invoice_id)))


def _held_by_drafts(account_id: int) -> dict[int, Decimal]:
    """Credit that draft invoices have provisionally taken, per grant."""
    money.register(g.conn)
    rows = g.conn.execute(
        """
        SELECT l.grant_id, usd_neg(usd_sum(l.credit_usd)) AS held_usd
          FROM credit_ledger l
          JOIN invoices i ON i.id = l.invoice_id
         WHERE l.account_id = ? AND i.status = 'draft'
         GROUP BY l.grant_id
        """,
        (account_id,),
    ).fetchall()
    return {row["grant_id"]: Decimal(row["held_usd"]) for row in rows}


def credit_show():
    """The caller's credit as it stands on the invoices they have been sent.

    A draft invoice has already drawn on the ledger, but the customer cannot
    see drafts, so what a draft holds is shown as still theirs.
    """
    held = _held_by_drafts(g.account.id)
    grants = credits.grants(g.conn, g.account.id)
    for grant in grants:
        grant["remaining_usd"] += held.get(grant["id"], money.ZERO)
    drafts = {
        row["id"]
        for row in g.conn.execute(
            "SELECT id FROM invoices WHERE account_id = ? AND status = 'draft'",
            (g.account.id,),
        )
    }
    ledger = [e for e in credits.ledger(g.conn, g.account.id) if e["invoice_id"] not in drafts]
    balance = sum((grant["remaining_usd"] for grant in grants if not grant["expired"]), money.ZERO)
    return ok(
        {
            "balance_usd": money.text(balance),
            "grants": serialize_many("credit_grant", grants),
            "ledger": serialize_many("credit_entry", ledger),
        }
    )


# -- admin: prices and discounts --------------------------------------------


def admin_suite_price_set(slug: str):
    params = payloads.read("suite_price_set")
    price = prices.set_price(g.conn, slug, params["usd_per_trial"], params.get("effective_from"))
    return ok(record(price))


def admin_suite_price_history(slug: str):
    suites.get(g.conn, slug)
    return ok(records(prices.history(g.conn, slug)))


def admin_price_list():
    return ok(records(prices.price_list(g.conn)))


def admin_aws_price_list():
    return ok(records(aws_prices.price_list(g.conn)))


def admin_aws_price_set(instance_type: str):
    params = payloads.read("aws_price_set")
    price = aws_prices.set_on_demand_price(
        g.conn, instance_type, params["usd_per_hour"], params.get("effective_from")
    )
    return ok(record(price))


def admin_aws_price_history(instance_type: str):
    if not aws_prices.history(g.conn, instance_type):
        aws_prices.on_demand_price_at(g.conn, instance_type)
    return ok(records(aws_prices.history(g.conn, instance_type)))


def admin_discount_list():
    return ok(records(discounts.tiers(g.conn)))


def admin_discount_set():
    params = payloads.read("discount_set")
    return ok(record(discounts.set_tier(g.conn, params["min_subtotal_usd"], params["percent"])))


def admin_discount_remove(min_subtotal_usd: str):
    if not discounts.remove_tier(g.conn, min_subtotal_usd):
        raise ApiError(404, "discount_not_found", f"no discount tier at {min_subtotal_usd}")
    return ok(records(discounts.tiers(g.conn)))


# -- admin: credits ---------------------------------------------------------


def admin_credit_grant(account_id: int):
    params = payloads.read("credit_grant")
    grant = credits.grant(
        g.conn,
        account_id,
        params["amount_usd"],
        params.get("kind", "promotional"),
        params.get("expires_at"),
        params.get("note", ""),
    )
    return ok(serialize("credit_grant_admin", grant), 201)


def admin_credit_show(account_id: int):
    accounts.get(g.conn, account_id)
    return ok(
        {
            "account_id": account_id,
            "balance_usd": money.text(credits.balance(g.conn, account_id)),
            "grants": serialize_many("credit_grant_admin", credits.grants(g.conn, account_id)),
            "ledger": records(credits.ledger(g.conn, account_id)),
        }
    )


def admin_credit_balances():
    return ok(records(credits.balances(g.conn)))


# -- admin: invoices --------------------------------------------------------


def admin_invoice_list():
    rows, pagination = query.select(g.conn, "admin_invoices", request.args)
    return ok(serialize_many("invoice_admin", money.records(rows)), pagination=pagination)


def admin_invoice_show(invoice_id: int):
    invoice = invoices.get(g.conn, invoice_id)
    data = _invoice_detail("invoice_admin", invoice)
    data["charges"] = records(charges.list_charges(g.conn, invoice_id=invoice_id))
    return ok(data)


def admin_invoice_run():
    """Build or rebuild the month's drafts, for one account or for all of them."""
    params = payloads.read("invoice_run")
    year, month = params["month"]
    if "account_id" in params:
        invoice = invoices.run_month(g.conn, params["account_id"], year, month)
        built = [invoice] if invoice else []
    else:
        built = invoices.run_all(g.conn, year, month)
    return ok([_invoice_detail("invoice_admin", invoice) for invoice in built])


def admin_invoice_issue(invoice_id: int):
    return ok(_invoice_detail("invoice_admin", invoices.issue(g.conn, invoice_id)))


def admin_invoice_pay(invoice_id: int):
    reference = payloads.read("invoice_pay").get("payment_reference")
    return ok(_invoice_detail("invoice_admin", invoices.mark_paid(g.conn, invoice_id, reference)))


def admin_invoice_void(invoice_id: int):
    reason = payloads.read("invoice_void").get("reason", "")
    return ok(_invoice_detail("invoice_admin", invoices.void(g.conn, invoice_id, reason)))


def admin_receivables():
    return ok(records(invoices.receivables(g.conn)))


# -- admin: AWS cost and margin ---------------------------------------------


def admin_breakdown(name: str):
    """Any breakdown in ``breakdowns.BREAKDOWNS``; the route says which."""
    args = breakdowns.BREAKDOWNS[name]["args"]
    month = _month_arg() if args == "month" else None
    account_id = query.int_arg(request.args, "account_id", None) if args == "account_id" else None
    rows = breakdowns.run(g.conn, name, month=month, account_id=account_id)
    return ok(records(rows))


def admin_cost_evaluation(evaluation_id: int):
    evaluations.get(g.conn, evaluation_id)
    data = record(breakdown.for_evaluation(g.conn, evaluation_id))
    data["jobs_costed"] = records(job_costs.list_costs(g.conn, evaluation_id=evaluation_id))
    return ok(data)


def admin_cost_uncosted():
    start, end = timestamp_arg("start"), timestamp_arg("end")
    return ok(records(job_costs.uncosted(g.conn, start, end)))
