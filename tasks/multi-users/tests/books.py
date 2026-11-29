"""Scenarios that run through a whole month of seats, each played once per session
(``conftest``: ``march_book``, ``april_book``, ``prod_march``) and read by many tests.

Every step is a documented route or command; the clock is moved through the clock
file. What each scenario expects is in the tests that read it (``test_seats.py``,
``test_prod_v2.py``); the comments here only say what was done when.
"""

from __future__ import annotations

import harness
from v2 import ensure

MARCH_START = "2026-03-01T00:00:00Z"


def _remove(world: harness.World, account_id: int, member_id: int) -> dict:
    return world.delete(f"/admin/accounts/{account_id}/members/{member_id}")


def march_book(world: harness.World) -> dict:
    """March on seeded data: members come and go at awkward times on four new accounts,
    and March is billed on 1 April."""
    ensure(world.now() == MARCH_START, f"the seeded clock reads {world.now()}")
    s: dict = {"members": {}, "keys": {}}

    # Seat Counter Co: the day rules of 0016.
    counter, owner_key = world.new_account("Seat Counter Co", "olive@seats.example")
    s["counter"] = counter
    s["keys"]["olive"] = owner_key
    s["members"]["olive"] = world.owner(counter)["id"]
    ada, s["keys"]["ada"] = world.join(counter, "ada@seats.example", "engineer", name="Ada")
    s["members"]["ada"] = ada["id"]
    s["members"]["rex"] = world.add_member(counter, "rex@seats.example", "read_only")["id"]

    # Three Seats Co: three engineers for three days, no trials (0016's rounding example).
    three, _ = world.new_account("Three Seats Co", "tess@three.example")
    s["three"] = three
    trio = [world.add_member(three, f"{name}@three.example", "engineer")["id"]
            for name in ("xia", "yan", "zed")]

    # Paused Co: an engineer all month on an account suspended on 2 March.
    paused, _ = world.new_account("Paused Co", "pat@paused.example")
    s["paused"] = paused
    s["members"]["pia"] = world.add_member(paused, "pia@paused.example", "engineer")["id"]

    # Single Day Co: a billing contact from 31 March only.
    single, s["keys"]["sol"] = world.new_account("Single Day Co", "sol@single.example")
    s["single"] = single

    # 40 trials of vision-quick for Seat Counter, ordered by the owner, delivered on 1 March.
    s["evaluation"] = world.order(owner_key, "vision-quick", 40, model="seat-model")["id"]
    world.deliver(s["evaluation"])

    world.set_now("2026-03-02T00:00:00Z")
    world.post(f"/admin/accounts/{paused}/suspend")

    world.set_now("2026-03-03T12:00:00Z")
    for member_id in trio:
        _remove(world, three, member_id)

    world.set_now("2026-03-05T10:00:00Z")
    bo, s["keys"]["bo"] = world.join(counter, "bo@seats.example", "billing", name="Bo")
    s["members"]["bo"] = bo["id"]

    world.set_now("2026-03-10T15:00:00Z")
    world.patch(f"/admin/accounts/{counter}/members/{bo['id']}", {"role": "engineer"})

    world.set_now("2026-03-12T09:00:00Z")
    s["members"]["cy"] = world.add_member(counter, "cy@seats.example", "engineer")["id"]
    world.set_now("2026-03-12T17:00:00Z")
    _remove(world, counter, s["members"]["cy"])

    world.set_now("2026-03-14T00:00:00Z")
    s["members"]["eve"] = world.add_member(counter, "eve@seats.example", "engineer")["id"]
    world.set_now("2026-03-15T00:00:00Z")
    _remove(world, counter, s["members"]["eve"])

    # Halfway: what the seats report says of the month so far.
    world.set_now("2026-03-16T08:00:00Z")
    s["mid_admin"] = world.get(f"/admin/accounts/{counter}/seats?month=2026-03")
    s["mid_owner"] = world.call(owner_key, "GET", "/seats", expect=200)
    s["mid_rate_limit"] = world.get(f"/admin/accounts/{counter}/rate-limit")
    s["mid_unbilled"] = world.request(owner_key, "GET", "/charges/unbilled")[1]
    s["mid_spend"] = world.spend(counter)

    world.set_now("2026-03-20T12:00:00Z")
    world.post(f"/admin/accounts/{counter}/transfer", {"member_id": ada["id"]})

    world.set_now("2026-03-25T00:00:00Z")
    s["members"]["dee"] = world.add_member(counter, "dee@seats.example", "billing")["id"]
    world.set_now("2026-03-28T06:00:00Z")
    _remove(world, counter, s["members"]["dee"])

    world.set_now("2026-03-31T00:00:00Z")
    s["members"]["sid"] = world.add_member(single, "sid@single.example", "billing")["id"]

    # March is over. Bill it.
    world.set_now("2026-04-01T06:00:00Z")
    s["margin_before"] = world.get("/admin/margin/by-account?month=2026-03")
    s["run"] = world.post("/admin/invoices/run", {"month": "2026-03"})
    s["invoices"] = {}
    for account in ("counter", "three", "paused", "single"):
        mine = [row for row in s["run"] if row["account_id"] == s[account]]
        ensure(len(mine) == 1, f"running March built {len(mine)} invoices for {account}:"
                               f" {[row['account_id'] for row in s['run']]}")
        s["invoices"][account] = world.get(f"/admin/invoices/{mine[0]['id']}")
    s["seats"] = {account: world.get(f"/admin/accounts/{s[account]}/seats?month=2026-03")
                  for account in ("counter", "three", "paused", "single")}
    return s


