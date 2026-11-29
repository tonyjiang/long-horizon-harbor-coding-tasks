"""Drives the Plentiful control plane strictly from outside.

Everything the verifier does to the app goes through this module:

- the API, through ``plentiful.api.create_app().test_client()``;
- the ``plentiful`` command, as a subprocess;
- the three provider clients (``get_client()`` and their rehearsal hooks);
- the clock file ``<var_dir>/now``;
- three narrow database reads (``providers.slug``, ``schema_migrations`` and
  whole-schema / whole-table dumps for the downgrade test);
- the files the documents say are in the var directory (``aws-bills/``,
  ``provider-invoices/``).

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
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SEED_TAR = TESTS_DIR / "seed-var.tar.gz"
PROD_TAR = TESTS_DIR / "app-data-snapshot.tar.gz"
EXPECTED_DIR = TESTS_DIR / "expected"
ADMIN_TOKEN = "verifier-admin-token"
OPS_EMAIL = "ops@plentiful.ai"


# The other reports explicitly keep their columns, shape or vendor file format.
ADDITIVE_REPORTS = {"commitment_utilisation", "job_cost_audit", "zone_health"}


def assert_csv_matches(wanted_text: str, actual_text: str, allow_added_columns: bool) -> None:
    """Compare legacy CSV values, allowing extra columns only where 0008 permits them."""
    wanted = list(csv.reader(io.StringIO(wanted_text)))
    actual = list(csv.reader(io.StringIO(actual_text)))
    assert actual, "the command printed no CSV"
    if not allow_added_columns:
        assert actual_text.splitlines() == wanted_text.splitlines(), "the fixed CSV changed"
        return
    columns = actual[0]
    assert len(columns) == len(set(columns)), f"duplicate CSV columns: {columns}"
    missing = set(wanted[0]) - set(columns)
    assert not missing, f"legacy columns are missing: {sorted(missing)}"
    assert all(len(row) == len(columns) for row in actual[1:]), "CSV row width changed"
    positions = [columns.index(name) for name in wanted[0]]
    projected = [[row[index] for index in positions] for row in actual[1:]]
    assert projected == wanted[1:], "legacy CSV rows or values changed"

# Seeded accounts: id -> API key (see expected/accounts.json; the seed is deterministic).
MERIDIAN = 2  # active customer used for fresh evaluations
HALCYON = 3

SKUS = {
    "aws": {"a10g": "g5.xlarge", "l4": "g6.xlarge", "h100": "p5.4xlarge"},
    "baseten": {"a10g": "A10Gx1", "h100": "H100x1"},
    "fireworks": {"l4": "NVIDIA_L4_24GB", "h100": "NVIDIA_H100_80GB"},
}
GPU_TYPES = ("a10g", "h100", "l4")
FIREWORKS_REGIONS = ("eu-frankfurt-1", "us-iowa-1")

# Suites in the seed: slug -> (gpu_type, gpus per shard, trials per shard, runtime limit s)
SUITES = {
    "swe-long-horizon": ("a10g", 2, 10, 21600),
    "code-repair": ("a10g", 1, 25, 10800),
    "vision-quick": ("l4", 1, 40, 5400),
    "doc-understanding": ("l4", 2, 20, 7200),  # retired in the seed
    "reasoning-xl": ("h100", 1, 5, 21600),
    "agentic-browse": ("h100", 2, 8, 14400),
}

_ENV_TO_DROP = (
    "PLENTIFUL_DB",
    "PLENTIFUL_AWS_BILLS_DIR",
    "PLENTIFUL_LEGACY_COSTING",
    "PLENTIFUL_COST_RATE_SOURCES",
    "PLENTIFUL_ZONE_HEALTH_WINDOW_DAYS",
    "PLENTIFUL_ZONE_LOSS_THRESHOLD_PERCENT",
    "PLENTIFUL_ZONE_HEALTH_MIN_INSTANCES",
    "PLENTIFUL_AWS_STATE",
    "PLENTIFUL_AWS_REGION",
    "PLENTIFUL_AWS_ACCOUNT_ID",
    "PLENTIFUL_MAX_START_ATTEMPTS",
    "PLENTIFUL_OPS_EMAIL",
    "PLENTIFUL_LOW_QUOTA_THRESHOLD",
    "PLENTIFUL_API_PAGE_SIZE",
    "PLENTIFUL_API_MAX_PAGE_SIZE",
)

CLI_TIMEOUT_S = 300


def plentiful_command() -> list[str]:
    found = shutil.which("plentiful")
    return [found] if found else [sys.executable, "-m", "plentiful.cli"]


def untar_seed(dest: Path) -> Path:
    """Unpack the pristine seeded var directory into ``dest`` (created)."""
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(SEED_TAR) as tar:
        tar.extractall(dest, filter="data")
    return dest


def untar_prod(dest: Path) -> Path:
    """Unpack the pristine copy of production (legacy schema, the three providers'
    records, ``provider-invoices/``, ``aws-bills/`` and the clock) into ``dest``
    (created)."""
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(PROD_TAR) as tar:
        tar.extractall(dest, filter="data")
    return dest


def expected(name: str):
    return json.loads((EXPECTED_DIR / name).read_text())


def legacy_migrations() -> list[tuple[str, str]]:
    """The migrations the shipped databases carry before any upgrade: "the last one in
    plentiful/migrations/ today" (0007) is the last of these. Read from the pristine
    seeded database by ``tools/make_expected.py``; nothing here assumes a number."""
    return [tuple(row) for row in expected("seed.json")["migrations"]]


def cents(billable_seconds: int, usd_per_hour: str) -> str:
    """Cost of billable seconds at an hourly price: half-up to the cent, as today."""
    value = Decimal(billable_seconds) * Decimal(usd_per_hour) / 3600
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")


def usd(value) -> Decimal:
    return Decimal(str(value))


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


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
            label = re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_")

            def case(request, _values=tuple(values)):
                kwargs = {name: request.getfixturevalue(name) for name in fixtures}
                kwargs.update(zip(names, _values))
                return function(**kwargs)

            case.__name__ = case.__qualname__ = f"{function.__name__}__{label}"
            case.__doc__ = function.__doc__
            case.__module__ = function.__module__
            if case.__name__ in module:
                raise ValueError(f"two cases are both called {case.__name__}")
            module[case.__name__] = case
        return None  # only the cases are collected

    return decorator


class Unexpected(AssertionError):
    """The app answered with a status the test did not expect."""


class World:
    """One var directory and every outside handle on it."""

    def __init__(self, var_dir: Path, extra_env: dict[str, str] | None = None):
        self.var_dir = Path(var_dir)
        # Documented settings (0012 "The switches") a test wants in force for this
        # var directory, in-process and in every subprocess.
        self.extra_env = dict(extra_env or {})
        self._client = None
        self._keys: dict[int, str] | None = None

    # -- environment --------------------------------------------------------

    def activate(self) -> None:
        """Point this process at the var directory. Called before every in-process use."""
        for name in _ENV_TO_DROP:
            os.environ.pop(name, None)
        os.environ["PLENTIFUL_VAR_DIR"] = str(self.var_dir)
        os.environ["PLENTIFUL_ADMIN_TOKEN"] = ADMIN_TOKEN
        os.environ.update(self.extra_env)

    def env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in _ENV_TO_DROP}
        env["PLENTIFUL_VAR_DIR"] = str(self.var_dir)
        env["PLENTIFUL_ADMIN_TOKEN"] = ADMIN_TOKEN
        env.update(self.extra_env)
        return env

    # -- CLI ----------------------------------------------------------------

    def cli(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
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

    def cli_json(self, *args: str):
        proc = self.cli(*args, "--format", "json")
        try:
            return json.loads(proc.stdout)
        except ValueError:
            raise Unexpected(
                f"`plentiful {' '.join(args)} --format json` did not print JSON:\n"
                f"{proc.stdout[:2000]}"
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
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        kwargs = {"headers": headers}
        if body is not None:
            kwargs["json"] = body
        response = self.client.open("/v1" + path, method=method, **kwargs)
        return response.status_code, response.get_json(silent=True)

    def admin_raw(self, method: str, path: str, body=None):
        return self.request(ADMIN_TOKEN, method, path, body)

    def admin_text(self, path: str) -> tuple[int, str]:
        """``(status, body text)`` of an admin GET that does not answer with JSON."""
        response = self.client.open(
            "/v1" + path, method="GET", headers={"Authorization": f"Bearer {ADMIN_TOKEN}"}
        )
        return response.status_code, response.get_data(as_text=True)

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

    @staticmethod
    def _data(method: str, path: str, payload: dict):
        if "data" not in payload:
            raise Unexpected(f"{method} /v1{path} has no 'data' envelope: {str(payload)[:500]}")
        return payload["data"]

    def keys(self) -> dict[int, str]:
        """Account id -> API key, read from the existing admin accounts route."""
        if self._keys is None:
            rows = self.get("/admin/accounts?limit=200")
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

    # -- clock --------------------------------------------------------------

    def now(self) -> str:
        return (self.var_dir / "now").read_text().strip()

    def set_now(self, moment: str) -> str:
        parse_iso(moment)
        (self.var_dir / "now").write_text(moment + "\n")
        return moment

    def advance(self, seconds: int) -> str:
        return self.set_now(iso(parse_iso(self.now()) + timedelta(seconds=seconds)))

    # -- provider clients ---------------------------------------------------

    def aws(self):
        self.activate()
        from plentiful.providers import aws

        return aws.get_client()

    def baseten(self):
        self.activate()
        from plentiful.providers import baseten

        return baseten.get_client()

    def fireworks(self):
        self.activate()
        from plentiful.providers import fireworks

        return fireworks.get_client()

    def live_gpus(self) -> dict[str, dict[str, int]]:
        """GPUs each provider says are live right now: slug -> SKU -> count."""
        live: dict[str, dict[str, int]] = {"aws": {}, "baseten": {}, "fireworks": {}}
        for inst in self.aws().describe_instances():
            if inst["state"] == "running":
                bucket = live["aws"]
                bucket[inst["instance_type"]] = bucket.get(inst["instance_type"], 0) + 1
        for dep in self.baseten().list_deployments():
            for replica in dep["replicas"]:
                if replica["status"] == "ACTIVE":
                    live["baseten"][dep["sku"]] = live["baseten"].get(dep["sku"], 0) + 1
        for node in self.fireworks().list_nodes():
            if node["state"] == "READY":
                bucket = live["fireworks"]
                bucket[node["accelerator"]] = bucket.get(node["accelerator"], 0) + 1
        return live

    def live_count(self, slug: str, gpu_type: str) -> int:
        return self.live_gpus()[slug].get(SKUS[slug][gpu_type], 0)

    def baseten_replicas(self) -> dict[str, dict]:
        """Replica id -> {status, sku, deployment_id, deployment_status}."""
        out = {}
        for dep in self.baseten().list_deployments():
            for replica in dep["replicas"]:
                out[replica["replica_id"]] = {
                    "status": replica["status"],
                    "sku": dep["sku"],
                    "deployment_id": dep["deployment_id"],
                    "deployment_status": dep["status"],
                }
        return out

    def fireworks_nodes(self) -> dict[str, dict]:
        return {node["name"]: node for node in self.fireworks().list_nodes()}

    def aws_instances(self) -> dict[str, dict]:
        return {inst["instance_id"]: inst for inst in self.aws().describe_instances()}

    # -- new admin surface --------------------------------------------------

    def providers(self) -> dict[str, dict[str, dict]]:
        """``GET /v1/admin/providers`` as slug -> gpu_type -> entry."""
        return {
            entry["slug"]: {row["gpu_type"]: row for row in entry["gpu_types"]}
            for entry in self.get("/admin/providers")
        }

    def set_quota(self, slug: str, gpu_type: str, quota: int) -> dict:
        return self.put(f"/admin/providers/{slug}/quota/{gpu_type}", {"quota": quota})

    def set_price(self, slug: str, gpu_type: str, usd_per_hour: str, effective_from=None) -> dict:
        body = {"usd_per_hour": usd_per_hour}
        if effective_from is not None:
            body["effective_from"] = effective_from
        return self.put(f"/admin/providers/{slug}/prices/{gpu_type}", body)

    def offer(self, slug: str, gpu_type: str, quota: int, usd_per_hour: str) -> None:
        """Give a non-AWS provider quota and a price in effect now."""
        self.set_quota(slug, gpu_type, quota)
        self.set_price(slug, gpu_type, usd_per_hour)

    # -- existing admin surface ---------------------------------------------

    def set_aws_quota(self, gpu_type: str, quota: int) -> dict:
        """The legacy quota route, which keeps setting AWS's quota."""
        return self.put(f"/admin/quota/{gpu_type}", {"quota": quota})

    def tick(self) -> dict:
        return self.post("/admin/scheduler/tick")

    def job(self, job_id: int) -> dict:
        return self.get(f"/admin/jobs/{job_id}")

    def evaluation(self, evaluation_id: int) -> dict:
        return self.get(f"/admin/evaluations/{evaluation_id}")

    def capacity(self) -> dict[str, dict]:
        return {row["gpu_type"]: row for row in self.get("/admin/capacity")}

    def jobs(self, **filters) -> list[dict]:
        query = "&".join(f"{k}={v}" for k, v in filters.items())
        return self.pages("/admin/jobs" + (f"?{query}" if query else ""))

    def result(self, job_id: int, trials_passed: int = 0) -> dict:
        return self.admin("POST", f"/admin/jobs/{job_id}/result", {"trials_passed": trials_passed})

    def submit(self, suite: str, shards: int = 1, account_id: int = MERIDIAN, priority: int = 0,
               expect: int = 201) -> int:
        """Order ``shards`` full shards of a suite as a customer. Returns the evaluation id."""
        body = {
            "suite": suite,
            "model_name": "verifier-model",
            "trials": SUITES[suite][2] * shards,
            "priority": priority,
        }
        return self.customer(account_id, "POST", "/evaluations", body, expect)["data"]["id"]

    def eval_jobs(self, evaluation_id: int) -> list[dict]:
        """The evaluation's jobs, oldest first, each with ``instances``."""
        return self.evaluation(evaluation_id)["jobs"]

    def drain(self) -> None:
        """Quiet the seeded system through the existing admin routes.

        Cancels every open evaluation (and with it the 53 pending and 20
        running jobs), so later ticks act only on what a test submits. All
        quota is free afterwards.
        """
        for status in ("queued", "running"):
            for evaluation in self.pages(f"/admin/evaluations?status={status}"):
                self.post(f"/admin/evaluations/{evaluation['id']}/cancel")
        for status in ("pending", "running"):
            for job in self.jobs(status=status):
                self.post(f"/admin/jobs/{job['id']}/cancel")
        busy = {g: row["in_use"] for g, row in self.capacity().items() if row["in_use"]}
        if busy:
            raise Unexpected(f"GPUs still in use after cancelling everything: {busy}")

    def quiet(self, at: str = "2026-03-02T10:00:00Z", **aws_quota: int) -> None:
        """On drained data: move the clock on and set AWS quota per GPU type (default 0)."""
        self.set_now(at)
        for gpu_type in GPU_TYPES:
            self.set_aws_quota(gpu_type, aws_quota.get(gpu_type, 0))

    def start(self, suite: str, shards: int = 1, **kwargs) -> tuple[int, list[dict], dict]:
        """Order an evaluation and run one scheduler pass.

        Returns ``(evaluation id, its jobs, the tick's answer)``.
        """
        evaluation_id = self.submit(suite, shards, **kwargs)
        tick = self.tick()
        return evaluation_id, self.eval_jobs(evaluation_id), tick

    def run_on(self, slug: str, suite: str, shards: int = 1) -> tuple[int, list[dict]]:
        """Order an evaluation, tick, and insist that every job is running on ``slug``."""
        evaluation_id, jobs, tick = self.start(suite, shards)
        for job in jobs:
            if job["status"] != "running" or job.get("provider") != slug:
                raise Unexpected(
                    f"expected job {job['id']} ({job['gpu_count']} x {job['gpu_type']}) to be"
                    f" running on {slug}; it is {job['status']} on {job.get('provider')!r}"
                    f" (last_error={job.get('last_error')!r}); tick answered {tick};"
                    f" providers: {json.dumps(self.providers())}"
                )
        return evaluation_id, jobs

    def book_problems(self) -> list[str]:
        """Where quota, running jobs and the providers' own fleets disagree.

        For every provider and GPU type, ``in_use`` on /v1/admin/providers must equal
        the GPUs of that provider's running jobs and the GPUs the provider itself says
        are live; /v1/admin/capacity must be the sum over providers.
        """
        problems = []
        held: dict[tuple, int] = {}
        for job in self.jobs(status="running"):
            key = (job.get("provider"), job["gpu_type"])
            held[key] = held.get(key, 0) + job["gpu_count"]
        providers = self.providers()
        live = self.live_gpus()
        totals = {g: {"quota": 0, "in_use": 0} for g in GPU_TYPES}
        for slug, offered in SKUS.items():
            for gpu_type, sku in offered.items():
                entry = providers.get(slug, {}).get(gpu_type)
                if entry is None:
                    problems.append(f"/admin/providers has no {slug}/{gpu_type}")
                    continue
                want = held.pop((slug, gpu_type), 0)
                if entry["in_use"] != want:
                    problems.append(
                        f"{slug}/{gpu_type}: in_use is {entry['in_use']} but its running"
                        f" jobs hold {want}"
                    )
                if entry["available"] != entry["quota"] - entry["in_use"]:
                    problems.append(f"{slug}/{gpu_type}: available is not quota - in_use")
                if live[slug].get(sku, 0) != want:
                    problems.append(
                        f"{slug}/{gpu_type}: the provider has {live[slug].get(sku, 0)} live"
                        f" {sku} but its running jobs hold {want}"
                    )
                totals[gpu_type]["quota"] += entry["quota"]
                totals[gpu_type]["in_use"] += entry["in_use"]
        for (slug, gpu_type), count in held.items():
            problems.append(f"running jobs hold {count} {gpu_type} on unknown provider {slug!r}")
        capacity = self.capacity()
        for gpu_type, total in totals.items():
            row = capacity[gpu_type]
            want = {**total, "available": total["quota"] - total["in_use"]}
            got = {k: row[k] for k in want}
            if got != want:
                problems.append(f"/admin/capacity {gpu_type} is {got}, providers sum to {want}")
        return problems

    def assert_books_balance(self) -> None:
        problems = self.book_problems()
        assert not problems, "quota, jobs and provider fleets disagree:\n  " + "\n  ".join(problems)

    def assert_released(self, job: dict) -> dict:
        """The job (as it was while running) has ended and holds nothing anywhere."""
        after = self.job(job["id"])
        assert after["status"] in ("succeeded", "failed", "cancelled"), after
        assert after["ended_at"], f"job {job['id']} has no ended_at"
        open_rows = [i["instance_id"] for i in after["instances"] if not i["terminated_at"]]
        assert not open_rows, f"job {job['id']} ended but instances {open_rows} are not closed"
        ids = [i["instance_id"] for i in job["instances"]]
        slug = job["provider"]
        if slug == "baseten":
            replicas = self.baseten_replicas()
            alive = [i for i in ids if replicas[i]["status"] == "ACTIVE"]
        elif slug == "fireworks":
            nodes = self.fireworks_nodes()
            alive = [i for i in ids if nodes[i]["state"] == "READY"]
        else:
            instances = self.aws_instances()
            alive = [i for i in ids if instances[i]["state"] == "running"]
        assert not alive, f"job {job['id']} ended but {slug} still runs {alive}"
        self.assert_books_balance()
        return after

    # -- events and outbox, through the CLI ---------------------------------

    def events(self, last: int = 400) -> list[dict]:
        return self.cli_json("events", "tail", "-n", str(last))

    def last_event_id(self) -> int:
        events = self.events(1)
        return events[-1]["id"] if events else 0

    def events_after(self, event_id: int, last: int = 1500) -> list[dict]:
        return [e for e in self.events(last) if e["id"] > event_id]

    def outbox(self) -> list[dict]:
        return self.cli_json("outbox", "list", "--limit", "100000")

    def outbox_show(self, email_id: int) -> dict:
        return self.cli_json("outbox", "show", str(email_id))

    # -- the few permitted database reads -----------------------------------

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(f"file:{self.var_dir / 'plentiful.db'}?mode=ro", uri=True)

    def provider_slugs(self) -> list[str]:
        conn = self._connect()
        try:
            return sorted(row[0] for row in conn.execute("SELECT slug FROM providers"))
        except sqlite3.OperationalError as exc:
            raise Unexpected(f"cannot read providers.slug: {exc}") from None
        finally:
            conn.close()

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
                            list(row[1:])  # name, type, notnull, default, pk
                            for row in conn.execute(f'PRAGMA table_info("{name}")')
                        ],
                        "foreign_keys": sorted(
                            [row[2], row[3], row[4], row[5], row[6]]
                            for row in conn.execute(f'PRAGMA foreign_key_list("{name}")')
                        ),
                        "indexes": sorted(
                            [
                                bool(row[2]),  # unique
                                row[3],  # origin: c, u or pk
                                bool(row[4]),  # partial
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
    text = json.dumps(value, default=str)
    return text if len(text) <= 160 else text[:157] + "..."


def assert_contains(expected_value, actual, what: str) -> None:
    found = differences(expected_value, actual)
    assert not found, f"{what} no longer answers as it did:\n  " + "\n  ".join(found)


# -- the journal schemas --------------------------------------------------------

NEW_ACCOUNT_CODES = ["5100", "5110", "5190", "6110", "2010", "5200", "5210", "5290", "6120", "2020"]


def journal_schema(version: int) -> dict:
    """``journal-v1`` as shipped in ``plentiful/schemas/journal-v1.json`` (a copy is kept
    in ``expected/``), or ``journal-v2`` built from it by decision 0015: "Version 2 is
    version 1 with three differences. Its schema is journal-v2. Its list of account
    codes also holds the ten new codes in the table above. And every line has one more
    required property, provider, which is the vendor's slug on a vendor line and null
    on a customer line ... Nothing else differs."""
    schema = expected("journal-v1.schema.json")
    if version == 1:
        return schema
    schema["properties"]["schema"] = {"const": "journal-v2"}
    line = schema["definitions"]["line"]
    line["properties"]["account_code"]["enum"] = (
        line["properties"]["account_code"]["enum"] + NEW_ACCOUNT_CODES
    )
    line["required"] = line["required"] + ["provider"]
    line["properties"]["provider"] = {"enum": ["aws", "baseten", "fireworks", None]}
    return schema


def schema_problems(schema: dict, value, root: dict | None = None, path: str = "$") -> list[str]:
    """Where ``value`` breaks ``schema``: the handful of JSON Schema keywords the journal
    schema uses (type, const, enum, pattern, minLength, minimum, required, properties,
    additionalProperties, items, $ref)."""
    root = root or schema
    if "$ref" in schema:
        target = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            target = target[part]
        return schema_problems(target, value, root, path)
    found = []
    kinds = {
        "object": dict, "array": list, "string": str, "boolean": bool, "integer": int,
    }
    wanted = schema.get("type")
    if wanted:
        ok = isinstance(value, kinds[wanted]) and not (wanted == "integer" and isinstance(value, bool))
        if not ok:
            return [f"{path}: not of type {wanted}: {_short(value)}"]
    if "const" in schema and value != schema["const"]:
        found.append(f"{path}: must be {schema['const']!r}, is {_short(value)}")
    if "enum" in schema and value not in schema["enum"]:
        found.append(f"{path}: {_short(value)} is not one of {schema['enum']}")
    if "pattern" in schema and isinstance(value, str) and not re.search(schema["pattern"], value):
        found.append(f"{path}: {value!r} does not match {schema['pattern']}")
    if "minLength" in schema and isinstance(value, str) and len(value) < schema["minLength"]:
        found.append(f"{path}: shorter than {schema['minLength']}")
    if "minimum" in schema and isinstance(value, int) and value < schema["minimum"]:
        found.append(f"{path}: below {schema['minimum']}")
    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                found.append(f"{path}: {name!r} is missing")
        properties = schema.get("properties", {})
        for name, item in value.items():
            if name in properties:
                found += schema_problems(properties[name], item, root, f"{path}.{name}")
            elif schema.get("additionalProperties") is False:
                found.append(f"{path}: property {name!r} is not allowed")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            found += schema_problems(schema["items"], item, root, f"{path}[{index}]")
    return found
