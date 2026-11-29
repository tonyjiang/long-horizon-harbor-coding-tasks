"""``docs/api/admin-finance.md``, "Commands": "The plentiful command follows the routes.
Existing commands keep their arguments and columns and mean what they meant when no
provider is named."

- "commitment list, commitment purchase, budget set, budget list, budget status, budget
  history, budget alerts, reconcile import, reconcile bills, reconcile run and reconcile
  show each take --provider SLUG. Without it the commitment and reconcile commands mean
  AWS, except that the two listings (commitment list, reconcile bills) show every
  provider's; the budget commands mean the total, and budget alerts shows all."
- "Rows of commitments, utilisation, bills, runs, budgets, budget statuses and budget
  alerts gain a provider column; it is empty for the total budget."
- "plentiful commitment minimum set PROVIDER MONTH USD [--note TEXT] and plentiful
  commitment minimum list PROVIDER are the minimum-spend routes."

(The reconcile commands are in test_reconcile_providers.py, which has invoices to give
them; ``plentiful site health`` is in test_site_health.py.)
"""

from __future__ import annotations

import harness

EMPTY = (None, "")


def test_commitment_commands_take_a_provider(quiet_world):
    """"commitment list, commitment purchase ... each take --provider SLUG. Without it
    the commitment ... commands mean AWS, except that ... commitment list ... show[s]
    every provider's." "Rows of commitments, utilisation ... gain a provider column."""
    w = quiet_world
    block = w.cli_json(
        "commitment", "purchase", "A10Gx1", "150", "0.6000", "--from", "2026-03", "--to",
        "2026-12", "--provider", "baseten",
    )
    harness.assert_contains(
        {"provider": "baseten", "instance_type": "A10Gx1", "hours_per_month": 150,
         "usd_per_hour": "0.6000", "start_month": "2026-03", "end_month": "2026-12"},
        block,
        "plentiful commitment purchase --provider baseten",
    )
    plain = w.cli_json(
        "commitment", "purchase", "g6.xlarge", "10", "0.5000", "--from", "2026-03", "--to", "2026-04"
    )
    assert plain["provider"] == "aws", plain
    refused = w.cli(
        "commitment", "purchase", "NVIDIA_L4_24GB", "10", "0.5000", "--from", "2026-03", "--to",
        "2026-04", "--provider", "fireworks", check=False,
    )
    assert refused.returncode != 0, "Fireworks sells no reserved hours"
    wrong = w.cli(
        "commitment", "purchase", "A10Gx1", "10", "0.5000", "--from", "2027-01", "--to", "2027-02",
        check=False,
    )
    assert wrong.returncode != 0, "without --provider the command means AWS, which has no A10Gx1"

    everyone = w.cli_json("commitment", "list")
    assert sorted((c["provider"], c["instance_type"]) for c in everyone) == [
        ("aws", "g5.xlarge"), ("aws", "g6.xlarge"), ("aws", "p5.4xlarge"), ("baseten", "A10Gx1"),
    ]
    assert [c["id"] for c in w.cli_json("commitment", "list", "--provider", "baseten")] == [block["id"]]
    assert {c["provider"] for c in w.cli_json("commitment", "list", "--provider", "aws")} == {"aws"}
    used = w.cli_json("commitment", "utilisation", "--open")
    mine = [r for r in used if r["commitment_id"] == block["id"]]
    assert [(r["provider"], r["instance_type"], r["month"]) for r in mine] == [
        ("baseten", "A10Gx1", "2026-03")
    ], mine
    assert {r["provider"] for r in used if r["commitment_id"] != block["id"]} == {"aws"}


