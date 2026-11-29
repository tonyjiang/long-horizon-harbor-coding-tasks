"""Drives the Plentiful control plane strictly from outside.

Everything the verifier does to the app goes through this module:

- the API, through ``plentiful.api.create_app().test_client()``;
- the ``plentiful`` command, as a subprocess;
- the clock file ``<var_dir>/now``;
- files in the var directory;
- two narrow database reads, both for the migration tests: ``schema_migrations``,
  and whole-schema / whole-table dumps to prove a downgrade restored everything.

No other ``plentiful`` internals are imported.
"""

from __future__ import annotations

import csv
import inspect
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SEED_TAR = TESTS_DIR / "seed-var.tar.gz"
PROD_TAR = TESTS_DIR / "app-data-snapshot.tar.gz"
EXPECTED_DIR = TESTS_DIR / "expected"
ADMIN_TOKEN = "verifier-admin-token"

LEGACY_MIGRATIONS = ["0001", "0002", "0003", "0004", "0005", "0006", "0007", "0008", "0009"]

# Seeded accounts (the seed is deterministic).
MERIDIAN = 2
HALCYON = 3

# Suites in the seed: slug -> (gpu_type, gpus per shard, trials per shard)
SUITES = {
    "swe-long-horizon": ("a10g", 2, 10),
    "code-repair": ("a10g", 1, 25),
    "vision-quick": ("l4", 1, 40),
    "doc-understanding": ("l4", 2, 20),  # retired in the seed
    "reasoning-xl": ("h100", 1, 5),
    "agentic-browse": ("h100", 2, 8),
}
GPU_TYPES = ("a10g", "h100", "l4")
CURRENCIES = ("EUR", "GBP", "USD")

# docs/pricing and docs/finance, as the documents state them.
PRICE_LISTS = {
    "EUR": [
        ("swe-long-horizon", "10.40", "2025-10-27T09:00:00Z"),
        ("code-repair", "5.20", "2025-10-27T09:00:00Z"),
        ("vision-quick", "3.50", "2025-10-27T09:00:00Z"),
        ("doc-understanding", "4.80", "2025-10-27T09:00:00Z"),
        ("reasoning-xl", "15.60", "2025-10-27T09:00:00Z"),
        ("agentic-browse", "13.00", "2025-12-01T09:00:00Z"),
        ("swe-long-horizon", "11.70", "2026-01-15T00:00:00Z"),
    ],
    "GBP": [
        ("swe-long-horizon", "8.75", "2025-10-27T09:00:00Z"),
        ("code-repair", "4.35", "2025-10-27T09:00:00Z"),
        ("vision-quick", "2.95", "2025-10-27T09:00:00Z"),
        ("doc-understanding", "4.00", "2025-10-27T09:00:00Z"),
        ("reasoning-xl", "13.00", "2025-10-27T09:00:00Z"),
        ("agentic-browse", "10.90", "2025-12-01T09:00:00Z"),
        ("swe-long-horizon", "9.80", "2026-01-15T00:00:00Z"),
    ],
}
TIERS = {
    "USD": [("0.00", "0.00"), ("10000.00", "5.00"), ("50000.00", "10.00")],
    "EUR": [("0.00", "0.00"), ("8000.00", "5.00"), ("40000.00", "10.00")],
    "GBP": [("0.00", "0.00"), ("7000.00", "5.00"), ("35000.00", "10.00")],
}
FX_SHEET = [  # month, base, quote, booking, average
    ("2025-10", "EUR", "USD", "1.1680", "1.1635"),
    ("2025-10", "USD", "GBP", "0.7450", "0.7490"),
    ("2025-11", "EUR", "USD", "1.1560", "1.1575"),
    ("2025-11", "USD", "GBP", "0.7610", "0.7600"),
    ("2025-12", "EUR", "USD", "1.1600", "1.1710"),
    ("2025-12", "USD", "GBP", "0.7550", "0.7480"),
    ("2026-01", "EUR", "USD", "1.1745", "1.1690"),
    ("2026-01", "USD", "GBP", "0.7430", "0.7410"),
    ("2026-02", "EUR", "USD", "1.1850", "1.1820"),
    ("2026-02", "USD", "GBP", "0.7300", "0.7350"),
    ("2026-03", "EUR", "USD", "1.1790", None),
    ("2026-03", "USD", "GBP", "0.7400", None),
]

