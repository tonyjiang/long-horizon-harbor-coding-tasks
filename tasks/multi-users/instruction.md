# AgentGym supports multiple users per account

AgentGym runs agent evaluations for AI labs. The control plane in `/app` was built on the idea that a customer is one person: an account has one `owner_email` and one API key, and everything that needs to write to the customer, bill them or say who did something reaches for those two.

The customers stopped being one person a while ago. Their contracts have always spoken of authorised users with roles; the software never caught up, and since November ops have been faking teams by hand inside the one-owner schema: overwriting the owner address, packing several addresses into it, opening extra accounts so that a second team could have a key, rotating keys in SQL, retyping invoices.

Your job has two halves:

1. Give accounts members, roles and keys, make everything that used to mean "the owner" or "the account's key" mean the right people and keys, and bill the seats they hold.
2. Migrate production, so that every account has its true team, the accounts that were opened by hand are folded back into the customers they belong to, and the history says who actually did what.

## What is where

The app is in `/app`; `README.md` and `docs/ARCHITECTURE.md` describe it as it stands today. `/app/var` is a copy of production as of 2026-03-01, with the evidence ops and legal collected for this migration beside the database, and `/opt/plentiful/app-data-snapshot.tar.gz` is a pristine archive of the same for when you want to start over. The app's clock is pinned by the file `var/now`, so "now" stays 2026-03-01 until someone rewrites that file. `python -m plentiful.seed --var-dir DIR` builds a clean demo history, one owner per account, for development. There is no network; everything you need is installed.

## Where the requirements are

In the repository, written by the people who decided them:

- `docs/contracts/` holds the Customer Terms and the two Addenda that changed them; Addendum 2 puts a price on seats.
- `docs/decisions/` holds the decision records, numbered in the order they were made, 0015 to 0019 on seats, keys and people among them.
- `docs/api/` describes the new and changed customer routes, admin routes, commands and export files.
- `docs/identity/` and `docs/ops/` describe the evidence files in the var directory.

These documents are authoritative, and so are the signed Order Forms in `var/contracts/`. Read all of them. A later decision record overrides an earlier one where they disagree, an Addendum overrides the Terms, and the later Addendum the earlier. Where they are silent, what the app does today is the precedent.

## Hard constraints

- The existing API and CLI are frozen: every existing route and command keeps working, with every field and column it has today, under the same name.
- A key that worked before the upgrade works after it, with the exceptions the decision records name.
- Nothing a customer was actually sent changes: not an email in the outbox, not an issued invoice.
- Schema and data changes ship as new migration files after the last existing one, applied by `plentiful db upgrade`, with a `plentiful db downgrade` that works on a freshly seeded database.
- `python -m plentiful.seed` must still build the same clean history.

## How this is graded

The grader works on fresh var directories of two kinds: a freshly seeded one, and a copy of production exactly as `/app/var` is now, evidence included. On each it runs `plentiful db upgrade` and then drives the app from outside: the API through `plentiful.api.create_app()`, the `plentiful` command, and the clock file. It checks the frozen surface, the behaviour of members, roles, keys, notices, limits and seats and of everything customers' systems are sent, and the production history account by account, evaluation by evaluation and month by month, moving the clock forward where a month has to end. Whatever you do to `/app/var` itself is not graded. The app's own test suite is yours to keep green and extend; the grader does not run it.
