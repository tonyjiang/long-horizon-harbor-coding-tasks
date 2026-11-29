"""What the version 2 tests share: seat arithmetic (decisions 0015 and 0016), webhook
signatures (0017, ``docs/api/webhook-secret.md``), the digest's wording (0018), a small
JSON Schema check for the schema files the documents name, and scenarios that are built
once per session and copied per test.

Nothing here imports the app; the schema files are read from the installed package's
directory, where ``docs`` place them (``plentiful/schemas/``).
"""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import re
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

import harness

# -- seats -----------------------------------------------------------------------

# Addendum 2 clause 9.1; 0015 "The seats that cost money are `engineer` at 39.00 and
# `billing` at 12.00 a month."
PRICE = {"engineer": Decimal("39.00"), "billing": Decimal("12.00")}
CHARGED = ("engineer", "billing")
LABEL = {"engineer": "Engineer seats", "billing": "Billing contact seats"}
CENT = Decimal("0.01")


def line_usd(role: str, seat_days: int, days_in_month: int) -> str:
    """0015/0016: price x seat-days / days in the month, multiplied first, rounded half up
    to the cent once for the line."""
    amount = (PRICE[role] * seat_days / Decimal(days_in_month)).quantize(CENT, ROUND_HALF_UP)
    return format(amount, "f")


def description(role: str, seat_days: int) -> str:
    """0015: `Engineer seats, <n> seat-days` / `Billing contact seats, <n> seat-days`,
    `1 seat-day` when it is one."""
    return f"{LABEL[role]}, {seat_days} seat-day{'' if seat_days == 1 else 's'}"


def seat_line(position: int, role: str, seat_days: int, days_in_month: int) -> dict:
    """The invoice line 0015 describes ("Each has kind `seats`, `suite` null, ...")."""
    return {"position": position, "kind": "seats", "suite": None,
            "description": description(role, seat_days), "evaluations": None,
            "trials": None, "line_usd": line_usd(role, seat_days, days_in_month)}


def report_line(role: str, seat_days: int, days_in_month: int) -> dict:
    """A line of the seats object (docs/api/seats.md)."""
    return {"role": role, "usd_per_month": format(PRICE[role], "f"),
            "seat_days": seat_days, "line_usd": line_usd(role, seat_days, days_in_month)}


def seat_lines_of(invoice: dict) -> list[dict]:
    return [line for line in invoice["lines"] if line["kind"] == "seats"]


def total(amounts) -> str:
    return format(sum((Decimal(str(a)) for a in amounts), Decimal("0.00")), "f")


# -- webhooks -------------------------------------------------------------------------


def signature(secret: str, body: str) -> str:
    """WHS "The signature": `sha256=` and the lowercase hex HMAC-SHA256 of the exact body
    bytes, keyed with the signing secret encoded as UTF-8."""
    return "sha256=" + hmac.new(secret.encode("utf-8"), body.encode("utf-8"),
                                hashlib.sha256).hexdigest()


def webhook_files(world: harness.World) -> dict[Path, dict]:
    """Every request the webhook stand-in has written, by file (README "Webhooks":
    ``var/webhooks/<account id>/<delivery id>.json``, headers and body)."""
    root = world.var_dir / "webhooks"
    if not root.exists():
        return {}
    return {path: json.loads(path.read_text()) for path in sorted(root.rglob("*.json"))}


def new_requests(world: harness.World, before: dict[Path, dict]) -> list[dict]:
    """Requests written since ``before`` (a ``webhook_files`` result), oldest delivery
    first, each with its ``file`` relative to the var directory."""
    found = []
    for path, sent in webhook_files(world).items():
        if path not in before:
            found.append({**sent, "file": str(path.relative_to(world.var_dir))})
    return sorted(found, key=lambda r: int(r["headers"].get("X-Plentiful-Delivery", 0)))


def verifies(request: dict, secret: str) -> bool:
    return request["headers"].get("X-Plentiful-Signature") == signature(secret, request["body"])


def deliver_webhooks(world: harness.World) -> list[dict]:
    """`plentiful webhook deliver`, the cron the README names, as JSON."""
    return world.cli_json("webhook", "deliver")


WHSEC = re.compile(r"^whsec_[0-9a-f]{48}$")


# -- the digest ---------------------------------------------------------------------


def long_day(day: str) -> str:
    """`2 March 2026`, as the digest writes days."""
    year, month, number = day.split("-")
    months = ["January", "February", "March", "April", "May", "June", "July", "August",
              "September", "October", "November", "December"]
    return f"{int(number)} {months[int(month) - 1]} {year}"


SUITE_NAMES = {"vision-quick": "Vision quick check", "code-repair": "Code repair",
               "swe-long-horizon": "Long-horizon SWE", "reasoning-xl": "Reasoning XL",
               "doc-understanding": "Document understanding",
               "agentic-browse": "Agentic browsing"}


def digest_line(evaluation: dict) -> str:
    """The line today's digest has for an evaluation (precedent: the legacy digest)."""
    return (f"  Evaluation {evaluation['id']} ({SUITE_NAMES[evaluation['suite']]}),"
            f" {evaluation['model_name']}: {evaluation['status']},"
            f" {evaluation['trials_completed']} of {evaluation['trials_requested']} trials"
            f" completed, {evaluation['trials_passed']} passed.")


