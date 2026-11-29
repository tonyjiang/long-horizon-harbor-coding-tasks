"""Drives the Plentiful control plane strictly from outside.

Everything the verifier does to the app goes through this module:

- the API, through ``plentiful.api.create_app().test_client()``;
- the ``plentiful`` command, as a subprocess;
- the clock file ``<var_dir>/now``;
- whole-schema / whole-table dumps of ``plentiful.db`` for the downgrade test only.

No other ``plentiful`` internals are imported.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SEED_TAR = TESTS_DIR / "seed-var.tar.gz"
PROD_TAR = TESTS_DIR / "app-data-snapshot.tar.gz"
EXPECTED_DIR = TESTS_DIR / "expected"
ADMIN_TOKEN = "verifier-admin-token"
OPS_EMAIL = "ops@plentiful.ai"

# The last legacy migration; everything after it is the agent's.
LEGACY_MIGRATIONS = 15

# Seeded accounts (the seed is deterministic).
MERIDIAN = 2  # active customer, owner eval-platform@meridianlabs.example
HALCYON = 3
KESTREL = 7  # suspended in the seed and in production

# Suites in the seed: slug -> (gpu_type, trials per shard, usd per trial on 2026-03-01)
SUITES = {
    "swe-long-horizon": ("a10g", 10, "13.50"),
    "code-repair": ("a10g", 25, "6.00"),
    "vision-quick": ("l4", 40, "4.00"),
    "reasoning-xl": ("h100", 5, "18.00"),
    "agentic-browse": ("h100", 8, "15.00"),
}
GPU_TYPES = ("a10g", "h100", "l4")

ROLES = ("owner", "billing", "engineer", "read_only")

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
    "PLENTIFUL_WEBHOOKS_DIR",
    "PLENTIFUL_AUTH_CACHE_TTL_S",
    "PLENTIFUL_AWS_BILLS_DIR",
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
    """Unpack the pristine seeded var directory into ``dest`` (created)."""
    return _untar(SEED_TAR, dest)


def untar_prod(dest: Path) -> Path:
    """Unpack the pristine copy of production, evidence included, into ``dest``."""
    return _untar(PROD_TAR, dest)


_EXPECTED_CACHE: dict[str, object] = {}


def expected(name: str):
    if name not in _EXPECTED_CACHE:
        _EXPECTED_CACHE[name] = json.loads((EXPECTED_DIR / name).read_text())
    return _EXPECTED_CACHE[name]


def truth() -> dict:
    return expected("truth.json")


def usd(value) -> Decimal:
    return Decimal(str(value))


def money(value) -> str:
    return format(Decimal(str(value)).quantize(Decimal("0.01")), "f")


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def fingerprint(secret: str) -> str:
    """What identifies a key (0007): first 16 hex characters of the SHA-256 of the key."""
    return hashlib.sha256(secret.encode()).hexdigest()[:16]


def canonical(address: str) -> str:
    """0011: lower case, sub-address removed."""
    local, _, domain = address.strip().lower().partition("@")
    return local.split("+", 1)[0] + "@" + domain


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


def error_code(payload) -> str | None:
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        return payload["error"].get("code")
    return None


class World:
    """One var directory and every outside handle on it."""

    def __init__(self, var_dir: Path):
        self.var_dir = Path(var_dir)
        self._client = None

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
        try:
            proc = subprocess.run(
                [*plentiful_command(), *[str(a) for a in args]],
                env=self.env(),
                capture_output=True,
                text=True,
                timeout=CLI_TIMEOUT_S,
                cwd=str(self.var_dir),
            )
        except subprocess.TimeoutExpired:
            raise Unexpected(
                f"`plentiful {' '.join(str(a) for a in args)}` did not finish in"
                f" {CLI_TIMEOUT_S} s"
            ) from None
        if check and proc.returncode != 0:
            raise Unexpected(
                f"`plentiful {' '.join(str(a) for a in args)}` exited {proc.returncode}\n"
                f"stdout: {proc.stdout[-1500:]}\nstderr: {proc.stderr[-1500:]}"
            )
        return proc

    def cli_json(self, *args):
        proc = self.cli(*args, "--format", "json")
        try:
            return json.loads(proc.stdout)
        except ValueError:
            raise Unexpected(
                f"`plentiful {' '.join(str(a) for a in args)} --format json` did not print"
                f" JSON:\n{proc.stdout[:1500]}"
            ) from None

    def cli_refused(self, *args) -> subprocess.CompletedProcess:
        """A command the API would refuse: non-zero exit, something on standard error."""
        proc = self.cli(*args, check=False)
        assert proc.returncode != 0, (
            f"`plentiful {' '.join(str(a) for a in args)}` should have failed; it printed"
            f" {proc.stdout[:300]!r}"
        )
        assert "Traceback" not in proc.stderr, proc.stderr[-1500:]
        assert proc.stderr.strip(), "a refused command gives its reason on standard error"
        return proc

    def upgrade(self) -> subprocess.CompletedProcess:
        return self.cli("db", "upgrade")

    def migrations_applied(self) -> list[dict]:
        """``plentiful db status``: the applied migrations."""
        rows = self.cli_json("db", "status")
        return [row for row in rows if row.get("state") == "applied"]

    # -- API ----------------------------------------------------------------

    @property
    def client(self):
        self.activate()
        if self._client is None:
            from plentiful.api import create_app

            self._client = create_app().test_client()
        return self._client

    def request(self, token: str | None, method: str, path: str, body=None, headers=None):
        """``(status, parsed JSON or None)`` for one API call. ``path`` is below /v1."""
        send = {"Authorization": f"Bearer {token}"} if token else {}
        send.update(headers or {})
        kwargs = {"headers": send}
        if body is not None:
            kwargs["json"] = body
        response = self.client.open("/v1" + path, method=method, **kwargs)
        return response.status_code, response.get_json(silent=True)

    def exchange(self, token: str | None, method: str, path: str, body=None, headers=None):
        """``(status, parsed JSON or None, response headers)`` for one API call."""
        send = {"Authorization": f"Bearer {token}"} if token else {}
        send.update(headers or {})
        kwargs = {"headers": send}
        if body is not None:
            kwargs["json"] = body
        response = self.client.open("/v1" + path, method=method, **kwargs)
        return response.status_code, response.get_json(silent=True), dict(response.headers)

    def text(self, token: str | None, method: str, path: str) -> tuple[int, str]:
        """``(status, body as text)``, for routes that answer CSV."""
        send = {"Authorization": f"Bearer {token}"} if token else {}
        response = self.client.open("/v1" + path, method=method, headers=send)
        return response.status_code, response.get_data(as_text=True)

    def admin_raw(self, method: str, path: str, body=None):
        return self.request(ADMIN_TOKEN, method, path, body)

    def admin(self, method: str, path: str, body=None, expect: int = 200) -> dict:
        """The whole response body of an admin call that must answer ``expect``."""
        status, payload = self.admin_raw(method, path, body)
        if status != expect:
            raise Unexpected(
                f"{method} /v1{path} {json.dumps(body) if body is not None else ''}"
                f" answered {status}, expected {expect}: {json.dumps(payload)[:1200]}"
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

    def patch(self, path: str, body=None, expect: int = 200):
        return self._data("PATCH", path, self.admin("PATCH", path, body, expect))

    def delete(self, path: str, expect: int = 200):
        return self._data("DELETE", path, self.admin("DELETE", path, None, expect))

    @staticmethod
    def _data(method: str, path: str, payload: dict):
        if "data" not in payload:
            raise Unexpected(f"{method} /v1{path} has no 'data' envelope: {str(payload)[:500]}")
        return payload["data"]

    def accounts(self) -> dict[int, dict]:
        """Account id -> the account as ``GET /v1/admin/accounts`` lists it."""
        return {row["id"]: row for row in self.pages("/admin/accounts")}

    def account_key(self, account_id: int) -> str:
        """The account's ``api_key`` as the existing admin route gives it (the owner's key)."""
        key = self.accounts()[account_id]["api_key"]
        if not key:
            raise Unexpected(f"account {account_id} has no api_key on /v1/admin/accounts")
        return key

    def call(self, key: str, method: str, path: str, body=None, expect=None, headers=None):
        """A customer call with a bearer key. With ``expect``, returns ``data`` (or the
        error body) and insists on the status; without, ``(status, payload)``."""
        status, payload = self.request(key, method, path, body, headers)
        if expect is None:
            return status, payload
        if status != expect:
            raise Unexpected(
                f"customer {method} /v1{path} {json.dumps(body) if body is not None else ''}"
                f" answered {status}, expected {expect}: {json.dumps(payload)[:1200]}"
            )
        if isinstance(payload, dict) and "data" in payload:
            return payload["data"]
        return payload

    def refused(self, key: str | None, method: str, path: str, body, status: int, code: str | None,
                headers=None):
        """A customer (or, with the admin token, operator) call that must be refused with
        this status and, if given, this error code."""
        got, payload = self.request(key, method, path, body, headers)
        assert got == status, (
            f"{method} /v1{path} {json.dumps(body) if body is not None else ''} answered {got}"
            f" {json.dumps(payload)[:400]}; expected {status}"
            + (f" {code}" if code else "")
        )
        if code is not None:
            assert error_code(payload) == code, (
                f"{method} /v1{path} answered {status} with code {error_code(payload)!r};"
                f" expected {code!r}"
            )
        return payload

    def pages(self, path: str, key: str | None = None) -> list[dict]:
        """Every row of a cursor-paginated list (``path`` may carry filters)."""
        rows, cursor = [], None
        separator = "&" if "?" in path else "?"
        for _ in range(2000):
            url = f"{path}{separator}limit=200" + (f"&cursor={cursor}" if cursor else "")
            status, payload = self.request(key or ADMIN_TOKEN, "GET", url)
            if status != 200 or not isinstance(payload, dict) or "data" not in payload:
                raise Unexpected(f"GET /v1{url} answered {status}: {json.dumps(payload)[:600]}")
            rows.extend(payload["data"])
            pagination = payload.get("pagination") or {}
            if not pagination.get("has_more"):
                return rows
            cursor = pagination["next_cursor"]
        raise Unexpected(f"GET /v1{path} never stops paging")

    # -- clock --------------------------------------------------------------

    def now(self) -> str:
        return (self.var_dir / "now").read_text().strip()

    def set_now(self, moment: str) -> str:
        parse_iso(moment)
        (self.var_dir / "now").write_text(moment + "\n")
        return moment

    def advance(self, seconds: int) -> str:
        return self.set_now(iso(parse_iso(self.now()) + timedelta(seconds=seconds)))

    # -- teams: the new admin surface (docs/api/admin-multi-users.md) -----------------

    def team(self, account_id: int) -> dict:
        return self.get(f"/admin/accounts/{account_id}/team")

    def members(self, account_id: int) -> dict[str, dict]:
        """Canonical address -> member object, inactive members included."""
        return {m["email"]: m for m in self.team(account_id)["members"]}

    def member(self, account_id: int, email: str) -> dict:
        members = self.members(account_id)
        if email not in members:
            raise Unexpected(
                f"account {account_id} has no member {email}; it has {sorted(members)}"
            )
        return members[email]

    def owner(self, account_id: int) -> dict:
        owners = [m for m in self.team(account_id)["members"] if m.get("role") == "owner"]
        if len(owners) != 1:
            raise Unexpected(f"account {account_id} has {len(owners)} owners right now")
        return owners[0]

    def add_member(self, account_id: int, email: str, role: str, **extra) -> dict:
        return self.post(
            f"/admin/accounts/{account_id}/members", {"email": email, "role": role, **extra}, 201
        )

    def issue_key(self, account_id: int, member_id: int, **extra) -> dict:
        """Key object plus ``api_key`` for a member, issued by an operator."""
        issued = self.post(
            f"/admin/accounts/{account_id}/keys", {"member_id": member_id, **extra}, 201
        )
        if not issued.get("api_key"):
            raise Unexpected(f"issuing a key answered without api_key: {issued}")
        return issued

    def key_for(self, account_id: int, email: str) -> str:
        """A fresh working key for the member with this address."""
        return self.issue_key(account_id, self.member(account_id, email)["id"])["api_key"]

    def join(self, account_id: int, email: str, role: str, **extra) -> tuple[dict, str]:
        """Add a member and give them a key: ``(member, secret)``."""
        member = self.add_member(account_id, email, role, **extra)
        return member, self.issue_key(account_id, member["id"])["api_key"]

    def new_account(self, name: str = "Verifier Co", owner_email: str = "boss@verifier.example"):
        """A fresh account through the old door: ``(account id, owner's key)``."""
        account = self.post("/admin/accounts", {"name": name, "owner_email": owner_email}, 201)
        return account["id"], account["api_key"]

    def spend(self, account_id: int) -> dict:
        return self.get(f"/admin/accounts/{account_id}/spend")

    # -- existing admin surface ---------------------------------------------

    def tick(self) -> dict:
        return self.post("/admin/scheduler/tick")

    def evaluation(self, evaluation_id: int) -> dict:
        return self.get(f"/admin/evaluations/{evaluation_id}")

    def make_room(self, quota: int = 600) -> None:
        """Give every GPU type far more quota than the backlog needs."""
        for gpu_type in GPU_TYPES:
            self.put(f"/admin/quota/{gpu_type}", {"quota": quota})

    def order(self, key: str, suite: str = "vision-quick", trials: int = 40,
              model: str = "verifier-model", expect: int = 201, headers=None) -> dict:
        body = {"suite": suite, "model_name": model, "trials": trials}
        return self.call(key, "POST", "/evaluations", body, expect=expect, headers=headers)

    def start(self, evaluation_id: int) -> list[dict]:
        """Make room, run the scheduler and return the evaluation's jobs, all running."""
        self.make_room()
        self.tick()
        jobs = [j for j in self.evaluation(evaluation_id)["jobs"]
                if j["status"] in ("pending", "running")]
        waiting = [j["id"] for j in jobs if j["status"] != "running"]
        if waiting:
            raise Unexpected(f"jobs {waiting} of evaluation {evaluation_id} did not start")
        return jobs

    def deliver(self, evaluation_id: int, passed: int = 1) -> dict:
        """Run every open shard of the evaluation to a result. Returns the evaluation."""
        for job in self.start(evaluation_id):
            self.admin("POST", f"/admin/jobs/{job['id']}/result", {"trials_passed": passed})
        return self.evaluation(evaluation_id)

    # -- events and outbox, through the CLI ---------------------------------

    def events(self, last: int = 400, name: str | None = None) -> list[dict]:
        args = ["events", "tail", "-n", str(last)]
        if name:
            args += ["--name", name]
        return self.cli_json(*args)

    def outbox(self, account_id: int | None = None) -> list[dict]:
        args = ["outbox", "list", "--limit", "100000"]
        if account_id is not None:
            args += ["--account", str(account_id)]
        return self.cli_json(*args)

    def outbox_show(self, email_id: int) -> dict:
        return self.cli_json("outbox", "show", str(email_id))

    def outbox_mark(self) -> int:
        """The highest outbox id so far."""
        rows = self.outbox()
        return max((row["id"] for row in rows), default=0)

    def mail_since(self, mark: int, customer_only: bool = True) -> list[dict]:
        """Outbox rows queued after ``mark``, oldest first, each with its body.
        Emails to operations are left out unless asked for."""
        rows = [row for row in self.outbox() if row["id"] > mark]
        if customer_only:
            rows = [row for row in rows if row["recipient"] != OPS_EMAIL]
        return [self.outbox_show(row["id"]) for row in sorted(rows, key=lambda r: r["id"])]

    # -- the downgrade test's database dumps ----------------------------------

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(f"file:{self.var_dir / 'plentiful.db'}?mode=ro", uri=True)

    def schema_dump(self) -> dict:
        """The schema by structure, so that a rebuilt table compares equal to the original."""
        conn = self._connect()
        try:
            objects = conn.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master"
                " WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
            ).fetchall()
            dump: dict = {"tables": {}, "views": {}, "indexes": {}, "triggers": []}
            for kind, name, table, _sql in objects:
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
        """Every row of every table, as sorted lists of values (the migration ledger apart)."""
        conn = self._connect()
        try:
            names = [
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                    " AND name NOT LIKE 'sqlite_%' ORDER BY name"
                )
            ]
            return {
                name: sorted(
                    (list(row) for row in conn.execute(f'SELECT * FROM "{name}"')),
                    key=repr,
                )
                for name in names
                if name != "schema_migrations"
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
    assert not found, f"{what} does not answer as expected:\n  " + "\n  ".join(found)


def event_digests(events: list[dict], chunk: int = 500) -> list[str]:
    """One digest per ``chunk`` events (id, time, name, payload), oldest first."""
    fields = ("id", "created_at", "name", "payload")
    plain = [{field: event[field] for field in fields} for event in events]
    return [
        hashlib.sha256(json.dumps(plain[i:i + chunk], sort_keys=True).encode()).hexdigest()
        for i in range(0, len(plain), chunk)
    ]


def outbox_sample(rows: list[dict], by_account: dict[str, list[int]]) -> list[int]:
    """The emails whose bodies the production tests read back one by one: every packed
    recipient, every email of an account opened by hand (8, 9, 12, 13, 14, 16), and
    every ninth email. Reading all 806 takes one command each."""
    merged = {i for a in ("8", "9", "12", "13", "14", "16") for i in by_account.get(a, [])}
    return sorted(r["id"] for r in rows
                  if any(sep in r["recipient"] for sep in (",", ";", " / "))
                  or r["id"] in merged or r["id"] % 9 == 0)


def keys_named(value, words: tuple[str, ...], path: str = "$") -> list[str]:
    """Paths of object keys whose name contains one of ``words`` (for "customers see
    nothing about jobs, GPUs, instances or cost")."""
    found = []
    if isinstance(value, dict):
        for key, inner in value.items():
            if any(word in key.lower() for word in words):
                found.append(f"{path}.{key}")
            found.extend(keys_named(inner, words, f"{path}.{key}"))
    elif isinstance(value, list):
        for index, inner in enumerate(value[:50]):
            found.extend(keys_named(inner, words, f"{path}[{index}]"))
    return found
