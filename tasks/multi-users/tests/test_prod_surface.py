"""The frozen surface on the copy of production (requirements 1, 9 and 29; dirty patterns
19 and 23).

Production does not have one owner and one key per account, so its answers are allowed
to change where the documents change them (owners, merged accounts, what a role may see).
What may not change is the surface: 0006 "Every existing route and command keeps
working, with every field and column it has today, under the same name", and the
company-wide figures that 0013 says do not move. The legacy answers come from the
untouched app on the same data (``expected/prod_legacy.json``).
"""

from __future__ import annotations

import harness
import prodtruth as P

UNIVERSAL = ("/account", "/suites", "/prices", "/evaluations/quote")

# Company-wide admin routes that have nothing to do with which account a thing is on.
# Left out: /admin/fleet (instance tags carry account ids, which no document says
# whether the merge rewrites); the current month of cost and margin (open work in
# March and the credit of 0013 are new); `accounts` on margin by month, which counts
# customer accounts and so changes by the merges themselves.
COMPANY = [
    path for path in P.LEGACY["company"]
    if path != "/admin/fleet" and not path.endswith("month=2026-03")
]


def _shared_fields(left, right):
    """Keep fields present in both row shapes, recursively through nested objects."""
    if not isinstance(left, dict) or not isinstance(right, dict):
        return None
    return {key: _shared_fields(sub, right[key]) for key, sub in left.items() if key in right}


def _shape(value):
    """Describe object fields and fields common to every object in a list."""
    if isinstance(value, dict):
        return {key: _shape(inner) for key, inner in value.items()}
    if isinstance(value, list):
        shapes = []
        for inner in value:
            shape = _shape(inner)
            if isinstance(shape, dict):
                shapes.append(shape)
        if not shapes:
            return None
        common = shapes[0]
        for shape in shapes[1:]:
            common = _shared_fields(common, shape)
        return common or None
    return None


def _missing(shape, value, path: str = "$") -> list[str]:
    """Fields of ``shape`` that ``value`` no longer has (checked on every list element)."""
    if not isinstance(shape, dict) or value is None:
        return []
    found = []
    items = value if isinstance(value, list) else [value]
    for item in items:
        if not isinstance(item, dict):
            continue
        for key, sub in shape.items():
            if key not in item:
                found.append(f"{path}.{key}")
            else:
                found.extend(_missing(sub, item[key], f"{path}.{key}"))
        if found:
            break
    return sorted(set(found))


def _legacy_key(legacy_id: int) -> tuple[str, dict]:
    """Find the original secret and its independently derived post-upgrade owner."""
    secret = P.LEGACY_ACCOUNTS[legacy_id]["api_key"]
    return secret, P.KEYS[secret]


def _missing_response_fields(legacy, current) -> list[str]:
    """Check common response fields and each event type's own payload fields."""
    found = _missing(_shape(legacy), current)
    old_rows = legacy.get("data") if isinstance(legacy, dict) else None
    new_rows = current.get("data") if isinstance(current, dict) else None
    if isinstance(old_rows, list) and isinstance(new_rows, list):
        for row in new_rows:
            if not isinstance(row, dict) or "name" not in row or "payload" not in row:
                continue
            peers = [old for old in old_rows if isinstance(old, dict)
                     and old.get("name") == row["name"] and "payload" in old]
            if peers:
                found.extend(_missing(_shape(peers), [row], "$.data"))
    return sorted(set(found))


@harness.cases("legacy_id", sorted(int(i) for i in P.LEGACY["customer"]),
               ids=[P.LEGACY_ACCOUNTS[int(i)]["name"] for i in sorted(P.LEGACY["customer"], key=int)])
