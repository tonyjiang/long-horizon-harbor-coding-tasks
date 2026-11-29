"""Admin CLI. Installed as ``plentiful``.

    plentiful db upgrade
    plentiful account create "Acme Robotics" ops@acme.test
    plentiful quota set a10g 8
    plentiful suite create swe-long-horizon "Long-horizon SWE" --gpu-type a10g \\
        --gpus-per-shard 2 --trials-per-shard 10 --shard-runtime 3600
    plentiful evaluation submit --account 1 --suite swe-long-horizon --model acme-v3 --trials 25
    plentiful scheduler run --interval 5
    plentiful price set swe-long-horizon 12.00
    plentiful invoice run 2026-03
    plentiful margin by-account 2026-03
    plentiful report run fleet_utilisation -p start=2026-02-01 --format csv
    plentiful import aws-prices prices.csv --dry-run
    plentiful reconcile run 2026-02

Every command that prints rows takes ``--format table|json``. The columns of
each table are listed in ``COLUMNS``.
"""

from __future__ import annotations

import importlib
import json
import sys
import time
from decimal import Decimal

import click

from . import (
    __version__,
    accounts,
    clock,
    db,
    digest,
    evaluations,
    events,
    feed,
    gpu,
    imports,
    jobs,
    migrate,
    money,
    notifications,
    quota,
    ratelimit,
    reports,
    scheduler,
    suites,
)
from .api import breakdowns, payloads
from .api import fleet as fleet_view
from .billing import BillingError, InvoiceNotFound, charges, credits, discounts, invoices, prices
from .costs import CostError, aws_prices, breakdown, job_costs
from .providers import aws as aws_mod

