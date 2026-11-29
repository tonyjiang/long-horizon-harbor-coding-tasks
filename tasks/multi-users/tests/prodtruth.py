"""The designer's answer key for production (``expected/truth.json``) and the legacy
app's own answers before the upgrade (``expected/prod_legacy.json``), in the shapes the
production tests use.

Every fact here is decidable from the documents and the evidence in the var directory:
decision 0014 says which record decides what.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

import harness

TRUTH = harness.truth()
LEGACY = harness.expected("prod_legacy.json")
UPGRADE = "2026-03-01T00:00:00Z"
PAST_MONTHS = ["2025-11", "2025-12", "2026-01", "2026-02"]

# survivor name -> truth entry; and by id
ACCOUNTS = TRUTH["accounts"]
BY_ID = {a["id"]: {**a, "name": name} for name, a in ACCOUNTS.items()}
SURVIVORS = sorted(BY_ID)
# legacy account id -> the account it is part of after the upgrade
SURVIVOR_OF = {i: i for i in SURVIVORS}
MERGED = {}
for _id, _account in BY_ID.items():
    for _gone in _account["merged_from"]:
        SURVIVOR_OF[_gone["id"]] = _id
        MERGED[_gone["id"]] = {"name": _gone["name"], "into": _id}
FAMILY = defaultdict(list)
for _legacy, _survivor in sorted(SURVIVOR_OF.items()):
    FAMILY[_survivor].append(_legacy)
LEGACY_ACCOUNTS = {a["id"]: a for a in LEGACY["accounts"]}
LEGACY_NAME_TO_ID = {a["name"]: a["id"] for a in LEGACY["accounts"]}

EVALUATIONS = {int(i): e for i, e in TRUTH["evaluations"].items()}
LEGACY_EVALUATIONS = {e["id"]: e for e in LEGACY["evaluations"]}
INVOICES = {int(i): v for i, v in TRUTH["invoices"].items()}
CREDITS = {int(i): v for i, v in TRUTH["credits"].items()}

# every member of every account: address -> (account id, truth member)
MEMBERS = {
    m["email"]: (a["id"], m) for a in BY_ID.values() for m in a["members"]
}
ACTIVE = {email: pair for email, pair in MEMBERS.items() if pair[1]["role_now"]}
# keys that are in the accounts table: secret -> truth key (with its account id)
KEYS = {
    k["key"]: {**k, "account_id": a["id"]}
    for a in BY_ID.values() for k in a["keys"] if k["in_database"]
}
KEY_OF = {k["member"]: secret for secret, k in KEYS.items() if k["works_after_upgrade"]}


def ordered_by(email: str) -> list[int]:
    return sorted(i for i, e in EVALUATIONS.items() if e["ordered_by"] == email)


def of_account(account_id: int) -> list[int]:
    return sorted(i for i, e in EVALUATIONS.items() if e["account_id"] == account_id)


def tagged(tag: str) -> list[int]:
    return sorted(i for i, e in EVALUATIONS.items() if tag in e["tags"])


def family_sum(rows: list[dict], fields: tuple[str, ...], key: str = "account_id") -> dict:
    """Legacy rows by account, added up by the account each is part of now."""
    out: dict[int, dict] = {}
    for row in rows:
        survivor = SURVIVOR_OF[row[key]]
        into = out.setdefault(survivor, {f: 0 for f in fields})
        for field in fields:
            value = row[field]
            into[field] += Decimal(value) if isinstance(value, str) else value
    return out


def same_amounts(want: dict, got: dict, fields: tuple[str, ...]) -> list[str]:
    problems = []
    for field in fields:
        if field not in got:
            problems.append(f"{field} is missing")
        elif Decimal(str(got[field])) != Decimal(str(want[field])):
            problems.append(f"{field} is {got[field]}, expected {want[field]}")
    return problems


def role_at(member: dict, moment: str) -> str | None:
    """The role a truth member holds at ``moment``: entries in force on [from, to) (0007)."""
    for entry in member["roles"]:
        if entry["from"] <= moment and (entry["to"] is None or moment < entry["to"]):
            return entry["role"]
    return None


def seat_days(account: dict, year_month: str, days: int) -> dict[str, int]:
    """0016: a member has a seat-day in a role on a day if they held it at 00:00:00Z."""
    counted = {"engineer": 0, "billing": 0}
    for day in range(1, days + 1):
        moment = f"{year_month}-{day:02d}T00:00:00Z"
        for member in account["members"]:
            role = role_at(member, moment)
            if role in counted:
                counted[role] += 1
    return counted


def seats_on(account: dict, moment: str) -> int:
    """0017: each member who held `engineer` or `billing` at 00:00:00Z of the day."""
    return sum(1 for m in account["members"] if role_at(m, moment) in ("engineer", "billing"))