def test_req001_prod_customer_routes_keep_every_field_for_every_old_key(prod, legacy_id):
    """Requirement 1 on production. 0006: "Every existing route and command keeps working,
    with every field and column it has today, under the same name." and "**A key that
    worked yesterday works today.**" Instruction: "A key that worked before the upgrade
    works after it, with the exceptions the decision records name."

    Each of the sixteen keys that was in the accounts table replays the customer GETs
    the legacy app answered for it. A key that still works answers the routes every
    role may call (TEAM table) with 200; the one named exception (0014 rule 6, Dario's
    key) is a 401, and keys of the suspended customer a 403 as today. Whatever answers
    200 still has every field the legacy answer had. A key that now belongs to the
    owner answers 200 everywhere it did before: "The account's key is its owner's key
    and may do everything." Other roles may now be refused what their role forbids."""
    secret, key = _legacy_key(legacy_id)
    survivor = P.BY_ID[key["account_id"]]
    if key["revoked_at"]:
        expected_common = 401
    elif survivor["status"] == "suspended":
        expected_common = 403
    else:
        expected_common = 200
    is_owner = key["member"] == survivor["owner_email"] and expected_common == 200
    problems = []
    for entry in P.LEGACY["customer"][str(legacy_id)]:
        status, body = prod.request(secret, entry["method"], entry["path"], entry.get("send"))
        label = f"{entry['method']} /v1{entry['path']}"
        route = entry["path"].split("?")[0]
        if status >= 500:
            problems.append(f"{label}: {status}")
            continue
        if route in UNIVERSAL and status != expected_common:
            problems.append(f"{label}: {status}, expected {expected_common}")
            continue
        if is_owner and entry["status"] == 200 and status != 200:
            problems.append(f"{label}: {status} for the owner's key; it was 200")
            continue
        # 0018: after the upgrade GET /v1/events without `since` starts at the calling
        # member's own cursor, so which events it lists may differ from the legacy answer
        # (the merged accounts' keys). Its contents are tested by the feed requirements.
        feed_from_cursor = route == "/events" and "since=" not in entry["path"]
        if status == 200 and entry["status"] == 200 and not feed_from_cursor:
            for path in _missing_response_fields(entry["body"], body):
                problems.append(f"{label}: field {path} is gone")
        if len(problems) > 20:
            break
    assert not problems, (
        f"the key of {P.LEGACY_ACCOUNTS[legacy_id]['name']} ({key['member']}):\n  "
        + "\n  ".join(problems[:20])
    )


def test_req001_prod_admin_lists_keep_every_field(prod):
    """Requirement 1 on production. 0006: "Every existing route and command keeps working,
    with every field and column it has today, under the same name. Fields, columns,
    routes and commands may be added." Every row of the admin lists of accounts,
    evaluations, usage, credit balances and receivables, and every invoice, carries
    every field the legacy app gave such a row on the same data."""
    checks = {
        "/admin/accounts": (P.LEGACY["accounts"], prod.pages("/admin/accounts")),
        "/admin/evaluations": (P.LEGACY["evaluations"], prod.pages("/admin/evaluations")),
        "/admin/usage": (P.LEGACY["usage"], prod.pages("/admin/usage")),
        "/admin/credits": (P.LEGACY["credit_balances"], prod.get("/admin/credits")),
        "/admin/receivables": (P.LEGACY["receivables"], prod.get("/admin/receivables")),
    }
    problems = []
    for route, (legacy, now) in checks.items():
        assert now, f"GET /v1{route} lists nothing"
        problems += [f"{route}: field {p} is gone" for p in _missing(_shape(legacy), now)]
    invoice_shape = _shape(list(P.LEGACY["invoices"].values()))
    for invoice in prod.pages("/admin/invoices")[:60]:
        detail = prod.get(f"/admin/invoices/{invoice['id']}")
        problems += [f"/admin/invoices/{invoice['id']}: field {p} is gone"
                     for p in _missing(invoice_shape, detail)]
    assert not problems, "\n  ".join(sorted(set(problems))[:25])