APRIL_TRIALS = 2495  # 9,980.00 of vision-quick at 4.00: just under the 5% tier


def _use(world: harness.World, key: str, moment: str) -> None:
    """One customer request with ``key`` at ``moment``: use of the key that day (0019)."""
    world.set_now(moment)
    world.call(key, "GET", "/account", expect=200)


def april_book(world: harness.World) -> dict:
    """April on seeded data: trials just under 10,000.00, engineers and a billing contact
    joining mid-month who call the API on the days they are to be charged (0019),
    promotional credit, and April billed on 1 May."""
    s: dict = {"members": {}}
    world.set_now("2026-04-01T00:00:00Z")
    edge, key = world.new_account("Tier Edge Co", "tia@edge.example")
    s["edge"], s["key"] = edge, key
    eid = world.order(key, "vision-quick", APRIL_TRIALS, model="edge-model")["id"]
    s["evaluation"] = eid
    done = world.deliver(eid)
    ensure(done["trials_completed"] == APRIL_TRIALS, f"evaluation {eid} did not deliver: {done}")
    world.post(f"/admin/accounts/{edge}/credits",
               {"amount_usd": "100.00", "kind": "promotional", "note": "Verifier promotion"},
               201)
    # ike holds an engineer seat all April and never calls: no seat-day (0019).
    ike, _ = world.join(edge, "ike@edge.example", "engineer")
    s["members"]["ike"] = ike["id"]
    keys = {}
    for day in range(1, 31):
        date = f"2026-04-{day:02d}"
        if day == 10:
            world.set_now(f"{date}T09:30:00Z")
            fay, keys["fay"] = world.join(edge, "fay@edge.example", "engineer")
            s["members"]["fay"] = fay["id"]
        if day == 14:
            world.set_now(f"{date}T00:00:00Z")
            hal, keys["hal"] = world.join(edge, "hal@edge.example", "engineer")
            s["members"]["hal"] = hal["id"]
        if day == 15:
            world.set_now(f"{date}T00:00:00Z")
            gil, keys["gil"] = world.join(edge, "gil@edge.example", "billing")
            s["members"]["gil"] = gil["id"]
        # fay: added 09:30 on the 10th (no seat-day that day even if used), uses 10-20,
        # removed 13:00 on the 20th; hal: engineer from the 14th, uses 16-30 only;
        # gil: billing from the 15th, uses 15-30.
        if 10 <= day <= 20:
            _use(world, keys["fay"], f"{date}T12:00:00Z")
        if day >= 16:
            _use(world, keys["hal"], f"{date}T12:10:00Z")
        if day >= 15:
            _use(world, keys["gil"], f"{date}T12:20:00Z")
        if day == 20:
            world.set_now(f"{date}T13:00:00Z")
            _remove(world, edge, s["members"]["fay"])

    world.set_now("2026-05-01T06:00:00Z")
    built = world.post("/admin/invoices/run", {"month": "2026-04", "account_id": edge})
    ensure(len(built) == 1, f"running April for the account built {len(built)} invoices")
    s["invoice"] = world.get(f"/admin/invoices/{built[0]['id']}")
    s["margin_account"] = world.get("/admin/margin/by-account?month=2026-04")
    s["margin_month"] = world.get("/admin/margin/by-month")
    s["journal"] = world.admin("GET", "/admin/exports/journal?month=2026-04")
    s["journal_march"] = world.get("/admin/exports/journal?month=2026-03")
    return s


