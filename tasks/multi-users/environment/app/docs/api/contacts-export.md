# The CRM contacts file, versions 1 and 2

`GET /v1/admin/exports/contacts?month=YYYY-MM&format=json|csv` and
`plentiful export contacts --month YYYY-MM [--format json|csv] [--out FILE]`
keep their parameters, their errors and the export record they leave in
`plentiful export list --kind contacts`. The JSON route still answers
`{"data": <the document>, "export": <the export record>}`, and the CSV route
the CSV text. What changes is the document (decision 0018).

## Which version

A month's file is version 1 if every account in it has had exactly one
member, active or not, at the moment the file is made, and version 2
otherwise. The JSON and the CSV of the same month at the same moment are
the same version. The accounts in a file are, in both versions, every
account created before the end of the month, by id, leaving out accounts
merged into another.

## Version 1

Exactly as before, validated against `plentiful/schemas/contacts-v1.json`:

```json
{
  "schema": "contacts-v1",
  "entity": "Plentiful.ai, Inc.",
  "month": "2026-03",
  "closed": true,
  "generated_at": "2026-04-04T07:00:00Z",
  "accounts": [
    {
      "account_id": 1,
      "account_name": "Plentiful Internal",
      "status": "active",
      "tier": "standard",
      "customer_since": "2025-10-27T09:00:00Z",
      "primary_contact": {"email": "ops@plentiful.ai", "role": "owner"},
      "evaluations": 3,
      "trials_charged": 40,
      "charge_usd": "120.00"
    }
  ]
}
```

`primary_contact.email` is the canonical address of the member who is the
owner when the file is made.

## Version 2

Validated against `plentiful/schemas/contacts-v2.json` before it is handed
over; a document that does not validate is not produced. The document has,
in this order, `schema` (the constant `"contacts-v2"`), `entity`, `month`,
`closed`, `generated_at` and `accounts`, with the same meanings and formats
as in version 1, and no other properties.

Each item of `accounts` has, in this order and with no other properties:

| Property | Type | Value |
|---|---|---|
| `account_id` | integer, at least 1 | as in version 1 |
| `account_name` | string | as in version 1 |
| `status` | `"active"` or `"suspended"` | as in version 1 |
| `tier` | string | the contract tier, as in version 1 |
| `customer_since` | timestamp | as in version 1 |
| `primary_contact` | object | `{"email": <owner's canonical address>, "role": "owner"}`, as in version 1 |
| `contacts` | array | every member with a role in force when the file is made, by member id |
| `evaluations` | integer, at least 0 | evaluations submitted in the month, as in version 1 |
| `trials_charged` | integer, at least 0 | trials charged in the month, as in version 1 |
| `charge_usd` | two-decimal string | trial charges of the month, as in version 1; seats are not in it |

Each item of `contacts` has exactly these four properties:

| Property | Type | Value |
|---|---|---|
| `member_id` | integer, at least 1 | the member's id |
| `email` | string | the member's canonical address |
| `name` | string or null | the member's name |
| `role` | `"owner"`, `"billing"`, `"engineer"` or `"read_only"` | the role in force when the file is made |

Every account has at least one contact, its owner, who appears both as
`primary_contact` and in `contacts`. Timestamps are `YYYY-MM-DDTHH:MM:SSZ`.

```json
{
  "schema": "contacts-v2",
  "entity": "Plentiful.ai, Inc.",
  "month": "2026-03",
  "closed": true,
  "generated_at": "2026-04-04T07:00:00Z",
  "accounts": [
    {
      "account_id": 4,
      "account_name": "Northwind Robotics",
      "status": "active",
      "tier": "standard",
      "customer_since": "2025-10-29T07:30:00Z",
      "primary_contact": {"email": "lena.vogt@northwind-robotics.example", "role": "owner"},
      "contacts": [
        {"member_id": 10, "email": "lena.vogt@northwind-robotics.example",
         "name": "Lena Vogt", "role": "owner"},
        {"member_id": 12, "email": "kofi.mensah@northwind-robotics.example",
         "name": "Kofi Mensah", "role": "engineer"},
        {"member_id": 13, "email": "signe.dahl@northwind-robotics.example",
         "name": "Signe Dahl", "role": "billing"}
      ],
      "evaluations": 9,
      "trials_charged": 412,
      "charge_usd": "5150.00"
    }
  ]
}
```

## CSV

The columns are those of today, in today's order: `month`, `account_id`,
`account_name`, `status`, `tier`, `customer_since`, `contact_email`,
`contact_role`, `evaluations`, `trials_charged`, `charge_usd`.

A version 1 file has one row per account, with the primary contact, as
today. A version 2 file has one row per account and contact: for each account
in account order, one row for each item of its `contacts` in member id order,
`contact_email` and `contact_role` being that member's address and role and
every other column the account's, repeated.