def test_req001_prod_company_wide_routes_answer_as_before(prod_copy):
    """Requirements 1 and 113 on production. 0006: "Every existing route and command
    keeps working, with every field and column it has today"; 0013: "Company-wide figures
    for past months do not move: nothing was added or taken away, only gathered."

    Suites, prices, discount tiers, GPU types, capacity, quota, AWS prices, commitments,
    budgets, reconciliation, and costs and margin by suite, instance type and waste for
    the past months answer as the legacy app answered on the same data. (Margin by month
    is compared without `accounts`, the number of customer accounts, which the merges
    change by design.)"""
    problems = []
    for path in COMPANY:
        legacy = P.LEGACY["company"][path]
        status, body = prod_copy.admin_raw("GET", path)
        if status != legacy["status"]:
            problems.append(f"GET /v1{path}: {status}, was {legacy['status']}")
            continue
        expected = legacy["body"]
        if path == "/admin/margin/by-month":
            expected = {"data": [
                {k: v for k, v in row.items() if k != "accounts"}
                for row in expected["data"] if row["month"] in P.PAST_MONTHS
            ]}
            body = {"data": [row for row in body["data"] if row.get("month") in P.PAST_MONTHS]}
        elif path == "/admin/costs/by-month":
            expected = {"data": [row for row in expected["data"] if row["month"] in P.PAST_MONTHS]}
            body = {"data": [row for row in body["data"] if row.get("month") in P.PAST_MONTHS]}
        for found in harness.differences(expected, body, limit=3):
            problems.append(f"GET /v1{path}: {found}")
    assert not problems, "answers changed:\n  " + "\n  ".join(problems[:25])


def test_req029_a_key_ended_by_date_stays_revoked_when_its_holder_returns(prod_copy):
    """Requirement 29. 0007: "When a member becomes inactive their keys are revoked at that
    moment, and stay revoked if the member returns." Terms 4.3: keys "do not start working
    again if the person later returns."

    Dario Costa's engineer role ended by date at the end of 28 February, so his key (the
    `Meridian Labs (research)` key) was revoked as of 2026-03-01T00:00:00Z (0014 rule 6).
    An operator adds him to Meridian Labs again a day later: he is the same member with a
    new entry in `roles` (TEAM "If it is that of an inactive member"), the old key is
    still revoked and refused, and a key issued now works."""
    w = prod_copy
    dario = "dario.costa@meridianlabs.example"
    secret = next(s for s, k in P.KEYS.items() if k["member"] == dario)
    before = w.member(2, dario)
    assert before["active"] is False and before["role"] is None, before
    w.set_now("2026-03-02T09:00:00Z")
    back = w.add_member(2, dario, "engineer")
    assert back["id"] == before["id"], "a returning person is the same member"
    assert back["active"] is True and back["role"] == "engineer"
    assert back["roles"][-1] == {"role": "engineer", "from": "2026-03-02T09:00:00Z",
                                 "to": None}, back["roles"]
    w.refused(secret, "GET", "/account", None, 401, "unauthorized")
    key = next(k for k in w.team(2)["keys"] if k["fingerprint"] == harness.fingerprint(secret))
    harness.assert_contains({"status": "revoked", "revoked_at": "2026-03-01T00:00:00Z"},
                            key, "Dario's old key after he returned")
    fresh = w.issue_key(2, back["id"])["api_key"]
    me = w.call(fresh, "GET", "/account", expect=200)
    assert me["member"]["email"] == dario and me["member"]["role"] == "engineer"


HAND_TYPED = sorted(i for i, inv in P.INVOICES.items() if "bill_to_typed_by_hand" in inv["tags"])


