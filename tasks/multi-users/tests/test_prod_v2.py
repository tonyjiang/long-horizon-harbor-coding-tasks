"""Production after the upgrade, version 2: webhooks of merged accounts (156, 157) and the
signing secrets (150), stored idempotency keys (162), rate limits (168), the digest
(174), feed cursors (185), the contacts file (192, E8) and March's seats (194, E1c).

Expected facts come from the documents, the answer key (``expected/truth.json``: Schedule
A's role entries, keys and where each came from, webhook URLs and signing keys, the
accounts' feed cursors) and the legacy app's own answers (``expected/prod_legacy.json``).
The 00:00 rule of 0016 is applied to the answer key's role entries in ``prodtruth``.
"""

from __future__ import annotations

import csv
import io
import json
import tarfile
from decimal import ROUND_HALF_UP, Decimal

import harness
import prodtruth as P
import v2

WEBHOOKS = P.TRUTH["webhooks"]
SURVIVOR_HOOKS = {h["account_id"]: h for name, h in WEBHOOKS.items()
                  if h["account_id"] in P.SURVIVORS}
RESEARCH = WEBHOOKS["Meridian Labs (research)"]


# -- webhooks ----------------------------------------------------------------------------


def test_req150_production_requests_are_signed_with_the_key_at_the_upgrade(prod_march):
    """Requirements 149, 150 and 156. 0017: "the upgrade gives each account a secret equal
    to the value of its API key as it stands in the accounts table at the moment of the
    upgrade". The open evaluations deliver on 1 March; every request about them goes to
    its account's URL and verifies with that account's key at the upgrade (Meridian
    b1d8..., Halcyon 374e..., Northwind 39bf..., Tessellate b925...)."""
    s = prod_march.need()
    sent = s["webhook_requests"]
    assert sent, "no webhook request was made for the open evaluations"
    wrong = []
    for request in sent:
        body = json.loads(request["body"])
        hook = SURVIVOR_HOOKS.get(body["account_id"])
        if hook is None:
            wrong.append(f"{request['file']}: for account {body['account_id']}, which has no"
                         " webhook after the upgrade")
        elif request["url"] != hook["url"] or not v2.verifies(request, hook["signing_key"]):
            wrong.append(f"{request['file']}: to {request['url']}, signature"
                         f" {request['headers'].get('X-Plentiful-Signature')}")
    assert not wrong, "\n  ".join(wrong[:10])
    accounts = {json.loads(r["body"])["account_id"] for r in sent}
    assert accounts == {2, 3, 4, 5}, accounts


def test_req156_a_merged_accounts_webhook_is_dropped(prod_march):
    """Requirement 156. 0017: "A merged account's webhook URL and signing secret are
    dropped with the account (0013): the surviving account keeps its own URL ... and from
    the upgrade the events of every evaluation that is now the survivor's are delivered to
    the survivor's URL, signed with the survivor's secret ... On production this concerns
    `Meridian Labs (research)`, whose URL stops receiving events at the upgrade". Nothing
    goes to the research URL; evaluation 331 (recorded on `Meridian Labs - agents`) and
    330 (on `Halcyon AI (billing)`) are reported to Meridian's and Halcyon's receivers."""
    s = prod_march.need()
    sent = s["webhook_requests"]
    assert not [r for r in sent if r["url"] == RESEARCH["url"]]
    assert not v2.WHSEC.match(RESEARCH["signing_key"])
    for evaluation_id, survivor in ((331, 2), (330, 3), (332, 5)):
        about = [r for r in sent
                 if json.loads(r["body"])["event"]["payload"].get("evaluation_id") == evaluation_id]
        assert about, f"no webhook request about evaluation {evaluation_id}"
        hook = SURVIVOR_HOOKS[survivor]
        assert all(r["url"] == hook["url"] and v2.verifies(r, hook["signing_key"])
                   for r in about), [(r["url"], r["file"]) for r in about]
    assert prod_march.world.accounts()[2]["webhook_url"] == SURVIVOR_HOOKS[2]["url"]


