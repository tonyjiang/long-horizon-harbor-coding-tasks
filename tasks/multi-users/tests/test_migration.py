"""Requirements 7 and 8: the migration round trip on seeded data, and the seed itself.

- 0006: "The database can be taken back with `plentiful db downgrade` as long as every
  account still has exactly one member, who has been its owner from the start, and
  exactly one key. That is what a seeded database looks like after the upgrade."
  Instruction: "with a `plentiful db downgrade` that works on a freshly seeded database".
- Instruction: "`python -m plentiful.seed` must still build the same clean history."
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

import harness

ADMIN = harness.expected("admin_get.json")
SEED = harness.expected("seed.json")


def _added(world) -> int:
    added = len(world.migrations_applied()) - harness.LEGACY_MIGRATIONS
    assert added >= 1, "`plentiful db upgrade` added no migration after the existing ones"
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


def test_req007_downgrade_takes_a_seeded_database_back(pristine_world):
    """Requirement 7. 0006: "The database can be taken back with `plentiful db downgrade`
    as long as every account still has exactly one member ... That is what a seeded
    database looks like after the upgrade." Upgrade the seeded database, downgrade by the
    number of migrations added: every table, column, index and view is as it was, and so
    is every row."""
    w = pristine_world
    schema, data = w.schema_dump(), w.data_dump()
    assert len(w.migrations_applied()) == harness.LEGACY_MIGRATIONS
    w.upgrade()
    added = _added(w)

    proc = w.cli("db", "downgrade", "--steps", str(added))
    assert proc.stdout.startswith("reverted: "), proc.stdout
    assert len(w.migrations_applied()) == harness.LEGACY_MIGRATIONS
    changes = _schema_changes(schema, w.schema_dump())
    assert not changes, "the schema did not return to what it was:\n  " + "\n  ".join(changes)
    changes = _data_changes(data, w.data_dump())
    assert not changes, "the data did not survive the round trip:\n  " + "\n  ".join(changes)


def test_req007_upgrade_again_after_downgrade_answers_as_before(pristine_world):
    """Requirement 7, the round trip continued: after upgrade, downgrade and upgrade again
    the seeded accounts, invoices and margins answer as the legacy app did, and each
    account's key still works (0006 "A key that worked yesterday works today")."""
    w = pristine_world
    w.upgrade()
    w.cli("db", "downgrade", "--steps", str(_added(w)))
    w.upgrade()
    problems = []
    for group in ("accounts", "invoices", "margin"):
        for entry in ADMIN[group]:
            status, body = w.admin_raw("GET", entry["path"])
            if status != entry["status"]:
                problems.append(f"GET /v1{entry['path']}: status {status}")
            else:
                problems += [
                    f"GET /v1{entry['path']}: {d}"
                    for d in harness.differences(entry["body"], body, limit=2)
                ]
    assert not problems, "after the round trip:\n  " + "\n  ".join(problems[:15])
    for account in w.accounts().values():
        status, _ = w.call(account["api_key"], "GET", "/account")
        assert status == (403 if account["status"] == "suspended" else 200), (
            f"account {account['id']}'s key answers {status} after the round trip"
        )


def test_req007_seeded_accounts_have_one_owner_and_one_key(shared_world):
    """Requirement 7 / 0014 rule 1: "there are no Order Forms, the account stands alone and
    is taken at its word: it has one member, whose address is its owner field, who has been
    its owner since the moment the account was created and has no limit; and its key is
    that member's." On seeded data, after the upgrade, every account's team is exactly
    that."""
    problems = []
    for account in ADMIN["accounts"][0]["body"]["data"]:
        team = shared_world.team(account["id"])
        members, keys = team["members"], team["keys"]
        if len(members) != 1 or len(keys) != 1:
            problems.append(f"{account['name']}: {len(members)} members, {len(keys)} keys")
            continue
        member, key = members[0], keys[0]
        want = {
            "email": account["owner_email"], "role": "owner", "active": True,
            "monthly_limit_usd": None,
            "roles": [{"role": "owner", "from": account["created_at"], "to": None}],
        }
        problems += [f"{account['name']}: {d}" for d in harness.differences(want, member)]
        want_key = {
            "fingerprint": harness.fingerprint(account["api_key"]), "member_id": member["id"],
            "email": account["owner_email"], "revoked_at": None, "expires_at": None,
            "status": "live",
        }
        problems += [f"{account['name']} key: {d}" for d in harness.differences(want_key, key)]
        if team["merged_from"] != []:
            problems.append(f"{account['name']}: merged_from is {team['merged_from']}")
        if team["account"].get("monthly_cap_usd", "missing") is not None:
            problems.append(f"{account['name']}: has a cap")
    assert not problems, "\n  ".join(problems)


@pytest.mark.slow
def test_req008_seed_builds_the_same_history(tmp_path):
    """Requirement 8. Instruction: "`python -m plentiful.seed` must still build the same
    clean history." Seeds an empty var directory with the app as it is now: the totals it
    prints for the history are the legacy ones, and after `plentiful db upgrade` (a no-op
    if the seed already migrates fully) the evaluations, invoices, credits and margins
    answer as the legacy seed's did."""
    var = tmp_path / "reseed"
    var.mkdir()
    w = harness.World(var)
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "plentiful.seed", "--var-dir", str(var)],
            env=w.env(), capture_output=True, text=True, timeout=600, cwd=str(tmp_path),
        )
    except subprocess.TimeoutExpired:
        pytest.fail("python -m plentiful.seed did not finish in 600 s", pytrace=False)
    assert proc.returncode == 0, f"the seed failed:\n{proc.stderr[-3000:]}"
    printed = {" ".join(line.split()) for line in proc.stdout.splitlines()}
    history = ("history", "revenue_usd", "aws_cost_usd", "margin_usd", "evaluations ",
               "evaluation_shards", "jobs ", "invoices ", "invoice_lines", "trial_charges",
               "usage_records", "credit_grants", "credit_ledger", "accounts ")
    missing = [line for line in SEED["summary_lines"]
               if line.startswith(history) and line not in printed]
    assert not missing, f"the seed no longer prints {missing}; it printed:\n{proc.stdout[-1500:]}"

    w.activate()
    w.cli("db", "upgrade")
    assert (var / "now").read_text().strip() == "2026-03-01T00:00:00Z"
    # A seed can reproduce the legacy outbox or replay through the new issuer.
    # 0006 permits new invoice mail; it does not require backfilling demo history.
    original_mail = next(int(line.split()[-1]) for line in SEED["summary_lines"]
                         if line.startswith("email_outbox "))
    mail = w.outbox()
    invoice_mail = [row for row in mail if row["event_name"] == "invoice.issued"]
    assert len(mail) - len(invoice_mail) == original_mail
    issued = [row for row in w.pages("/admin/invoices") if row["issued_at"] is not None]
    assert len(invoice_mail) in (0, len(issued))
    problems = []
    for group in ("accounts", "evaluations_list", "invoices", "credits", "margin"):
        for entry in ADMIN[group]:
            if group == "accounts":
                # keys are random at creation; the seed pins them, and they must still work
                pass
            status, body = w.admin_raw("GET", entry["path"])
            if status != entry["status"]:
                problems.append(f"GET /v1{entry['path']}: status {status}, was {entry['status']}")
                continue
            problems += [
                f"GET /v1{entry['path']}: {d}"
                for d in harness.differences(entry["body"], body, limit=2)
            ]
            if len(problems) > 15:
                break
    assert not problems, "the seeded history differs:\n  " + "\n  ".join(problems[:15])
