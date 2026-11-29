"""Request handlers. Each one is named in the route table in ``routes``.

Handlers validate input, call the core modules and serialize the result.
``g.conn`` is the request's connection; ``g.account`` is set on customer routes.

Customer handlers deal in suites and evaluations only. The jobs, GPUs and EC2
instances behind an evaluation are served by the ``admin_*`` handlers.
"""

from __future__ import annotations

import json

from flask import g, jsonify, request

from .. import (
    accounts,
    evaluations,
    feed,
    finance,
    gpu,
    jobs,
    notifications,
    quota,
    scheduler,
    suites,
    usage,
)
from ..billing import BillingError, prices
from ..costs import CostError, breakdown
from ..providers import aws as aws_mod
from . import fleet, idempotency, payloads, query
from .errors import ApiError
from .serializers import customer_event, plain, record, serialize, serialize_many

# jobs.submit enforces this range on the shard jobs; checking it here gives the
# customer a 400 about their evaluation rather than an error about a job.
PRIORITY_RANGE = (-10, 10)


def ok(data, status: int = 200, **extra):
    return jsonify({"data": data, **extra}), status


def _own_evaluation(evaluation_id: int) -> evaluations.Evaluation:
    """The evaluation, if it belongs to the caller. Otherwise it does not exist."""
    evaluation = evaluations.get(g.conn, evaluation_id)
    if evaluation.account_id != g.account.id:
        raise evaluations.EvaluationNotFound(f"no evaluation with id {evaluation_id}")
    return evaluation


def _open_evaluation(evaluation: evaluations.Evaluation) -> evaluations.Evaluation:
    if evaluation.is_terminal:
        raise ApiError(
            409, "evaluation_finished", f"evaluation {evaluation.id} already {evaluation.status}"
        )
    return evaluation


def _evaluations_from(rows) -> list[evaluations.Evaluation]:
    return [evaluations.Evaluation(**dict(row)) for row in rows]


def _job_detail(job: jobs.Job) -> dict:
    data = serialize("job_admin", job)
    data["instances"] = serialize_many("instance", jobs.instances(g.conn, job.id))
    return data


def timestamp_arg(name: str) -> str | None:
    raw = request.args.get(name)
    if not raw:
        return None
    try:
        return payloads.parse_timestamp(raw)
    except ValueError as exc:
        raise ApiError(400, "invalid_parameter", f"{name} {exc}") from None


# -- customer ---------------------------------------------------------------


def account_show():
    return ok(serialize("account", g.account))


def suite_list():
    """The catalog, each suite with its current price per trial (null if it has none)."""
    current = {p["suite_slug"]: p["usd_per_trial"] for p in prices.price_list(g.conn)}
    data = []
    for suite in suites.list_all(g.conn, active_only=True):
        entry = serialize("suite", suite)
        entry["usd_per_trial"] = plain("usd_per_trial", current.get(suite.slug))
        data.append(entry)
    return ok(data)


def evaluation_submit():
    body = payloads.read("evaluation_submit")
    low, high = PRIORITY_RANGE
    if not low <= body.get("priority", 0) <= high:
        raise ApiError(400, "invalid_evaluation", f"priority must be between {low} and {high}")
    params = {
        "suite_slug": body["suite"],
        "model_name": body["model_name"],
        "trials": body["trials"],
        "priority": body.get("priority", 0),
    }
    key = request.headers.get("Idempotency-Key")
    if key is None:
        evaluation = evaluations.submit(g.conn, g.account.id, **params)
        return ok(serialize("evaluation", evaluation), 201)
    evaluation, replayed = idempotency.submit_once(g.conn, g.account.id, g.api_key, key, params)
    response, status = ok(serialize("evaluation", evaluation), 200 if replayed else 201)
    response.headers["Idempotent-Replay"] = "true" if replayed else "false"
    return response, status


def evaluation_list():
    rows, pagination = query.select(
        g.conn, "evaluations", request.args, where=["account_id = ?"], params=[g.account.id]
    )
    return ok(serialize_many("evaluation", _evaluations_from(rows)), pagination=pagination)


def evaluation_show(evaluation_id: int):
    evaluation = _own_evaluation(evaluation_id)
    data = serialize("evaluation", evaluation)
    data["shards"] = serialize_many("shard", evaluations.shards(g.conn, evaluation.id))
    return ok(data)


