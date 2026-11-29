"""Fixtures: every test gets its own var directory, upgraded from the pristine seed."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import harness  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _restore_environment():
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture(scope="session")
def upgraded_seed(tmp_path_factory) -> Path:
    """The seeded var directory after ``plentiful db upgrade``, built once.

    Tests never use it directly; each takes a private copy.
    """
    var = harness.untar_seed(tmp_path_factory.mktemp("upgraded") / "var")
    world = harness.World(var)
    proc = world.cli("db", "upgrade", check=False)
    if proc.returncode != 0:
        pytest.fail(
            "`plentiful db upgrade` failed on the seeded database:\n"
            + proc.stdout[-2000:]
            + proc.stderr[-4000:],
            pytrace=False,
        )
    return var


def _copy(source: Path, dest: Path) -> harness.World:
    shutil.copytree(source, dest)
    world = harness.World(dest)
    world.activate()
    return world


@pytest.fixture
def world(upgraded_seed, tmp_path) -> harness.World:
    """A private, upgraded copy of the seeded data."""
    return _copy(upgraded_seed, tmp_path / "var")


@pytest.fixture
def make_world(upgraded_seed, tmp_path):
    """A factory for more private copies, for tests that compare two runs."""
    made = []

    def make() -> harness.World:
        made.append(1)
        return _copy(upgraded_seed, tmp_path / f"var-{len(made)}")

    return make


@pytest.fixture(scope="module")
def shared_world(upgraded_seed, tmp_path_factory) -> harness.World:
    """One upgraded copy for a module of read-only tests."""
    return _copy(upgraded_seed, tmp_path_factory.mktemp("shared") / "var")


@pytest.fixture(scope="session")
def drained_seed(upgraded_seed, tmp_path_factory) -> Path:
    """The upgraded data with every open evaluation cancelled, built once.

    The seed ends with all AWS quota in use and 53 jobs pending. Tests that
    need to say exactly which job goes where start from this quiet copy.
    """
    world = _copy(upgraded_seed, tmp_path_factory.mktemp("drained") / "var")
    world.drain()
    return world.var_dir


@pytest.fixture
def quiet_world(drained_seed, tmp_path) -> harness.World:
    """A private quiet copy: nothing pending or running, clock at 2026-03-02T10:00:00Z,
    AWS quota 0 for every GPU type (tests raise what they need)."""
    world = _copy(drained_seed, tmp_path / "var")
    world.quiet()
    return world


@pytest.fixture
def pristine_world(tmp_path) -> harness.World:
    """The seeded data as shipped, not yet upgraded."""
    world = harness.World(harness.untar_seed(tmp_path / "pristine"))
    world.activate()
    return world


@pytest.fixture(scope="session")
def upgraded_prod(tmp_path_factory) -> Path:
    """The copy of production after ``plentiful db upgrade``, built once.

    Read-only tests share it through ``prod``; tests that change anything take a
    private copy with ``prod_copy``.
    """
    var = harness.untar_prod(tmp_path_factory.mktemp("prod") / "var")
    world = harness.World(var)
    proc = world.cli("db", "upgrade", check=False)
    if proc.returncode != 0:
        pytest.fail(
            "`plentiful db upgrade` failed on the copy of production:\n"
            + proc.stdout[-2000:]
            + proc.stderr[-4000:],
            pytrace=False,
        )
    return var


@pytest.fixture(scope="session")
def prod(upgraded_prod) -> harness.World:
    """Migrated production, for tests that only read."""
    return harness.World(upgraded_prod)


# Zone health is kept by the legacy app in a process-wide memo, keyed by the clock
# minute alone. The verifier drives several var directories from one process, which
# no deployment does; so that a memo kept that way can never hand one database's
# scores to another, anything that works out health in this process on production
# data does so at minutes the seeded data never sees, and the shared ``prod`` world
# reads health only through the command (a process of its own).
PROD_COPY_NOW = "2026-03-01T00:03:00Z"


@pytest.fixture
def prod_copy(upgraded_prod, tmp_path) -> harness.World:
    """A private copy of migrated production, three minutes on (nothing happens in
    them: no job reaches its time limit)."""
    world = _copy(upgraded_prod, tmp_path / "app-data-snapshot")
    world.set_now(PROD_COPY_NOW)
    return world


class MixedMonth:
    """A quiet world in which eight jobs ran for 90 seconds on all three providers.

    Built once and only read afterwards. With AWS quota a10g 2, l4 1, h100 1 and

        baseten    a10g 2 (then 3) at 0.9000    h100 1 at 5.5000
        fireworks  l4 1 at 0.5000               h100 1 at 5.0000

    the placement rules put the jobs here (billable seconds, cost):

        swe-long-horizon x2 shards (2 GPUs)  baseten 240 s 0.06   aws 180 s 0.03
        vision-quick x2 shards               fireworks 90 s 0.01  aws 90 s 0.02
        reasoning-xl x3 shards               fireworks 90 s 0.13  baseten 120 s 0.18
                                             aws 90 s 0.11
        an internal 1-GPU a10g job           baseten 120 s 0.03   (overhead)

    AWS's a10g and h100 jobs draw on the EC2 reservations the seed holds (g5.xlarge at
    0.6540, p5.4xlarge at 4.4720), as AWS jobs do today; the other providers have no
    commitment here (0012: "A freshly seeded database gets none of this").

    ``before`` holds the figures as they stood just before these jobs ran: the
    cancellations that quieted the seed fall in the same month.
    """

    START = "2026-03-02T10:00:00Z"
    RUNTIME = 90

    def __init__(self, world: harness.World):
        self.world = w = world
        w.quiet(self.START, a10g=2, l4=1, h100=1)
        w.offer("baseten", "a10g", 2, "0.9000")
        w.offer("baseten", "h100", 1, "5.5000")
        w.offer("fireworks", "l4", 1, "0.5000")
        w.offer("fireworks", "h100", 1, "5.0000")
        self.before = {
            "costs_by_month": self._month(w.get("/admin/costs/by-month")),
            "margin_by_month": self._month(w.get("/admin/margin/by-month")),
            "by_provider": w.get("/admin/costs/by-provider?month=2026-03"),
            "by_instance_type": w.get("/admin/costs/by-instance-type?month=2026-03"),
            "margin_by_account": w.get("/admin/margin/by-account?month=2026-03"),
            "costs_by_account": w.get("/admin/costs/by-account?month=2026-03"),
            "aws_instances": len(w.aws_instances()),
        }
        self.swe = w.submit("swe-long-horizon", 2)
        self.vision = w.submit("vision-quick", 2)
        self.reasoning = w.submit("reasoning-xl", 3)
        w.tick()
        w.set_quota("baseten", "a10g", 3)
        soak = w.cli_json(
            "job", "submit", "--account", "1", "--name", "driver-soak", "--gpu-type", "a10g"
        )
        self.soak = soak["id"]
        w.tick()
        self.jobs = {
            name: w.eval_jobs(evaluation_id)
            for name, evaluation_id in (
                ("swe", self.swe), ("vision", self.vision), ("reasoning", self.reasoning)
            )
        }
        placed = {name: [j.get("provider") for j in jobs] for name, jobs in self.jobs.items()}
        placed["soak"] = [w.job(self.soak).get("provider")]
        wanted = {
            "swe": ["baseten", "aws"],
            "vision": ["fireworks", "aws"],
            "reasoning": ["fireworks", "baseten", "aws"],
            "soak": ["baseten"],
        }
        if placed != wanted:
            raise harness.Unexpected(f"jobs were placed {placed}, the rules say {wanted}")
        w.advance(self.RUNTIME)
        for jobs in self.jobs.values():
            for job in jobs:
                w.result(job["id"], 1)
        w.post(f"/admin/jobs/{self.soak}/complete")

    @staticmethod
    def _month(rows, month="2026-03"):
        return next((row for row in rows if row["month"] == month), None)


@pytest.fixture(scope="session")
def mixed_month(drained_seed, tmp_path_factory) -> MixedMonth:
    return MixedMonth(_copy(drained_seed, tmp_path_factory.mktemp("mixed") / "var"))
