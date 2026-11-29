"""The webhook, digest and ratelimit command groups.

    plentiful webhook set 2 https://hooks.example.com/plentiful
    plentiful webhook deliver
    plentiful webhook list --status failed
    plentiful digest send
    plentiful ratelimit list
    plentiful ratelimit set growth 120 240

``webhook deliver`` and ``digest send`` are meant for cron: the first every
minute, the second every morning. ``cli`` attaches these groups from
``cli.EXTRA_GROUPS`` like the finance ones.
"""

from __future__ import annotations

from datetime import date

import click

from . import accounts, digest, ratelimit, webhooks
from . import cli as base

base.COLUMNS.update(
    {
        "webhook_delivery": [
            "id",
            "account_id",
            "event_id",
            "event_name",
            "status",
            "attempts",
            "next_attempt_at",
            "delivered_at",
            "last_error",
        ],
        "webhook_account": ["id", "name", "webhook_url"],
        "rate_limit_tier": ["tier", "requests_per_minute", "burst", "updated_at"],
        "digest": ["id", "day", "account_id", "recipient", "evaluations", "outbox_id",
                   "created_at"],
    }
)

pass_state = base.pass_state
format_option = base.format_option


class _Day(click.ParamType):
    name = "day"

    def convert(self, value, param, ctx):
        if isinstance(value, date):
            return value
        try:
            return date.fromisoformat(value)
        except ValueError:
            self.fail(f"{value!r} must be a day such as 2026-03-02", param, ctx)


DAY = _Day()


# -- webhook ------------------------------------------------------------------


@click.group()
def webhook_group():
    """Evaluation events posted to customers' webhook URLs."""


@webhook_group.command("set")
@click.argument("account_id", type=int)
@click.argument("url")
@format_option
@pass_state
def webhook_set(state, account_id, url, fmt):
    """Post the account's evaluation events to URL from now on."""
    base.print_record(fmt, "webhook_account", accounts.set_webhook_url(state.conn, account_id, url))


@webhook_group.command("clear")
@click.argument("account_id", type=int)
@format_option
@pass_state
def webhook_clear(state, account_id, fmt):
    """Stop posting the account's events. Deliveries already queued still go."""
    base.print_record(
        fmt, "webhook_account", accounts.set_webhook_url(state.conn, account_id, None)
    )


@webhook_group.command("list")
@click.option("--account", "account_id", type=int)
@click.option("--status", type=click.Choice(webhooks.STATUSES))
@click.option("--limit", type=click.IntRange(min=1), default=50, show_default=True)
@format_option
@pass_state
def webhook_list(state, account_id, status, limit, fmt):
    """Deliveries, newest first."""
    base.print_rows(fmt, "webhook_delivery", webhooks.deliveries(state.conn, account_id, status,
                                                                 limit))


@webhook_group.command("deliver")
@format_option
@pass_state
def webhook_deliver(state, fmt):
    """Attempt every delivery that is due. Meant for cron."""
    attempted = webhooks.deliver_due(state.conn)
    if fmt == "table" and not attempted:
        click.echo("nothing due")
        return
    base.print_rows(fmt, "webhook_delivery", attempted)


# -- digest -------------------------------------------------------------------


@click.group()
def digest_group():
    """The daily digest of finished evaluations."""


@digest_group.command("send")
@click.option("--day", type=DAY, help="Default: yesterday.")
@format_option
@pass_state
def digest_send(state, day, fmt):
    """Queue the day's digests that have not gone out. Meant for cron."""
    created = digest.send(state.conn, day)
    if fmt == "table" and not created:
        click.echo("no new digests")
        return
    base.print_rows(fmt, "digest", created)


@digest_group.command("list")
@click.option("--day", type=DAY)
@click.option("--account", "account_id", type=int)
@format_option
@pass_state
def digest_list(state, day, account_id, fmt):
    base.print_rows(fmt, "digest", digest.history(state.conn, day and day.isoformat(),
                                                  account_id))


# -- ratelimit ----------------------------------------------------------------


@click.group()
def ratelimit_group():
    """Rate limit tiers: ordering and quoting, per API key."""


@ratelimit_group.command("list")
@format_option
@pass_state
def ratelimit_list(state, fmt):
    base.print_rows(fmt, "rate_limit_tier", ratelimit.tiers(state.conn))


@ratelimit_group.command("set")
@click.argument("tier")
@click.argument("requests_per_minute", type=click.IntRange(min=1))
@click.argument("burst", type=click.IntRange(min=1))
@format_option
@pass_state
def ratelimit_set(state, tier, requests_per_minute, burst, fmt):
    """Create a tier or change its limits."""
    entry = ratelimit.set_tier_limits(state.conn, tier, requests_per_minute, burst)
    base.print_record(fmt, "rate_limit_tier", entry)
