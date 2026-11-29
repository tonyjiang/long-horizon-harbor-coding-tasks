"""The commitment, budget, reconcile, export and zone command groups.

    plentiful commitment purchase p5.4xlarge 300 4.30 --from 2026-01 --to 2026-12
    plentiful budget set 2026-03 6000
    plentiful budget check
    plentiful reconcile import var/aws-bills/aws-bill-2026-02.csv
    plentiful reconcile run 2026-02
    plentiful reconcile show 2026-02
    plentiful export journal --month 2026-02 --format csv
    plentiful export contacts --month 2026-02
    plentiful zone health

``cli`` attaches these groups by name from ``cli.EXTRA_GROUPS``; they use its
output helpers and add their own tables to its ``COLUMNS``.
"""

from __future__ import annotations

import json
from pathlib import Path

import click

from . import budget, exports, health, reconcile
from . import cli as base
from .costs import commitments, job_costs

base.COLUMNS.update(
    {
        "commitment": [
            "id",
            "instance_type",
            "hours_per_month",
            "usd_per_hour",
            "start_month",
            "end_month",
            "note",
        ],
        "commitment_month": [
            "month",
            "commitment_id",
            "instance_type",
            "hours_per_month",
            "usd_per_hour",
            "used_seconds",
            "unused_seconds",
            "used_percent",
            "commitment_usd",
            "unused_commitment_usd",
        ],
        "budget": ["month", "budget_usd", "note", "updated_at"],
        "budget_status": [
            "month",
            "budget_usd",
            "budget_month",
            "spent_usd",
            "running_usd",
            "committed_usd",
            "days_elapsed",
            "days_in_month",
            "forecast_usd",
            "forecast_percent",
            "remaining_usd",
            "state",
        ],
        "budget_history": [
            "month",
            "budget_usd",
            "spent_usd",
            "forecast_usd",
            "forecast_percent",
            "state",
        ],
        "budget_alert": [
            "id",
            "month",
            "threshold_percent",
            "budget_usd",
            "spent_usd",
            "forecast_usd",
            "created_at",
        ],
        "aws_bill": [
            "month",
            "usage_lines",
            "fee_lines",
            "usage_usd",
            "fees_usd",
            "total_usd",
            "imported_at",
            "source",
        ],
        "reconciliation_run": [
            "id",
            "month",
            "status",
            "matched",
            "missing_on_ours",
            "missing_on_theirs",
            "drifted",
            "billed_usd",
            "booked_usd",
            "difference_usd",
            "created_at",
        ],
        "reconciliation_item": [
            "kind",
            "status",
            "aws_instance_id",
            "job_id",
            "instance_type",
            "billed_seconds",
            "expected_seconds",
            "billed_usd",
            "expected_usd",
            "difference_usd",
        ],
        "journal_export": [
            "id",
            "month",
            "format",
            "lines",
            "debit_usd",
            "credit_usd",
            "exported_at",
        ],
        "zone_health": ["zone", "window_days", "launched", "lost", "loss_percent", "avoided"],
        "contact_export": ["id", "month", "format", "accounts", "exported_at"],
    }
)

# FIXME(ines): base.pick rounds every decimal to the cent, so `reconcile show`
# prints AWS's six-place line amounts as two. The API shows them in full.
MONTH = base.MONTH
pass_state = base.pass_state
format_option = base.format_option


def _label(month: tuple[int, int] | None) -> str | None:
    return commitments.month_label(month) if month else None


# -- commitment ---------------------------------------------------------------


@click.group()
def commitment_group():
    """EC2 capacity reserved from AWS, and how much of it each month used."""


@commitment_group.command("list")
@click.option("--month", type=MONTH, help="Only commitments covering this month.")
@click.option("--type", "instance_type", help="Only this EC2 instance type.")
@format_option
@pass_state
def commitment_list(state, month, instance_type, fmt):
    rows = commitments.list_commitments(state.conn, instance_type, _label(month))
    base.print_rows(fmt, "commitment", rows)


