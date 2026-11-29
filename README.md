# Long-horizon Harbor coding tasks

To make challenging, long-horizon coding tasks, I picked the **refactoring and enhancement** theme.
My three Harbor tasks tell a story of growing pains. **AgentGym AI**, a startup based in San Francisco, provides evaluation and RL environments for companies training LLMs. As its business expands globally, it needs more and more GPUs. It’s facing three problems - the basis for the three Harbor tasks:
- It has been exclusively using AWS infrastructure, but needs to add Baseten and Fireworks. The codebase assumes AWS everywhere!
- It needs to support currencies besides the US dollar. But again,  one currency is assumed everywhere in the codebase.
- It has always treated each customer as one user: one email and one API key per account. Now customers are teams, with members, roles, their own keys and paid seats. And again, the whole codebase assumes one user per customer!

| Task | The growing pain | What the agent must keep consistent |
| --- | --- | --- |
| [Multi-providers](tasks/multi-providers/) | AWS is assumed everywhere. Add Baseten and Fireworks. | Placement, retries, quotas, costs, budgets, reconciliation and historical records |
| [Multi-currencies](tasks/multi-currencies/) | Every amount is assumed to be in US dollars. Add EUR and GBP billing while keeping the books in USD. | Prices, credit, receipts, settlement, corrections, FX and durable month-end closes |
| [Multi-users](tasks/multi-users/) | Each customer gets one email and one API key. Support teams with members, roles, their own keys and paid seats. | Identity, roles, keys, seats, attribution, account merges and billing |

These changes reach deep into the app. Adding a provider affects placement, retries
and cost reports. Adding a paid seat affects invoices, discount tiers and journals.
The agent has to carry each change through the codebase, migrate existing data,
and keep the old interfaces working. That's where the long horizon comes from.

If your plan starts with "just add a column," billing is about to ruin your afternoon.

## Why I built the app from scratch

I created a new codebase for these tasks, with coding agents helping write it.
That gave me room to reshape the architecture, introduce realistic inconsistencies
in the data, and adapt the tasks as I learned from trials. During the early
iterations, my coding agent also had useful context from helping build the app.

I then built the Harbor pieces around it: instructions, synthetic app-data
snapshots, reference solutions and hidden verifiers. Each task ships its own
starting version of the app, so you can run any of the three independently.

AgentGym's control plane is called **Plentiful** internally, which is why the
Python package, CLI and paths in each task are named `plentiful`.

The customers, provider clients and snapshots are all synthetic. You don't need a
cloud account or real customer data. Inside the app, contracts and operational
documents describe the fictional production setting the agent has to work with.

## Start here

- [Task design](docs/task-design.md) explains how the dependencies create a long horizon.
- [Evaluation](docs/evaluation.md) walks through results, caveats and actual failures.
- `tasks/<task>/README.md` summarizes the task and how to run its controls.
- `tasks/<task>/environment/app/` contains the starting code and existing tests.
- `tasks/<task>/instruction.md` is the assignment the agent receives.
- `tasks/<task>/tests/` and `solution/` contain the hidden verifier and answer key.

## How the trials went

The nine saved attempts used Claude Code 2.1.329 and the model identifier
`claude-sonnet-5-5` through a private model gateway. These runs cover
historical task versions; I haven't rerun the model trials against this packaged
repository.

| Task | Fully passing attempts | Trajectory records per attempt |
| --- | --- | --- |
| Multi-providers | 0 / 3 | 177–273 |
| Multi-currencies | 1 / 3 | 187–286 |
| Multi-users | 2 / 3 | 165–247 |

The table counts every record in each exported main trajectory. Every attempt also
has more than 100 records from the agent itself. These are observed run lengths;
I haven't established the minimum number of steps needed to solve each task.
Nine attempts are a small sample, and the success rates vary quite a bit. The
[evaluation notes](docs/evaluation.md) explain the counting method, version
boundaries and failures behind these numbers.

Each task also has a saved historical oracle and nop run. The reference solutions
(oracle) passed 458/458 checks for `multi-providers`, 505/505 for `multi-currencies`
and 716/716 for `multi-users`. The unchanged starting apps (nop) all received
reward 0. Like the model trials, these cover historical task versions and haven't
been rerun against this packaged repository. The reports are in
[`evaluations/`](evaluations/).

## Run locally

You'll need [uv](https://docs.astral.sh/uv/), Python 3.12, Git and Docker with Linux
containers. Each task requests 2 CPUs and 4 GiB RAM, so run one trial at a time if
Docker has limited resources. The first image build downloads the pinned app
dependencies and Claude Code. Grading uses the tools already installed in the image.

```bash
uv sync --locked

# Check packaging, reference patches and the bundled evidence inventory.
uv run python scripts/validate.py

# Apply the reference solution and grade it. No model key required.
uv run harbor run -p tasks/multi-providers -a oracle

# Grade the unchanged starting app. Expected reward: 0.
uv run harbor run -p tasks/multi-providers -a nop
```

Swap `multi-providers` for `multi-currencies` or `multi-users` to try another task.
To run all three reference solutions:

```bash
uv run harbor run -p tasks -a oracle -n 1
```

For a coding-agent run, export an Anthropic API key and choose a model available
to your account. These runs incur API usage. The historical gateway used the alias
shown above; check your own account for a model you can actually call.

```bash
export ANTHROPIC_API_KEY='your-api-key'
export HARBOR_MODEL='your-available-model-id'
uv run harbor run -p tasks/multi-providers -a claude-code \
  -m "$HARBOR_MODEL" --agent-kwarg version=2.1.329 -k 3 -n 1
```

To keep those two variables in a file instead, copy `.env.example` to `.env`
(which Git ignores), fill it in, and run `set -a; source .env; set +a`.

The task configs allow `api.anthropic.com` during agent execution, so you can run
them without that gateway. For another endpoint, update `allowed_hosts`
and the Anthropic base URL settings in `task.toml`. Harbor puts new run output in
`jobs/`, which Git ignores. The saved evidence lives in `evaluations/`.

## Repository layout

```text
tasks/{multi-providers,multi-currencies,multi-users}/
  environment/
    app/                     # Starting application, public tests and requirements docs
    app-data-snapshot/       # Synthetic database and supporting evidence
    Dockerfile
  README.md                  # Task summary and control commands
  instruction.md
  task.toml
  tests/                     # Hidden verifier and pristine fixtures
  solution/                  # Reference patch and solve.sh
docs/                        # Design rationale and evaluation walkthrough
evaluations/                 # Curated historical trials and controls
scripts/validate.py          # Package and evidence integrity checks
```

Docker builds the agent's image from `environment/`. The hidden verifier and
reference patch sit outside that directory; Harbor uploads them when it's time to
grade a run or execute the answer key. The app reads its working data from
`/app/var`. To start over, use the pristine archive at
`/opt/plentiful/app-data-snapshot.tar.gz` inside the container.

Each Dockerfile pins the app and verifier dependencies. The root Python environment
contains Harbor only. The fixture archives belong to the tasks, so keep them.
Scratch work, credentials and raw agent session directories
are left out of this repository.