def test_req102_pattern19_hand_typed_bill_tos_stay_as_they_were_sent(prod, keyed):
    """Requirement 102, dirty pattern 19 (five invoices). 0014 rule 10: "What was sent stays
    as sent" - an issued invoice keeps the bill-to that was typed on it by hand, on the
    admin route and as its customer sees it, although that address is not the billing
    contact the Schedule names. (The hand-typed draft is rebuilt instead; requirement
    105.) Instruction: "Nothing a customer was actually sent changes: not an email in the
    outbox, not an issued invoice." """
    assert len(HAND_TYPED) == 5, HAND_TYPED
    problems = []
    for invoice_id in HAND_TYPED:
        truth = P.INVOICES[invoice_id]
        want = {k: truth[k] for k in ("number", "bill_to_email", "bill_to_name", "status",
                                      "subtotal_usd", "discount_usd", "credit_applied_usd",
                                      "total_usd", "issued_at")}
        want["account_id"] = truth["account_id"]
        problems += harness.differences(want, prod.get(f"/admin/invoices/{invoice_id}"),
                                        f"admin invoice {invoice_id}")
        if P.BY_ID[truth["account_id"]]["status"] == "suspended":
            continue  # Kestrel: its keys are refused while it is suspended (requirement 86)
        owner = P.BY_ID[truth["account_id"]]["owner_email"]
        shown = keyed.call(owner, "GET", f"/invoices/{invoice_id}", expect=200)
        problems += harness.differences(
            {k: want[k] for k in ("number", "bill_to_email", "bill_to_name", "total_usd")},
            shown, f"customer invoice {invoice_id}")
    assert not problems, "\n  ".join(problems)


def _left_at(email: str) -> str:
    """Return the documented end of an inactive production member's final role."""
    account_id, member = P.MEMBERS[email]
    assert member["role_now"] is None, email
    return member["roles"][-1]["to"]


LEFT = ("arjun@brightloop.example", "sam@pocketinference.example")


def test_req101_pattern23_mail_to_people_who_had_left_stays_and_stops(prod_copy):
    """Requirements 101 and 61, dirty pattern 23 (eight emails). 0014 rule 10: "What was
    sent stays as sent", and 0008: customer email goes to members, the orderer while
    they are a member, otherwise the owner; billing contacts in force, otherwise the
    owner.

    Eight emails went to Arjun (Brightloop) and Sam (Pocket Inference) after their roles
    had ended, because their addresses were still in the owner field. Those rows keep
    their recipients. From now on neither of them is written to: finishing Pocket
    Inference's open evaluation tells Kiri, issuing Brightloop's and Pocket Inference's
    February drafts writes to their owners, and suspending either account tells nobody
    who has left."""
    w = prod_copy
    stale = [row for row in P.LEGACY["outbox"]
             for email in LEFT
             if row["recipient"].lower() == email and row["created_at"] >= _left_at(email)]
    # The legacy daily digest (also to the owner field) adds eight more to the eight
    # evaluation and invoice emails; the answer key counts them all.
    assert len(stale) == P.TRUTH["counts"]["outbox_to_someone_who_had_left"], [r["id"] for r in stale]
    now = {row["id"]: row for row in w.outbox()}
    for row in stale:
        assert now[row["id"]]["recipient"] == row["recipient"], row
        assert now[row["id"]]["subject"] == row["subject"], row

    mark = w.outbox_mark()
    pocket_open = [i for i in P.TRUTH["open_evaluations"] if P.EVALUATIONS[i]["account_id"] == 15]
    for evaluation_id in pocket_open:
        w.deliver(evaluation_id)
    for account_id in (11, 15):
        drafts = [row for row in w.pages(f"/admin/invoices?account_id={account_id}")
                  if row["status"] == "draft"]
        for draft in drafts:
            w.post(f"/admin/invoices/{draft['id']}/issue")
        w.post(f"/admin/accounts/{account_id}/suspend")
    sent = w.mail_since(mark)
    assert sent, "finishing, issuing and suspending wrote to nobody"
    to = sorted({row["recipient"] for row in sent})
    assert not set(to) & set(LEFT), f"new mail went to people who had left: {to}"
    allowed = set()
    for account_id in (11, 15):
        truth = P.BY_ID[account_id]
        allowed.add(truth["owner_email"])
        allowed.update(truth["invoice_recipients"]["2026-03-01"]["emails"])
        allowed.update(
            truth["suspension_recipients"]["0011 (in force): owner and members with a working key"])
    allowed.update(P.EVALUATIONS[i]["notify_if_it_finishes_now"] for i in pocket_open)
    assert set(to) <= allowed, f"mail went to {to}; expected only {sorted(allowed)}"