_ENV_TO_DROP = (
    "PLENTIFUL_DB",
    "PLENTIFUL_AWS_STATE",
    "PLENTIFUL_AWS_REGION",
    "PLENTIFUL_AWS_ACCOUNT_ID",
    "PLENTIFUL_MAX_START_ATTEMPTS",
    "PLENTIFUL_OPS_EMAIL",
    "PLENTIFUL_LOW_QUOTA_THRESHOLD",
    "PLENTIFUL_API_PAGE_SIZE",
    "PLENTIFUL_API_MAX_PAGE_SIZE",
    "PLENTIFUL_LEGACY_COSTING",
    "PLENTIFUL_COST_RATE_SOURCES",
    "PLENTIFUL_ZONE_LOSS_THRESHOLD_PERCENT",
)

CLI_TIMEOUT_S = 300


def plentiful_command() -> list[str]:
    found = shutil.which("plentiful")
    return [found] if found else [sys.executable, "-m", "plentiful.cli"]


def _untar(archive: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as tar:
        tar.extractall(dest, filter="data")
    return dest


def untar_seed(dest: Path) -> Path:
    """Unpack the pristine seeded var directory (legacy schema) into ``dest``."""
    return _untar(SEED_TAR, dest)


def untar_prod(dest: Path) -> Path:
    """Unpack the pristine copy of production (legacy schema, the evidence files and the
    clock) into ``dest``."""
    return _untar(PROD_TAR, dest)


def expected(name: str):
    return json.loads((EXPECTED_DIR / name).read_text())


# -- money, as the documents define it ------------------------------------------

D = Decimal
CENT = Decimal("0.01")
_RULES = {"USD": ROUND_HALF_UP, "EUR": ROUND_HALF_EVEN, "GBP": ROUND_DOWN}


def dec(value) -> Decimal:
    return Decimal(str(value))


def text(value) -> str:
    return format(dec(value).quantize(CENT), "f")


def customer_round(value, currency: str) -> str:
    """International terms 4.2 / decision 0010: USD half up, EUR half even, GBP down."""
    return format(dec(value).quantize(CENT, rounding=_RULES[currency]), "f")


def books_round(value) -> str:
    """Dollar figures in the books: half up to the cent (0008, 0010)."""
    return format(dec(value).quantize(CENT, rounding=ROUND_HALF_UP), "f")


def to_usd_exact(amount, currency: str, rate: str) -> Decimal:
    """finance/README.md: multiply when the currency is the base (EUR,USD), divide when it
    is the quote (USD,GBP). Not rounded."""
    if currency == "USD":
        return dec(amount)
    if currency == "EUR":
        return dec(amount) * dec(rate)
    return dec(amount) / dec(rate)


def to_usd(amount, currency: str, rate: str) -> str:
    return books_round(to_usd_exact(amount, currency, rate))


def from_usd_exact(amount_usd, currency: str, rate: str) -> Decimal:
    if currency == "USD":
        return dec(amount_usd)
    if currency == "EUR":
        return dec(amount_usd) / dec(rate)
    return dec(amount_usd) * dec(rate)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def cases(argnames: str, argvalues, ids=None):
    """Like ``pytest.mark.parametrize``, but each case becomes a test function of its own,
    named ``<test>__<case>``.

    The CTRF plugin in the image reports parametrized tests under the name before the
    bracket, so twenty cases would show as one result. Separate functions keep the
    report one line per case.
    """
    names = [name.strip() for name in argnames.split(",")]
    module = inspect.stack()[1].frame.f_globals

    def decorator(function):
        fixtures = [p for p in inspect.signature(function).parameters if p not in names]
        for index, values in enumerate(argvalues):
            if len(names) == 1:
                values = (values,)
            label = ids[index] if ids else "-".join(str(v) for v in values)
            label = re.sub(r"[^A-Za-z0-9]+", "_", str(label)).strip("_")

            def case(request, _values=tuple(values)):
                kwargs = {name: request.getfixturevalue(name) for name in fixtures}
                kwargs.update(zip(names, _values))
                return function(**kwargs)

            case.__name__ = case.__qualname__ = f"{function.__name__}__{label}"
            case.__doc__ = function.__doc__
            case.__module__ = function.__module__
            for mark in getattr(function, "pytestmark", []):
                case = mark(case)
            if case.__name__ in module:
                raise ValueError(f"two cases are both called {case.__name__}")
            module[case.__name__] = case
        return None  # only the cases are collected

    return decorator


class Unexpected(AssertionError):
    """The app answered with a status the test did not expect."""


class World:
    """One var directory and every outside handle on it."""

    def __init__(self, var_dir: Path):
        self.var_dir = Path(var_dir)
        self._client = None
        self._keys: dict[int, str] | None = None

    # -- environment --------------------------------------------------------

    def activate(self) -> None:
        """Point this process at the var directory. Called before every in-process use."""
        for name in _ENV_TO_DROP:
            os.environ.pop(name, None)
        os.environ["PLENTIFUL_VAR_DIR"] = str(self.var_dir)
        os.environ["PLENTIFUL_ADMIN_TOKEN"] = ADMIN_TOKEN

    def env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in _ENV_TO_DROP}
        env["PLENTIFUL_VAR_DIR"] = str(self.var_dir)
        env["PLENTIFUL_ADMIN_TOKEN"] = ADMIN_TOKEN
        return env

    # -- CLI ----------------------------------------------------------------

    def cli(self, *args, check: bool = True) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            [*plentiful_command(), *[str(a) for a in args]],
            env=self.env(),
            capture_output=True,
            text=True,
            timeout=CLI_TIMEOUT_S,
            cwd=str(self.var_dir),
        )
        if check and proc.returncode != 0:
            raise Unexpected(
                f"`plentiful {' '.join(str(a) for a in args)}` exited {proc.returncode}\n"
                f"stdout: {proc.stdout[-2000:]}\nstderr: {proc.stderr[-2000:]}"
            )
        return proc

    def cli_json(self, *args):
        proc = self.cli(*args, "--format", "json")
        try:
            return json.loads(proc.stdout)
        except ValueError:
            raise Unexpected(
                f"`plentiful {' '.join(str(a) for a in args)} --format json` did not print"
                f" JSON:\n{proc.stdout[:2000]}"
            ) from None

    def upgrade(self) -> subprocess.CompletedProcess:
        return self.cli("db", "upgrade")

    # -- API ----------------------------------------------------------------

    @property
    def client(self):
        self.activate()
        if self._client is None:
            from plentiful.api import create_app

            self._client = create_app().test_client()
        return self._client

    def request(self, token: str | None, method: str, path: str, body=None):
        """``(status, parsed JSON or None)`` for one API call. ``path`` is below /v1."""
        self.activate()
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        kwargs = {"headers": headers}
        if body is not None:
            kwargs["json"] = body
        response = self.client.open("/v1" + path, method=method, **kwargs)
        return response.status_code, response.get_json(silent=True)

    def request_text(self, token: str | None, method: str, path: str):
        """``(status, body text)`` for a route that may answer with something other than JSON."""
        self.activate()
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        response = self.client.open("/v1" + path, method=method, headers=headers)
        return response.status_code, response.get_data(as_text=True)

    def admin_raw(self, method: str, path: str, body=None):
        return self.request(ADMIN_TOKEN, method, path, body)

    def admin(self, method: str, path: str, body=None, expect: int = 200) -> dict:
        """The whole response body of an admin call that must answer ``expect``."""
        status, payload = self.admin_raw(method, path, body)
        if status != expect:
            raise Unexpected(
                f"{method} /v1{path} {json.dumps(body) if body is not None else ''}"
                f" answered {status}, expected {expect}: {json.dumps(payload)[:1500]}"
            )
        if not isinstance(payload, dict):
            raise Unexpected(f"{method} /v1{path} did not answer with a JSON object")
        return payload

    def get(self, path: str):
        """``data`` of an admin GET."""
        return self._data("GET", path, self.admin("GET", path))

    def post(self, path: str, body=None, expect: int = 200):
        return self._data("POST", path, self.admin("POST", path, body, expect))

    def put(self, path: str, body=None, expect: int = 200):
        return self._data("PUT", path, self.admin("PUT", path, body, expect))

    def delete(self, path: str, expect: int = 200):
        return self._data("DELETE", path, self.admin("DELETE", path, None, expect))

    @staticmethod
    def _data(method: str, path: str, payload: dict):
        if "data" not in payload:
            raise Unexpected(f"{method} /v1{path} has no 'data' envelope: {str(payload)[:500]}")
        return payload["data"]

    def keys(self) -> dict[int, str]:
        """Account id -> API key, read from the existing admin accounts route."""
        if self._keys is None:
            rows = self.pages("/admin/accounts")
            self._keys = {row["id"]: row["api_key"] for row in rows}
        return self._keys

    def customer_raw(self, account_id: int, method: str, path: str, body=None):
        return self.request(self.keys()[account_id], method, path, body)

    def customer(self, account_id: int, method: str, path: str, body=None, expect: int = 200):
        status, payload = self.customer_raw(account_id, method, path, body)
        if status != expect:
            raise Unexpected(
                f"customer {account_id}: {method} /v1{path} answered {status},"
                f" expected {expect}: {json.dumps(payload)[:1500]}"
            )
        return payload

    def pages(self, path: str) -> list[dict]:
        """Every row of a cursor-paginated admin list (``path`` may carry filters)."""
        rows, cursor = [], None
        separator = "&" if "?" in path else "?"
        while True:
            url = f"{path}{separator}limit=200" + (f"&cursor={cursor}" if cursor else "")
            payload = self.admin("GET", url)
            rows.extend(payload["data"])
            pagination = payload.get("pagination") or {}
            if not pagination.get("has_more"):
                return rows
            cursor = pagination["next_cursor"]

    def customer_pages(self, account_id: int, path: str) -> list[dict]:
        rows, cursor = [], None
        separator = "&" if "?" in path else "?"
        while True:
            url = f"{path}{separator}limit=200" + (f"&cursor={cursor}" if cursor else "")
            payload = self.customer(account_id, "GET", url)
            rows.extend(payload["data"])
            pagination = payload.get("pagination") or {}
            if not pagination.get("has_more"):
                return rows
            cursor = pagination["next_cursor"]

    # -- clock --------------------------------------------------------------

    def now(self) -> str:
        return (self.var_dir / "now").read_text().strip()

    def set_now(self, moment: str) -> str:
        parse_iso(moment)
        (self.var_dir / "now").write_text(moment + "\n")
        return moment

    def advance(self, seconds: int) -> str:
        return self.set_now(iso(parse_iso(self.now()) + timedelta(seconds=seconds)))

    # -- accounts and currencies ---------------------------------------------

    def create_account(self, name: str, email: str, currency: str | None = None) -> dict:
        body = {"name": name, "owner_email": email}
        if currency is not None:
            body["currency"] = currency
        account = self.post("/admin/accounts", body, expect=201)
        self._keys = None
        return account

    def currency_of(self, account_id: int) -> dict:
        return self.get(f"/admin/accounts/{account_id}/currency")

    def set_currency(self, account_id: int, currency: str, effective_from: str, expect=200):
        return self.put(
            f"/admin/accounts/{account_id}/currency",
            {"currency": currency, "effective_from": effective_from},
            expect=expect,
        )

    def set_rate(self, month: str, code: str, booking: str, average: str | None = None):
        base, quote = ("EUR", "USD") if code == "EUR" else ("USD", "GBP")
        body = {"base": base, "quote": quote, "booking_rate": booking}
        if average is not None:
            body["average_rate"] = average
        return self.put(f"/admin/fx-rates/{month}/{code}", body)

    # -- operating the seeded system ------------------------------------------

    def set_quota(self, gpu_type: str, quota: int) -> dict:
        return self.put(f"/admin/quota/{gpu_type}", {"quota": quota})

    def tick(self) -> dict:
        return self.post("/admin/scheduler/tick")

    def job(self, job_id: int) -> dict:
        return self.get(f"/admin/jobs/{job_id}")

    def evaluation(self, evaluation_id: int) -> dict:
        return self.get(f"/admin/evaluations/{evaluation_id}")

    def jobs(self, **filters) -> list[dict]:
        query = "&".join(f"{k}={v}" for k, v in filters.items())
        return self.pages("/admin/jobs" + (f"?{query}" if query else ""))

    def result(self, job_id: int, trials_passed: int = 0) -> dict:
        return self.admin("POST", f"/admin/jobs/{job_id}/result", {"trials_passed": trials_passed})

    def submit(self, account_id: int, suite: str, trials: int, expect: int = 201) -> int:
        """Order ``trials`` trials of a suite as a customer. Returns the evaluation id."""
        body = {"suite": suite, "model_name": "verifier-model", "trials": trials, "priority": 5}
        return self.customer(account_id, "POST", "/evaluations", body, expect)["data"]["id"]

    def deliver(self, evaluation_id: int, passed: int = 0) -> None:
        """Start every pending job of the evaluation and report each one's result now.

        Quota must allow all of its jobs at once (``quiet`` sets it generously).
        """
        self.tick()
        jobs = self.evaluation(evaluation_id)["jobs"]
        waiting = [j["id"] for j in jobs if j["status"] not in ("running", "succeeded")]
        if waiting:
            raise Unexpected(f"evaluation {evaluation_id}: jobs {waiting} did not start")
        for job in jobs:
            if job["status"] == "running":
                self.result(job["id"], passed)
        status = self.evaluation(evaluation_id)["status"]
        if status != "completed":
            raise Unexpected(f"evaluation {evaluation_id} is {status} after delivery")

    def order_and_deliver(self, account_id: int, suite: str, trials: int) -> int:
        evaluation_id = self.submit(account_id, suite, trials)
        self.deliver(evaluation_id)
        return evaluation_id

    def drain(self) -> None:
        """Quiet the seeded system through the existing admin routes: cancel every open
        evaluation and every pending or running job."""
        for status in ("queued", "running"):
            for evaluation in self.pages(f"/admin/evaluations?status={status}"):
                self.post(f"/admin/evaluations/{evaluation['id']}/cancel")
        for status in ("pending", "running"):
            for job in self.jobs(status=status):
                self.post(f"/admin/jobs/{job['id']}/cancel")

    def quiet(self, at: str, quota: int = 80) -> None:
        """On drained data: move the clock and give every GPU type room."""
        self.set_now(at)
        for gpu_type in GPU_TYPES:
            self.set_quota(gpu_type, quota)

    def run_month(self, month: str, account_id: int | None = None) -> list[dict]:
        body = {"month": month}
        if account_id is not None:
            body["account_id"] = account_id
        return self.post("/admin/invoices/run", body)

    def invoice(self, invoice_id: int) -> dict:
        return self.get(f"/admin/invoices/{invoice_id}")

    def invoices_of(self, account_id: int) -> list[dict]:
        return self.pages(f"/admin/invoices?account_id={account_id}")

    # -- events and outbox, through the CLI ---------------------------------

    def events(self, last: int = 400, name: str | None = None) -> list[dict]:
        args = ["events", "tail", "-n", str(last)]
        if name:
            args += ["--name", name]
        return self.cli_json(*args)

    def last_event_id(self) -> int:
        events = self.events(1)
        return events[-1]["id"] if events else 0

    def events_after(self, event_id: int, last: int = 2000) -> list[dict]:
        return [e for e in self.events(last) if e["id"] > event_id]

    def outbox(self) -> list[dict]:
        return self.cli_json("outbox", "list", "--limit", "100000")

    def outbox_show(self, email_id: int) -> dict:
        return self.cli_json("outbox", "show", str(email_id))

    # -- the permitted database reads (migration tests only) -----------------

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(f"file:{self.var_dir / 'plentiful.db'}?mode=ro", uri=True)

    def migrations(self) -> list[tuple[str, str]]:
        conn = self._connect()
        try:
            return [
                (row[0], row[1])
                for row in conn.execute(
                    "SELECT version, name FROM schema_migrations ORDER BY version"
                )
            ]
        finally:
            conn.close()

    def schema_dump(self) -> dict:
        """The schema by structure, so that a rebuilt table compares equal to the original."""
        conn = self._connect()
        try:
            objects = conn.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master"
                " WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
            ).fetchall()
            dump: dict = {"tables": {}, "views": {}, "indexes": {}, "triggers": []}
            for kind, name, table, sql in objects:
                if kind == "table":
                    dump["tables"][name] = {
                        "columns": [
                            list(row[1:])
                            for row in conn.execute(f'PRAGMA table_info("{name}")')
                        ],
                        "foreign_keys": sorted(
                            [row[2], row[3], row[4], row[5], row[6]]
                            for row in conn.execute(f'PRAGMA foreign_key_list("{name}")')
                        ),
                        "indexes": sorted(
                            [
                                bool(row[2]),
                                row[3],
                                bool(row[4]),
                                [c[2] for c in conn.execute(f'PRAGMA index_info("{row[1]}")')],
                            ]
                            for row in conn.execute(f'PRAGMA index_list("{name}")')
                        ),
                    }
                elif kind == "view":
                    dump["views"][name] = [
                        row[1] for row in conn.execute(f'PRAGMA table_info("{name}")')
                    ]
                elif kind == "index":
                    dump["indexes"][name] = [
                        table,
                        [c[2] for c in conn.execute(f'PRAGMA index_info("{name}")')],
                    ]
                else:
                    dump["triggers"].append([name, table])
            return dump
        finally:
            conn.close()

    def data_dump(self) -> dict[str, list]:
        """Every row of every table and view, as sorted lists of values."""
        conn = self._connect()
        try:
            names = [
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
                    " AND name NOT LIKE 'sqlite_%' ORDER BY name"
                )
            ]
            return {
                name: sorted(
                    (list(row) for row in conn.execute(f'SELECT * FROM "{name}"')),
                    key=repr,
                )
                for name in names
            }
        finally:
            conn.close()


