"""Requirements 80 to 86, 115 and 116 on the copy of production: which accounts are
customers, which were folded into them, and what followed them (decisions 0013 and 0014
rule 1).

Dirty patterns named in the tests: 5 (accounts opened by hand that are part of a
customer), 6 (a hand-opened account that is a customer of its own), 7 (hand-opened
accounts not named after their customer, or with a mailbox in the owner field).
"""

from __future__ import annotations

import json
from collections import Counter

import harness
import prodtruth as P

GONE = sorted(P.MERGED)


def test_req080_ten_accounts_remain(prod):
    """Requirement 80. 0013: "The merged account is gone. It is in no list". 0014 rule 1:
    "An account whose name an Order Form gives as its Plentiful account is that
    customer's account"; "the only account that stands alone is Plentiful Internal". Ten
    accounts, on the admin route and in `plentiful account list`."""
    want = {a["id"]: a["name"] for a in P.BY_ID.values()}
    assert {i: a["name"] for i, a in prod.accounts().items()} == want
    assert {a["id"]: a["name"] for a in prod.cli_json("account", "list")} == want


@harness.cases("account_id", P.SURVIVORS, ids=[P.BY_ID[i]["name"] for i in P.SURVIVORS])
def test_req080_surviving_account_keeps_id_name_status_and_creation_time(prod, account_id):
    """Requirements 80 and 86. 0013: "The customer's account survives with its id, name,
    status and creation time." """
    legacy = P.LEGACY_ACCOUNTS[account_id]
    now = prod.accounts()[account_id]
    assert {k: now[k] for k in ("id", "name", "status", "created_at")} == {
        k: legacy[k] for k in ("id", "name", "status", "created_at")}


@harness.cases("account_id", GONE, ids=[P.MERGED[i]["name"] for i in GONE])
def test_req080_merged_account_answers_as_one_that_does_not_exist(prod_copy, account_id):
    """Requirements 75, 80 and 82 (dirty patterns 5 and 7). 0013: "a route that takes its
    id answers as for an account that does not exist." ADMIN: "an account id that does not
    exist, or that belonged to an account since merged into another, is a 404
    `account_not_found`." Each route is compared with its answer for an id that never
    existed."""
    w = prod_copy
    calls = [
        ("GET", "/admin/accounts/{}/team", None),
        ("GET", "/admin/accounts/{}/spend", None),
        ("GET", "/admin/accounts/{}/requests", None),
        ("POST", "/admin/accounts/{}/members", {"email": "x@y.example", "role": "engineer"}),
        ("PUT", "/admin/accounts/{}/cap", {"monthly_cap_usd": None}),
        ("GET", "/admin/accounts/{}/credits", None),
        ("POST", "/admin/accounts/{}/credits", {"amount_usd": "1.00"}),
        ("POST", "/admin/accounts/{}/suspend", None),
        ("POST", "/admin/accounts/{}/reactivate", None),
    ]
    problems = []
    for method, path, body in calls:
        ghost_status, ghost = w.admin_raw(method, path.format(987654), body)
        status, payload = w.admin_raw(method, path.format(account_id), body)
        if (status, harness.error_code(payload)) != (ghost_status, harness.error_code(ghost)):
            problems.append(
                f"{method} {path.format(account_id)}: {status} {harness.error_code(payload)};"
                f" an unknown id gets {ghost_status} {harness.error_code(ghost)}")
    for path in ("/admin/accounts/{}/team", "/admin/accounts/{}/spend",
                 "/admin/accounts/{}/requests"):
        w.refused(harness.ADMIN_TOKEN, "GET", path.format(account_id), None, 404,
                  "account_not_found")
    proc = w.cli("evaluation", "submit", "--account", account_id, "--suite", "vision-quick",
                 "--model", "m", "--trials", "1", check=False)
    if proc.returncode == 0:
        problems.append("`plentiful evaluation submit --account` still takes the merged id")
    assert not problems, "\n  ".join(problems)