def evaluation_cancel(evaluation_id: int):
    evaluation = _open_evaluation(_own_evaluation(evaluation_id))
    with notifications.by_customer():
        evaluation = evaluations.cancel(g.conn, evaluation.id, aws_mod.get_client())
    return ok(serialize("evaluation", evaluation))


def event_list():
    """The account's evaluation events after ``since``, or after its cursor if not given.

    A page cursor carries its own position, so ``cursor=`` alone does not
    restart from the account's cursor.
    """
    names = ", ".join("?" for _ in query.CUSTOMER_EVENTS)
    where = [
        f"name IN ({names})",
        "CAST(json_extract(payload, '$.evaluation_id') AS INTEGER)"
        " IN (SELECT id FROM evaluations WHERE account_id = ?)",
    ]
    params = [*query.CUSTOMER_EVENTS, g.account.id]
    since = query.int_arg(request.args, "since", None, minimum=0)
    if since is None and not request.args.get("cursor"):
        since = g.account.events_cursor
    if since:
        where.append("id > ?")
        params.append(since)
    rows, pagination = query.select(g.conn, "events", request.args, where=where, params=params)
    decoded = [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]
    return ok([customer_event(event) for event in decoded], pagination=pagination)


def event_ack():
    """Move the account's feed cursor up to an event it has processed."""
    params = payloads.read("events_ack")
    return ok({"events_cursor": feed.ack(g.conn, g.account.id, params["event_id"])})


# -- admin: accounts --------------------------------------------------------


def admin_account_create():
    params = payloads.read("account_create")
    account = accounts.create(g.conn, params["name"], params["owner_email"])
    return ok(serialize("account_admin", account), 201)


def admin_account_list():
    rows, pagination = query.select(g.conn, "accounts", request.args)
    return ok(serialize_many("account_admin", rows), pagination=pagination)


def admin_account_set_status(account_id: int, status: str):
    account = accounts.set_status(g.conn, account_id, status)
    return ok(serialize("account_admin", account))


# -- admin: suites and evaluations ------------------------------------------


def admin_suite_create():
    suite = suites.create(g.conn, **payloads.read("suite_create"))
    return ok(serialize("suite_admin", suite), 201)


def admin_suite_list():
    return ok(serialize_many("suite_admin", suites.list_all(g.conn)))


def admin_suite_set_active(slug: str, active: bool):
    return ok(serialize("suite_admin", suites.set_active(g.conn, slug, active)))


def admin_evaluation_list():
    rows, pagination = query.select(g.conn, "admin_evaluations", request.args)
    return ok(serialize_many("evaluation_admin", _evaluations_from(rows)), pagination=pagination)


def admin_evaluation_show(evaluation_id: int):
    evaluation = evaluations.get(g.conn, evaluation_id)
    data = serialize("evaluation_admin", evaluation)
    data["gpu_seconds"] = evaluations.gpu_seconds(g.conn, evaluation.id)
    data["shards"] = serialize_many("shard_admin", evaluations.shards(g.conn, evaluation.id))
    data["jobs"] = [_job_detail(job) for job in evaluations.jobs_for(g.conn, evaluation.id)]
    data.update(_evaluation_money(evaluation.id))
    return ok(data)


def _evaluation_money(evaluation_id: int) -> dict:
    """``cost`` and ``margin`` for the admin evaluation detail.

    Margin needs every delivered shard priced and all usage costed. When a
    price is missing, ``margin`` is null and ``margin_unavailable`` says why.
    """
    cost = record(breakdown.for_evaluation(g.conn, evaluation_id))
    cost.pop("evaluation_id")
    try:
        margin = finance.for_evaluation(g.conn, evaluation_id)
    except (BillingError, CostError) as exc:
        return {"cost": cost, "margin": None, "margin_unavailable": str(exc)}
    keys = ("trials_charged", "revenue_usd", "aws_cost_usd", "margin_usd", "margin_percent")
    return {"cost": cost, "margin": record({key: margin[key] for key in keys})}


def admin_evaluation_cancel(evaluation_id: int):
    evaluation = _open_evaluation(evaluations.get(g.conn, evaluation_id))
    evaluation = evaluations.cancel(g.conn, evaluation.id, aws_mod.get_client())
    return ok(serialize("evaluation_admin", evaluation))


# -- admin: jobs ------------------------------------------------------------


def admin_job_list():
    rows, pagination = query.select(g.conn, "admin_jobs", request.args)
    return ok(serialize_many("job_admin", rows), pagination=pagination)