# -- CSV ----------------------------------------------------------------------


def csv_rows(text_value: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(text_value)))


def csv_contains(wanted: str, actual: str) -> list[str]:
    """Where the CSV ``actual`` fails to hold every column and row of ``wanted``, in order.
    Added columns are allowed."""
    want = list(csv.reader(io.StringIO(wanted)))
    got = list(csv.reader(io.StringIO(actual)))
    if not want:
        return []
    if not got:
        return ["no output"]
    header = got[0]
    missing = [c for c in want[0] if c not in header]
    if missing:
        return [f"columns {missing} are gone (header is {header})"]
    index = [header.index(c) for c in want[0]]
    if index != sorted(index):
        return [f"columns are out of order: {header}"]
    if len(got) != len(want):
        return [f"{len(got) - 1} rows, expected {len(want) - 1}"]
    problems = []
    for number, (w, g) in enumerate(zip(want[1:], got[1:]), start=2):
        picked = [g[i] if i < len(g) else None for i in index]
        if picked != w:
            problems.append(f"line {number}: {picked} was {w}")
            if len(problems) > 5:
                break
    return problems


# -- comparing answers with snapshots -----------------------------------------


def differences(expected_value, actual, path: str = "$", limit: int = 12) -> list[str]:
    """Where ``actual`` fails to contain ``expected_value``.

    Dicts: every expected key must be present with a matching value; extra
    keys are allowed. Lists: same length and order. Anything else: equal.
    """
    found: list[str] = []
    _walk(expected_value, actual, path, found, limit)
    return found