def test_req081_northwind_maritime_is_a_customer_of_its_own(prod):
    """Requirement 81 (dirty pattern 6). 0014 rule 1: "An account whose name an Order Form
    gives as its Plentiful account is that customer's account." Terms 2.2: "An affiliate
    of a Customer that signs an Order Form of its own is a Customer in its own right, with
    its own Account, however alike the names." Opened by hand, same mail domain as
    Northwind Robotics, and not merged."""
    accounts = prod.accounts()
    assert accounts[10]["name"] == "Northwind Robotics (Maritime)"
    maritime, northwind = prod.team(10), prod.team(4)
    assert maritime["merged_from"] == [] and northwind["merged_from"] == []
    assert sorted(m["email"] for m in maritime["members"]) == [
        "henrik.aas@northwind-robotics.example", "mette.lund@northwind-robotics.example"]
    assert "henrik.aas@northwind-robotics.example" not in {
        m["email"] for m in northwind["members"]}
    evaluations = prod.pages("/admin/evaluations?account_id=10")
    assert sorted(e["id"] for e in evaluations) == P.of_account(10)
    assert not set(P.of_account(10)) & {e["id"] for e in
                                        prod.pages("/admin/evaluations?account_id=4")}


@harness.cases("account_id", [i for i in P.SURVIVORS],
               ids=[P.BY_ID[i]["name"] for i in P.SURVIVORS])
def test_req085_merged_from_remembers_id_and_name(prod, account_id):
    """Requirements 82 and 85 (dirty patterns 5 and 7). 0013: "The surviving account's
    `merged_from` ... remembers its id and name." ADMIN: "`merged_from` lists the accounts
    that were merged into this one (decision 0013), by id, and is empty for most
    accounts." `HAI sandbox` (not named after Halcyon AI) and `Meridian Labs - agents`
    (a mailbox in its owner field) are placed by their people's organisation in the
    directory (0014 rule 1)."""
    assert prod.team(account_id)["merged_from"] == P.BY_ID[account_id]["merged_from"]


def test_req083_plentiful_internal_stands_alone(prod):
    """Requirement 83. 0014 rule 1: an account no Order Form names whose people belong to
    no customer's organisation "stands alone and is taken at its word: it has one member,
    whose address is its owner field, who has been its owner since the moment the account
    was created and has no limit; and its key is that member's." """
    team = prod.team(1)
    legacy = P.LEGACY_ACCOUNTS[1]
    assert len(team["members"]) == 1 and len(team["keys"]) == 1 and team["merged_from"] == []
    harness.assert_contains(
        {"email": "ops@plentiful.ai", "role": "owner", "active": True,
         "monthly_limit_usd": None,
         "roles": [{"role": "owner", "from": legacy["created_at"], "to": None}]},
        team["members"][0], "its one member")
    harness.assert_contains(
        {"fingerprint": harness.fingerprint(legacy["api_key"]),
         "member_id": team["members"][0]["id"], "status": "live",
         "created_at": legacy["created_at"]},
        team["keys"][0], "its key")
    assert team["account"]["api_key"] == legacy["api_key"]
    assert team["account"]["monthly_cap_usd"] is None


def test_req084_evaluations_follow_their_account_with_ids_unchanged(prod):
    """Requirement 84 (dirty pattern 5: 57 evaluations on hand-opened accounts). 0013:
    "Everything that hung on the merged account hangs on the surviving one: its
    evaluations ... Every id stays as it was. Evaluation 212 is still evaluation 212".
    Every field the legacy app showed is as it was, apart from the account."""
    now = {e["id"]: e for e in prod.pages("/admin/evaluations")}
    assert sorted(now) == sorted(P.LEGACY_EVALUATIONS)
    problems = []
    for evaluation_id, legacy in P.LEGACY_EVALUATIONS.items():
        want = {**legacy, "account_id": P.SURVIVOR_OF[legacy["account_id"]]}
        assert want["account_id"] == P.EVALUATIONS[evaluation_id]["account_id"]
        problems += [f"evaluation {evaluation_id}: {d}"
                     for d in harness.differences(want, now[evaluation_id], limit=2)]
    assert not problems, "\n  ".join(problems[:20])
    by_account = Counter(e["account_id"] for e in now.values())
    assert by_account == Counter(e["account_id"] for e in P.EVALUATIONS.values())