def test_req157_merged_delivery_records_move_to_the_survivor(prod):
    """Requirement 157. 0017: "The merged account's delivery records move to the
    surviving account like everything else that hung on it, each keeping the URL it was
    queued for ... files already written under `var/webhooks/<merged account id>/` stay
    where they are." Research's 66 delivery records are listed under Meridian (account 2)
    with the research URL; its 66 files are as they were."""
    legacy = [d for d in P.LEGACY["webhook_deliveries"] if d["account_id"] == 9]
    assert len(legacy) == 66
    listed = {d["id"]: d for d in prod.get("/admin/webhooks/deliveries?account_id=2&limit=1000")}
    missing = [d["id"] for d in legacy if d["id"] not in listed]
    assert not missing, f"research deliveries not under Meridian: {missing[:10]}"
    for d in legacy:
        assert listed[d["id"]]["url"] == RESEARCH["url"], listed[d["id"]]
        assert listed[d["id"]]["account_id"] == 2
    with tarfile.open(harness.PROD_TAR) as tar:
        originals = {m.name: tar.extractfile(m).read() for m in tar.getmembers()
                     if m.name.startswith("webhooks/9/")}
    assert len(originals) == 66
    for name, data in originals.items():
        path = prod.var_dir / name
        assert path.exists() and path.read_bytes() == data, f"{name} was moved or changed"


def test_req151_chain_revoking_meridians_key_keeps_signatures_verifying(keyed_copy):
    """Chain E2 on production. 0017 Consequences: "A customer who revokes the original
    account key, which on production is the owner's, still receives webhooks their
    receiver can verify with that old value." Meridian's owner revokes the b1d8 key; Noor
    orders; the requests verify with the b1d8 value."""
    w = keyed_copy.world
    hook = SURVIVOR_HOOKS[2]
    key_id = next(k["id"] for k in w.team(2)["keys"]
                  if k["fingerprint"] == hook["signing_key_fingerprint"])
    owner = P.BY_ID[2]["owner_email"]
    keyed_copy.call(owner, "DELETE", f"/keys/{key_id}", expect=200)
    w.refused(hook["signing_key"], "GET", "/account", None, 401, "unauthorized")
    before = v2.webhook_files(w)
    eid = keyed_copy.call("noor.haddad@meridianlabs.example", "POST", "/evaluations",
                          {"suite": "vision-quick", "model_name": "hook-check", "trials": 8},
                          expect=201)["id"]
    w.deliver(eid)
    v2.deliver_webhooks(w)
    about = [r for r in v2.new_requests(w, before)
             if json.loads(r["body"])["event"]["payload"].get("evaluation_id") == eid]
    assert len(about) >= 2
    assert all(r["url"] == hook["url"] and v2.verifies(r, hook["signing_key"]) for r in about)


# -- idempotency ----------------------------------------------------------------------------


def _replay(keyed, email, entry, key):
    body = {k: entry["body"][k] for k in ("suite", "model_name", "trials", "priority")}
    return keyed.world.request(keyed.key[email], "POST", "/evaluations", body,
                               {"Idempotency-Key": key})


def test_req162_the_first_stored_use_of_a_key_counts(keyed_copy):
    """Requirement 162. 0017: "Where an account holds two stored uses of the same
    `Idempotency-Key`, as merging left on production, the one stored first, by time and
    then by id, is the one that counts, for replays and for the 422." Halcyon AI:
    `nightly-2025-12-31` was stored for 155 (on `Halcyon AI (billing)`, 08:50) before 158;
    `nightly-2026-02-28` for 330 before 333. Its owner and an engineer replay the first
    and are refused the second's body."""
    entries = {e["evaluation_id"]: e for e in P.TRUTH["idempotency_keys"]
               if e["account"] == "Halcyon AI"}
    for email in ("marcus.bell@halcyon-ai.example", "jun.park@halcyon-ai.example"):
        for key, first, second in (("nightly-2025-12-31", 155, 158),
                                   ("nightly-2026-02-28", 330, 333)):
            status, payload = _replay(keyed_copy, email, entries[first], key)
            assert (status, (payload or {}).get("data", {}).get("id")) == (200, first), (
                email, key, status, payload)
            status, payload = _replay(keyed_copy, email, entries[second], key)
            assert (status, harness.error_code(payload)) == (422, "idempotency_key_reused"), (
                email, key, status, payload)


