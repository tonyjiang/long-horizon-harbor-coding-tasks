# Customer API: the team

Routes for customers, added with members, roles and keys (decisions 0007 to
0012). They sit under `/v1` beside the existing customer routes and behave
like them: a bearer key is required, a successful answer is `{"data": ...}`,
an error is `{"error": {"code": ..., "message": ...}}`, and nothing in any
answer says anything about jobs, GPUs or what an evaluation costs us.

## Who may call what

The caller is the member the key belongs to, in the role that member holds
at the moment of the request. A key that does not work (unknown, revoked,
expired, or belonging to a member with no role in force) is a 401
`unauthorized`. A working key on a suspended account is a 403
`account_suspended`, as today. A working key whose role is not allowed the
route is a 403 `forbidden`.

| Route | owner | billing | engineer | read_only |
|---|---|---|---|---|
| `GET /account`, `GET /suites`, `GET /prices`, `POST /evaluations/quote` | yes | yes | yes | yes |
| `GET /evaluations`, `GET /evaluations/<id>`, `GET /events` | all | all | own | all |
| `POST /evaluations` | yes | no | yes | no |
| `POST /evaluations/<id>/cancel` | any | no | own | no |
| `GET /charges/unbilled`, `GET /invoices`, `GET /invoices/<id>`, `GET /credits` | yes | yes | no | no |
| `GET /members`, `GET /spend` | yes | yes | yes | yes |
| `POST /members`, `PATCH /members/<id>`, `DELETE /members/<id>`, `POST /account/transfer`, `PUT /account/cap` | yes | no | no | no |
| `GET /keys`, `POST /keys`, `DELETE /keys/<id>`, `GET /requests` | all | own | own | own |

"own" for evaluations is decision 0009: an engineer deals only in the
evaluations that engineer ordered, and anyone else's is a 404
`evaluation_not_found`. "no" is a 403 `forbidden`, whatever the request
says.

`GET /account` gains two fields: `monthly_cap_usd`, and `member`, the
calling member as a member object.

## The member object

```json
{
  "id": 14,
  "email": "wei.chen@example.com",
  "name": "Wei Chen",
  "role": "engineer",
  "active": true,
  "monthly_limit_usd": "20000.00",
  "roles": [
    {"role": "engineer", "from": "2025-11-10T00:00:00Z", "to": null}
  ]
}
```

`email` is the canonical address. `name` may be null. `role` is the role in
force now, or null, and `active` says whether there is one.
`monthly_limit_usd` is a two-decimal string or null. `roles` is the member's
whole history, oldest first; `to` is the moment an entry stops being in
force, or null. Member ids are unique across accounts.

## Members

`GET /members` lists the account's active members, by id.

`POST /members` adds one. Body: `email` and `role`, with optional `name` and
`monthly_limit_usd`. `role` is `billing`, `engineer` or `read_only`; asking
for `owner` is a 400 `invalid_member`, because ownership moves only by
transfer. An address that is not an email address is a 400 `invalid_member`.
An address that, read as decision 0011 reads addresses, is that of an active
member is a 409 `member_exists`. If it is that of an inactive member, that
member becomes active again, with the same id and a new entry in `roles`.
The role starts now. Answers 201 with the member.

`PATCH /members/<id>` changes `role`, `monthly_limit_usd`, `name`, or any of
them. A new role takes effect now: the entry in force ends at this moment
and the new one starts at it. Giving the role the member already has changes
nothing and adds no entry. `monthly_limit_usd` may be null to remove the
limit; a negative amount or anything that is not money is a 400. Changing
the owner's role is a 409 `owner_required`; giving anyone the role `owner`
is a 400 `invalid_member`. Answers with the member.

`DELETE /members/<id>` ends the member's role now and revokes their keys.
The owner cannot be removed: 409 `owner_required`. Answers with the member,
now inactive.

In all three, an id that is not an active member of the caller's account is
a 404 `member_not_found`.

`POST /account/transfer` with `{"member_id": n}` makes that member the owner
from this moment and the caller an engineer from the same moment. Everyone
keeps their keys. The member must be active and not the caller (404
`member_not_found`, 400 `invalid_member`). Answers with the account, as
`GET /account` now shows it to the caller.

`PUT /account/cap` with `{"monthly_cap_usd": "6000.00"}`, or null to remove
it. Answers with the account.

## Keys

```json
{
  "id": 31,
  "fingerprint": "5481f0b6fc55b2c4",
  "member_id": 14,
  "email": "wei.chen@example.com",
  "created_at": "2026-03-01T09:00:00Z",
  "expires_at": null,
  "revoked_at": null,
  "status": "live"
}
```

`status` is `live`, `expired` or `revoked`; a revoked key that has also
passed its expiry is `revoked`. The key itself is never shown again after it
is created.

`GET /keys` lists the caller's keys, or every key of the account when the
caller is the owner, by id, whatever their status.

`POST /keys` creates a key. Body, all optional: `member_id` (default: the
caller) and `expires_at`, a timestamp in the future (400 otherwise). Only
the owner may name another member, who must be active (404
`member_not_found`); anyone else naming another member gets a 403
`forbidden`. Answers 201 with the key object plus `api_key`, the key itself,
this once.

`DELETE /keys/<id>` revokes a key now. A member may revoke their own keys,
the owner anyone's, and a key may revoke itself. A key that is not the
caller's to revoke, or does not exist, is a 404 `key_not_found`. Revoking a
key that is already revoked or expired changes nothing and answers 200.
Answers with the key.

## Requests

`GET /requests` lists request-log rows, oldest first, paged as `GET
/v1/events` is: the caller's own, or the whole account's when the caller is
the owner. Each is `{"id", "method", "path", "status", "created_at",
"member_id", "email", "key_id"}`. Rows from before members existed have
null in the last three and are visible only to the owner.

## Spend

`GET /spend` answers with where the caller and the account stand against
their limits this month (decisions 0010 and 0012):

```json
{
  "month": "2026-03",
  "member": {"monthly_limit_usd": "8000.00", "delivered_usd": "0.00", "open_usd": "4050.00"},
  "account": {"monthly_cap_usd": null, "delivered_usd": "1210.00", "open_usd": "9450.00"}
}
```

## Orders

`POST /evaluations` is checked against the limits before anything is
created. The two refusals are 403 `member_limit_exceeded` and 403
`account_cap_exceeded`.

Evaluations carry `ordered_by` and `cancelled_by`, and credit grants
`requested_by`, as decision 0009 describes.