def _walk(exp, act, path, found, limit) -> None:
    if len(found) >= limit:
        return
    if isinstance(exp, dict):
        if not isinstance(act, dict):
            found.append(f"{path}: expected an object, got {_short(act)}")
            return
        for key, value in exp.items():
            if key not in act:
                found.append(f"{path}.{key}: missing (expected {_short(value)})")
                if len(found) >= limit:
                    return
            else:
                _walk(value, act[key], f"{path}.{key}", found, limit)
    elif isinstance(exp, list):
        if not isinstance(act, list):
            found.append(f"{path}: expected a list, got {_short(act)}")
            return
        if len(exp) != len(act):
            found.append(f"{path}: expected {len(exp)} item(s), got {len(act)}")
            return
        for index, (e, a) in enumerate(zip(exp, act)):
            _walk(e, a, f"{path}[{index}]", found, limit)
    elif exp != act or type(exp) is not type(act) and not _both_numbers(exp, act):
        found.append(f"{path}: expected {_short(exp)}, got {_short(act)}")


def _both_numbers(a, b) -> bool:
    numeric = (int, float)
    return (
        isinstance(a, numeric)
        and isinstance(b, numeric)
        and not isinstance(a, bool)
        and not isinstance(b, bool)
    )


def _short(value) -> str:
    dumped = json.dumps(value, default=str)
    return dumped if len(dumped) <= 160 else dumped[:157] + "..."