def single_digest(account_name: str, day: str, evaluations: list[dict]) -> str:
    """Today's digest body for one account (0018: "gets exactly today's email")."""
    noun = "evaluation" if len(evaluations) == 1 else "evaluations"
    return "\n".join([f"Hello {account_name},", "",
                      f"{len(evaluations)} {noun} finished on {long_day(day)}:", "",
                      *(digest_line(e) for e in evaluations), "",
                      "You pay only for completed trials.", "", "Plentiful.ai"])


def combined_digest(day: str, accounts: list[tuple[str, list[dict]]]) -> str:
    """0018's body for a person who gets the digests of two or more accounts."""
    count = sum(len(evaluations) for _, evaluations in accounts)
    lines = ["Hello,", "", f"{count} evaluations finished on {long_day(day)} on your accounts:"]
    for name, evaluations in accounts:
        lines += ["", f"{name}:", *(digest_line(e) for e in evaluations)]
    lines += ["", "You pay only for completed trials.", "", "Plentiful.ai"]
    return "\n".join(lines)


def digest_subject(day: str) -> str:
    return f"Your Plentiful evaluations on {long_day(day)}"


# -- schema files ---------------------------------------------------------------------


def app_schema(name: str) -> dict:
    """``plentiful/schemas/<name>`` of the installed app (0015, 0018 name the files)."""
    spec = importlib.util.find_spec("plentiful")
    assert spec is not None and spec.submodule_search_locations, "plentiful is not installed"
    path = Path(list(spec.submodule_search_locations)[0]) / "schemas" / name
    assert path.exists(), f"plentiful/schemas/{name} does not exist"
    return json.loads(path.read_text())


_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def schema_errors(schema: dict, value, root: dict | None = None, path: str = "$") -> list[str]:
    """The keywords the app's schema files use (type, const, enum, pattern, required,
    properties, additionalProperties, items, $ref, minLength, minimum, minItems)."""
    root = root or schema
    if "$ref" in schema:
        target = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            target = target[part]
        return schema_errors(target, value, root, path)
    errors: list[str] = []
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: {value!r} is not {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} is not one of {schema['enum']}")
    kind = schema.get("type")
    if kind is not None:
        kinds = kind if isinstance(kind, list) else [kind]
        ok = False
        for k in kinds:
            if k == "integer":
                ok |= isinstance(value, int) and not isinstance(value, bool)
            elif k == "number":
                ok |= isinstance(value, (int, float)) and not isinstance(value, bool)
            else:
                ok |= isinstance(value, _TYPES[k])
        if not ok:
            return errors + [f"{path}: {value!r} is not of type {kind}"]
    if isinstance(value, str):
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: {value!r} does not match {schema['pattern']}")
        if len(value) < schema.get("minLength", 0):
            errors.append(f"{path}: too short")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: below {schema['minimum']}")
    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                errors.append(f"{path}: {name} is required")
        properties = schema.get("properties", {})
        for name, inner in value.items():
            if name in properties:
                errors += schema_errors(properties[name], inner, root, f"{path}.{name}")
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: {name} is not allowed")
            elif isinstance(schema.get("additionalProperties"), dict):
                errors += schema_errors(schema["additionalProperties"], inner, root,
                                        f"{path}.{name}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        if isinstance(schema.get("items"), dict):
            for index, item in enumerate(value):
                errors += schema_errors(schema["items"], item, root, f"{path}[{index}]")
    return errors


# -- scenarios built once ---------------------------------------------------------------


class Built:
    """A var directory a scenario was played on once, and what the scenario wrote down.

    If the scenario could not be played (the app refused a documented step), every test
    that uses it fails with that reason when it calls ``need()``."""

    STATE = "verifier-scenario.json"

    def __init__(self, var_dir: Path, state: dict | None, problem: str | None):
        self.var_dir = var_dir
        self.state = state
        self.problem = problem
        self._world: harness.World | None = None

    def need(self) -> dict:
        if self.problem:
            pytest.fail(self.problem, pytrace=False)
        return self.state

    @property
    def world(self) -> harness.World:
        """One shared world on the built directory, for tests that only read."""
        self.need()
        if self._world is None:
            self._world = harness.World(self.var_dir)
        self._world.activate()
        return self._world

    def copy(self, dest: Path) -> harness.World:
        """A private copy, for tests that change things."""
        import shutil

        self.need()
        shutil.copytree(self.var_dir, dest)
        world = harness.World(dest)
        world.activate()
        return world


def build(source: Path, dest: Path, scenario) -> Built:
    """Copy ``source`` to ``dest`` and play ``scenario(world) -> state`` on it once."""
    import shutil

    shutil.copytree(source, dest)
    world = harness.World(dest)
    world.activate()
    title = (scenario.__doc__ or scenario.__name__).strip().splitlines()[0]
    try:
        state = scenario(world)
    except AssertionError as exc:
        return Built(dest, None, f"the scenario could not be played ({title}):\n{exc}")
    (dest / Built.STATE).write_text(json.dumps(state))
    return Built(dest, state, None)


def ensure(condition: bool, message: str) -> None:
    """A scenario step that has to hold for the scenario to go on."""
    if not condition:
        raise harness.Unexpected(message)