COLUMNS = {
    "account": ["id", "name", "owner_email", "status", "api_key", "created_at"],
    "account_tier": ["id", "name", "tier"],
    "quota": ["gpu_type", "instance_type", "quota", "in_use", "available", "updated_at"],
    "suite": [
        "slug",
        "name",
        "gpu_type",
        "gpus_per_shard",
        "trials_per_shard",
        "shard_runtime_s",
        "active",
        "created_at",
    ],
    "suite_detail": [
        "slug",
        "name",
        "description",
        "gpu_type",
        "gpus_per_shard",
        "trials_per_shard",
        "shard_runtime_s",
        "active",
        "created_at",
    ],
    "evaluation": [
        "id",
        "account_id",
        "suite_slug",
        "model_name",
        "status",
        "priority",
        "trials_requested",
        "trials_completed",
        "trials_passed",
        "score",
        "submitted_at",
        "started_at",
        "finished_at",
    ],
    "shard": [
        "id",
        "shard_index",
        "status",
        "trials",
        "attempts",
        "trials_completed",
        "trials_passed",
        "failure_reason",
        "finished_at",
    ],
    "job": [
        "id",
        "account_id",
        "evaluation_id",
        "name",
        "gpu_type",
        "gpu_count",
        "status",
        "priority",
        "aws_az",
        "submitted_at",
        "started_at",
        "ended_at",
        "failure_reason",
    ],
    "job_detail": [
        "id",
        "account_id",
        "evaluation_id",
        "shard_id",
        "name",
        "gpu_type",
        "gpu_count",
        "status",
        "priority",
        "max_runtime_s",
        "submitted_at",
        "started_at",
        "ended_at",
        "failure_reason",
        "start_attempts",
        "last_error",
        "aws_region",
        "aws_az",
    ],
    "instance": ["aws_instance_id", "instance_type", "az", "launched_at", "terminated_at"],
    "fleet": [
        "instance_id",
        "instance_type",
        "az",
        "state",
        "state_reason",
        "job_id",
        "account_id",
        "launched_at",
        "arn",
    ],
    "event": ["id", "created_at", "name", "payload"],
    "migration": ["version", "name", "state"],
    "tick": ["started", "deferred", "failed_to_launch", "timed_out", "lost"],
    "outbox": ["id", "created_at", "sent_at", "recipient", "event_name", "subject"],
    "outbox_detail": [
        "id",
        "recipient",
        "subject",
        "event_name",
        "account_id",
        "job_id",
        "evaluation_id",
        "created_at",
        "sent_at",
        "body",
    ],
    "report": ["name", "title", "params"],
    # -- revenue: what customers pay --
    "price": [
        "suite_slug",
        "suite_name",
        "active",
        "usd_per_trial",
        "effective_from",
        "effective_until",
    ],
    "price_history": [
        "suite_slug",
        "usd_per_trial",
        "effective_from",
        "effective_until",
        "created_at",
    ],
    "discount": ["min_subtotal_usd", "below_subtotal_usd", "percent"],
    "credit_grant": [
        "id",
        "account_id",
        "kind",
        "credit_usd",
        "remaining_usd",
        "expires_at",
        "expired",
        "note",
        "granted_at",
    ],
    "credit_balance": ["account_id", "name", "balance_usd", "prepaid_usd", "promotional_usd"],
    "credit_entry": [
        "id",
        "created_at",
        "entry",
        "credit_usd",
        "grant_id",
        "kind",
        "invoice_id",
        "invoice_number",
        "note",
    ],
    "invoice": [
        "id",
        "account_id",
        "number",
        "period_start",
        "status",
        "trials",
        "subtotal_usd",
        "discount_usd",
        "credit_applied_usd",
        "total_usd",
        "issued_at",
        "due_at",
    ],
    "invoice_detail": [
        "id",
        "account_id",
        "number",
        "status",
        "period_start",
        "period_end",
        "bill_to_name",
        "bill_to_email",
        "trials",
        "subtotal_usd",
        "discount_percent",
        "discount_usd",
        "credit_applied_usd",
        "total_usd",
        "issued_at",
        "due_at",
        "paid_at",
        "payment_reference",
        "voided_at",
        "void_reason",
    ],
    "invoice_line": [
        "position",
        "kind",
        "suite_slug",
        "description",
        "evaluations",
        "trials",
        "line_usd",
    ],
    "invoice_evaluation": [
        "evaluation_id",
        "suite_slug",
        "model_name",
        "status",
        "trials_requested",
        "trials_charged",
        "charge_usd",
    ],
    "receivable": [
        "account_id",
        "name",
        "owner_email",
        "open_invoices",
        "overdue_invoices",
        "outstanding_usd",
        "overdue_usd",
        "oldest_due_at",
    ],
    # -- cost: what we pay AWS --
    "aws_price": ["instance_type", "usd_per_hour", "effective_from"],
    "aws_price_history": [
        "instance_type",
        "usd_per_hour",
        "effective_from",
        "effective_until",
        "created_at",
    ],
    "cost_evaluation": [
        "evaluation_id",
        "jobs",
        "wasted_jobs",
        "aws_instance_seconds",
        "aws_cost_usd",
        "wasted_aws_cost_usd",
    ],
    "job_cost": [
        "job_id",
        "month",
        "instance_type",
        "outcome",
        "job_ending",
        "aws_instance_seconds",
        "aws_usd_per_hour",
        "aws_cost_usd",
    ],
    "uncosted": [
        "usage_record_id",
        "job_id",
        "instance_type",
        "started_at",
        "aws_instance_seconds",
    ],
    # -- the breakdowns in api.breakdowns.BREAKDOWNS, by name --
    "costs.by_evaluation": [
        "evaluation_id",
        "account_id",
        "suite_slug",
        "jobs",
        "wasted_jobs",
        "aws_instance_seconds",
        "aws_cost_usd",
        "delivered_aws_cost_usd",
        "wasted_aws_cost_usd",
    ],
    "costs.by_account": [
        "account_id",
        "account_name",
        "evaluations",
        "jobs",
        "wasted_jobs",
        "aws_instance_seconds",
        "aws_cost_usd",
        "delivered_aws_cost_usd",
        "wasted_aws_cost_usd",
    ],
    "costs.by_suite": [
        "suite_slug",
        "evaluations",
        "jobs",
        "wasted_jobs",
        "aws_instance_seconds",
        "aws_cost_usd",
        "delivered_aws_cost_usd",
        "wasted_aws_cost_usd",
    ],
    "costs.by_instance_type": [
        "instance_type",
        "jobs",
        "wasted_jobs",
        "aws_instance_seconds",
        "aws_cost_usd",
        "delivered_aws_cost_usd",
        "wasted_aws_cost_usd",
        "overhead_aws_cost_usd",
        "aws_reserved_seconds",
        "unused_commitment_usd",
    ],
    "costs.by_month": [
        "month",
        "jobs",
        "wasted_jobs",
        "aws_instance_seconds",
        "aws_cost_usd",
        "delivered_aws_cost_usd",
        "wasted_aws_cost_usd",
        "overhead_jobs",
        "overhead_aws_cost_usd",
        "aws_reserved_seconds",
        "unused_commitment_usd",
    ],
    "costs.wasted": [
        "job_ending",
        "wasted_jobs",
        "wasted_aws_instance_seconds",
        "wasted_aws_cost_usd",
    ],
    "margin.by_account": [
        "month",
        "account_id",
        "account_name",
        "evaluations_charged",
        "trials_charged",
        "charge_usd",
        "discount_usd",
        "promo_credit_usd",
        "revenue_usd",
        "jobs",
        "aws_cost_usd",
        "wasted_aws_cost_usd",
        "margin_usd",
        "margin_percent",
    ],
    "margin.by_month": [
        "month",
        "accounts",
        "trials_charged",
        "charge_usd",
        "discount_usd",
        "promo_credit_usd",
        "revenue_usd",
        "aws_cost_usd",
        "wasted_aws_cost_usd",
        "overhead_aws_cost_usd",
        "unused_commitment_usd",
        "margin_usd",
        "margin_percent",
    ],
    "margin.by_suite": [
        "suite_slug",
        "trials_charged",
        "revenue_usd",
        "jobs",
        "aws_cost_usd",
        "wasted_aws_cost_usd",
        "margin_usd",
        "margin_percent",
    ],
    "margin.by_evaluation": [
        "evaluation_id",
        "account_id",
        "suite_slug",
        "model_name",
        "status",
        "trials_requested",
        "trials_charged",
        "revenue_usd",
        "jobs",
        "aws_cost_usd",
        "wasted_aws_cost_usd",
        "margin_usd",
        "margin_percent",
    ],
}

CLI_ERRORS = (
    evaluations.EvaluationError,
    evaluations.EvaluationNotFound,
    suites.SuiteError,
    suites.SuiteNotFound,
    jobs.JobError,
    jobs.JobNotFound,
    accounts.AccountError,
    accounts.AccountNotFound,
    quota.QuotaError,
    gpu.UnknownGpuType,
    aws_mod.AwsError,
    reports.ReportError,
    BillingError,
    InvoiceNotFound,
    CostError,
    money.MoneyError,
    ratelimit.RateLimitError,
    ratelimit.TierNotFound,
    digest.DigestError,
    feed.FeedError,
)


# -- output -----------------------------------------------------------------