def assert_contains(expected_value, actual, what: str) -> None:
    found = differences(expected_value, actual)
    assert not found, f"{what} does not answer as it should:\n  " + "\n  ".join(found)


# -- a JSON Schema checker for the keywords the journal schemas use -----------


def schema_problems(schema: dict, document, root: dict | None = None, path: str = "$") -> list:
    """Validate ``document`` against ``schema`` (the subset of JSON Schema that
    ``journal-v1.json`` and ``journal-v2.json`` use: type, const, enum, pattern,
    minLength, minimum, required, properties, additionalProperties, items, $ref)."""
    root = root or schema
    if "$ref" in schema:
        ref = schema["$ref"]
        assert ref.startswith("#/"), ref
        target = root
        for part in ref[2:].split("/"):
            target = target[part]
        return schema_problems(target, document, root, path)
    problems = []
    kind = schema.get("type")
    checks = {
        "object": lambda v: isinstance(v, dict),
        "array": lambda v: isinstance(v, list),
        "string": lambda v: isinstance(v, str),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "boolean": lambda v: isinstance(v, bool),
        "null": lambda v: v is None,
    }
    kinds = kind if isinstance(kind, list) else [kind]
    if kind and not any(checks[name](document) for name in kinds):
        return [f"{path}: expected {kind}, got {_short(document)}"]
    if "const" in schema and document != schema["const"]:
        problems.append(f"{path}: expected {schema['const']!r}, got {_short(document)}")
    if "enum" in schema and document not in schema["enum"]:
        problems.append(f"{path}: {_short(document)} is not one of {schema['enum']}")
    if isinstance(document, str):
        if "pattern" in schema and not re.search(schema["pattern"], document):
            problems.append(f"{path}: {document!r} does not match {schema['pattern']}")
        if len(document) < schema.get("minLength", 0):
            problems.append(f"{path}: too short")
    if "minimum" in schema and isinstance(document, (int, float)):
        if document < schema["minimum"]:
            problems.append(f"{path}: below {schema['minimum']}")
    if isinstance(document, dict):
        for key in schema.get("required", []):
            if key not in document:
                problems.append(f"{path}: {key} is required")
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extra = sorted(set(document) - set(props))
            if extra:
                problems.append(f"{path}: fields not allowed: {extra}")
        for key, sub in props.items():
            if key in document:
                problems.extend(schema_problems(sub, document[key], root, f"{path}.{key}"))
    if isinstance(document, list) and "items" in schema:
        for index, item in enumerate(document):
            problems.extend(schema_problems(schema["items"], item, root, f"{path}[{index}]"))
    return problems