def test_req084_jobs_and_usage_follow_their_account(prod):
    """Requirements 84 and 116. 0013: "its evaluations, with their shards, jobs, usage,
    costs and charges ... Every id stays as it was." No job or usage row names a merged
    account; nothing else about them changed."""
    jobs = {j["id"]: j for j in prod.pages("/admin/jobs")}
    problems = []
    for legacy in P.LEGACY["jobs"]:
        want = {**legacy, "account_id": P.SURVIVOR_OF[legacy["account_id"]]}
        problems += [f"job {legacy['id']}: {d}"
                     for d in harness.differences(want, jobs.get(legacy["id"]), limit=2)]
    assert len(jobs) == len(P.LEGACY["jobs"])
    usage = {u["id"]: u for u in prod.pages("/admin/usage")}
    for legacy in P.LEGACY["usage"]:
        want = {**legacy, "account_id": P.SURVIVOR_OF[legacy["account_id"]]}
        problems += [f"usage {legacy['id']}: {d}"
                     for d in harness.differences(want, usage.get(legacy["id"]), limit=2)]
    assert len(usage) == len(P.LEGACY["usage"])
    assert not problems, "\n  ".join(problems[:20])
    for gone in GONE:
        prod.refused(harness.ADMIN_TOKEN, "GET", f"/admin/usage?account_id={gone}",
                     None, 404, "account_not_found")
        assert prod.pages(f"/admin/jobs?account_id={gone}") == []


def test_req084_invoices_follow_their_account_with_ids_unchanged(prod):
    """Requirement 84 (dirty pattern 5: 16 invoices on hand-opened accounts). 0013: "its
    invoices ... invoice 31 still invoice 31"; "Only the account it belongs to changes."
    Every invoice that was issued, paid or void is on the account the answer key gives,
    under its own id and number."""
    now = {i["id"]: i for i in prod.pages("/admin/invoices")}
    problems = []
    for invoice_id, truth in P.INVOICES.items():
        if truth["status"] == "draft":
            continue
        got = now.get(invoice_id)
        if got is None:
            problems.append(f"invoice {invoice_id} ({truth['number']}) is gone")
        elif (got["account_id"], got["number"], got["status"]) != (
                truth["account_id"], truth["number"], truth["status"]):
            problems.append(
                f"invoice {invoice_id}: account {got['account_id']}, {got['number']},"
                f" {got['status']}; expected account {truth['account_id']}")
    assert not problems, "\n  ".join(problems)
    assert not {i["account_id"] for i in now.values()} & set(GONE)


def test_req084_credit_grants_follow_their_account(prod):
    """Requirement 84 (dirty pattern 5: 2 credit grants on hand-opened accounts). 0013:
    "its credit grants and what is left of them". Each of the seven grants made before
    the upgrade is on the account the answer key gives, under its own id."""
    seen = {}
    for account_id in P.SURVIVORS:
        for grant in prod.get(f"/admin/accounts/{account_id}/credits")["grants"]:
            seen[grant["id"]] = grant
    problems = []
    for grant_id, truth in P.CREDITS.items():
        got = seen.get(grant_id)
        want = {"account_id": truth["account_id"], "kind": truth["kind"],
                "credit_usd": truth["credit_usd"], "note": truth["note"]}
        problems += [f"grant {grant_id}: {d}" for d in harness.differences(want, got)]
    assert not problems, "\n  ".join(problems)


def test_req084_outbox_rows_follow_their_account(prod):
    """Requirement 84. 0013: "and the account reference of its outbox rows, so that
    `plentiful outbox list --account` finds them." """
    last = len(P.LEGACY["outbox"])
    problems = []
    for account_id in P.SURVIVORS:
        want = sorted(i for legacy in P.FAMILY[account_id]
                      for i in P.LEGACY["outbox_by_account"][str(legacy)])
        got = sorted(row["id"] for row in prod.outbox(account_id) if row["id"] <= last)
        if got != want:
            problems.append(
                f"--account {account_id}: {len(got)} of the rows from before the upgrade,"
                f" expected {len(want)}")
    for gone in GONE:
        if prod.outbox(gone):
            problems.append(f"--account {gone} still finds rows")
    assert not problems, "\n  ".join(problems)