def _read(source, name: str):
    if isinstance(source, dict):
        return source[name]
    try:
        return getattr(source, name)
    except AttributeError:
        return source[name]


def _plain(column: str, value):
    """Money prints with two decimals, hourly AWS prices with four. Never a float."""
    if isinstance(value, Decimal):
        return money.rate_text(value) if column.endswith("usd_per_hour") else money.text(value)
    return value


def pick(kind: str, source) -> dict:
    return {column: _plain(column, _read(source, column)) for column in COLUMNS[kind]}


def _cell(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True)
    return str(value)


def _rows_table(kind: str, records: list[dict]) -> str:
    columns = COLUMNS[kind]
    if not records:
        return "(none)"
    cells = [[_cell(record[c]) for c in columns] for record in records]
    widths = [max(len(c), *(len(row[i]) for row in cells)) for i, c in enumerate(columns)]
    lines = ["  ".join(c.upper().ljust(w) for c, w in zip(columns, widths)).rstrip()]
    lines += ["  ".join(v.ljust(w) for v, w in zip(row, widths)).rstrip() for row in cells]
    return "\n".join(lines)


def _rows_json(kind: str, records: list[dict]) -> str:
    return json.dumps(records, indent=2)


def _record_table(kind: str, record: dict) -> str:
    width = max(len(key) for key in record)
    return "\n".join(f"{key.ljust(width)}  {_cell(value)}" for key, value in record.items())


def _record_json(kind: str, record: dict) -> str:
    return json.dumps(record, indent=2)


FORMATS = {
    "table": {"rows": _rows_table, "record": _record_table},
    "json": {"rows": _rows_json, "record": _record_json},
}


def print_rows(fmt: str, kind: str, sources) -> None:
    click.echo(FORMATS[fmt]["rows"](kind, [pick(kind, s) for s in sources]))


def print_record(fmt: str, kind: str, source) -> None:
    click.echo(FORMATS[fmt]["record"](kind, pick(kind, source)))


format_option = click.option(
    "--format",
    "fmt",
    type=click.Choice(sorted(FORMATS)),
    default="table",
    show_default=True,
    help="Output format.",
)


class _Parsed(click.ParamType):
    """A click type backed by one of the API's body parsers."""

    def __init__(self, name: str, parse):
        self.name = name
        self.parse = parse

    def convert(self, value, param, ctx):
        if not isinstance(value, str):
            return value
        try:
            return self.parse(value)
        except ValueError as exc:
            self.fail(f"{value!r} {exc}", param, ctx)


MONTH = _Parsed("month", payloads.parse_month)
TIMESTAMP = _Parsed("timestamp", payloads.parse_timestamp)


# -- plumbing ---------------------------------------------------------------


class State:
    """Per-invocation resources, opened on first use."""

    def __init__(self):
        self._conn = None

    @property
    def conn(self):
        if self._conn is None:
            self._conn = db.connect()
        return self._conn

    @property
    def aws(self):
        return aws_mod.get_client()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None


pass_state = click.make_pass_decorator(State, ensure=True)


class PlentifulGroup(click.Group):
    """Turns the core's exceptions into a one-line error and exit status 1."""

    def invoke(self, ctx):
        try:
            return super().invoke(ctx)
        except CLI_ERRORS as exc:
            raise click.ClickException(str(exc)) from exc


@click.group(cls=PlentifulGroup)
@click.version_option(__version__, prog_name="plentiful")
@click.pass_context
def main(ctx):
    """Plentiful.ai control plane administration."""
    state = ctx.ensure_object(State)
    ctx.call_on_close(state.close)
    notifications.register()


# -- db ---------------------------------------------------------------------


@main.group("db")
def db_group():
    """Schema migrations."""


@db_group.command("upgrade")
@click.option("--target", help="Stop after this version, e.g. 0001.")
@pass_state
def db_upgrade(state, target):
    """Apply pending migrations."""
    ran = migrate.upgrade(state.conn, target)
    click.echo("applied: " + ", ".join(ran) if ran else "nothing to apply")


@db_group.command("downgrade")
@click.option("--steps", type=click.IntRange(min=1), default=1, show_default=True)
@pass_state
def db_downgrade(state, steps):
    """Revert the most recent migrations."""
    reverted = migrate.downgrade(state.conn, steps)
    click.echo("reverted: " + ", ".join(reverted) if reverted else "nothing to revert")


@db_group.command("status")
@format_option
@pass_state
def db_status(state, fmt):
    """Show which migrations are applied."""
    done = set(migrate.applied(state.conn))
    rows = [
        {
            "version": m.version,
            "name": m.name,
            "state": "applied" if m.version in done else "pending",
        }
        for m in migrate.discover()
    ]
    print_rows(fmt, "migration", rows)


# -- account ----------------------------------------------------------------


@main.group("account")
def account_group():
    """Customer accounts."""


@account_group.command("create")
@click.argument("name")
@click.argument("owner_email")
@format_option
@pass_state
def account_create(state, name, owner_email, fmt):
    """Create an account and print its API key."""
    print_record(fmt, "account", accounts.create(state.conn, name, owner_email))


@account_group.command("list")
@format_option
@pass_state
def account_list(state, fmt):
    print_rows(fmt, "account", accounts.list_all(state.conn))


@account_group.command("suspend")
@click.argument("account_id", type=int)
@format_option
@pass_state
def account_suspend(state, account_id, fmt):
    """Block the account's API key. Running jobs are left alone."""
    print_record(fmt, "account", accounts.set_status(state.conn, account_id, "suspended"))


