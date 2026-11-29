# Evaluation evidence

## Selected historical runs

All nine model attempts used Claude Code 2.1.329 and the model identifier
`claude-sonnet-5-5` through a private model gateway. Each selected job requested
three attempts. Rewards require every hidden test to pass.

| Task | Source model job | Fully passing attempts | Hidden tests per attempt |
| --- | --- | --- | --- |
| Multi-providers | `plentiful-multi-providers-model-v3` | 0 / 3 | 458 |
| Multi-currencies | `multi-currencies-hard-v5-model` | 1 / 3 | 505 |
| Multi-users | `multi-users-v3-model` | 2 / 3 | 716 |

The combined observed result is 3/9 (33.3%). This is a descriptive count across
three different tasks, not a reliable estimate of future model performance. The
selected Multi-currencies job is the v5 run; earlier candidate versions are excluded.

The manifest lists every trial, job label, recorded task checksum, lock
digest, reward, test summary, trajectory counts and hashes of committed evidence.
Task/trial names and path labels are normalized to `multi-providers`, `multi-currencies` and
`multi-users`. Recorded trial UUIDs and task hashes preserve linkage to the original runs.

## Version boundaries

The pre-extraction task checksums were compared with saved trial results:

- **Multi-currencies:** the selected model and control checksums match the source task.
- **Multi-providers:** the saved final oracle/nop controls match the source task. The model
  job has a different checksum. Its 0/3 result belongs to that historical version.
- **Multi-users:** model, saved control and current source checksums differ. Its 2/3
  result belongs to the historical model version; the old controls do not validate
  today's package.

The extracted packages also change directory/task names, snapshot filenames,
documentation and model endpoint configuration. Historical model runs have not
been rerun on the extracted packages. The manifest preserves these boundaries
instead of silently assigning historical results to a new task hash.

The saved oracle/nop controls are historical too. Oracle and nop have not been
rerun on the extracted packages, so the saved results make no claim that today's
starting apps, reference patches, snapshots and verifiers were graded together.
`scripts/validate.py` checks only that each package loads and its reference patch
applies. Current packages also include deterministic reservation tests and sorted
reconciliation notice examples that postdate every saved run.

## How steps are counted

`trajectory_records` is the length of the exported `agent/trajectory.json` `steps`
array. `agent_records` counts entries with `source == "agent"`; the remaining
records can include user instructions and continuation messages. `tool_calls`
counts calls attached to these records. These are different quantities.

The main trajectories contain 165–286 total records; every attempt also exceeds
100 agent records. Native Claude session directories and separate subagent logs
are excluded, so these counts are not a complete census of delegated work. A
long recorded run also does not prove a minimum solution length.

## Failure walkthroughs

These examples report observed verifier failures. Trajectories and agent patches
are included for inspecting implementation decisions; the examples do not claim
to identify the first causal mistake in each run.

### Multi-providers: placement, retries and compatibility

Trial [`multi-providers__4u8YffK`](../evaluations/multi-providers/model/multi-providers__4u8YffK/)
passed 452/458 checks. Its report includes retry paths where fetching the evaluation
returned HTTP 400 because a money conversion received float `0.0`. Other failures
concern provider/region selection and site health.

The frozen finance flow also reported changed budget-alert IDs. That is a separate
compatibility failure in this historical verifier; it should not be treated as
the sole evidence for provider-migration difficulty. Read the complete
[`ctrf.json`](../evaluations/multi-providers/model/multi-providers__4u8YffK/verifier/ctrf.json)
and [agent patch](../evaluations/multi-providers/model/multi-providers__4u8YffK/verifier/agent.patch).

### Multi-users: totals correct, attribution wrong

Trial [`multi-users__HtbwBWE`](../evaluations/multi-users/model/multi-users__HtbwBWE/)
passed 713/716 checks. The three failures are seeded-history member-spend reports
for different months. Counts and charges match, but the member field is
`operator` instead of each account owner's email.

This shows why checking financial totals alone is insufficient after a migration
from one person to many: the money and attribution must agree. The exact expected
and actual rows are in
[`ctrf.json`](../evaluations/multi-users/model/multi-users__HtbwBWE/verifier/ctrf.json).

### Multi-currencies: a narrow interface miss after a broad implementation

Trial [`multi-currencies__xcRqo53`](../evaluations/multi-currencies/model/multi-currencies__xcRqo53/)
passed 504/505 checks. Updating an FX rate for unsupported currency `CHF` returned
HTTP 400 where the API contract requires 404. See
[`ctrf.json`](../evaluations/multi-currencies/model/multi-currencies__xcRqo53/verifier/ctrf.json).

This is a narrow contract failure, and the binary reward makes it count as a
failed attempt. Its 286-record trajectory supports an observed long run; the
single failed assertion by itself says little about the breadth of the remaining
implementation. The other failed Multi-currencies attempt passed 492/505 checks, and the
third passed all 505.

## Evidence handling

Each historical job includes its configuration and result. Each trial includes
its result/config/lock, verifier report, reward, captured patch and test output.
Model trials also include the exported trajectory. Raw agent session directories,
plugin state, duplicated transcripts and scratch artifacts are excluded.

Local source-checkout prefixes are replaced with `<source-repository>`, and the
historical gateway URL in the manifest with `<model-gateway>`. Evidence
is checked for the source `.env` credentials and common provider-token formats;
any replacements are recorded in `evaluations/redactions.json`. Synthetic
application keys inside task fixtures remain part of the authored scenario.

No new model trials or oracle/nop controls were run during extraction. The recorded historical model alias and
gateway settings remain evidence, while runnable task configs use the standard
Anthropic endpoint.
