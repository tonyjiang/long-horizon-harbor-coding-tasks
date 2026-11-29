# Admin API: teams

Routes for operators, added with members, roles and keys. They sit under
`/v1/admin` with the rest of the admin API and behave like it: the admin
bearer token is required (anything else is a 401), a successful answer is
`{"data": ...}`, and an error is `{"error": {"code": ..., "message": ...}}`.

Member and key objects are the ones `docs/api/team.md` defines. In every
route here an account id that does not exist, or that belonged to an account
since merged into another, is a 404 `account_not_found`.

## GET /v1/admin/accounts/<id>/team

Everything about one account's team:

```json
{
  "account": {"id": 3, "name": "...", "owner_email": "...", "api_key": "...",
              "status": "active", "created_at": "...", "monthly_cap_usd": "20000.00"},
  "members": [],
  "keys": [],
  "merged_from": [{"id": 8, "name": "..."}]
}
```

`account` is the account as `GET /v1/admin/accounts` lists it, plus
`monthly_cap_usd`. `members` is every member the account has or has had,
inactive ones included, by id. `keys` is every key of those members, by id,
whatever its status. `merged_from` lists the accounts that were merged into
this one (decision 0013), by id, and is empty for most accounts.

## Members

`POST /v1/admin/accounts/<id>/members`, `PATCH
/v1/admin/accounts/<id>/members/<member_id>` and `DELETE
/v1/admin/accounts/<id>/members/<member_id>` do for an operator what
`POST /members`, `PATCH /members/<id>` and `DELETE /members/<id>` do for an
owner, with the same bodies, checks, status codes and answers.

`POST /v1/admin/accounts/<id>/transfer` with `{"member_id": n}` makes that
member the owner now and the former owner an engineer. The member must be
active (404 `member_not_found`) and not already the owner (400
`invalid_member`). Answers as `GET /v1/admin/accounts/<id>/team`.

`PUT /v1/admin/accounts/<id>/cap` with `{"monthly_cap_usd": ...}` sets or,
with null, removes the cap. Answers as `GET /v1/admin/accounts/<id>/team`.

## Keys

`POST /v1/admin/accounts/<id>/keys` with `{"member_id": n}` and an optional
`expires_at` creates a key for an active member of the account. Answers 201
with the key object plus `api_key`, the key itself, this once.

`DELETE /v1/admin/accounts/<id>/keys/<key_id>` revokes a key of the account
now (404 `key_not_found` if it is not one). Answers with the key.

## GET /v1/admin/accounts/<id>/requests

Every request-log row of the account, shaped and paged as `GET /v1/requests`.

## GET /v1/admin/accounts/<id>/spend

Where the account and each of its active members stand this month:

```json
{
  "month": "2026-03",
  "account": {"monthly_cap_usd": "20000.00", "delivered_usd": "0.00", "open_usd": "2010.00"},
  "members": [
    {"member_id": 9, "email": "...", "monthly_limit_usd": "6000.00",
     "delivered_usd": "0.00", "open_usd": "810.00"}
  ]
}
```

`members` has one item per active member, by member id. Amounts on
evaluations an operator ordered are in the account's figures and in no
member's.

## Existing routes

`GET /v1/admin/accounts`, the account routes and the receivables route keep
their fields; decision 0006 says how `owner_email` and `api_key` are read.
`POST /v1/admin/accounts/<id>/credits` accepts `requested_by` (decision
0009). Evaluations an operator cancels through
`POST /v1/admin/evaluations/<id>/cancel` are cancelled by an operator.
