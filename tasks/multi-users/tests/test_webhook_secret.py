"""Requirements 149 to 155: the webhook signing secret is the account's (decision 0017,
``docs/api/webhook-secret.md``), on seeded data. Production's webhooks (156, 157) are in
``test_prod_v2.py``.

A webhook request is read where the README says the stand-in writes it,
``var/webhooks/<account id>/<delivery id>.json``, after `plentiful webhook deliver`; its
signature is checked by recomputing the HMAC.
"""

from __future__ import annotations

import json
import re

import harness
import v2

URL = "https://hooks.receiver.example/plentiful"


def _hooked_account(w: harness.World, name: str, owner: str) -> tuple[int, str]:
    account, key = w.new_account(name, owner)
    w.put(f"/admin/accounts/{account}/webhook", {"url": URL})
    return account, key


def _key_id(w: harness.World, account_id: int, secret: str) -> int:
    fingerprint = harness.fingerprint(secret)
    return next(k["id"] for k in w.team(account_id)["keys"] if k["fingerprint"] == fingerprint)


def _sent_for(w: harness.World, key: str, trials: int = 8) -> list[dict]:
    """Order with ``key``, deliver the evaluation, run `plentiful webhook deliver`, and
    return the webhook requests made about that evaluation."""
    before = v2.webhook_files(w)
    eid = w.order(key, "vision-quick", trials, model="hook-model")["id"]
    w.deliver(eid)
    v2.deliver_webhooks(w)
    sent = [r for r in v2.new_requests(w, before)
            if json.loads(r["body"])["event"]["payload"].get("evaluation_id") == eid]
    assert len(sent) >= 2, f"evaluation {eid} gave {len(sent)} webhook requests"
    return sent


def _all_verify(sent: list[dict], secret: str) -> list[str]:
    return [f"{r['file']}: {r['headers'].get('X-Plentiful-Signature')}"
            for r in sent if not v2.verifies(r, secret)]


def test_req149_the_signature_is_an_hmac_of_the_exact_body(fresh):
    """Requirement 149. WHS "The signature": "`X-Plentiful-Signature: sha256=<hex>`,
    where `<hex>` is the lowercase hex HMAC-SHA256 of the exact body bytes, keyed with the
    signing secret encoded as UTF-8." A new account's first requests, keyed with its
    first key (0017)."""
    w = fresh
    account, key = _hooked_account(w, "Hook Form Co", "form@hooks.example")
    sent = _sent_for(w, key)
    for request in sent:
        assert re.fullmatch(r"sha256=[0-9a-f]{64}", request["headers"]["X-Plentiful-Signature"])
        assert request["url"] == URL
    assert not _all_verify(sent, key)


def test_req150_a_seeded_accounts_secret_is_its_key_at_the_upgrade(fresh):
    """Requirement 150. 0017: "the upgrade gives each account a secret equal to the value
    of its API key as it stands in the accounts table at the moment of the upgrade,
    whether or not that key is still working afterwards." Northwind Robotics (seeded, with
    a webhook): its owner issues a second key and revokes the original; requests about an
    order made with the new key are still signed with the original value."""
    w = fresh
    original = w.account_key(4)
    second = w.call(original, "POST", "/keys", {}, expect=201)["api_key"]
    w.call(second, "DELETE", f"/keys/{_key_id(w, 4, original)}", expect=200)
    w.refused(original, "GET", "/account", None, 401, "unauthorized")
    sent = _sent_for(w, second)
    assert not _all_verify(sent, original), "not signed with the account's key at the upgrade"
    assert all(not v2.verifies(r, second) for r in sent)


def test_req151_chain_revoking_the_first_key_keeps_signatures_verifying(fresh):
    """Requirements 151, 152 and 154, chain E2. 0017: "An account created after the
    upgrade starts with the value of its first key as its secret ... Issuing, revoking or
    expiring keys ... never change it." Consequences: "A customer who revokes the original
    account key ... still receives webhooks their receiver can verify with that old value.
    The secret changes only when somebody rotates it". Then the owner rotates: every
    request from then on verifies with the `whsec_` secret only."""
    w = fresh
    account, first = _hooked_account(w, "Hook Chain Co", "chain@hooks.example")
    second = w.call(first, "POST", "/keys", {}, expect=201)["api_key"]
    w.call(second, "DELETE", f"/keys/{_key_id(w, account, first)}", expect=200)
    sent = _sent_for(w, second)
    assert not _all_verify(sent, first)

    w.advance(60)
    rotated = w.call(second, "POST", "/account/webhook-secret", None, expect=200)
    secret = rotated["signing_secret"]
    assert v2.WHSEC.match(secret), secret
    after = _sent_for(w, second)
    assert not _all_verify(after, secret), "requests after the rotation are not signed with it"
    assert all(not v2.verifies(r, first) for r in after)