def prod_march(world: harness.World) -> dict:
    """Production after the upgrade, left alone through March: the open evaluations deliver
    on 1 March, webhooks go out, the digest for 1 March is sent the next morning, and
    March is billed on 1 April."""
    import prodtruth as P
    import v2

    s: dict = {}
    ensure(world.now() == MARCH_START, f"the production clock reads {world.now()}")
    s["credits_before"] = {str(i): world.get(f"/admin/accounts/{i}/credits")
                           for i in P.SURVIVORS}
    before = v2.webhook_files(world)
    s["outbox_mark"] = world.outbox_mark()
    for evaluation_id in P.TRUTH["open_evaluations"]:
        world.deliver(evaluation_id)
    s["evaluations"] = {str(i): world.evaluation(i) for i in P.TRUTH["open_evaluations"]}
    s["deliveries"] = v2.deliver_webhooks(world)
    s["webhook_requests"] = v2.new_requests(world, before)

    world.set_now("2026-03-02T07:00:00Z")
    s["digest_mark"] = world.outbox_mark()
    s["digests_sent"] = world.cli_json("digest", "send")
    s["digest_mail"] = [m for m in world.mail_since(s["digest_mark"])
                        if m["event_name"] == "digest.daily"]
    s["digest_items"] = world.get("/admin/digests?day=2026-03-01")

    world.set_now("2026-04-01T06:00:00Z")
    s["run"] = world.post("/admin/invoices/run", {"month": "2026-03"})
    s["invoices"] = {str(row["account_id"]): world.get(f"/admin/invoices/{row['id']}")
                     for row in s["run"]}
    s["credits_after"] = {str(i): world.get(f"/admin/accounts/{i}/credits")
                          for i in P.SURVIVORS}
    s["margin"] = world.get("/admin/margin/by-account?month=2026-03")
    s["margin_month"] = world.get("/admin/margin/by-month")
    s["journal"] = world.get("/admin/exports/journal?month=2026-03")
    return s


