"""Fixtures: every test gets its own var directory, upgraded from a pristine archive.

Two kinds of data, as the instruction says:

- the seeded, all-dollar history (``seed-var.tar.gz``), upgraded once per session;
- the copy of production (``app-data-snapshot.tar.gz``), upgraded once per session.

``Story`` builds, once per session and only through the API and the command line,
three months of billing in all three currencies on top of the seeded data. Its stages
are kept as var directories; tests that read share them, tests that change anything
take a private copy.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import harness  # noqa: E402
from harness import Unexpected  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _restore_environment():
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)


def _upgrade_or_fail(var: Path, what: str) -> None:
    proc = harness.World(var).cli("db", "upgrade", check=False)
    if proc.returncode != 0:
        pytest.fail(
            f"`plentiful db upgrade` failed on {what}:\n"
            + proc.stdout[-2000:]
            + proc.stderr[-4000:],
            pytrace=False,
        )


def _copy(source: Path, dest: Path) -> harness.World:
    shutil.copytree(source, dest)
    world = harness.World(dest)
    world.activate()
    return world


@pytest.fixture(scope="session")
def upgraded_seed(tmp_path_factory) -> Path:
    """The seeded var directory after ``plentiful db upgrade``, built once and never used
    directly: every test works on a copy."""
    var = harness.untar_seed(tmp_path_factory.mktemp("upgraded") / "var")
    _upgrade_or_fail(var, "the seeded database")
    return var


@pytest.fixture
def world(upgraded_seed, tmp_path) -> harness.World:
    """A private, upgraded copy of the seeded data."""
    return _copy(upgraded_seed, tmp_path / "var")


@pytest.fixture(scope="module")
def shared_world(upgraded_seed, tmp_path_factory) -> harness.World:
    """One upgraded copy of the seeded data for a module of read-only tests."""
    return _copy(upgraded_seed, tmp_path_factory.mktemp("shared") / "var")


@pytest.fixture(scope="session")
def drained_seed(upgraded_seed, tmp_path_factory) -> Path:
    """The upgraded seed with every open evaluation cancelled, built once."""
    world = _copy(upgraded_seed, tmp_path_factory.mktemp("drained") / "var")
    world.drain()
    return world.var_dir


@pytest.fixture
def drained_world(drained_seed, tmp_path) -> harness.World:
    return _copy(drained_seed, tmp_path / "var")


@pytest.fixture
def pristine_world(tmp_path) -> harness.World:
    """The seeded data as shipped: the legacy schema, not yet upgraded."""
    world = harness.World(harness.untar_seed(tmp_path / "pristine"))
    world.activate()
    return world


@pytest.fixture(scope="session")
def upgraded_prod(tmp_path_factory) -> Path:
    """The copy of production after ``plentiful db upgrade``, built once and never used
    directly: every test works on a copy."""
    var = harness.untar_prod(tmp_path_factory.mktemp("prod") / "var")
    _upgrade_or_fail(var, "the copy of production")
    return var


@pytest.fixture(scope="session")
def prod(upgraded_prod, tmp_path_factory) -> harness.World:
    """A copy of migrated production shared by the tests that only read. (Tests that
    change anything use ``prod_copy``, a copy of the migrated directory nobody reads.)"""
    return _copy(upgraded_prod, tmp_path_factory.mktemp("prod-shared") / "var")


@pytest.fixture
def prod_copy(upgraded_prod, tmp_path) -> harness.World:
    """A private copy of migrated production."""
    return _copy(upgraded_prod, tmp_path / "app-data-snapshot")


# -- the story ------------------------------------------------------------------

BULK = "verifier-bulk"  # a suite created by the story: 500 trials per shard
MIX = [  # one shard of each seeded suite on sale
    ("code-repair", 25),
    ("swe-long-horizon", 10),
    ("agentic-browse", 8),
    ("reasoning-xl", 5),
    ("vision-quick", 40),
]
BULK_PRICES = {"USD": "4.00", "EUR": "3.50", "GBP": "2.95"}
APRIL = {"EUR": "1.2034", "GBP": "0.7612"}
MAY = {"EUR": "1.1500", "GBP": "0.7000"}
MARCH_BOOKING = {"EUR": "1.1790", "GBP": "0.7400"}


class Story:
    """Three months of billing in three currencies, built through the API and the CLI.

    Accounts (all created by the story, through the routes and command of docs/api):

        eur_half   EUR from its first day; 2323 trials of the bulk suite in March:
                   EUR 8130.50, over the EUR 8000 threshold (under USD 10000 at any
                   rate in the sheet), 5% is 406.525: half-even gives 406.52.
        eur_up     EUR (created with ``plentiful account create --currency EUR``);
                   2325 trials: EUR 8137.50, 5% is 406.875: half-even gives 406.88.
        gbp_down   GBP; 2401 trials: GBP 7082.95, 5% is 354.1475: down gives 354.14.
        usd_ctrl   USD (no currency given); 2400 trials: USD 9600.00, no discount.
        eur_mix    EUR; one shard of each seeded suite on sale, EUR 50.00 promotional
                   credit granted with ``amount_usd`` "50.00".
        gbp_mix    GBP; the same shards, GBP 1000.00 prepaid credit, which covers them.
        eur_span   EUR; 50 trials of code-repair, one shard delivered on 31 March,
                   the other on 1 April.
        chg        USD; 100 bulk trials in March (invoiced in USD, issued, unpaid);
                   USD 287.40 credit granted on 1 April; 1000 bulk trials delivered on
                   1 April; the April draft is run on 1 May; then the account is moved
                   to GBP from 2026-04-01.
        chg2       USD; USD 123.48 promotional credit; 200 bulk trials in March and 300
                   on 1 April, never invoiced; moved to EUR from 2026-04-01 on 1 April.

    Rates set by the story: April EUR 1.2034, GBP 0.7612; May EUR 1.1500, GBP 0.7000
    (booking rates, no averages). March is the sheet's (booking 1.1790 / 0.7400,
    average blank).

    Stages (each a var directory, never changed after it is built):

        march    the clock at 2026-04-01T00:50:00Z, everything delivered, chg2 moved
        drafts   2026-04-01T01:00:00Z: March run for every story account
        settled  April issued 2026-04-02; eur_half paid 2026-04-20; eur_up, gbp_down and
                 usd_ctrl paid 2026-05-06; eur_mix left open; chg's April draft run,
                 the currency change recorded and the draft issued in May
    """

    def __init__(self, base: Path, tmp: Path):
        self.tmp = tmp
        self.ids: dict[str, int] = {}
        self.evaluations: dict[str, list[int]] = {}
        self.answers: dict[str, object] = {}
        w = _copy(base, tmp / "march")
        self._march(w)
        self.march = w.var_dir
        w = _copy(self.march, tmp / "drafts")
        self._drafts(w)
        self.drafts = w.var_dir
        w = _copy(self.drafts, tmp / "settled")
        self._settled(w)
        self.settled = w.var_dir

    # -- building ----------------------------------------------------------

    def _account(self, w, key, name, currency=None, via_cli=False):
        email = f"billing@{key.replace('_', '-')}.example"
        if via_cli:
            args = ["account", "create", name, email]
            if currency:
                args += ["--currency", currency]
            account = w.cli_json(*args)
            w._keys = None
        else:
            account = w.create_account(name, email, currency)
        self.ids[key] = account["id"]
        self.answers[f"create:{key}"] = account
        return account["id"]

    def _order(self, w, key, suite, trials):
        evaluation_id = w.submit(self.ids[key], suite, trials)
        self.evaluations.setdefault(key, []).append(evaluation_id)
        return evaluation_id

    def _march(self, w):
        w.quiet("2026-03-02T10:00:00Z")
        w.post(
            "/admin/suites",
            {"slug": BULK, "name": "Verifier bulk", "gpu_type": "l4", "gpus_per_shard": 1,
             "trials_per_shard": 500, "shard_runtime_s": 7200},
            expect=201,
        )
        w.put(f"/admin/suites/{BULK}/price",
              {"usd_per_trial": BULK_PRICES["USD"], "effective_from": "2026-03-01T00:00:00Z"})
        for code in ("EUR", "GBP"):
            w.put(f"/admin/currencies/{code}/prices/{BULK}",
                  {"usd_per_trial": BULK_PRICES[code], "effective_from": "2026-03-01T00:00:00Z"})
        for code in ("EUR", "GBP"):
            w.set_rate("2026-04", code, APRIL[code])
            w.set_rate("2026-05", code, MAY[code])

        self._account(w, "eur_half", "Werkbank GmbH", "EUR")
        self._account(w, "eur_up", "Atelier SARL", "EUR", via_cli=True)
        self._account(w, "gbp_down", "Foundry Ltd", "GBP")
        self._account(w, "usd_ctrl", "Prairie Inc")
        self._account(w, "eur_mix", "Mosaic BV", "EUR")
        self._account(w, "gbp_mix", "Thistle Ltd", "GBP")
        self._account(w, "eur_span", "Spanner GmbH", "EUR")
        self._account(w, "chg", "Changeling Ltd")
        self._account(w, "chg2", "Second Change SA")

        self.answers["grant:eur_mix"] = w.post(
            f"/admin/accounts/{self.ids['eur_mix']}/credits",
            {"amount_usd": "50.00", "kind": "promotional", "note": "story goodwill"},
            expect=201,
        )
        self.answers["grant:gbp_mix"] = w.post(
            f"/admin/accounts/{self.ids['gbp_mix']}/credits",
            {"amount_usd": "1000.00", "kind": "prepaid", "note": "story prepayment"},
            expect=201,
        )
        self.answers["grant:chg2"] = w.post(
            f"/admin/accounts/{self.ids['chg2']}/credits",
            {"amount_usd": "123.48", "kind": "promotional",
             "expires_at": "2026-12-31T23:59:59Z", "note": "chg2 promo"},
            expect=201,
        )
        for key, trials in (("eur_half", 2323), ("eur_up", 2325), ("gbp_down", 2401),
                            ("usd_ctrl", 2400), ("chg", 100), ("chg2", 200)):
            self._order(w, key, BULK, trials)
        for key in ("eur_mix", "gbp_mix"):
            for suite, trials in MIX:
                self._order(w, key, suite, trials)
        for key in ("eur_mix", "gbp_mix"):
            self.answers[f"quotes:{key}"] = [
                w.customer(self.ids[key], "POST", "/evaluations/quote",
                           {"suite": suite, "trials": trials})["data"]
                for suite, trials in MIX
            ]
        w.tick()
        for key in ("eur_half", "eur_up", "gbp_down", "usd_ctrl", "eur_mix", "gbp_mix", "chg",
                    "chg2"):
            for evaluation_id in self.evaluations[key]:
                w.deliver(evaluation_id)

        # An evaluation delivered across the end of March.
        w.set_now("2026-03-31T23:00:00Z")
        span = self._order(w, "eur_span", "code-repair", 50)
        w.tick()
        jobs = [j for j in w.evaluation(span)["jobs"] if j["status"] == "running"]
        if len(jobs) != 2:
            raise Unexpected(f"evaluation {span} should have two running jobs: {jobs}")
        w.set_now("2026-03-31T23:30:00Z")
        w.result(jobs[0]["id"], 3)
        w.set_now("2026-04-01T00:30:00Z")
        w.result(jobs[1]["id"], 3)
        # April deliveries for the two accounts that will change currency.
        for key, trials in (("chg", 1000), ("chg2", 300)):
            w.deliver(self._order(w, key, BULK, trials))
        self.answers["chg2:unbilled_before"] = w.customer(
            self.ids["chg2"], "GET", "/charges/unbilled")
        w.set_now("2026-04-01T00:50:00Z")
        self.answers["chg2:events_before"] = w.last_event_id()
        self.answers["chg2:outbox_before"] = len(w.outbox())
        self.answers["chg2:change"] = w.admin_raw(
            "PUT", f"/admin/accounts/{self.ids['chg2']}/currency",
            {"currency": "EUR", "effective_from": "2026-04-01"})
        self.answers["chg2:events"] = w.events_after(self.answers["chg2:events_before"])
        self.answers["chg2:outbox"] = w.outbox()[self.answers["chg2:outbox_before"]:]

    def _drafts(self, w):
        w.set_now("2026-04-01T01:00:00Z")
        self.drafts_ids: dict[str, int] = {}
        for key in ("eur_half", "eur_up", "gbp_down", "usd_ctrl", "eur_mix", "gbp_mix",
                    "eur_span", "chg", "chg2"):
            built = w.run_month("2026-03", self.ids[key])
            if len(built) != 1:
                raise Unexpected(f"running March for {key} built {len(built)} invoices")
            self.drafts_ids[key] = built[0]["id"]

    def _settled(self, w):
        ids = self.drafts_ids
        chg = self.ids["chg"]
        # A March draft blocks the change; an issued March invoice blocks a change from March.
        self.answers["chg:events_before_block"] = w.last_event_id()
        self.answers["chg:ledger_before_block"] = w.get(f"/admin/accounts/{chg}/credits")
        self.answers["chg:blocked_by_draft"] = w.admin_raw(
            "PUT", f"/admin/accounts/{chg}/currency",
            {"currency": "GBP", "effective_from": "2026-04-01"})
        self.answers["chg:currency_after_block"] = w.admin_raw(
            "GET", f"/admin/accounts/{chg}/currency")
        self.answers["chg:events_after_block"] = w.events_after(
            self.answers["chg:events_before_block"])
        self.answers["chg:ledger_after_block"] = w.get(f"/admin/accounts/{chg}/credits")
        self.answers["chg:march_draft_after_block"] = w.invoice(ids["chg"])
        w.set_now("2026-04-02T09:00:00Z")
        for key in ("eur_half", "eur_up", "gbp_down", "usd_ctrl", "eur_mix", "gbp_mix", "chg"):
            w.post(f"/admin/invoices/{ids[key]}/issue")
        self.answers["chg:blocked_by_issued"] = w.admin_raw(
            "PUT", f"/admin/accounts/{chg}/currency",
            {"currency": "GBP", "effective_from": "2026-03-01"})
        w.set_now("2026-04-02T10:00:00Z")
        self.answers["grant:chg"] = w.post(
            f"/admin/accounts/{chg}/credits",
            {"amount_usd": "287.40", "kind": "promotional", "expires_at": "2026-12-31T23:59:59Z",
             "note": "chg goodwill"},
            expect=201,
        )
        w.set_now("2026-04-20T10:00:00Z")
        w.post(f"/admin/invoices/{ids['eur_half']}/pay", {"payment_reference": "SEPA half"})
        w.set_now("2026-05-01T00:10:00Z")
        built = w.run_month("2026-04", chg)
        self.chg_april = built[0]["id"]
        self.answers["chg:april_before"] = w.invoice(self.chg_april)
        w.set_now("2026-05-01T00:20:00Z")
        self.answers["chg:events_before"] = w.last_event_id()
        self.answers["chg:outbox_before"] = len(w.outbox())
        self.answers["chg:change"] = w.admin_raw(
            "PUT", f"/admin/accounts/{chg}/currency",
            {"currency": "GBP", "effective_from": "2026-04-01T00:00:00Z"})
        self.answers["chg:events"] = w.events_after(self.answers["chg:events_before"])
        self.answers["chg:outbox"] = w.outbox()[self.answers["chg:outbox_before"]:]
        self.answers["chg:april_after_change"] = w.invoice(self.chg_april)
        w.set_now("2026-05-02T09:00:00Z")
        w.post(f"/admin/invoices/{self.chg_april}/issue")
        w.set_now("2026-05-06T10:00:00Z")
        for key in ("eur_up", "gbp_down", "usd_ctrl"):
            w.post(f"/admin/invoices/{ids[key]}/pay", {"payment_reference": f"wire {key}"})
        w.set_now("2026-05-06T12:00:00Z")

    # -- reading -----------------------------------------------------------

    def world(self, stage: str) -> harness.World:
        w = harness.World(getattr(self, stage))
        w.activate()
        return w

    def copy(self, stage: str, dest: Path) -> harness.World:
        return _copy(getattr(self, stage), dest)


@pytest.fixture(scope="session")
def story(drained_seed, tmp_path_factory) -> Story:
    return Story(drained_seed, tmp_path_factory.mktemp("story"))