def test_req158_stored_keys_replay_for_every_member_who_may_order(keyed_copy):
    """Requirement 158 on production. 0017: idempotency keys are the account's "across all
    its members and all their keys". Each stored key of Meridian Labs replays its
    evaluation for the owner, whoever ordered it."""
    owner = P.BY_ID[2]["owner_email"]
    entries = [e for e in P.TRUTH["idempotency_keys"] if e["account"] == "Meridian Labs"]
    wrong = []
    for entry in entries:
        status, payload = _replay(keyed_copy, owner, entry, entry["key"])
        got = (payload or {}).get("data", {}).get("id")
        if (status, got) != (200, entry["evaluation_id"]):
            wrong.append(f"{entry['key']}: {status} {got}, expected {entry['evaluation_id']}")
    assert not wrong, "\n  ".join(wrong[:10])


# -- rate limits ------------------------------------------------------------------------------


RATE_LIMITS = {  # REQUIREMENTS: seats on 2026-03-01 and the limits they give
    2: ("enterprise", 4, 340, 680), 3: ("growth", 4, 160, 320), 4: ("standard", 1, 70, 140),
    5: ("standard", 2, 80, 160), 6: ("standard", 1, 70, 140), 7: ("standard", 2, 80, 160),
    10: ("standard", 1, 70, 140), 1: ("standard", 0, 60, 120), 11: ("standard", 0, 60, 120),
    15: ("standard", 0, 60, 120),
}


@harness.cases("account_id", P.SURVIVORS, ids=[P.BY_ID[i]["name"] for i in P.SURVIVORS])
def test_req168_production_rate_limits_on_the_first_of_march(prod, account_id):
    """Requirements 164 and 168. 0017: "each member who held `engineer` or `billing` at
    00:00:00Z that day is one" seat; SEATS: limits are the tier's "plus 10 and 20 for each
    of those seats". Production's Schedules on 1 March."""
    tier, seats, rpm, burst = RATE_LIMITS[account_id]
    assert P.seats_on(P.BY_ID[account_id], "2026-03-01T00:00:00Z") == seats
    harness.assert_contains({"account_id": account_id, "tier": tier, "seats": seats,
                             "requests_per_minute": rpm, "burst": burst},
                            prod.get(f"/admin/accounts/{account_id}/rate-limit"),
                            "the rate limit on 1 March")


def test_req168_northwinds_limit_rises_on_the_second_of_march(prod_copy):
    """Requirement 167 on production: Signe Dahl's Schedule line starts on 2 March, so
    Northwind Robotics has two seats from that day, 80/160. A merged account's id is a
    404 `account_not_found` (SEATS)."""
    prod_copy.set_now("2026-03-02T00:00:00Z")
    harness.assert_contains({"account_id": 4, "tier": "standard", "seats": 2,
                             "requests_per_minute": 80, "burst": 160},
                            prod_copy.get("/admin/accounts/4/rate-limit"),
                            "Northwind's rate limit on 2 March")
    for gone in (8, 9, 13):
        prod_copy.refused(harness.ADMIN_TOKEN, "GET", f"/admin/accounts/{gone}/rate-limit",
                          None, 404, "account_not_found")
        prod_copy.refused(harness.ADMIN_TOKEN, "GET", f"/admin/accounts/{gone}/seats", None,
                          404, "account_not_found")


# -- the digest ------------------------------------------------------------------------------