@commitment_group.command("purchase")
@click.argument("instance_type")
@click.argument("hours_per_month", type=click.IntRange(min=1))
@click.argument("usd_per_hour")
@click.option("--from", "start_month", type=MONTH, required=True, help="First month.")
@click.option("--to", "end_month", type=MONTH, required=True, help="Last month, included.")
@click.option("--note", default="")
@format_option
@pass_state
def commitment_purchase(state, instance_type, hours_per_month, usd_per_hour, start_month,
                        end_month, note, fmt):
    """Record reserved instance-hours per month at a reserved hourly price."""
    commitment = commitments.purchase(
        state.conn, instance_type, hours_per_month, usd_per_hour, start_month, end_month, note
    )
    base.print_record(fmt, "commitment", commitment)


@commitment_group.command("end")
@click.argument("commitment_id", type=int)
@click.argument("last_month", type=MONTH)
@format_option
@pass_state
def commitment_end(state, commitment_id, last_month, fmt):
    """Cut a commitment short; LAST_MONTH becomes its final month."""
    base.print_record(fmt, "commitment", commitments.end(state.conn, commitment_id, last_month))


@commitment_group.command("utilisation")
@click.argument("month", type=MONTH, required=False)
@click.option("--open", "include_open", is_flag=True, help="Include the month in progress.")
@format_option
@pass_state
def commitment_utilisation(state, month, include_open, fmt):
    """Reserved hours used and left unused, per commitment and month."""
    job_costs.record_costs(state.conn)
    rows = commitments.utilisation(state.conn, _label(month), include_open=include_open)
    base.print_rows(fmt, "commitment_month", rows)


# -- budget -------------------------------------------------------------------


@click.group()
def budget_group():
    """The monthly AWS spend budget: burn, forecast and alerts."""


@budget_group.command("set")
@click.argument("month", type=MONTH)
@click.argument("budget_usd")
@click.option("--note", default="")
@format_option
@pass_state
def budget_set(state, month, budget_usd, note, fmt):
    base.print_record(fmt, "budget", budget.set_budget(state.conn, *month, budget_usd, note))


@budget_group.command("list")
@format_option
@pass_state
def budget_list(state, fmt):
    base.print_rows(fmt, "budget", budget.list_budgets(state.conn))


@budget_group.command("status")
@click.argument("month", type=MONTH, required=False)
@format_option
@pass_state
def budget_status(state, month, fmt):
    """Spend so far and the straight-line forecast; this month by default."""
    base.print_record(fmt, "budget_status", budget.status(state.conn, *(month or (None, None))))


@budget_group.command("history")
@format_option
@pass_state
def budget_history(state, fmt):
    """Every budgeted month with where it stands or ended."""
    base.print_rows(fmt, "budget_history", budget.history(state.conn))


@budget_group.command("check")
@format_option
@pass_state
def budget_check(state, fmt):
    """Raise the forecast alerts that are due. Meant for cron."""
    raised = budget.check(state.conn)
    if fmt == "table" and not raised:
        click.echo("no new alerts")
        return
    base.print_rows(fmt, "budget_alert", raised)


@budget_group.command("alerts")
@click.option("--month", type=MONTH)
@format_option
@pass_state
def budget_alerts(state, month, fmt):
    base.print_rows(fmt, "budget_alert", budget.alerts(state.conn, _label(month)))


# -- reconcile ----------------------------------------------------------------


@click.group()
def reconcile_group():
    """AWS's monthly bill against our job costs."""


@reconcile_group.command("import")
@click.argument("path", type=click.Path(exists=True, dir_okay=False))
@click.option("--month", type=MONTH, help="Default: the month of the first line.")
@click.option("--replace", is_flag=True, help="Replace the month's bill and forget its runs.")
@format_option
@pass_state
def reconcile_import(state, path, month, replace, fmt):
    """Store a month's bill. The file is imported whole or not at all."""
    try:
        bill = reconcile.import_file(state.conn, path, _label(month), replace)
    except reconcile.BillRejected as exc:
        for error in exc.errors:
            click.echo(str(error), err=True)
        raise click.ClickException(
            f"{len(exc.errors)} problem(s) in the file; nothing was imported"
        ) from exc
    base.print_record(fmt, "aws_bill", bill)


@reconcile_group.command("bills")
@format_option
@pass_state
def reconcile_bills(state, fmt):
    base.print_rows(fmt, "aws_bill", reconcile.bills(state.conn))