@account_group.command("activate")
@click.argument("account_id", type=int)
@format_option
@pass_state
def account_activate(state, account_id, fmt):
    print_record(fmt, "account", accounts.set_status(state.conn, account_id, "active"))


@account_group.command("set-tier")
@click.argument("account_id", type=int)
@click.argument("tier")
@format_option
@pass_state
def account_set_tier(state, account_id, tier, fmt):
    """Move the account to another contract tier; see `plentiful ratelimit list`."""
    print_record(fmt, "account_tier", accounts.set_tier(state.conn, account_id, tier))


# -- quota ------------------------------------------------------------------


def _quota_row(entry: quota.Quota) -> dict:
    return {
        "gpu_type": entry.gpu_type,
        "instance_type": gpu.instance_type_for(entry.gpu_type),
        "quota": entry.quota,
        "in_use": entry.in_use,
        "available": entry.available,
        "updated_at": entry.updated_at,
    }


@main.group("quota")
def quota_group():
    """GPU quota per GPU type."""


@quota_group.command("set")
@click.argument("gpu_type")
@click.argument("count", type=click.IntRange(min=0))
@format_option
@pass_state
def quota_set(state, gpu_type, count, fmt):
    """Set how many GPUs of a type we may run at once."""
    print_record(fmt, "quota", _quota_row(quota.set_quota(state.conn, gpu_type, count)))


@quota_group.command("show")
@format_option
@pass_state
def quota_show(state, fmt):
    print_rows(fmt, "quota", [_quota_row(q) for q in quota.snapshot(state.conn)])


# -- suite ------------------------------------------------------------------


@main.group("suite")
def suite_group():
    """Evaluation suites: the catalog customers order from."""


@suite_group.command("create")
@click.argument("slug")
@click.argument("name")
@click.option("--gpu-type", required=True)
@click.option("--gpus-per-shard", type=int, default=1, show_default=True)
@click.option("--trials-per-shard", type=int, required=True)
@click.option("--shard-runtime", "shard_runtime_s", type=int, required=True,
              help="Time limit of one shard's job, in seconds.")
@click.option("--description", default="")
@format_option
@pass_state
def suite_create(state, slug, name, gpu_type, gpus_per_shard, trials_per_shard,
                 shard_runtime_s, description, fmt):
    """Add a suite to the catalog."""
    suite = suites.create(
        state.conn, slug, name, gpu_type, gpus_per_shard, trials_per_shard, shard_runtime_s,
        description,
    )
    print_record(fmt, "suite_detail", suite)


@suite_group.command("list")
@click.option("--active", "active_only", is_flag=True, help="Leave out retired suites.")
@format_option
@pass_state
def suite_list(state, active_only, fmt):
    print_rows(fmt, "suite", suites.list_all(state.conn, active_only))


@suite_group.command("retire")
@click.argument("slug")
@format_option
@pass_state
def suite_retire(state, slug, fmt):
    """Stop taking orders for a suite. Evaluations already submitted carry on."""
    print_record(fmt, "suite_detail", suites.set_active(state.conn, slug, False))


@suite_group.command("restore")
@click.argument("slug")
@format_option
@pass_state
def suite_restore(state, slug, fmt):
    print_record(fmt, "suite_detail", suites.set_active(state.conn, slug, True))


# -- evaluation -------------------------------------------------------------


@main.group("evaluation")
def evaluation_group():
    """Evaluations: what customers order."""


@evaluation_group.command("submit")
@click.option("--account", "account_id", type=int, required=True)
@click.option("--suite", "suite_slug", required=True)
@click.option("--model", "model_name", required=True)
@click.option("--trials", type=int, required=True)
@click.option("--priority", type=click.IntRange(-10, 10), default=0, show_default=True)
@format_option
@pass_state
def evaluation_submit(state, account_id, suite_slug, model_name, trials, priority, fmt):
    """Order an evaluation on behalf of an account."""
    evaluation = evaluations.submit(
        state.conn, account_id, suite_slug, model_name, trials, priority
    )
    print_record(fmt, "evaluation", evaluation)


@evaluation_group.command("list")
@click.option("--account", "account_id", type=int)
@click.option("--status", type=click.Choice(evaluations.STATUSES))
@click.option("--limit", type=click.IntRange(min=1), default=50, show_default=True)
@format_option
@pass_state
def evaluation_list(state, account_id, status, limit, fmt):
    rows = evaluations.list_evaluations(state.conn, account_id, status, limit)
    print_rows(fmt, "evaluation", rows)


@evaluation_group.command("show")
@click.argument("evaluation_id", type=int)
@format_option
@pass_state
def evaluation_show(state, evaluation_id, fmt):
    """Show an evaluation, its shards, and every job that ran for it."""
    evaluation = evaluations.get(state.conn, evaluation_id)
    shards = evaluations.shards(state.conn, evaluation_id)
    shard_jobs = evaluations.jobs_for(state.conn, evaluation_id)
    record = pick("evaluation", evaluation)
    record["gpu_seconds"] = evaluations.gpu_seconds(state.conn, evaluation_id)
    if fmt == "json":
        record["shards"] = [pick("shard", shard) for shard in shards]
        record["jobs"] = [pick("job", job) for job in shard_jobs]
        click.echo(json.dumps(record, indent=2))
        return
    click.echo(FORMATS[fmt]["record"]("evaluation", record))
    click.echo("")
    print_rows(fmt, "shard", shards)
    click.echo("")
    print_rows(fmt, "job", shard_jobs)