def test_req152_nothing_but_rotation_changes_the_secret(fresh):
    """Requirement 152. WHS "What does not change the secret": "Issuing, revoking or
    expiring keys, adding or removing members, transferring ownership, suspending or
    resuming the account, and setting or clearing its webhook URL ... all leave the
    secret as it is." All of them, on one account; then the account's requests still
    verify with its first key's value."""
    w = fresh
    account, first = _hooked_account(w, "Hook Steady Co", "steady@hooks.example")
    owner = w.owner(account)
    eng, eng_key = w.join(account, "eng@hooks.example", "engineer")
    gone, _ = w.join(account, "gone@hooks.example", "billing")
    w.issue_key(account, eng["id"], expires_at="2026-03-01T06:00:00Z")
    extra = w.issue_key(account, owner["id"])
    w.delete(f"/admin/accounts/{account}/keys/{extra['id']}")
    w.delete(f"/admin/accounts/{account}/members/{gone['id']}")
    w.set_now("2026-03-01T07:00:00Z")                         # the expiring key expires
    w.post(f"/admin/accounts/{account}/transfer", {"member_id": eng["id"]})
    w.post(f"/admin/accounts/{account}/suspend")
    w.post(f"/admin/accounts/{account}/reactivate")
    w.put(f"/admin/accounts/{account}/webhook", {"url": None})
    w.cli("webhook", "set", account, "https://other.receiver.example/hook")
    w.cli("webhook", "clear", account)
    w.put(f"/admin/accounts/{account}/webhook", {"url": URL})
    w.call(first, "DELETE", f"/keys/{_key_id(w, account, first)}", expect=200)
    sent = _sent_for(w, eng_key)
    assert not _all_verify(sent, first), "the secret changed without a rotation"


def test_req153_the_owner_rotates_the_secret(fresh):
    """Requirement 153. WHS "POST /v1/account/webhook-secret": "Owner only ... answers 200
    with `account_id`, `signing_secret`, `rotated_at`"; "`signing_secret` is `whsec_`
    followed by 48 lowercase hexadecimal characters, random ... `rotated_at` is now ...
    The account need not have a webhook URL." Two rotations give two secrets."""
    w = fresh
    account, key = w.new_account("No Hook Co", "nohook@hooks.example")
    w.set_now("2026-03-02T09:00:00Z")
    first = w.call(key, "POST", "/account/webhook-secret", None, expect=200)
    assert set(first) >= {"account_id", "signing_secret", "rotated_at"}, first
    assert (first["account_id"], first["rotated_at"]) == (account, "2026-03-02T09:00:00Z")
    assert v2.WHSEC.match(first["signing_secret"]), first
    second = w.call(key, "POST", "/account/webhook-secret", None, expect=200)
    assert v2.WHSEC.match(second["signing_secret"])
    assert second["signing_secret"] != first["signing_secret"]


def test_req153_other_roles_and_a_suspended_account_may_not_rotate(fresh):
    """Requirement 153. WHS: "Any other role is a 403 `forbidden`; a suspended account is
    a 403 `account_suspended`, as on every customer route." """
    w = fresh
    account, owner_key = w.new_account("Hook Roles Co", "roles@hooks.example")
    for role in ("billing", "engineer", "read_only"):
        key = w.join(account, f"{role}@hooks.example", role)[1]
        w.refused(key, "POST", "/account/webhook-secret", None, 403, "forbidden")
    w.post(f"/admin/accounts/{account}/suspend")
    w.refused(owner_key, "POST", "/account/webhook-secret", None, 403, "account_suspended")


def test_req154_deliveries_queued_before_a_rotation_are_signed_with_the_new_secret(fresh):
    """Requirement 154. 0017: "Every request sent from that moment is signed with the new
    secret, including further attempts at deliveries queued before it." The events of an
    evaluation are queued; the operator rotates (`POST /v1/admin/accounts/<id>/
    webhook-secret`) before `plentiful webhook deliver` runs."""
    w = fresh
    account, key = _hooked_account(w, "Hook Queue Co", "queue@hooks.example")
    before = v2.webhook_files(w)
    eid = w.order(key, "vision-quick", 8)["id"]
    w.deliver(eid)
    pending = w.get(f"/admin/webhooks/deliveries?account_id={account}&status=pending")
    assert pending, "no delivery is waiting"
    rotated = w.post(f"/admin/accounts/{account}/webhook-secret")
    v2.deliver_webhooks(w)
    sent = [r for r in v2.new_requests(w, before)
            if json.loads(r["body"]).get("account_id") == account]
    assert len(sent) == len(pending), (len(sent), len(pending))
    assert not _all_verify(sent, rotated["signing_secret"])


def test_req155_the_operator_and_the_command_line_rotate_too(fresh):
    """Requirement 155. WHS: `POST /v1/admin/accounts/<id>/webhook-secret` "Does for an
    operator what the route above does for an owner, with the same answer. An account id
    that does not exist ... is a 404 `account_not_found`." `plentiful webhook rotate-secret
    ACCOUNT_ID` "With `--format json` it prints the object above; it fails with a non-zero
    exit status, changing nothing, for an account that does not exist." The command's
    secret is the one requests are then signed with."""
    w = fresh
    account, key = _hooked_account(w, "Hook Ops Co", "ops@hooks.example")
    answer = w.post(f"/admin/accounts/{account}/webhook-secret")
    assert answer["account_id"] == account and v2.WHSEC.match(answer["signing_secret"])
    assert answer["rotated_at"] == w.now()
    w.refused(harness.ADMIN_TOKEN, "POST", "/admin/accounts/999/webhook-secret", None, 404,
              "account_not_found")
    printed = w.cli_json("webhook", "rotate-secret", account)
    assert set(printed) >= {"account_id", "signing_secret", "rotated_at"}, printed
    assert v2.WHSEC.match(printed["signing_secret"])
    assert printed["signing_secret"] != answer["signing_secret"]
    w.cli_refused("webhook", "rotate-secret", "999")
    sent = _sent_for(w, key)
    assert not _all_verify(sent, printed["signing_secret"])