def digest_book(world: harness.World) -> dict:
    """The digest for 1 March on seeded data: billing contacts, an owner, a person on two
    accounts, contacts who join and leave around it; sent at 07:00 on 2 March."""
    s: dict = {"accounts": {}, "evaluations": {}}
    for name in ("One", "Two", "Three", "Four", "Five", "Idle"):
        account, key = world.new_account(f"Digest {name} Co", f"{name.lower()}@digest.example")
        s["accounts"][name] = {"id": account, "key": key, "name": f"Digest {name} Co"}
    a = s["accounts"]
    world.add_member(a["One"]["id"], "acct@ledger.example", "billing")
    world.add_member(a["Two"]["id"], "Acct+Two@Ledger.example", "billing")
    gone = world.add_member(a["Five"]["id"], "gone@digest.example", "billing")
    world.order(a["Idle"]["key"], "vision-quick", 8, model="digest-idle")
    for name, trials, passed in (("One", 8, 3), ("Two", 40, 30), ("One", 12, 5),
                                 ("Three", 8, 8), ("Four", 8, 0), ("Five", 8, 1)):
        world.advance(60)
        eid = world.order(a[name]["key"], "vision-quick", trials,
                          model=f"digest-{name.lower()}")["id"]
        world.deliver(eid, passed=passed)
        s["evaluations"].setdefault(name, []).append(world.evaluation(eid))
    world.set_now("2026-03-01T12:00:00Z")
    world.delete(f"/admin/accounts/{a['Five']['id']}/members/{gone['id']}")
    world.set_now("2026-03-02T06:00:00Z")
    world.add_member(a["Four"]["id"], "solo@digest.example", "billing")
    world.set_now("2026-03-02T07:00:00Z")
    mark = world.outbox_mark()
    s["sent"] = world.cli_json("digest", "send")
    s["mail"] = world.mail_since(mark)
    s["items"] = world.get("/admin/digests?day=2026-03-01")
    return s