@evaluation_group.command("cancel")
@click.argument("evaluation_id", type=int)
@format_option
@pass_state
def evaluation_cancel(state, evaluation_id, fmt):
    """Stop an evaluation. The account owner is told that we cancelled it."""
    evaluation = evaluations.cancel(state.conn, evaluation_id, state.aws)
    print_record(fmt, "evaluation", evaluation)


# -- job --------------------------------------------------------------------


@main.group("job")
def job_group():
    """GPU jobs: one per evaluation shard, plus ad-hoc internal ones."""


@job_group.command("submit")
@click.option("--account", "account_id", type=int, required=True)
@click.option("--name", required=True)
@click.option("--gpu-type", required=True)
@click.option("--gpu-count", type=int, default=1, show_default=True)
@click.option("--priority", type=int, default=0, show_default=True)
@click.option("--max-runtime", "max_runtime_s", type=int, default=jobs.DEFAULT_MAX_RUNTIME_S,
              show_default=True, help="Seconds.")
@format_option
@pass_state
def job_submit(state, account_id, name, gpu_type, gpu_count, priority, max_runtime_s, fmt):
    """Queue an ad-hoc internal job that belongs to no evaluation."""
    job = jobs.submit(
        state.conn, account_id, name, gpu_type, gpu_count, priority, max_runtime_s
    )
    print_record(fmt, "job_detail", job)


@job_group.command("list")
@click.option("--account", "account_id", type=int)
@click.option("--status", type=click.Choice(jobs.STATUSES))
@click.option("--limit", type=click.IntRange(min=1), default=50, show_default=True)
@format_option
@pass_state
def job_list(state, account_id, status, limit, fmt):
    print_rows(fmt, "job", jobs.list_jobs(state.conn, account_id, status, limit))


@job_group.command("show")
@click.argument("job_id", type=int)
@format_option
@pass_state
def job_show(state, job_id, fmt):
    """Show a job and its EC2 instances."""
    job = jobs.get(state.conn, job_id)
    instances = jobs.instances(state.conn, job_id)
    if fmt == "json":
        record = pick("job_detail", job)
        record["instances"] = [pick("instance", row) for row in instances]
        click.echo(json.dumps(record, indent=2))
        return
    print_record(fmt, "job_detail", job)
    if instances:
        click.echo("")
        print_rows(fmt, "instance", instances)


@job_group.command("cancel")
@click.argument("job_id", type=int)
@format_option
@pass_state
def job_cancel(state, job_id, fmt):
    print_record(fmt, "job_detail", jobs.cancel(state.conn, job_id, state.aws))


@job_group.command("complete")
@click.argument("job_id", type=int)
@format_option
@pass_state
def job_complete(state, job_id, fmt):
    """Mark a running job as succeeded."""
    print_record(fmt, "job_detail", jobs.complete(state.conn, job_id, state.aws))


@job_group.command("fail")
@click.argument("job_id", type=int)
@click.option("--reason", default="operator_failed", show_default=True)
@format_option
@pass_state
def job_fail(state, job_id, reason, fmt):
    """Mark a running job as failed."""
    print_record(fmt, "job_detail", jobs.fail(state.conn, job_id, reason, state.aws))


@job_group.command("result")
@click.argument("job_id", type=int)
@click.option("--passed", "trials_passed", type=click.IntRange(min=0), required=True,
              help="How many of the shard's trials passed.")
@format_option
@pass_state
def job_result(state, job_id, trials_passed, fmt):
    """Report a finished shard, as its worker would."""
    evaluation = evaluations.report_shard(state.conn, job_id, trials_passed, state.aws)
    print_record(fmt, "evaluation", evaluation)


# -- scheduler --------------------------------------------------------------


@main.group("scheduler")
def scheduler_group():
    """The job scheduler."""


@scheduler_group.command("tick")
@format_option
@pass_state
def scheduler_tick(state, fmt):
    """Run one scheduler pass."""
    print_record(fmt, "tick", scheduler.tick(state.conn, state.aws).as_dict())


@scheduler_group.command("run")
@click.option("--interval", type=click.FloatRange(min=0), default=5.0, show_default=True,
              help="Seconds between passes.")
@click.option("--ticks", type=click.IntRange(min=1), help="Stop after this many passes.")
@pass_state
def scheduler_run(state, interval, ticks):
    """Run the scheduler until interrupted."""
    done = 0
    try:
        while True:
            result = scheduler.tick(state.conn, state.aws).as_dict()
            summary = " ".join(f"{name}={len(result[name])}" for name in COLUMNS["tick"])
            click.echo(f"{clock.now_iso()} tick {summary}")
            done += 1
            if ticks is not None and done >= ticks:
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        click.echo("scheduler stopped")


# -- fleet ------------------------------------------------------------------


@main.group("fleet")
def fleet_group():
    """The EC2 fleet."""


@fleet_group.command("list")
@click.option("--state", "instance_state", type=click.Choice(fleet_view.STATES))
@format_option
@pass_state
def fleet_list(state, instance_state, fmt):
    """List EC2 instances and the jobs they serve."""
    print_rows(fmt, "fleet", fleet_view.describe(state.conn, state.aws, instance_state))


@fleet_group.command("interrupt")
@click.argument("instance_id")
@click.option("--reason", default="Server.InternalError", show_default=True)
@pass_state
def fleet_interrupt(state, instance_id, reason):
    """Kill an instance from the AWS side, to rehearse a lost instance."""
    state.aws.interrupt(instance_id, reason)
    click.echo(f"interrupted {instance_id}; the next scheduler tick will fail its job")


# -- events -----------------------------------------------------------------