def admin_job_show(job_id: int):
    return ok(_job_detail(jobs.get(g.conn, job_id)))


def admin_job_cancel(job_id: int):
    job = jobs.cancel(g.conn, job_id, aws_mod.get_client())
    return ok(serialize("job_admin", job))


def admin_job_result(job_id: int):
    """A worker reports a finished shard. Returns the job and its evaluation."""
    params = payloads.read("job_result")
    evaluation = evaluations.report_shard(
        g.conn, job_id, params["trials_passed"], aws_mod.get_client()
    )
    return ok(
        serialize("job_admin", jobs.get(g.conn, job_id)),
        evaluation=serialize("evaluation_admin", evaluation),
    )


def admin_job_complete(job_id: int):
    job = jobs.complete(g.conn, job_id, aws_mod.get_client())
    return ok(serialize("job_admin", job))


def admin_job_fail(job_id: int):
    reason = payloads.read("job_fail").get("reason", "worker_error").strip()
    if not reason:
        raise ApiError(400, "invalid_request", "reason cannot be blank")
    job = jobs.fail(g.conn, job_id, reason, aws_mod.get_client())
    return ok(serialize("job_admin", job))


# -- admin: GPUs and EC2 ----------------------------------------------------


def admin_gpu_type_list():
    data = []
    for name in gpu.names():
        entry = serialize("gpu_type", gpu.get(name))
        entry["available"] = quota.available(g.conn, name)
        data.append(entry)
    return ok(data)


def admin_capacity_list():
    return ok(serialize_many("capacity", quota.snapshot(g.conn)))


def admin_quota_list():
    return ok(serialize_many("quota", quota.snapshot(g.conn)))


def admin_quota_set(gpu_type: str):
    params = payloads.read("quota_set")
    if params["quota"] < 0:
        raise ApiError(400, "invalid_request", "quota cannot be negative")
    return ok(serialize("quota", quota.set_quota(g.conn, gpu_type, params["quota"])))


def _usage_records(account_id: int | None, start: str | None, end: str | None):
    """Usage that ended in ``[start, end)``, for one account or for all of them."""
    if account_id is not None:
        accounts.get(g.conn, account_id)
        return usage.for_account(g.conn, account_id, start, end)
    clauses, params = [], []
    if start is not None:
        clauses.append("ended_at >= ?")
        params.append(start)
    if end is not None:
        clauses.append("ended_at < ?")
        params.append(end)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = g.conn.execute(
        f"SELECT * FROM usage_records{where} ORDER BY ended_at, id", params
    ).fetchall()
    return [usage.UsageRecord(**dict(row)) for row in rows]


def admin_usage_list():
    start, end = timestamp_arg("start"), timestamp_arg("end")
    if start and end and start >= end:
        raise ApiError(400, "invalid_parameter", "start must be before end")
    account_id = query.int_arg(request.args, "account_id", None)
    records = _usage_records(account_id, start, end)

    by_type: dict[str, dict] = {}
    for used in records:
        line = by_type.setdefault(
            used.gpu_type,
            {
                "gpu_type": used.gpu_type,
                "instance_type": used.instance_type,
                "jobs": 0,
                "gpu_seconds": 0,
            },
        )
        line["jobs"] += 1
        line["gpu_seconds"] += used.gpu_seconds
    for line in by_type.values():
        line["gpu_hours"] = round(line["gpu_seconds"] / 3600, 4)
    total_seconds = sum(line["gpu_seconds"] for line in by_type.values())
    summary = {
        "start": start,
        "end": end,
        "account_id": account_id,
        "by_gpu_type": [by_type[name] for name in sorted(by_type)],
        "total_gpu_hours": round(total_seconds / 3600, 4),
    }
    return ok(serialize_many("usage", records), summary=summary)


def admin_fleet_list():
    state = request.args.get("state") or None
    if state is not None and state not in fleet.STATES:
        raise ApiError(400, "invalid_filter", f"unknown state: {state!r}")
    client = aws_mod.get_client()
    instances = fleet.describe(g.conn, client, state)
    return ok(
        serialize_many("fleet_instance", instances),
        region=client.region,
        aws_account_id=client.account_id,
    )


def admin_scheduler_tick():
    result = scheduler.tick(g.conn, aws_mod.get_client())
    return ok(result.as_dict())