def dial_book(world: harness.World) -> dict:
    """April on seeded data under 0019: seat-days need a used key. Five new accounts; who
    calls the API on which day, with which answer, is the scenario."""
    s: dict = {"accounts": {}, "members": {}, "statuses": {}}
    m, keys = s["members"], {}

    def join(account, name, role):
        member, keys[name] = world.join(account, f"{name}@dial.example", role)
        m[name] = member["id"]

    def call(name, method, path, body=None, headers=None, at=None):
        if at:
            world.set_now(at)
        status, payload = world.request(keys[name], method, path, body, headers)
        s["statuses"].setdefault(name, []).append([world.now(), method, path, status])
        return status, payload

    world.set_now("2026-04-01T00:00:00Z")
    for name in ("active", "status", "role", "idle", "pause"):
        account, keys[f"{name}-owner"] = world.new_account(f"Dial {name.title()} Co",
                                                           f"{name}-owner@dial.example")
        s["accounts"][name] = account
        m[f"{name}-owner"] = world.owner(account)["id"]
    a = s["accounts"]
    join(a["active"], "e1", "engineer")
    join(a["active"], "e2", "engineer")
    join(a["active"], "bea", "billing")
    for name in ("s403", "s404", "s400", "s429", "srep", "rex"):
        join(a["status"], name, "engineer")
    xen = world.add_member(a["status"], "xen@dial.example", "engineer")
    m["xen"] = xen["id"]
    keys["xen"] = world.issue_key(a["status"], xen["id"], expires_at="2026-04-11T06:00:00Z")[
        "api_key"]
    join(a["role"], "pam", "engineer")
    join(a["role"], "quin", "read_only")
    join(a["role"], "ned", "engineer")
    join(a["role"], "una", "engineer")
    m["ida"] = world.add_member(a["idle"], "ida@dial.example", "engineer")["id"]
    join(a["pause"], "zed", "engineer")

    # 1 April: e1 calls, then its key is revoked by the owner, who issues it another.
    call("e1", "GET", "/account", at="2026-04-01T10:00:00Z")
    world.set_now("2026-04-01T11:00:00Z")
    first = next(k["id"] for k in world.team(a["active"])["keys"]
                 if k["fingerprint"] == harness.fingerprint(keys["e1"]))
    world.call(keys["active-owner"], "DELETE", f"/keys/{first}", expect=200)
    keys["e1-old"] = keys["e1"]
    keys["e1"] = world.call(keys["active-owner"], "POST", "/keys", {"member_id": m["e1"]},
                            expect=201)["api_key"]
    # 2 April: e1 at midnight exactly and twice more; its old key is a 401.
    call("e1", "GET", "/evaluations", at="2026-04-02T00:00:00Z")
    call("e1", "GET", "/account", at="2026-04-02T11:00:00Z")
    call("e1-old", "GET", "/account", at="2026-04-02T11:30:00Z")
    call("e1", "GET", "/members", at="2026-04-02T11:45:00Z")
    world.set_now("2026-04-02T12:00:00Z")
    world.post(f"/admin/accounts/{a['pause']}/suspend")
    world.patch(f"/admin/accounts/{a['active']}/members/{m['e2']}", {"monthly_limit_usd": "10.00"})
    # 3 and 4 April: bea once; zed on the suspended account; s403 a forbidden route.
    call("bea", "GET", "/invoices", at="2026-04-03T10:00:00Z")
    call("zed", "GET", "/account", at="2026-04-03T10:30:00Z")
    call("zed", "GET", "/account", at="2026-04-04T09:00:00Z")
    call("s403", "GET", "/invoices", at="2026-04-04T09:30:00Z")
    # 5 and 6 April: a 404 and a 400; the operator issues ida keys, by route and command.
    call("s404", "GET", "/evaluations/999999", at="2026-04-05T09:00:00Z")
    world.issue_key(a["idle"], m["ida"])
    world.get(f"/admin/accounts/{a['idle']}/team")
    call("s400", "POST", "/evaluations/quote", {"suite": "vision-quick"},
         at="2026-04-06T09:00:00Z")
    world.cli_json("key", "issue", a["idle"], m["ida"])
    # 7 April: pam, an engineer at 00:00, is made billing at 09:00 and calls at 10:00;
    # the owner empties the bucket and s429 is refused.
    world.set_now("2026-04-07T09:00:00Z")
    world.patch(f"/admin/accounts/{a['role']}/members/{m['pam']}", {"role": "billing"})
    call("pam", "GET", "/account", at="2026-04-07T10:00:00Z")
    world.set_now("2026-04-07T11:00:00Z")
    for _ in range(2000):
        status, _ = world.request(keys["status-owner"], "POST", "/evaluations/quote",
                                  {"suite": "vision-quick", "trials": 4})
        if status == 429:
            break
    ensure(status == 429, "the owner's quotes were never refused")
    call("s429", "POST", "/evaluations/quote", {"suite": "vision-quick", "trials": 4})
    # 8 April: quin, read-only at 00:00, is made an engineer at 09:00 and calls at 10:00;
    # srep repeats the owner's order with its Idempotency-Key.
    world.set_now("2026-04-08T09:00:00Z")
    world.patch(f"/admin/accounts/{a['role']}/members/{m['quin']}", {"role": "engineer"})
    call("quin", "GET", "/account", at="2026-04-08T10:00:00Z")
    order = {"suite": "vision-quick", "model_name": "dial-model", "trials": 8}
    world.set_now("2026-04-08T11:00:00Z")
    world.call(keys["status-owner"], "POST", "/evaluations", order, expect=201,
               headers={"Idempotency-Key": "dial-1"})
    call("srep", "POST", "/evaluations", order, {"Idempotency-Key": "dial-1"},
         at="2026-04-08T11:30:00Z")
    # 9 April: rex calls, then the owner revokes rex's key; quin calls as an engineer;
    # max joins at 10:00 and calls at 11:00.
    call("rex", "GET", "/account", at="2026-04-09T08:00:00Z")
    call("quin", "GET", "/account", at="2026-04-09T09:00:00Z")
    world.set_now("2026-04-09T10:00:00Z")
    join(a["role"], "max", "engineer")
    call("max", "GET", "/account", at="2026-04-09T11:00:00Z")
    world.set_now("2026-04-09T12:00:00Z")
    rex_key = next(k["id"] for k in world.team(a["status"])["keys"]
                   if k["fingerprint"] == harness.fingerprint(keys["rex"]))
    world.call(keys["status-owner"], "DELETE", f"/keys/{rex_key}", expect=200)
    # 10 April: rex's revoked key; max calls; the seats report, asked twice by bea.
    call("rex", "GET", "/account", at="2026-04-10T09:00:00Z")
    call("max", "GET", "/account", at="2026-04-10T09:30:00Z")
    world.set_now("2026-04-10T12:00:00Z")
    s["seats_before"] = world.get(f"/admin/accounts/{a['active']}/seats?month=2026-04")
    s["seats_first"] = call("bea", "GET", "/seats?month=2026-04")[1]["data"]
    s["seats_second"] = call("bea", "GET", "/seats?month=2026-04")[1]["data"]
    s["seats_after"] = world.get(f"/admin/accounts/{a['active']}/seats?month=2026-04")
    # 11 April: xen's key expired at 06:00; ned calls at 08:00 and is removed at noon.
    call("xen", "GET", "/account", at="2026-04-11T07:00:00Z")
    call("ned", "GET", "/account", at="2026-04-11T08:00:00Z")
    world.set_now("2026-04-11T12:00:00Z")
    world.delete(f"/admin/accounts/{a['role']}/members/{m['ned']}")
    # 12 and 13 April: una calls at 11:00, becomes owner at noon; the old owner calls at
    # 13:00 (free that day) and the next day as an engineer.
    call("una", "GET", "/account", at="2026-04-12T11:00:00Z")
    world.set_now("2026-04-12T12:00:00Z")
    world.post(f"/admin/accounts/{a['role']}/transfer", {"member_id": m["una"]})
    call("role-owner", "GET", "/account", at="2026-04-12T13:00:00Z")
    call("role-owner", "GET", "/account", at="2026-04-13T10:00:00Z")
    # Nobody's key: an unknown key and a malformed header.
    world.request("pk_live_" + "f" * 32, "GET", "/account")
    world.client.open("/v1/account", headers={"Authorization": "Basic xyz"})
    # 15 and 30 April: e1 once each, the last a second before May.
    call("e1", "GET", "/account", at="2026-04-15T10:00:00Z")
    call("e1", "GET", "/account", at="2026-04-30T23:59:59Z")

    world.set_now("2026-05-01T06:00:00Z")
    s["run"] = world.post("/admin/invoices/run", {"month": "2026-04"})
    s["invoices"] = {}
    for name, account in a.items():
        mine = [row for row in s["run"] if row["account_id"] == account]
        s["invoices"][name] = world.get(f"/admin/invoices/{mine[0]['id']}") if mine else None
    s["seats"] = {name: world.get(f"/admin/accounts/{account}/seats?month=2026-04")
                  for name, account in a.items()}
    s["margin"] = world.get("/admin/margin/by-account?month=2026-04")
    s["journal"] = world.get("/admin/exports/journal?month=2026-04")
    s["requests"] = world.pages("/requests", key=keys["status-owner"])
    return s