@main.group("events")
def events_group():
    """The event log."""


@events_group.command("tail")
@click.option("-n", "--lines", type=click.IntRange(min=1), default=20, show_default=True)
@click.option("--name", type=click.Choice(events.EVENT_NAMES), help="Only this event.")
@format_option
@pass_state
def events_tail(state, lines, name, fmt):
    """Show the most recent events, oldest first."""
    print_rows(fmt, "event", events.history(state.conn, name, lines))


# -- price ------------------------------------------------------------------


@main.group("price")
def price_group():
    """Suite prices: US dollars per completed trial."""


@price_group.command("set")
@click.argument("suite_slug")
@click.argument("usd_per_trial")
@click.option("--from", "effective_from", type=TIMESTAMP, help="Default: now.")
@format_option
@pass_state
def price_set(state, suite_slug, usd_per_trial, effective_from, fmt):
    """Set a suite's price per trial. Evaluations already submitted keep theirs."""
    price = prices.set_price(state.conn, suite_slug, usd_per_trial, effective_from)
    print_record(fmt, "price_history", {**price, "effective_until": None})


@price_group.command("list")
@format_option
@pass_state
def price_list(state, fmt):
    """The price in effect for every priced suite."""
    print_rows(fmt, "price", prices.price_list(state.conn))


@price_group.command("history")
@click.argument("suite_slug", required=False)
@format_option
@pass_state
def price_history(state, suite_slug, fmt):
    if suite_slug is not None:
        suites.get(state.conn, suite_slug)
    print_rows(fmt, "price_history", prices.history(state.conn, suite_slug))


# -- aws-price --------------------------------------------------------------


@main.group("aws-price")
def aws_price_group():
    """What AWS charges us: EC2 on-demand prices per instance-hour."""


@aws_price_group.command("set")
@click.argument("instance_type")
@click.argument("usd_per_hour")
@click.option("--from", "effective_from", type=TIMESTAMP, help="Default: now.")
@format_option
@pass_state
def aws_price_set(state, instance_type, usd_per_hour, effective_from, fmt):
    """Record an EC2 on-demand price. Jobs it now covers are costed again."""
    price = aws_prices.set_on_demand_price(
        state.conn, instance_type, usd_per_hour, effective_from
    )
    print_record(fmt, "aws_price_history", {**price, "effective_until": None})


@aws_price_group.command("list")
@format_option
@pass_state
def aws_price_list(state, fmt):
    print_rows(fmt, "aws_price", aws_prices.price_list(state.conn))


@aws_price_group.command("history")
@click.argument("instance_type", required=False)
@format_option
@pass_state
def aws_price_history(state, instance_type, fmt):
    print_rows(fmt, "aws_price_history", aws_prices.history(state.conn, instance_type))


# -- discount ---------------------------------------------------------------


@main.group("discount")
def discount_group():
    """Volume discount tiers on a month's invoice."""


@discount_group.command("list")
@format_option
@pass_state
def discount_list(state, fmt):
    print_rows(fmt, "discount", discounts.tiers(state.conn))


@discount_group.command("set")
@click.argument("min_subtotal_usd")
@click.argument("percent")
@format_option
@pass_state
def discount_set(state, min_subtotal_usd, percent, fmt):
    """Give PERCENT off a month that comes to MIN_SUBTOTAL_USD or more."""
    discounts.set_tier(state.conn, min_subtotal_usd, percent)
    print_rows(fmt, "discount", discounts.tiers(state.conn))


@discount_group.command("remove")
@click.argument("min_subtotal_usd")
@format_option
@pass_state
def discount_remove(state, min_subtotal_usd, fmt):
    if not discounts.remove_tier(state.conn, min_subtotal_usd):
        raise click.ClickException(f"no discount tier at {min_subtotal_usd}")
    print_rows(fmt, "discount", discounts.tiers(state.conn))


# -- credit -----------------------------------------------------------------


@main.group("credit")
def credit_group():
    """Account credit, in US dollars."""


@credit_group.command("grant")
@click.argument("account_id", type=int)
@click.argument("amount_usd")
@click.option("--kind", type=click.Choice(credits.KINDS), default="promotional",
              show_default=True)
@click.option("--expires", "expires_at", type=TIMESTAMP)
@click.option("--note", default="")
@format_option
@pass_state
def credit_grant(state, account_id, amount_usd, kind, expires_at, note, fmt):
    grant = credits.grant(state.conn, account_id, amount_usd, kind, expires_at, note)
    print_record(fmt, "credit_grant", grant)


@credit_group.command("balances")
@format_option
@pass_state
def credit_balances(state, fmt):
    """Spendable credit per account."""
    print_rows(fmt, "credit_balance", credits.balances(state.conn))


@credit_group.command("show")
@click.argument("account_id", type=int)
@format_option
@pass_state
def credit_show(state, account_id, fmt):
    """An account's grants, with what is left of each."""
    accounts.get(state.conn, account_id)
    print_rows(fmt, "credit_grant", credits.grants(state.conn, account_id))


@credit_group.command("ledger")
@click.argument("account_id", type=int)
@format_option
@pass_state
def credit_ledger(state, account_id, fmt):
    """Every credit movement for an account, oldest first."""
    accounts.get(state.conn, account_id)
    print_rows(fmt, "credit_entry", credits.ledger(state.conn, account_id))


# -- invoice ----------------------------------------------------------------


