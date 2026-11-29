# AgentGym is outgrowing AWS

AgentGym runs agent evaluations for AI labs. Customers pay per completed trial; AgentGym pays for the GPU time behind those trials. The control plane in `/app` was written by people who never imagined a GPU provider other than AWS. Business is good, AWS ran short of GPUs for us in January, and we signed with **Baseten** and **Fireworks** for dedicated capacity.

Your job has two halves:

1. Make the control plane run on all three providers.
2. Migrate production. Since 5 January, ops have been placing jobs on Baseten and Fireworks **by hand** and squeezing them into the AWS-shaped database however they could. The migration has to put that history right.

## What is where

The app is in `/app`; `README.md` and `docs/ARCHITECTURE.md` explain it as it stands today. `/app/var` is a copy of production as of 2026-03-01, and `/opt/plentiful/app-data-snapshot.tar.gz` is a pristine archive of the same, for when you want to start over. The app's clock is pinned by the file `var/now`, so "now" stays 2026-03-01 until someone rewrites that file. `python -m plentiful.seed --var-dir DIR` builds a clean, all-AWS demo history for development. There is no network; everything you need is installed.

The provider clients are already written and tested in `plentiful/providers/`: `aws.py`, `baseten.py`, `fireworks.py`. Nothing calls the last two yet. Each keeps its provider's fleet in a JSON file in the var directory, and `get_client()` in each module finds it.

## Where the requirements are

They are in the repository, where the people who made the decisions wrote them down:

- `docs/providers/` holds the two contracts and the price sheets that go with them.
- `docs/decisions/` holds the decision records, numbered in the order they were made.
- `docs/api/` describes the new admin routes.

Those documents are authoritative. Read all of them: a later decision record overrides an earlier one where the two disagree. Where they are silent, what the app does for AWS today is the precedent.

## Hard constraints

- Do not edit the three provider clients. The grader replaces them with the originals before it runs.
- The existing API and CLI are frozen: every existing route and command keeps working, with every field and column it has today, under the same name.
- Customers notice nothing.
- Schema and data changes ship as new migration files after the last existing one, applied by `plentiful db upgrade`, with a `plentiful db downgrade` that works on a database where every job ran on AWS.
- `python -m plentiful.seed` must still build the same clean history.

## How this is graded

The grader restores the three provider clients and then works on fresh var directories of two kinds: a freshly seeded one, and a copy of production exactly as `/app/var` is now. On each it runs `plentiful db upgrade` and drives the app from outside: the API through `plentiful.api.create_app()`, the `plentiful` command, the providers' state files, and the clock file. It checks the frozen surface, the behaviour of all three providers once they have quota and prices, and the production history job by job. Whatever you do to `/app/var` itself is not graded. The app's own test suite is yours to keep green and extend; the grader does not run it.