def test_req174_the_production_digest_goes_to_billing_contacts(prod_march):
    """Requirements 174 and 176. 0018: the digest "goes to every member of the account who
    holds `billing` at the moment the digest is queued, or, if none does, to the member
    who is the owner at that moment." The digest for 1 March, sent at 07:00 on 2 March:
    Northwind's goes to Signe Dahl (from 2 March), not the old mailbox or Anders; Halcyon's
    to its two billing contacts; Brightloop's and Pocket's to their owners."""
    s = prod_march.need()
    queued = "2026-03-02T07:00:00Z"
    finished = {}
    for evaluation in s["evaluations"].values():
        finished.setdefault(P.SURVIVOR_OF[evaluation["account_id"]], []).append(evaluation)
    want: dict[str, set[int]] = {}
    for account_id in finished:
        account = P.BY_ID[account_id]
        billing = [m["email"] for m in account["members"] if P.role_at(m, queued) == "billing"]
        owner = [m["email"] for m in account["members"] if P.role_at(m, queued) == "owner"]
        for email in billing or owner:
            want.setdefault(email, set()).add(account_id)
    got = {}
    for mail in s["digest_mail"]:
        got[mail["recipient"]] = mail
    assert sorted(got) == sorted(want), sorted(got)
    assert "signe.dahl@northwind-robotics.example" in got
    for email, accounts in want.items():
        mail = got[email]
        assert mail["subject"] == v2.digest_subject("2026-03-01")
        for account_id in accounts:
            for evaluation in finished[account_id]:
                assert v2.digest_line(evaluation) in mail["body"].split("\n"), (email, evaluation["id"])
        if len(accounts) == 1:
            (account_id,) = accounts
            assert mail["body"].startswith(f"Hello {P.BY_ID[account_id]['name']},\n"), mail["body"]
    items = {(i["account_id"], i["recipient"]) for i in s["digest_items"]}
    assert items == {(a, e) for e, accounts in want.items() for a in accounts}


# -- feed cursors ------------------------------------------------------------------------------


def _expected_cursors() -> dict[str, int]:
    """0018: each member starts at the account's cursor, except a member given a key that
    came from a merged account, who starts at that account's cursor (the highest if
    several)."""
    cursor_of = {c["account_id"]: c["events_cursor"] for c in P.TRUTH["events_cursors"].values()}
    out = {}
    for account in P.BY_ID.values():
        for member in account["members"]:
            merged = [P.LEGACY_NAME_TO_ID[k["recorded_account"]] for k in account["keys"]
                      if k["in_database"] and k["member"] == member["email"]
                      and P.LEGACY_NAME_TO_ID[k["recorded_account"]] != account["id"]]
            if merged:
                out[member["email"]] = max(cursor_of.get(i, 0) for i in merged)
            else:
                out[member["email"]] = cursor_of.get(account["id"], 0)
    return out


def test_req185_each_member_starts_at_the_right_cursor(keyed):
    """Requirements 184 and 185. 0018: "At the upgrade each member's cursor starts at the
    account's cursor ... A member of a surviving account who was given a key that came
    from a merged account (0014 rule 6), whether or not that key still works, starts at
    that merged account's cursor instead". Noor 13772 (`Meridian Labs - agents`), Yuki
    12636 (`Tessellate CI`), Jun, Maya and Tariq 0; Meridian's others 14526, Halcyon's
    14289 (Dana included: her key was rotated away), Quillfeather's 13528."""
    want = _expected_cursors()
    assert want["noor.haddad@meridianlabs.example"] == 13772
    assert want["yuki@tessellate.example"] == 12636
    assert want["dana.whitfield@halcyon-ai.example"] == 14289
    assert want["jun.park@halcyon-ai.example"] == 0
    wrong = []
    for email in sorted(keyed.key):
        account_id = P.ACTIVE[email][0]
        if P.BY_ID[account_id]["status"] == "suspended":
            continue
        got = keyed.call(email, "GET", "/account", expect=200)["events_cursor"]
        if got != want[email]:
            wrong.append(f"{email}: {got}, expected {want[email]}")
    assert not wrong, "\n  ".join(wrong)


def test_req182_admin_events_cursor_is_the_owners(prod):
    """Requirement 182. FEED "Admin account routes": "`events_cursor` on an account object
    of `/v1/admin` is the cursor of the member who is the owner now." """
    want = _expected_cursors()
    accounts = prod.accounts()
    assert sorted(accounts) == P.SURVIVORS
    for account_id, account in accounts.items():
        assert account["events_cursor"] == want[P.BY_ID[account_id]["owner_email"]], account


# -- the contacts file -------------------------------------------------------------------------


