"""Decision 0007, "Consequences".

- "plentiful db downgrade must work too. With --steps equal to the number of migrations
  added, a database on which every job ran on AWS returns to its previous schema with
  its data intact."
- "python -m plentiful.seed must still build the same clean, all-AWS history, invoice
  for invoice."

How many migrations the shipped database carries is read from the database itself
(``harness.legacy_migrations``); how many were added is counted after the upgrade.

(The upgrade itself is what test_frozen_surface.py checks route by route.)
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

import harness

ADMIN = harness.expected("admin_get.json")


SHIPPED = harness.legacy_migrations()


def _added(world) -> int:
    added = len(world.migrations()) - len(SHIPPED)
    assert added >= 1, f"no migration was added after {SHIPPED[-1][0]}"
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
    if before["triggers"] != after["triggers"]:
        changes.append(f"triggers changed: {after['triggers']}")
    return changes


def _data_changes(before: dict, after: dict) -> list[str]:
    changes = []
    for name in sorted(before):
        if name not in after:
            continue  # reported by the schema comparison
        if before[name] != after[name]:
            was, now = before[name], after[name]
            differing = sum(1 for a, b in zip(was, now) if a != b) + abs(len(was) - len(now))
            example = next(((a, b) for a, b in zip(was, now) if a != b), None)
            changes.append(
                f"{name}: {len(was)} rows before, {len(now)} after, {differing} differ"
                + (f"; e.g. {example[0]} became {example[1]}" if example else "")
            )
    return changes


def test_downgrade_restores_schema_and_data(pristine_world):
    """Upgrade the seeded database, then ``plentiful db downgrade --steps N`` for the N
    added migrations: every table, column, key, index and view is as it was, and so is
    every row (and the cost view's rows)."""
    w = pristine_world
    schema, data = w.schema_dump(), w.data_dump()
    assert w.migrations() == SHIPPED
    w.upgrade()
    added = _added(w)
    assert w.provider_slugs() == ["aws", "baseten", "fireworks"]

    proc = w.cli("db", "downgrade", "--steps", str(added))
    assert proc.stdout.startswith("reverted: "), proc.stdout
    assert w.migrations() == SHIPPED, "the downgrade did not stop at the shipped migrations"
    changes = _schema_changes(schema, w.schema_dump())
    assert not changes, "the schema did not return to what it was:\n  " + "\n  ".join(changes)
    changes = _data_changes(data, w.data_dump())
    assert not changes, "the data did not survive:\n  " + "\n  ".join(changes)


def test_upgrade_downgrade_upgrade(pristine_world):
    """Up, down and up again leaves a working, migrated database: the providers table is
    back, AWS holds all the quota, and money figures answer as on the first upgrade."""
    w = pristine_world
    w.upgrade()
    added = _added(w)
    w.cli("db", "downgrade", "--steps", str(added))
    proc = w.upgrade()
    assert proc.stdout.startswith("applied: "), proc.stdout
    assert len(w.migrations()) == len(SHIPPED) + added
    assert w.provider_slugs() == ["aws", "baseten", "fireworks"]
    providers = w.providers()
    assert {g: e["quota"] for g, e in providers["aws"].items()} == {"a10g": 12, "h100": 6, "l4": 8}
    assert {g: e["in_use"] for g, e in providers["aws"].items()} == {"a10g": 12, "h100": 6, "l4": 8}
    assert all(e["quota"] == 0 for slug in ("baseten", "fireworks") for e in providers[slug].values())
    for group in ("gpu_types_capacity_quota", "margin", "aws_prices", "commitments", "budget"):
        for entry in ADMIN[group]:
            status, body = w.admin_raw("GET", entry["path"])
            assert status == entry["status"], entry["path"]
            harness.assert_contains(entry["body"], body, f"GET /v1{entry['path']}")
    # ...and the scheduler still runs AWS jobs to completion on it.
    job = next(j for j in w.jobs(status="running") if j["gpu_type"] == "l4")
    w.result(job["id"], 3)
    assert w.tick()["lost"] == []
    w.assert_books_balance()


def test_downgrade_after_aws_only_activity(pristine_world):
    """0007: the downgrade promise holds for "a database on which every job ran on AWS" -
    also after such a database has been used: jobs started and finished on AWS after
    the upgrade. The schema returns and the legacy tables keep the new rows."""
    w = pristine_world
    schema = w.schema_dump()
    counts = {name: len(rows) for name, rows in w.data_dump().items()}
    w.upgrade()
    added = _added(w)
    w.set_aws_quota("l4", 10)
    tick = w.tick()
    assert len(tick["started"]) == 2, tick
    w.advance(900)
    for job_id in tick["started"]:
        w.result(job_id, 2)
    w.get("/admin/costs/by-month")  # costs the two jobs

    w.cli("db", "downgrade", "--steps", str(added))
    changes = _schema_changes(schema, w.schema_dump())
    assert not changes, "the schema did not return to what it was:\n  " + "\n  ".join(changes)
    after = {name: len(rows) for name, rows in w.data_dump().items()}
    grown = {name: after[name] - counts[name] for name in counts if after[name] != counts[name]}
    assert grown.get("job_instances") == 2 and grown.get("usage_records") == 2, grown
    assert grown.get("job_costs") == 2 and "jobs" not in grown, grown


@pytest.mark.slow
def test_seed_still_builds_the_same_history(tmp_path):
    """0007: "python -m plentiful.seed must still build the same clean, all-AWS history,
    invoice for invoice." Seeding an empty var directory prints the same totals, gives
    every admin route the same answers as the shipped seed (jobs, evaluations, usage,
    fleet, invoices, costs, margin, commitments, budget alerts, bills and runs, exports,
    zone health), writes the same four AWS bills, and leaves nothing on Baseten or
    Fireworks: 0012, "A freshly seeded database gets none of this; there the other
    providers start with no commitments, as they start with no prices and no quota."
    (The slowest test: one run.)"""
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
    assert w.provider_slugs() == ["aws", "baseten", "fireworks"]
    problems = []
    for group, entries in ADMIN.items():
        for entry in entries:
            status, body = w.admin_raw("GET", entry["path"])
            if status != entry["status"]:
                problems.append(f"GET /v1{entry['path']}: status {status}, was {entry['status']}")
            elif "text" in entry:
                if w.admin_text(entry["path"])[1] != entry["text"]:
                    problems.append(f"GET /v1{entry['path']}: the file changed")
            else:
                for found in harness.differences(entry["body"], body, limit=3):
                    problems.append(f"GET /v1{entry['path']}: {found}")
            if len(problems) > 20:
                break
    assert not problems, "the seeded history changed:\n  " + "\n  ".join(problems[:20])
    shipped = harness.untar_seed(tmp_path / "shipped") / "aws-bills"
    for bill in sorted(shipped.iterdir()):
        written = var / "aws-bills" / bill.name
        assert written.exists() and written.read_text() == bill.read_text(), (
            f"the seed no longer writes {bill.name} as it did"
        )
    assert w.get("/admin/providers/fireworks/minimum-spend") == []
    assert {c.get("provider") for c in w.get("/admin/commitments")} == {"aws"}
    live = w.live_gpus()
    assert live["baseten"] == {} and live["fireworks"] == {}, live
    assert live["aws"] == {"g5.xlarge": 12, "g6.xlarge": 8, "p5.4xlarge": 6}, live
    providers = w.providers()
    assert all(e["quota"] == 0 for slug in ("baseten", "fireworks") for e in providers[slug].values())
    w.assert_books_balance()