def test_minimum_spend_commands(quiet_world):
    """"plentiful commitment minimum set PROVIDER MONTH USD [--note TEXT] and plentiful
    commitment minimum list PROVIDER are the minimum-spend routes ... All of them take
    --format json like the commands they sit beside."""
    w = quiet_world
    entry = w.cli_json("commitment", "minimum", "set", "fireworks", "2026-03", "200.00", "--note", "terms")
    harness.assert_contains(
        {"provider": "fireworks", "month": "2026-03", "minimum_usd": "200.00", "note": "terms"},
        entry,
        "plentiful commitment minimum set",
    )
    w.cli_json("commitment", "minimum", "set", "fireworks", "2026-01", "150.00")
    listed = w.cli_json("commitment", "minimum", "list", "fireworks")
    assert [(e["month"], e["minimum_usd"]) for e in listed] == [("2026-01", "150.00"), ("2026-03", "200.00")]
    route = w.get("/admin/providers/fireworks/minimum-spend")
    assert [(e["month"], e["minimum_usd"], e["note"]) for e in route] == [
        ("2026-01", "150.00", ""), ("2026-03", "200.00", "terms"),
    ]
    assert w.cli_json("commitment", "minimum", "list", "baseten") == []
    refused = w.cli("commitment", "minimum", "set", "baseten", "2026-03", "1.00", check=False)
    assert refused.returncode != 0, "only Fireworks has a minimum spend"
    assert w.cli("commitment", "minimum", "list", "coreweave", check=False).returncode != 0


def test_budget_commands_take_a_provider(quiet_world):
    """"budget set, budget list, budget status, ... budget alerts ... each take
    --provider SLUG ... the budget commands mean the total, and budget alerts shows
    all." "Rows of ... budgets, budget statuses and budget alerts gain a provider
    column; it is empty for the total budget."

    Half-way through March Fireworks' minimum of 30.00 is over its budget of 20.00."""
    w = quiet_world
    w.set_now("2026-03-16T12:00:00Z")
    w.cli_json("commitment", "minimum", "set", "fireworks", "2026-03", "30.00")
    entry = w.cli_json("budget", "set", "2026-03", "20", "--provider", "fireworks", "--note", "pilot")
    harness.assert_contains(
        {"provider": "fireworks", "month": "2026-03", "budget_usd": "20.00", "note": "pilot"},
        entry,
        "plentiful budget set --provider fireworks",
    )
    assert w.get("/admin/providers/fireworks/budgets")[0]["budget_usd"] == "20.00"
    assert [(b["provider"], b["month"]) for b in w.cli_json("budget", "list", "--provider", "fireworks")] == [
        ("fireworks", "2026-03")
    ]
    total = w.cli_json("budget", "list")
    assert [b["month"] for b in total] == ["2025-11", "2026-01"], "budget list means the total"
    assert all(b["provider"] in EMPTY for b in total), total

    status = w.cli_json("budget", "status", "--provider", "fireworks")
    route = w.get("/admin/budget/status?provider=fireworks")
    assert status["provider"] == "fireworks"
    for name in ("month", "budget_usd", "spent_usd", "committed_usd", "forecast_usd",
                 "forecast_percent", "state", "days_elapsed"):
        assert status[name] == route[name], (name, status[name], route[name])
    assert (status["forecast_usd"], status["state"]) == ("30.00", "exceeded"), status
    mine = w.cli_json("budget", "status")
    assert mine["provider"] in EMPTY and mine["budget_usd"] == "4200.00", mine

    raised = w.cli_json("budget", "check")
    assert sorted((a["provider"], a["threshold_percent"]) for a in raised) == [
        ("fireworks", 80), ("fireworks", 100),
    ], raised
    assert len(w.cli_json("budget", "alerts", "--provider", "fireworks")) == 2
    assert w.cli_json("budget", "alerts", "--provider", "baseten") == []
    everything = w.cli_json("budget", "alerts")
    assert len(everything) == 6, "budget alerts shows all: the four on file and Fireworks' two"
    assert [a["provider"] in EMPTY for a in everything] == [True] * 4 + [False] * 2, everything
    assert len(w.cli_json("budget", "alerts", "--month", "2026-03")) == 2
