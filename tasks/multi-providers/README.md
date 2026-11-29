# Multi-providers

Extend an AWS-only GPU control plane to AWS, Baseten and Fireworks while preserving interfaces and repairing synthetic historical data.

- `instruction.md`: the agent's assignment.
- `environment/app/`: starting app, public regression tests and authoritative requirements.
- `environment/app-data-snapshot/`: synthetic database and supporting records.
- `tests/`: hidden verifier, pristine fixtures and expected legacy outputs.
- `solution/`: reference implementation patch and `solve.sh`.

The Docker image copies the snapshot into `/app/var` and keeps a pristine archive
at `/opt/plentiful/app-data-snapshot.tar.gz`. The documents describe a fictional
production setting; the snapshot contains authored task data.

Run from the repository root with Docker running:

```bash
uv run harbor run -p tasks/multi-providers -a oracle
uv run harbor run -p tasks/multi-providers -a nop
```

Expected controls: oracle reward 1, nop reward 0. A model attempt earns 1 only
when every hidden test passes. Neither the hidden tests nor the reference patch
are in the agent image. The verifier runs against private copies of pristine data.

See the root [README](../../README.md) for model runs and
[evaluation notes](../../docs/evaluation.md) for historical results and version caveats.