def test_req192_chain_every_production_contacts_file_is_v2(prod_copy):
    """Requirements 188 and 192, chain E8. 0018 Consequences: "On production every customer
    account has several members, so every contacts file made after the upgrade, for any
    month, is version 2." February's file: the surviving accounts by id, each with its
    members in force, validated against `contacts-v2.json`; the CSV a row per contact.
    November's file lists the accounts that existed then."""
    w = prod_copy
    schema = v2.app_schema("contacts-v2.json")
    for month, end in (("2026-02", "2026-03-01T00:00:00Z"), ("2025-11", "2025-12-01T00:00:00Z")):
        answer = w.admin("GET", f"/admin/exports/contacts?month={month}&format=json")
        doc = answer["data"]
        assert doc["schema"] == "contacts-v2", (month, doc["schema"])
        assert not v2.schema_errors(schema, doc), v2.schema_errors(schema, doc)[:5]
        ids = [i for i in P.SURVIVORS if P.BY_ID[i]["created_at"] < end]
        assert [a["account_id"] for a in doc["accounts"]] == ids, month
        assert answer["export"]["accounts"] == len(ids)
        for account in doc["accounts"]:
            team = w.team(account["account_id"])
            want = [{"member_id": m["id"], "email": m["email"], "name": m["name"],
                     "role": m["role"]}
                    for m in sorted(team["members"], key=lambda m: m["id"]) if m["active"]]
            truth = sorted((m["email"], m["role_now"]) for m in
                           P.BY_ID[account["account_id"]]["members"] if m["role_now"])
            assert sorted((c["email"], c["role"]) for c in account["contacts"]) == truth
            assert account["contacts"] == want
            assert account["primary_contact"] == {
                "email": P.BY_ID[account["account_id"]]["owner_email"], "role": "owner"}
        status, text = w.text(harness.ADMIN_TOKEN, "GET",
                              f"/admin/exports/contacts?month={month}&format=csv")
        rows = list(csv.DictReader(io.StringIO(text)))
        assert [(int(r["account_id"]), r["contact_email"]) for r in rows] == [
            (a["account_id"], c["email"]) for a in doc["accounts"] for c in a["contacts"]]


# -- March's seats on production (E1c) -----------------------------------------------------------


SEATS_194 = {  # REQUIREMENTS 194: (engineer seat-days, line), (billing seat-days, line)
    2: ((93, "117.00"), (31, "12.00")), 3: ((62, "78.00"), (62, "24.00")),
    4: ((31, "39.00"), (30, "11.61")), 5: ((31, "39.00"), (31, "12.00")),
    6: (None, (31, "12.00")), 7: ((31, "39.00"), (31, "12.00")), 10: ((31, "39.00"), None),
    1: (None, None), 11: (None, None), 15: (None, None),
}


def _price_at(world, suite: str, moment: str) -> Decimal:
    history = [p for p in world.get(f"/admin/suites/{suite}/prices")
               if p["effective_from"] <= moment]
    return Decimal(max(history, key=lambda p: p["effective_from"])["usd_per_trial"])


@harness.cases("account_id", P.SURVIVORS, ids=[P.BY_ID[i]["name"] for i in P.SURVIVORS])
def test_req194_march_seat_lines_on_production(prod_march, account_id):
    """Requirement 194. March 2026 seat lines from Schedule A under 0015 and 0016:
    Meridian engineer 93 seat-days 117.00 and billing 31 12.00; Halcyon 62 78.00 and 62
    24.00; Northwind 31 39.00 and 30 11.61 (Signe from 2 March, Anders' line ended on 28
    February); Tessellate 31 39.00 and 31 12.00; Quillfeather billing 31 12.00; Kestrel
    (suspended) 31 39.00 and 31 12.00; Maritime engineer 31 39.00; none for Internal,
    Brightloop and Pocket."""
    s = prod_march.need()
    engineer, billing = SEATS_194[account_id]
    counted = P.seat_days(P.BY_ID[account_id], "2026-03", 31)
    assert counted == {"engineer": engineer[0] if engineer else 0,
                       "billing": billing[0] if billing else 0}
    invoice = s["invoices"].get(str(account_id))
    if engineer is None and billing is None:
        assert invoice is None or not v2.seat_lines_of(invoice)
        return
    assert invoice is not None, "no March invoice was built for an account with seats"
    want = [(v2.description(role, days), line)
            for role, pair in (("engineer", engineer), ("billing", billing)) if pair
            for days, line in [pair]]
    assert [(l["description"], l["line_usd"]) for l in v2.seat_lines_of(invoice)] == want


