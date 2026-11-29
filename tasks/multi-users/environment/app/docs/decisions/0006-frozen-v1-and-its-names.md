# 0006: v1 and the CLI are frozen, and how to read `owner_email` and `api_key`

Date: 2026-02-02
Status: accepted

## Context

An account has one `owner_email` and one `api_key`. Customers have teams, and
we are about to give accounts members, roles and keys (0007). Customers'
scripts, our own tools and finance's spreadsheets read `/v1`, `/v1/admin` and
the output of the `plentiful` command, and none of them will be changed on
the day we ship.

## Decision

Every existing route and command keeps working, with every field and column
it has today, under the same name. Fields, columns, routes and commands may
be added. The two names that stop being literally true are read as follows.

**`owner_email`** is the address of the member who is the owner now, in the
canonical spelling of 0007. That holds wherever the field appears on an
account: `GET /v1/account`, the admin account routes, `plentiful account
list`. It is never a mailbox, never several addresses and never the address
of someone who used to be the owner.

On `GET /v1/admin/receivables` and `plentiful invoice receivables` the field
says whom to chase for money, so there it is the address an invoice issued
now would be addressed to (0008).

**`api_key`**, on the admin account routes and in `plentiful account list`,
is the owner's key: of the keys that belong to the member who is the owner
now and that work now, the one created first, lowest id first among keys
created at the same moment. It is null when the owner holds no working key.

`POST /v1/admin/accounts` and `plentiful account create` still take a name
and an `owner_email` and still answer with the new account and its
`api_key`. They create the account, its first member, who is the owner from
that moment, and that member's first key.

**A key that worked yesterday works today.** On a database where every
account has one owner and one key, such as a freshly seeded one, every
existing route and command answers after the upgrade exactly as it did
before, apart from added fields, and a session of orders, cancellations,
results, suspensions, invoices and payments plays out as it does today. The
account's key is its owner's key and may do everything. There is one planned
difference: issuing an invoice now queues an email (0008), so the outbox
gains rows it did not have.

Customers still see nothing about jobs, GPUs, instances or cost. The new
routes of `docs/api/team.md` follow the same rule.

## Consequences

`owner_email` can change without anyone calling an account route, because a
role can begin or end on a date (0007).

Anything that used to read the owner's address in order to write to somebody
must now say whom it means. 0008 lists them.

The database can be taken back with `plentiful db downgrade` as long as every
account still has exactly one member, who has been its owner from the start,
and exactly one key. That is what a seeded database looks like after the
upgrade. Production will not look like that and we do not expect to take it
back.
