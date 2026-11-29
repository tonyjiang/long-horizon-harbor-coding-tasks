# Task design

## A story of growing pains

AgentGym is a fictional startup that runs evaluation workloads for companies
training language models. Its original application makes three convenient
assumptions: every GPU comes from AWS, every amount is in dollars and every account
has one person with one API key. Each task asks an agent to generalize one of those
assumptions while preserving the existing system's behavior.

The starting applications were authored for these tasks. They are working legacy
systems with API routes, CLI commands, migrations, regression tests and operational
documents. The data snapshots are synthetic, including the inconsistencies the
agent must repair.

## What makes the work long horizon

The feature request is only the entry point. A change must stay consistent across
several dependent parts of the application:

| Task | Dependency chain | Requirement sources inside the app |
| --- | --- | --- |
| Multi-providers | Provider choice → capacity → placement → loss/retry → costs → budgets and journals | `docs/providers/`, `docs/contracts/`, `docs/decisions/` and `docs/api/` |
| Multi-currencies | Account currency → effective prices → charges/credit → invoices → receipts → carrying values and closes | `docs/pricing/`, `docs/finance/`, `docs/contracts/`, `docs/decisions/` and `docs/api/` |
| Multi-users | Identity → membership/key → actor and seat history → access and usage → merged accounts and finance | `docs/identity/`, `docs/ops/`, `docs/contracts/`, `docs/decisions/` and `docs/api/` |

The agent also has to preserve existing interfaces, handle old and new states,
upgrade existing databases, respect a pinned application clock and reconcile
records that do not all agree. Historical sent records and mutable drafts have
different rules. A local fix can leave a downstream report, retry path or export
incorrect.

Requirements live in contracts, API pages and dated decisions, with later decisions
superseding earlier ones. The instructions tell the agent where to look. This
tests whether it can carry requirements through a codebase over a sustained run.
It does not rely on a secret requirement revealed only by the verifier.

## Verification choices

The agent can run the starting app's existing regression tests. The hidden verifier
adds feature-specific API/CLI checks, migration and rollback checks, structured
output checks, historical-data checks and frozen legacy behavior checks.

Fixtures include pristine seed and app-data snapshot archives. Tests work on
private temporary copies, so editing the agent's working database cannot substitute
for implementing the migration. Multi-providers restores the authored provider clients
before grading. Each task's Docker build context excludes the hidden verifier and
reference patch.

Rewards are binary: every hidden check must pass for reward 1. An oracle run applies
the reference patch and runs the same verifier. A nop run grades the
unchanged starting application. The collection includes both controls and all
three model attempts from each selected historical job.

## What the trials establish

The exported trajectories show sustained work across hundreds of records, and
the test reports show which contracts remained broken at the end. They support a
claim about the observed runs, rather than a claim that every agent necessarily
needs that many steps.

The selected jobs have different success rates. Multi-users passed in two of three
attempts; Multi-providers passed in none. Several failures missed only a few assertions.
The [evaluation walkthrough](evaluation.md) makes those differences visible and
distinguishes narrow interface failures from broader consistency failures.

The original workspace contains earlier iterations and experimental runs. This
repository keeps the selected task packages and evidence needed to review them.
It does not present the selected jobs as an exhaustive record of every experiment.