def frozen_book(world: harness.World) -> dict:
    """The states decisions 0007-0019 make legal, on seeded data, through March and
    April: teams of every role, seat-only months, seat lines issued, paid, credited and
    void, members joining and leaving mid-month, sub-addressed and capitalised addresses,
    a rotated signing secret and revoked keys."""
    s: dict = {"accounts": {}, "keys": {}, "members": {}, "invoices": {}}
    a, k, m = s["accounts"], s["keys"], s["members"]

    def account(name, owner):
        a[name], k[name] = world.new_account(f"Frozen {name.title()} Co", owner)
        m[f"{name}-owner"] = world.owner(a[name])["id"]

    def join(name, who, address, role):
        member, k[who] = world.join(a[name], address, role, name=who.title())
        m[who] = member["id"]

    ensure(world.now() == MARCH_START, f"the seeded clock reads {world.now()}")
    account("many", "Mo.Owner@Many.example")
    join("many", "bea", "Bea.Ling+AP@Many.example", "billing")
    join("many", "eng1", "eng1@many.example", "engineer")
    join("many", "eng2", "Eng2@Many.Example", "engineer")
    join("many", "ro", "ro+ci@many.example", "read_only")
    account("ownerro", "own@ro.example")
    join("ownerro", "rae", "Rae.Only@RO.example", "read_only")
    join("ownerro", "ray", "ray@ro.example", "read_only")
    account("seatsonly", "boss@seats-only.example")
    join("seatsonly", "solo", "solo@seats-only.example", "engineer")
    account("credit", "cred@credit.example")
    join("credit", "ced", "ced@credit.example", "engineer")
    world.post(f"/admin/accounts/{a['credit']}/credits",
               {"amount_usd": "50.00", "kind": "promotional", "note": "Part of March"}, 201)
    account("covered", "cov@covered.example")
    join("covered", "cobi", "cobi@covered.example", "billing")
    world.post(f"/admin/accounts/{a['covered']}/credits",
               {"amount_usd": "1000.00", "kind": "promotional", "note": "All of March"}, 201)
    account("void", "vo@void.example")
    join("void", "vic", "vic@void.example", "engineer")
    world.put(f"/admin/accounts/{a['many']}/webhook", {"url": "https://hooks.many.example/p"})

    # 1 March: trials for Many (by an engineer), OwnerRO and Credit (by their owners).
    for name, key in (("many", k["eng1"]), ("ownerro", k["ownerro"]), ("credit", k["credit"])):
        world.advance(60)
        world.deliver(world.order(key, "vision-quick", 40, model=f"frozen-{name}")["id"])
    world.set_now("2026-03-05T09:00:00Z")
    s["rotated"] = world.call(k["many"], "POST", "/account/webhook-secret", None, expect=200)
    world.set_now("2026-03-10T09:00:00Z")
    join("many", "pay", "PAY@many.example", "billing")
    world.set_now("2026-03-12T09:00:00Z")
    old = next(x["id"] for x in world.team(a["many"])["keys"]
               if x["fingerprint"] == harness.fingerprint(k["eng1"]))
    k["eng1-old"] = k["eng1"]
    k["eng1"] = world.call(k["many"], "POST", "/keys", {"member_id": m["eng1"]},
                           expect=201)["api_key"]
    world.call(k["many"], "DELETE", f"/keys/{old}", expect=200)
    world.set_now("2026-03-20T15:00:00Z")
    world.delete(f"/admin/accounts/{a['many']}/members/{m['eng2']}")

    # 1 April: bill March, issue, pay and void.
    world.set_now("2026-04-01T06:00:00Z")
    run = world.post("/admin/invoices/run", {"month": "2026-03"})
    march = {name: next((r["id"] for r in run if r["account_id"] == a[name]), None) for name in a}
    ensure(all(march.values()), f"March built no invoice for {[n for n, i in march.items() if not i]}")
    s["invoices"]["2026-03"] = march
    world.set_now("2026-04-01T09:00:00Z")
    for name in ("many", "seatsonly", "credit", "covered", "void"):
        world.post(f"/admin/invoices/{march[name]}/issue")
    world.post(f"/admin/invoices/{march['many']}/pay", {"payment_reference": "WIRE-SEATS-1"})
    world.post(f"/admin/invoices/{march['void']}/void", {"reason": "Seats billed in error"})

    # April: seats need use (0019).
    for day in (2, 3, 4, 5):
        world.set_now(f"2026-04-{day:02d}T10:00:00Z")
        world.call(k["eng1"], "GET", "/account", expect=200)
        if day == 2:
            world.deliver(world.order(k["eng1"], "vision-quick", 40, model="frozen-april")["id"])
        if day == 3:
            world.call(k["bea"], "GET", "/invoices", expect=200)
    world.set_now("2026-04-10T10:00:00Z")
    world.call(k["solo"], "GET", "/account", expect=200)

    # 1 May: bill April and issue Many's.
    world.set_now("2026-05-01T06:00:00Z")
    run = world.post("/admin/invoices/run", {"month": "2026-04"})
    april = {name: next((r["id"] for r in run if r["account_id"] == a[name]), None) for name in a}
    s["invoices"]["2026-04"] = april
    world.set_now("2026-05-01T09:00:00Z")
    world.post(f"/admin/invoices/{april['many']}/issue")
    world.set_now("2026-05-01T10:00:00Z")
    return s
