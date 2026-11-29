# The webhook signing secret

Every account has one signing secret, and every webhook request is signed
with it (decision 0017). These routes replace it. They behave like the other
routes of their kind: customer routes need a working key, admin routes the
admin token; a success is `{"data": ...}` and an error
`{"error": {"code": ..., "message": ...}}`.

## The signature

Unchanged in form: `X-Plentiful-Signature: sha256=<hex>`, where `<hex>` is the
lowercase hex HMAC-SHA256 of the exact body bytes, keyed with the signing
secret encoded as UTF-8. The request is signed when it is sent, with the
secret the account has at that moment. Until it is first rotated, an
account's secret is the value of the key described in 0017: the account's
API key at the upgrade, or the first key of an account created after it.

## POST /v1/account/webhook-secret

Owner only. Any other role is a 403 `forbidden`; a suspended account is a
403 `account_suspended`, as on every customer route. No body.

Replaces the caller's account's signing secret with a new one and answers
200 with:

```json
{
  "account_id": 2,
  "signing_secret": "whsec_3f0c1d9a8b7e6f5a4b3c2d1e0f9a8b7c6d5e4f3a2b1c0d9e",
  "rotated_at": "2026-03-02T09:00:00Z"
}
```

`signing_secret` is `whsec_` followed by 48 lowercase hexadecimal characters,
random, and is shown in this answer only. `rotated_at` is now. Every webhook
request sent from this moment on is signed with it, including further
attempts at deliveries queued before it. The account need not have a
webhook URL. The answer is the same whether or not one is set.

## POST /v1/admin/accounts/<id>/webhook-secret

Does for an operator what the route above does for an owner, with the same
answer. An account id that does not exist, or was merged into another, is a
404 `account_not_found`.

## plentiful webhook rotate-secret ACCOUNT_ID

The same for the command line. With `--format json` it prints the object
above; it fails with a non-zero exit status, changing nothing, for an
account that does not exist.

## What does not change the secret

Issuing, revoking or expiring keys, adding or removing members, transferring
ownership, suspending or resuming the account, and setting or clearing its
webhook URL (`PUT /v1/admin/accounts/<id>/webhook`, `plentiful webhook set`
and `clear`) all leave the secret as it is.
