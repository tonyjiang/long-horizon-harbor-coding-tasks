"""Migration, downgrade and the seed.

Instruction, "Hard constraints": "Schema and data changes ship as new migration files
after the last existing one, applied by ``plentiful db upgrade``, with a ``plentiful db
downgrade`` that works on a database where every account has always been a dollar
account." and "``python -m plentiful.seed`` must still build the same clean history."

Decision 0006, "The seed": the seed "also sets the euro and sterling price lists and the
discount thresholds of docs/pricing/ and loads the rate sheet". Decision 0006,
"Consequences": "A downgrade of the schema is required to work only on a database in
which every account has been a USD account throughout."
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

import harness

ADMIN = harness.expected("admin_get.json")


def _added(world) -> int:
    added = len(world.migrations()) - len(harness.LEGACY_MIGRATIONS)
    assert added >= 1, "no migration was added after 0009"
    return added


def _schema_changes(before: dict, after: dict) -> list[str]:
    changes = []
    for kind in ("tables", "views", "indexes"):
        for name in sorted(set(before[kind]) | set(after[kind])):
            if name not in after[kind]:
                changes.append(f"{kind[:-1]} {name} is gone")
            elif name not in before[kind]:
                changes.append(f"{kind[:-1]} {name} was left behind")
            elif before[kind][name] != after[kind][name]:
                changes.append(
                    f"{kind[:-1]} {name} changed:\n      was {json.dumps(before[kind][name])}"
                    f"\n      now {json.dumps(after[kind][name])}"
                )
    if sorted(before["triggers"]) != sorted(after["triggers"]):
        changes.append(f"triggers changed: {after['triggers']}")
    return changes


def _data_changes(before: dict, after: dict) -> list[str]:
    changes = []
    for name in sorted(before):
        if name not in after:
            continue  # reported by the schema comparison
        if before[name] != after[name]:
            was, now = before[name], after[name]
            example = next(((a, b) for a, b in zip(was, now) if a != b), None)
            changes.append(
                f"{name}: {len(was)} rows before, {len(now)} after"
                + (f"; e.g. {example[0]} became {example[1]}" if example else "")
            )
    return changes


def test_new_migrations_come_after_0009(shared_world):
    """Instruction: "Schema and data changes ship as new migration files after the last
    existing one, applied by plentiful db upgrade." The nine legacy migrations are
    unchanged and at least one comes after them."""
    applied = shared_world.migrations()
    assert [v for v, _ in applied[:9]] == harness.LEGACY_MIGRATIONS, applied[:9]
    assert len(applied) > 9, "`plentiful db upgrade` applied no migration after 0009"
    assert all(version > "0009" for version, _ in applied[9:]), applied[9:]


def test_upgrade_is_idempotent(shared_world):
    """Frozen CLI: a second ``plentiful db upgrade`` has nothing left to apply."""
    proc = shared_world.cli("db", "upgrade")
    assert proc.stdout.strip() == "nothing to apply"


def test_downgrade_restores_schema_and_data(pristine_world):
    """Instruction: "a plentiful db downgrade that works on a database where every account
    has always been a dollar account". Upgrade the seeded database, then
    ``plentiful db downgrade --steps N`` for the N added migrations: every table, column,
    key, index and view is as it was, and so is every row (the euro and sterling lists,
    tiers and rates the upgrade put in place are gone with them)."""
    w = pristine_world
    schema, data = w.schema_dump(), w.data_dump()
    w.upgrade()
    added = _added(w)
    proc = w.cli("db", "downgrade", "--steps", str(added))
    assert proc.stdout.startswith("reverted: "), proc.stdout
    assert [version for version, _ in w.migrations()] == harness.LEGACY_MIGRATIONS
    changes = _schema_changes(schema, w.schema_dump())
    assert not changes, "the schema did not return to what it was:\n  " + "\n  ".join(changes)
    changes = _data_changes(data, w.data_dump())
    assert not changes, "the data did not survive:\n  " + "\n  ".join(changes)


def test_upgrade_downgrade_upgrade(pristine_world):
    """Up, down and up again leaves a working, migrated database: the price lists, tiers
    and rates are back and dollar figures answer as on the first upgrade."""
    w = pristine_world
    w.upgrade()
    added = _added(w)
    w.cli("db", "downgrade", "--steps", str(added))
    proc = w.upgrade()
    assert proc.stdout.startswith("applied: "), proc.stdout
    assert len(w.migrations()) == 9 + added
    eur = {(p["suite_slug"], p["usd_per_trial"]) for p in w.get("/admin/currencies/EUR/prices")}
    assert ("vision-quick", "3.50") in eur, eur
    assert len(w.get("/admin/fx-rates")) == 12
    for group in ("margin", "invoices", "credits"):
        for entry in ADMIN[group]:
            status, body = w.admin_raw("GET", entry["path"])
            assert status == entry["status"], entry["path"]
            harness.assert_contains(entry["body"], body, f"GET /v1{entry['path']}")


def test_downgrade_after_dollar_activity(pristine_world):
    """The downgrade promise holds for an all-dollar database that has been used after the
    upgrade: a dollar account created, an order delivered and invoiced. The schema returns
    and the legacy tables keep the new rows."""
    w = pristine_world
    schema = w.schema_dump()
    counts = {name: len(rows) for name, rows in w.data_dump().items()}
    w.upgrade()
    added = _added(w)
    w.drain()
    w.quiet("2026-03-02T10:00:00Z")
    account = w.create_account("Downgrade Inc", "ops@downgrade.example")
    w.order_and_deliver(account["id"], "vision-quick", 40)
    w.set_now("2026-04-01T00:10:00Z")
    built = w.run_month("2026-03", account["id"])
    w.post(f"/admin/invoices/{built[0]['id']}/issue")

    proc = w.cli("db", "downgrade", "--steps", str(added))
    assert proc.stdout.startswith("reverted: "), proc.stdout
    changes = _schema_changes(schema, w.schema_dump())
    assert not changes, "the schema did not return to what it was:\n  " + "\n  ".join(changes)
    data_after = w.data_dump()
    after = {name: len(rows) for name, rows in data_after.items()}
    assert after["accounts"] == counts["accounts"] + 1
    assert after["invoices"] == counts["invoices"] + 1
    assert after["trial_charges"] == counts["trial_charges"] + 1
    # The schema rollback preserves data; the upgraded app need not serve the old schema.
    columns = [column[0] for column in schema["tables"]["invoices"]["columns"]]
    invoices = [dict(zip(columns, row)) for row in data_after["invoices"]]
    invoice = next(row for row in invoices if row["id"] == built[0]["id"])
    assert invoice["total_usd"] == "160.00" and invoice["status"] == "issued", invoice


@pytest.mark.slow
def test_seed_builds_the_same_history_and_the_three_currencies(tmp_path):
    """Instruction: "python -m plentiful.seed must still build the same clean history."
    0006: the seed "builds the same all-dollar history it builds today. It also sets the
    euro and sterling price lists and the discount thresholds of docs/pricing/ and loads
    the rate sheet". Seeding an empty var directory prints the same totals, every
    snapshotted admin answer is as the legacy seed's, and the lists, tiers and the
    twelve rows of the rate sheet are in place."""
    var = tmp_path / "reseeded"
    var.mkdir()
    w = harness.World(var)
    proc = subprocess.run(
        [sys.executable, "-m", "plentiful.seed", "--var-dir", str(var)],
        env=w.env(),
        capture_output=True,
        text=True,
        timeout=900,
        cwd=str(tmp_path),
    )
    assert proc.returncode == 0, f"the seed failed:\n{proc.stdout[-1500:]}\n{proc.stderr[-3000:]}"
    printed = [" ".join(line.split()) for line in proc.stdout.splitlines()]
    for line in harness.expected("seed.json")["summary_lines"]:
        assert line in printed, f"the seed no longer prints {line!r}:\n{proc.stdout[-600:]}"
    assert w.now() == "2026-03-01T00:00:00Z"
    w.activate()
    problems = []
    for group in ("accounts", "invoices", "credits", "margin", "suites_and_prices", "costs"):
        for entry in ADMIN[group]:
            status, body = w.admin_raw("GET", entry["path"])
            if status != entry["status"]:
                problems.append(f"GET /v1{entry['path']}: status {status}, was {entry['status']}")
            else:
                for found in harness.differences(entry["body"], body, limit=3):
                    problems.append(f"GET /v1{entry['path']}: {found}")
    assert not problems, "the seeded history changed:\n  " + "\n  ".join(problems[:20])
    for code in ("EUR", "GBP"):
        history = {
            (p["suite_slug"], p["usd_per_trial"], p["effective_from"])
            for slug in harness.SUITES
            for p in w.get(f"/admin/currencies/{code}/prices/{slug}")
        }
        assert history == set(harness.PRICE_LISTS[code]), (code, sorted(history))
        tiers = [(t["min_subtotal_usd"], t["percent"])
                 for t in w.get(f"/admin/currencies/{code}/discounts")]
        assert tiers == harness.TIERS[code], (code, tiers)
    rates = [
        (r["month"], r["base"], r["quote"], r["booking_rate"], r["average_rate"])
        for r in w.get("/admin/fx-rates")
    ]
    assert rates == harness.FX_SHEET, rates