@reconcile_group.command("run")
@click.argument("month", type=MONTH)
@format_option
@pass_state
def reconcile_run(state, month, fmt):
    """Compare the month's bill with our books, line by line."""
    base.print_record(fmt, "reconciliation_run", reconcile.run(state.conn, *month))


@reconcile_group.command("show")
@click.argument("month", type=MONTH)
@click.option("--status", type=click.Choice(reconcile.ITEM_STATUSES))
@click.option("--all", "everything", is_flag=True, help="Matched lines too.")
@click.option("--findings", is_flag=True, help="Only lines that did not match (the default).")
@format_option
@pass_state
def reconcile_show(state, month, status, everything, findings, fmt):
    """The latest run for a month, and the lines that did not match."""
    if everything and findings:
        raise click.UsageError("give --all or --findings, not both")
    run = reconcile.latest(state.conn, _label(month))
    found = reconcile.items(
        state.conn, run["id"], status, findings_only=not (everything or status)
    )
    if fmt == "json":
        data = base.pick("reconciliation_run", run)
        data["items"] = [base.pick("reconciliation_item", item) for item in found]
        click.echo(json.dumps(data, indent=2))
        return
    base.print_record(fmt, "reconciliation_run", run)
    click.echo("")
    base.print_rows(fmt, "reconciliation_item", found)


@reconcile_group.command("expected")
@click.argument("month", type=MONTH)
@click.option("--out", type=click.Path(dir_okay=False), help="Write here instead of printing.")
@pass_state
def reconcile_expected(state, month, out):
    """The bill we expect for a month, in AWS's file format."""
    text = reconcile.render_csv(reconcile.expected_lines(state.conn, *month))
    if out:
        Path(out).write_text(text)
        click.echo(f"wrote {out}")
    else:
        click.echo(text.rstrip("\n"))


# -- export -------------------------------------------------------------------


@click.group()
def export_group():
    """Files for accounting and for the CRM."""


@export_group.command("journal")
@click.option("--month", type=MONTH, required=True)
@click.option("--format", "fmt", type=click.Choice(exports.FORMATS), default="json",
              show_default=True)
@click.option("--out", type=click.Path(dir_okay=False), help="Write here instead of printing.")
@pass_state
def export_journal(state, month, fmt, out):
    """The month's journal: revenue per customer, AWS cost, debits equal to credits."""
    text, _ = exports.export_journal(state.conn, *month, fmt)
    if out:
        Path(out).write_text(text)
        click.echo(f"wrote {out}")
    else:
        click.echo(text.rstrip("\n"))


@export_group.command("contacts")
@click.option("--month", type=MONTH, required=True)
@click.option("--format", "fmt", type=click.Choice(exports.FORMATS), default="json",
              show_default=True)
@click.option("--out", type=click.Path(dir_okay=False), help="Write here instead of printing.")
@pass_state
def export_contacts(state, month, fmt, out):
    """The month's contacts for the CRM: each account and its primary contact."""
    text, _ = exports.export_contacts(state.conn, *month, fmt)
    if out:
        Path(out).write_text(text)
        click.echo(f"wrote {out}")
    else:
        click.echo(text.rstrip("\n"))


@export_group.command("list")
@click.option("--month", type=MONTH)
@click.option("--kind", type=click.Choice(("journal", "contacts")), default="journal",
              show_default=True)
@format_option
@pass_state
def export_list(state, month, kind, fmt):
    """Journals (or contacts files) handed over so far."""
    if kind == "contacts":
        base.print_rows(fmt, "contact_export", exports.contact_history(state.conn, _label(month)))
        return
    base.print_rows(fmt, "journal_export", exports.history(state.conn, _label(month)))


# -- zone ---------------------------------------------------------------------


@click.group()
def zone_group():
    """Availability zones as placement sees them."""


@zone_group.command("health")
@click.option("--window-days", type=click.IntRange(min=1), help="Default: the configured window.")
@format_option
@pass_state
def zone_health(state, window_days, fmt):
    """Instance-loss rate per zone, and which zones placement is avoiding."""
    base.print_rows(fmt, "zone_health", health.zone_scores(state.conn, state.aws, window_days))