def _print_invoice(state, fmt: str, invoice: dict) -> None:
    by_evaluation = charges.by_evaluation(state.conn, invoice_id=invoice["id"])
    if fmt == "json":
        data = pick("invoice_detail", invoice)
        data["lines"] = [pick("invoice_line", line) for line in invoice["lines"]]
        data["evaluations"] = [pick("invoice_evaluation", row) for row in by_evaluation]
        click.echo(json.dumps(data, indent=2))
        return
    print_record(fmt, "invoice_detail", invoice)
    click.echo("")
    print_rows(fmt, "invoice_line", invoice["lines"])
    if by_evaluation:
        click.echo("")
        print_rows(fmt, "invoice_evaluation", by_evaluation)


@main.group("invoice")
def invoice_group():
    """Monthly invoices."""


@invoice_group.command("list")
@click.option("--account", "account_id", type=int)
@click.option("--status", type=click.Choice(invoices.STATUSES))
@click.option("--limit", type=click.IntRange(min=1), default=50, show_default=True)
@format_option
@pass_state
def invoice_list(state, account_id, status, limit, fmt):
    print_rows(fmt, "invoice", invoices.list_invoices(state.conn, account_id, status, limit))


@invoice_group.command("show")
@click.argument("invoice_id", type=int)
@format_option
@pass_state
def invoice_show(state, invoice_id, fmt):
    """An invoice with its lines and the evaluations charged on it."""
    _print_invoice(state, fmt, invoices.get(state.conn, invoice_id))


@invoice_group.command("run")
@click.argument("month", type=MONTH)
@click.option("--account", "account_id", type=int, help="Default: every account.")
@format_option
@pass_state
def invoice_run(state, month, account_id, fmt):
    """Build or rebuild the draft invoices for MONTH (YYYY-MM). Safe to repeat."""
    if account_id is None:
        built = invoices.run_all(state.conn, *month)
    else:
        invoice = invoices.run_month(state.conn, account_id, *month)
        built = [invoice] if invoice else []
    print_rows(fmt, "invoice", built)


@invoice_group.command("issue")
@click.argument("invoice_id", type=int)
@format_option
@pass_state
def invoice_issue(state, invoice_id, fmt):
    """Finalise a draft: number it and date it."""
    _print_invoice(state, fmt, invoices.issue(state.conn, invoice_id))


@invoice_group.command("pay")
@click.argument("invoice_id", type=int)
@click.option("--reference", help="The payment's reference, e.g. a wire number.")
@format_option
@pass_state
def invoice_pay(state, invoice_id, reference, fmt):
    """Record that an issued invoice has been paid in full."""
    _print_invoice(state, fmt, invoices.mark_paid(state.conn, invoice_id, reference))


@invoice_group.command("void")
@click.argument("invoice_id", type=int)
@click.option("--reason", default="")
@format_option
@pass_state
def invoice_void(state, invoice_id, reason, fmt):
    """Cancel a draft or issued invoice, so its month can be run again."""
    _print_invoice(state, fmt, invoices.void(state.conn, invoice_id, reason))


@invoice_group.command("receivables")
@format_option
@pass_state
def invoice_receivables(state, fmt):
    """What each account owes on issued invoices, and whom to chase."""
    print_rows(fmt, "receivable", invoices.receivables(state.conn))


# -- cost and margin --------------------------------------------------------


@main.group("cost")
def cost_group():
    """What running evaluations costs us on AWS."""


@main.group("margin")
def margin_group():
    """Revenue beside AWS cost. For our eyes only."""


@cost_group.command("evaluation")
@click.argument("evaluation_id", type=int)
@format_option
@pass_state
def cost_evaluation(state, evaluation_id, fmt):
    """What one evaluation has cost so far, job by job."""
    evaluations.get(state.conn, evaluation_id)
    total = breakdown.for_evaluation(state.conn, evaluation_id)
    job_rows = job_costs.list_costs(state.conn, evaluation_id=evaluation_id)
    if fmt == "json":
        data = pick("cost_evaluation", total)
        data["jobs_costed"] = [pick("job_cost", row) for row in job_rows]
        click.echo(json.dumps(data, indent=2))
        return
    print_record(fmt, "cost_evaluation", total)
    click.echo("")
    print_rows(fmt, "job_cost", job_rows)


@cost_group.command("uncosted")
@click.option("--from", "start", type=TIMESTAMP)
@click.option("--to", "end", type=TIMESTAMP)
@format_option
@pass_state
def cost_uncosted(state, start, end, fmt):
    """Usage we cannot cost because no AWS price is on file for it."""
    print_rows(fmt, "uncosted", job_costs.uncosted(state.conn, start, end))


def _breakdown_command(name: str) -> click.Command:
    """A command for one entry of ``breakdowns.BREAKDOWNS``; its table is ``COLUMNS[name]``."""
    spec = breakdowns.BREAKDOWNS[name]
    source = breakdowns.SOURCES[name.split(".")[0]]

    @format_option
    @pass_state
    def command(state, fmt, month=None, account_id=None):
        rows = breakdowns.run(state.conn, name, month=month, account_id=account_id)
        print_rows(fmt, name, rows)

    if spec["args"] == "month":
        command = click.argument("month", type=MONTH)(command)
    if spec["args"] == "account_id":
        command = click.option("--account", "account_id", type=int)(command)
    summary = (getattr(source, spec["call"]).__doc__ or "").strip().splitlines()[0]
    return click.command(spec["call"].replace("_", "-"), help=summary)(command)


BREAKDOWN_GROUPS = {"costs": cost_group, "margin": margin_group}

for _name in breakdowns.BREAKDOWNS:
    BREAKDOWN_GROUPS[_name.split(".")[0]].add_command(_breakdown_command(_name))


