# Evaluation records

| Task | Model attempts | Controls |
| --- | --- | --- |
| Multi-providers | [Three attempts](multi-providers/model/) | [Oracle](multi-providers/oracle/) · [Nop](multi-providers/nop/) |
| Multi-currencies | [Three attempts](multi-currencies/model/) | [Oracle](multi-currencies/oracle/) · [Nop](multi-currencies/nop/) |
| Multi-users | [Three attempts](multi-users/model/) | [Oracle](multi-users/oracle/) · [Nop](multi-users/nop/) |

[The manifest](manifest.json) records trial summaries, version checksums, extraction
changes and file hashes. [Redactions](redactions.json) records sanitized local paths
and any credential replacements.

Read the [evaluation walkthrough](../docs/evaluation.md) for version caveats, step
counts and concrete failures. Use the root [run commands](../README.md#run-locally)
for new trials. Saved configurations retain the original paths and model settings
as historical evidence.