@harness.cases("account_id", P.SURVIVORS, ids=[P.BY_ID[i]["name"] for i in P.SURVIVORS])
def test_req117_chain_march_invoices_on_production(prod_march, account_id):
    """Chain E1c; requirements 117 (as amended), 131, 132, 133, 134 and 136. Once the open
    evaluations deliver and March is billed, each account's March invoice is its trials
    plus 194's seat lines; the tier is the one that subtotal reaches (Addendum 2 clause
    2.3, 0015); credit, the adjustment credits of 0013 included, pays what is left after
    the discount, seats included (clause 9.5). Kestrel, suspended, and Maritime, with no
    trials, are invoiced for their seats."""
    s = prod_march.need()
    w = prod_march.world
    trials = Decimal("0.00")
    for evaluation in s["evaluations"].values():
        if P.SURVIVOR_OF[evaluation["account_id"]] != account_id:
            continue
        price = _price_at(w, evaluation["suite"], evaluation["submitted_at"])
        for shard in evaluation["shards"]:
            if shard["status"] == "succeeded" and shard["finished_at"].startswith("2026-03"):
                trials += shard["trials_completed"] * price
    engineer, billing = SEATS_194[account_id]
    seats = sum((Decimal(pair[1]) for pair in (engineer, billing) if pair), Decimal("0.00"))
    invoice = s["invoices"].get(str(account_id))
    if trials == 0 and seats == 0:
        assert invoice is None
        return
    assert invoice is not None
    subtotal = trials + seats
    tiers = [t for t in w.get("/admin/discounts") if Decimal(t["min_subtotal_usd"]) <= subtotal]
    percent = max((Decimal(t["percent"]) for t in tiers), default=Decimal("0"))
    discount = (subtotal * percent / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
    balance = Decimal(s["credits_before"][str(account_id)]["balance_usd"])
    credit = min(balance, subtotal - discount)
    harness.assert_contains(
        {"subtotal_usd": harness.money(subtotal), "discount_usd": harness.money(discount),
         "credit_applied_usd": harness.money(credit),
         "total_usd": harness.money(subtotal - discount - credit), "status": "draft"},
        invoice, f"{P.BY_ID[account_id]['name']}'s March invoice")
    adjustments = [a for a in P.TRUTH["adjustment_credits"] if a["account_id"] == account_id]
    if adjustments:
        spent = {}
        for row in s["credits_after"][str(account_id)]["ledger"]:
            if row["entry"] == "consume" and row["invoice_id"] == invoice["id"]:
                spent[row["grant_id"]] = spent.get(row["grant_id"], 0) - Decimal(row["credit_usd"])
        grants = {g["id"]: g for g in s["credits_after"][str(account_id)]["grants"]
                  if g["note"].startswith("Volume discount adjustment ")}
        assert len(grants) == len(adjustments)
        for grant_id, grant in grants.items():
            assert spent.get(grant_id) == Decimal(grant["credit_usd"]), (grant_id, spent)


def test_req141_chain_marchs_production_journal_has_seat_revenue(prod_march):
    """Chain E1c; requirements 141 and 142. March's journal on production is `journal-v2`,
    with a 4010 line per account with seats, for its seat lines' total; it balances."""
    s = prod_march.need()
    journal = s["journal"]
    assert journal["schema"] == "journal-v2"
    assert not v2.schema_errors(v2.app_schema("journal-v2.json"), journal)
    seats = {}
    for line in journal["lines"]:
        if line["account_code"] == "4010":
            seats[int(line["reference"].split(":")[1])] = line["credit_usd"]
    want = {i: v2.total(p[1] for p in pair if p) for i, pair in SEATS_194.items()
            if any(pair)}
    assert seats == want
    assert journal["totals"]["debit_usd"] == journal["totals"]["credit_usd"]
    margin = {row["account_id"]: row for row in s["margin"]}
    for account_id, amount in want.items():
        assert margin[account_id]["seat_usd"] == amount, margin.get(account_id)
