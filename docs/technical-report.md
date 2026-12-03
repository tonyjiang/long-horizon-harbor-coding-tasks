# Technical Report for Creating Harbor Tasks

## Define the capability you are targeting

> What sub-domain of software engineering did you target? What led you to choose this sub-domain?

The sub-domain I picked is refactoring & enhancement of a legacy codebase. The main reasons behind my choice are:

1. To make long-horizon tasks, I designed a codebase that has several simplistic assumptions, which will cause realistic problems when the business grows and the code needs to be generalized. A large number of files must be modified to accommodate new business needs. For example, the codebase has been exclusively using AWS infrastructure and needs to add Baseten and Fireworks. But AWS is assumed everywhere!
2. Compared to other subdomains, such as library upgrade and feature implementation, this design's scope can be much bigger: schema changes, database migrations, and API change with backward compatibility. This allows us to meet the requirement of making long-horizon tasks.
3. The major steps of the tasks - schema changes, database migrations, and API changes - are all realistic and common in software engineering. Practicality is important, or at least desirable, for tasks.

## Defend the headroom of your submission

> What failure modes did you identify? What, specifically, in your trajectories lead you to this conclusion?

For my tasks, 3 of 9 trials passed (growth 0/3, teams 2/3, abroad 1/3). Every trial ran between 165 and 286 steps.

Here are the failure modes I have identified:

1. Incomplete implementation - the agent reads the requirements, but fails to implement all necessary changes consistently over a large scope.
2. Local fixes that break other components.
3. Self-check does not catch failures.
4. My explanation of the above failures is this could be primarily due to context rot. All faulty code was written after context grows above 240K; it gets worse after 300k (this information is from trajectories). This is what makes long-horizon tasks valuable because it adds extra stress to the agent. Self-check is worth highlighting: because it is done after implementation, the context has grown to over 300k. That's why self-check often can't achieve its goal. In contrast, in my first attempt, tasks with only 50+ steps all passed easily.

## State how you will scale to 1000 tasks

> While maintaining production quality. What data sources will you leverage? How will you augment this data? What does your QA loop look like?

For a large, coherent set of 1000 tasks, I would leverage open-source codebases that have both backend and frontend code (this is not strictly necessary, but it helps in making long-horizon tasks). We can pick ten high-quality projects - examples include Airflow, Flyte, Grafana, Prometheus, OpenSearch, KubeFlow, and MLFlow. We use their early checkouts - say from 2023 or earlier. This way our starting point is organic data (not AI generated). Then, based on bug reports, feature requests, and library upgrades, we can create a challenging long-horizon task for each codebase.

This step can be automated as well using Stack V3. We can programmatically read the metadata of codebases for any selection criteria and pick a commit in 2023, then check out the code at that commit. This way we can easily select any number of codebases with substantial backend and frontend. But their quality won't be as good as the handpicked ones.

Next, I will augment the original data by generating more than 1000 synthetic codebases using the following methods:

1. Rewrite the backend code in 10 different programming languages (Python, TypeScript, Rust, etc.).
2. For each language, rewrite the backend using different frameworks. Here are some Python examples:
   1. For the API, we can have at least 8 choices: http.server, FastAPI, Flask, Django, Tornado, and aiohttp.
   2. For the ORM, at least 8 choices: SQLAlchemy, Tortoise ORM, Piccolo, Prisma, PyPika (a query builder), Peewee, PonyORM, and raw SQL.
   3. Pydantic vs dataclass.

   Ecosystems for other languages are not as rich as Python's, but we can easily 5x the number of codebases in this step. By the way, it's OK for Python to be over-represented since that's just a reflection of reality.

3. For the frontend, we can rewrite the codebases using at least these 6 frameworks: React, Vue, Angular, Svelte, Preact, and SolidJS.
4. For data diversity, I would use multiple models for code rewriting. Most open-weight models with 100B parameters should be good enough.

These steps can be placed into a unified template so that the process is automated. Now we can potentially have 10 \* 10 \* 5 \* 6 = 3,000 synthetic codebases. We can make a task similar to the original task for each codebase.

We want a design whose size (3000) is larger than the target (1000) since some cases might not pan out successfully. We also might change the design itself. For example, the selection of original codebases and the design of tasks are labor-intensive. If necessary, we can start with only 5 codebases. Or we might decide to cut two programming languages. We will have the wiggleroom.

The QA loop for tasks should be programmatic. These filtering steps are done once per task:

1. Environment screening. Did all the tests pass? Code compiled? Can the web server be started? If not, we discard the task.
2. Keep the task only if no-op run and oracle run work as expected.

Now we can run trials and inspect results - all programmatically:

1. Run 3 trials per task - using 3 different coding agents.
2. Discard tasks with 3 passes since there is no headroom.
3. Discard tasks with any trial under 100 steps, pass or failure.
4. Review trajectories using LLM. Among other things, for each failure, determine if the cause was real coding difficulty or task setup issue. Discard the task if it's the latter.

Finally, we should spot check some tasks by hand, for example those with substantial differences in trial outcomes. In the end, it's likely we will have more than 1000 high-quality tasks. This is also helpful in developing a good intuition around synthetic data and Harbor tasks.