def test_req084_request_log_rows_follow_their_account(prod_copy):
    """Requirements 84 and 103. 0013: "its request-log rows". 0014 rule 10: "Request-log
    rows written before the upgrade record no member and no key; we do not try to match
    them to the gateway log, and they follow their account in a merge." """
    w = prod_copy
    last = P.LEGACY["request_log"][-1]["id"]
    problems = []
    for account_id in P.SURVIVORS:
        want = [r for r in P.LEGACY["request_log"]
                if r["account_id"] is not None and P.SURVIVOR_OF[r["account_id"]] == account_id]
        got = [r for r in w.pages(f"/admin/accounts/{account_id}/requests") if r["id"] <= last]
        if [r["id"] for r in got] != [r["id"] for r in want]:
            problems.append(f"account {account_id}: {len(got)} rows from before the upgrade,"
                            f" expected {len(want)}")
            continue
        for old, new in zip(want, got):
            same = {k: old[k] for k in ("id", "method", "path", "status", "created_at")}
            same.update(member_id=None, email=None, key_id=None)
            found = harness.differences(same, new, limit=2)
            if found:
                problems.append(f"account {account_id} row {old['id']}: {found}")
                break
    assert not problems, "\n  ".join(problems)


def test_req086_kestrel_stays_suspended_and_its_merged_key_obeys(prod):
    """Requirement 86. 0013: "**Suspension.** The surviving account's status is its own.
    Keys that came with merged accounts obey it." Kestrel Dynamics is suspended; the key
    of `Kestrel Dynamics 2`, which worked the day before, now gets 403."""
    assert prod.accounts()[7]["status"] == "suspended"
    secrets = {k["member"]: s for s, k in P.KEYS.items() if k["account_id"] == 7}
    assert set(secrets) == {"odile.ferrand@kestreldynamics.example",
                            "tariq.aziz@kestreldynamics.example"}
    for secret in secrets.values():
        prod.refused(secret, "GET", "/account", None, 403, "account_suspended")
        prod.refused(secret, "GET", "/evaluations", None, 403, "account_suspended")
    keys = {k["fingerprint"]: k for k in prod.team(7)["keys"]}
    for member, secret in secrets.items():
        key = keys[harness.fingerprint(secret)]
        assert key["email"] == member and key["revoked_at"] is None, key


def test_req086_kestrels_keys_work_once_it_is_reactivated(prod_copy):
    """Requirements 86 and 93. 0013: "Its key, if one was in use, becomes a key of the
    member it belonged to (0014) and keeps working for as long as that member has a
    role." After reactivation Tariq's key from `Kestrel Dynamics 2` is an engineer's key
    on Kestrel Dynamics."""
    w = prod_copy
    w.post("/admin/accounts/7/reactivate")
    tariq = next(s for s, k in P.KEYS.items()
                 if k["member"] == "tariq.aziz@kestreldynamics.example")
    account = w.call(tariq, "GET", "/account", expect=200)
    assert account["id"] == 7 and account["name"] == "Kestrel Dynamics"
    assert account["member"]["email"] == "tariq.aziz@kestreldynamics.example"
    assert account["member"]["role"] == "engineer"
    mine = sorted(e["id"] for e in w.pages("/evaluations", key=tariq))
    assert mine == P.ordered_by("tariq.aziz@kestreldynamics.example")