# -- report -----------------------------------------------------------------


@main.group("report")
def report_group():
    """Reports defined in plentiful/reports/definitions."""


@report_group.command("list")
@format_option
@pass_state
def report_list(state, fmt):
    rows = [
        {
            "name": definition.name,
            "title": definition.title,
            "params": ", ".join(
                f"{p.name}={p.default}" if p.default is not None else p.name
                for p in definition.params
            ),
        }
        for definition in reports.load_all()
    ]
    print_rows(fmt, "report", rows)


def _report_params(pairs: tuple[str, ...]) -> dict:
    params = {}
    for pair in pairs:
        name, separator, value = pair.partition("=")
        if not separator or not name:
            raise click.BadParameter(f"{pair!r} is not name=value", param_hint="-p")
        params[name.strip()] = value.strip()
    return params


@report_group.command("run")
@click.argument("name")
@click.option("-p", "--param", "pairs", multiple=True, metavar="NAME=VALUE",
              help="A report parameter. Repeat for more.")
@click.option("--format", "fmt", type=click.Choice(sorted(reports.FORMATS)), default="table",
              show_default=True)
@click.option("--sql", "show_sql", is_flag=True, help="Print the query instead of running it.")
@pass_state
def report_run(state, name, pairs, fmt, show_sql):
    """Run a report and print it."""
    if show_sql:
        click.echo(reports.build_sql(reports.load(name)))
        return
    result = reports.run(state.conn, name, _report_params(pairs))
    if fmt == "table":
        click.echo(result.definition.title)
    click.echo(reports.render(result, fmt).rstrip("\n"))


# -- import -----------------------------------------------------------------


def _report_import(result: imports.ImportResult) -> None:
    for error in result.errors:
        click.echo(str(error), err=True)
    if result.errors:
        raise click.ClickException(
            f"{len(result.errors)} problem(s) in the file; nothing was imported"
        )
    if result.dry_run:
        click.echo(f"dry run: {result.rows} row(s) are fine; nothing was imported")
    else:
        click.echo(f"imported {result.imported} row(s)")


@main.group("import")
def import_group():
    """CSV imports. A file is imported whole or not at all."""


@import_group.command("quota")
@click.argument("path", type=click.Path(exists=True, dir_okay=False))
@click.option("--dry-run", is_flag=True, help="Check the file and import nothing.")
@pass_state
def import_quota(state, path, dry_run):
    """GPU quota per GPU type: gpu_type,quota"""
    _report_import(imports.run_file(state.conn, "quota", path, dry_run))


@import_group.command("aws-prices")
@click.argument("path", type=click.Path(exists=True, dir_okay=False))
@click.option("--dry-run", is_flag=True, help="Check the file and import nothing.")
@pass_state
def import_aws_prices(state, path, dry_run):
    """The EC2 on-demand price sheet: instance_type,usd_per_hour,effective_from"""
    _report_import(imports.run_file(state.conn, "aws_prices", path, dry_run))


# -- outbox -----------------------------------------------------------------


@main.group("outbox")
def outbox_group():
    """Emails waiting to go out, and those already sent."""


@outbox_group.command("list")
@click.option("--pending", is_flag=True, help="Only emails not yet sent.")
@click.option("--account", "account_id", type=int)
@click.option("--limit", type=click.IntRange(min=1), default=50, show_default=True)
@format_option
@pass_state
def outbox_list(state, pending, account_id, limit, fmt):
    print_rows(fmt, "outbox", notifications.outbox(state.conn, pending, account_id, limit))


@outbox_group.command("show")
@click.argument("email_id", type=int)
@format_option
@pass_state
def outbox_show(state, email_id, fmt):
    row = state.conn.execute("SELECT * FROM email_outbox WHERE id = ?", (email_id,)).fetchone()
    if row is None:
        raise click.ClickException(f"no email with id {email_id}")
    print_record(fmt, "outbox_detail", row)


@outbox_group.command("mark-sent")
@click.argument("email_ids", type=int, nargs=-1)
@click.option("--all", "everything", is_flag=True, help="Everything pending.")
@pass_state
def outbox_mark_sent(state, email_ids, everything):
    """Stamp emails as sent, by id or all at once."""
    if bool(email_ids) == everything:
        raise click.UsageError("give email ids or --all, not both")
    marked = notifications.mark_sent(state.conn, None if everything else list(email_ids))
    click.echo(f"marked {marked} email(s) as sent")


# -- groups defined elsewhere -------------------------------------------------

# command name -> "module:attribute" of a click group. They are imported last
# because they use the helpers above.
EXTRA_GROUPS = {
    "commitment": "plentiful.cli_finops:commitment_group",
    "budget": "plentiful.cli_finops:budget_group",
    "reconcile": "plentiful.cli_finops:reconcile_group",
    "export": "plentiful.cli_finops:export_group",
    "zone": "plentiful.cli_finops:zone_group",
    "webhook": "plentiful.cli_integrations:webhook_group",
    "digest": "plentiful.cli_integrations:digest_group",
    "ratelimit": "plentiful.cli_integrations:ratelimit_group",
}

# Under ``python -m plentiful.cli`` this module is ``__main__``; the groups
# must find it under its real name or they would import a second copy.
sys.modules.setdefault("plentiful.cli", sys.modules[__name__])

for _command, _target in EXTRA_GROUPS.items():
    _module, _, _attribute = _target.partition(":")
    main.add_command(getattr(importlib.import_module(_module), _attribute), _command)


if __name__ == "__main__":
    main()
