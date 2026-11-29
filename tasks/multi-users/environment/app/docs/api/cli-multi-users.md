# The `plentiful` command: teams

New commands and one new importer and report, added with members, roles and
keys. Like the existing commands they take `--format`, and with `--format
json` they print the same objects the API returns for the same thing
(`docs/api/team.md`). A command that the API would refuse fails with a
non-zero exit status and the reason on standard error, changing nothing.

## Members

```
plentiful member list ACCOUNT_ID [--all]
plentiful member add ACCOUNT_ID EMAIL --role ROLE [--name NAME] [--limit USD]
plentiful member set-role ACCOUNT_ID MEMBER_ID ROLE
plentiful member set-limit ACCOUNT_ID MEMBER_ID USD|none
plentiful member remove ACCOUNT_ID MEMBER_ID
plentiful account transfer ACCOUNT_ID MEMBER_ID
plentiful account set-cap ACCOUNT_ID USD|none
```

`member list` prints active members, and with `--all` inactive ones too.
The others do what the admin routes of the same purpose do
(`docs/api/admin-multi-users.md`) and print the member, or for the two `account`
commands the account as `plentiful account list` prints one.

## Keys

```
plentiful key list ACCOUNT_ID
plentiful key issue ACCOUNT_ID MEMBER_ID [--expires TIMESTAMP]
plentiful key revoke ACCOUNT_ID KEY_ID
```

`key issue` prints the key object with `api_key`, the only time the key is
shown.

## Existing commands

`plentiful account create` and `plentiful account list` are as decision 0006
describes. `plentiful credit grant` takes `--requested-by ADDRESS`.
`plentiful evaluation submit` and `plentiful evaluation cancel` act as an
operator (decision 0009).

## Importing members

```
plentiful import members FILE [--dry-run]
```

A CSV with the header `account_id,email,name,role,monthly_limit_usd`, for
loading a team in one go. Each row is one person on one account. `name` and
`monthly_limit_usd` may be empty. A row for somebody who is not an active
member of that account adds them in that role from now, as `POST /members`
would. A row for an active member moves them to that role from now if it
differs from the one they hold, and sets their name and limit to the row's,
an empty limit meaning none. `role` may not be `owner`, and a row may not
change the owner's role.

It behaves as the other importers do. The file is all or nothing: every row
is checked, and if any is wrong nothing is imported, each problem is
reported with its line number, and the command fails. `--dry-run` checks and
imports nothing. A successful import emits `import.completed`.

## The `member_spend` report

```
plentiful report run member_spend -p start=2026-01-01 -p end=2026-02-01
```

Who ordered what was delivered. `start` and `end` are dates, with the same
defaults and meaning as on `job_outcomes`: the report covers shards that
finished on or after `start` and before `end`. One row per account and
ordering member with charges in that period, with the columns `account`
(the account's name), `member` (the canonical address of the member who
ordered the evaluations, or `operator`), `evaluations` (how many evaluations
those charges are for), `trials` (trials charged) and `charge_usd`. Rows are
sorted by account name, then member. The totals row sums the last three
columns. It is listed by `plentiful report list` like the others.

## Events

The changes above are recorded in the event log like other state changes,
under the names `member.added`, `member.role_changed`, `member.removed`,
`account.transferred`, `key.issued` and `key.revoked`, each with at least
`account_id` and `member_id` in its payload.