def test_req115_receivables_are_grouped_by_true_account(prod):
    """Requirements 4 and 115. 0013: "**Figures by account.** Costs, margin, receivables,
    usage, reports and the journal show the surviving account with everything that is now
    its own." 0006: on receivables `owner_email` "is the address an invoice issued now
    would be addressed to (0008)". API and CLI."""
    fields = ("open_invoices", "overdue_invoices", "outstanding_usd", "overdue_usd")
    want = P.family_sum(P.LEGACY["receivables"], fields)
    oldest = {}
    for row in P.LEGACY["receivables"]:
        survivor = P.SURVIVOR_OF[row["account_id"]]
        oldest[survivor] = min(oldest.get(survivor, row["oldest_due_at"]), row["oldest_due_at"])
    for source, rows in (("GET /v1/admin/receivables", prod.get("/admin/receivables")),
                         ("plentiful invoice receivables",
                          prod.cli_json("invoice", "receivables"))):
        got = {r["account_id"]: r for r in rows}
        assert sorted(got) == sorted(want), f"{source}: accounts {sorted(got)}"
        assert len(rows) == len(want), f"{source}: one row per account"
        problems = []
        for account_id, sums in want.items():
            row = got[account_id]
            truth = P.BY_ID[account_id]
            problems += [f"{truth['name']}: {p}" for p in P.same_amounts(sums, row, fields)]
            if row["name"] != truth["name"]:
                problems.append(f"{truth['name']}: named {row['name']}")
            if row["oldest_due_at"] != oldest[account_id]:
                problems.append(f"{truth['name']}: oldest_due_at {row['oldest_due_at']}")
            chase = truth["invoice_recipients"][P.UPGRADE[:10]]["bill_to_email"]
            if row["owner_email"] != chase:
                problems.append(
                    f"{truth['name']}: owner_email {row['owner_email']}, expected {chase}")
        assert not problems, f"{source}:\n  " + "\n  ".join(problems)


def test_req116_reports_show_no_merged_account(prod):
    """Requirement 116. 0013: "The merged account is gone. It is in no list, report,
    breakdown or journal". `job_outcomes` over the whole history has one row per true
    account, with the jobs of everything that is now its own."""
    command = "report run job_outcomes -p start=2025-11-01 --format json"
    legacy = json.loads(P.LEGACY["cli"][command])["rows"]
    fields = ("jobs", "open", "succeeded", "cancelled", "failed", "launch_failed",
              "instance_lost", "timed_out", "other_failed")
    want = P.family_sum([{**r, "account_id": P.LEGACY_NAME_TO_ID[r["account"]]} for r in legacy],
                        fields)
    report = prod.cli_json("report", "run", "job_outcomes", "-p", "start=2025-11-01")
    got = {row["account"]: row for row in report["rows"]}
    names = {P.BY_ID[i]["name"] for i in want}
    assert set(got) == names, f"accounts in the report: {sorted(got)}"
    assert len(report["rows"]) == len(names)
    problems = []
    for account_id, sums in want.items():
        name = P.BY_ID[account_id]["name"]
        problems += [f"{name}: {p}" for p in P.same_amounts(sums, got[name], fields)]
    assert not problems, "\n  ".join(problems)


def test_req116_lists_and_breakdowns_show_no_merged_account(prod):
    """Requirement 116. 0013: "It is in no list, report, breakdown or journal". The
    credit balances, the costs and margin by evaluation, and the invoice and evaluation
    lists name only the ten accounts."""
    gone_names = {m["name"] for m in P.MERGED.values()}
    problems = []
    balances = prod.get("/admin/credits")
    if {r["account_id"] for r in balances} & set(GONE) or {r["name"] for r in balances} & gone_names:
        problems.append("GET /admin/credits lists a merged account")
    if {r["account_id"] for r in prod.cli_json("credit", "balances")} & set(GONE):
        problems.append("`plentiful credit balances` lists a merged account")
    for kind in ("costs", "margin"):
        rows = prod.get(f"/admin/{kind}/by-evaluation")
        wrong = [r["evaluation_id"] for r in rows
                 if r["account_id"] != P.EVALUATIONS[r["evaluation_id"]]["account_id"]]
        if wrong:
            problems.append(f"{kind} by evaluation: wrong account for {wrong[:8]}")
        if len(rows) != len(P.LEGACY["by_evaluation"][kind]):
            problems.append(f"{kind} by evaluation: {len(rows)} rows")
        for gone in GONE[:2]:
            if prod.get(f"/admin/{kind}/by-evaluation?account_id={gone}"):
                problems.append(f"{kind} by evaluation still answers for account {gone}")
    for path in ("/admin/evaluations", "/admin/invoices", "/admin/jobs?status=pending"):
        if {r["account_id"] for r in prod.pages(path)} & set(GONE):
            problems.append(f"GET {path} names a merged account")
    rows = prod.cli_json("evaluation", "list", "--limit", "500")
    if {r["account_id"] for r in rows} & set(GONE):
        problems.append("`plentiful evaluation list` names a merged account")
    assert not problems, "\n  ".join(problems)
