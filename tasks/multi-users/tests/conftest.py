"""Fixtures: every test gets its own var directory, upgraded from a pristine archive.

Two kinds of data, as the instruction says the grader uses:

- the freshly seeded var directory (``seed-var.tar.gz``): one owner and one key per
  account, no evidence files;
- the copy of production exactly as the image ships it (``app-data-snapshot.tar.gz``), evidence
  included.

Each is unpacked and upgraded with ``plentiful db upgrade`` once per session; tests work
on private copies (or, when they only read, on a shared one).
"""

from __future__ import annotations

import json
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


def _upgrade(var: Path, what: str) -> Path:
    world = harness.World(var)
    proc = world.cli("db", "upgrade", check=False)
    if proc.returncode != 0:
        pytest.fail(
            f"`plentiful db upgrade` failed on {what}:\n"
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


# -- seeded data ----------------------------------------------------------------


@pytest.fixture(scope="session")
def upgraded_seed(tmp_path_factory) -> Path:
    """The seeded var directory after ``plentiful db upgrade``, built once."""
    var = harness.untar_seed(tmp_path_factory.mktemp("upgraded") / "var")
    return _upgrade(var, "the seeded database")


@pytest.fixture
def world(upgraded_seed, tmp_path) -> harness.World:
    """A private, upgraded copy of the seeded data."""
    return _copy(upgraded_seed, tmp_path / "var")


@pytest.fixture(scope="module")
def shared_world(upgraded_seed, tmp_path_factory) -> harness.World:
    """One upgraded copy of the seeded data for a module of read-only tests."""
    return _copy(upgraded_seed, tmp_path_factory.mktemp("shared") / "var")


@pytest.fixture(scope="session")
def ticked_seed(upgraded_seed, tmp_path_factory) -> Path:
    """The upgraded seeded data after one scheduler tick with room for everything.

    The seed leaves 53 jobs waiting; starting them costs seconds of EC2 stand-in work,
    which every test that delivers an evaluation would otherwise pay again. Tests on
    teams of their own start from here. The seeded jobs are then running, and nothing
    in those tests depends on them."""
    world = _copy(upgraded_seed, tmp_path_factory.mktemp("ticked") / "var")
    world.make_room()
    world.tick()
    return world.var_dir


@pytest.fixture
def fresh(ticked_seed, tmp_path) -> harness.World:
    """A private copy of the ticked seeded data, for tests that build their own accounts."""
    return _copy(ticked_seed, tmp_path / "var")


@pytest.fixture
def pristine_world(tmp_path) -> harness.World:
    """The seeded data as shipped: legacy migrations only, not yet upgraded."""
    world = harness.World(harness.untar_seed(tmp_path / "pristine"))
    world.activate()
    return world


class Team:
    """A fresh account, created through the old door on seeded data, with one member in
    each role (two engineers), each holding one key issued by an operator.

    ``team.key[role]`` is the secret, ``team.member[role]`` the member object as it was
    when added, ``team.email[role]`` the canonical address. Roles: owner, billing,
    engineer, engineer2, read_only.
    """

    NAME = "Verifier Co"
    ADDRESSES = {
        "owner": "olga@verifier.example",
        "billing": "bill@verifier.example",
        "engineer": "erin@verifier.example",
        "engineer2": "emil@verifier.example",
        "read_only": "rhea@verifier.example",
    }
    FILE = "verifier-team.json"

    def __init__(self, world: harness.World, build: bool = False):
        self.world = world
        path = world.var_dir / self.FILE
        if build:
            account_id, owner_key = world.new_account(self.NAME, self.ADDRESSES["owner"])
            record = {
                "account_id": account_id,
                "key": {"owner": owner_key},
                "member": {"owner": world.owner(account_id)},
            }
            for name, address in self.ADDRESSES.items():
                if name == "owner":
                    continue
                member, key = world.join(
                    account_id, address, name.rstrip("2"), name=name.capitalize()
                )
                record["member"][name] = member
                record["key"][name] = key
            path.write_text(json.dumps(record))
        record = json.loads(path.read_text())
        self.account_id: int = record["account_id"]
        self.key: dict[str, str] = record["key"]
        self.member: dict[str, dict] = record["member"]
        self.email = dict(self.ADDRESSES)
        self.id = {name: member["id"] for name, member in self.member.items()}

    def call(self, role: str, method: str, path: str, body=None, expect=None, headers=None):
        return self.world.call(self.key[role], method, path, body, expect, headers)

    def refused(self, role: str, method: str, path: str, body, status: int, code=None):
        return self.world.refused(self.key[role], method, path, body, status, code)

    def order(self, role: str, trials: int = 40, suite: str = "vision-quick", **kwargs) -> dict:
        return self.world.order(self.key[role], suite, trials, **kwargs)


@pytest.fixture(scope="session")
def team_seed(ticked_seed, tmp_path_factory) -> Path:
    """The upgraded (and ticked) seeded data plus the verifier's own team, built once."""
    world = _copy(ticked_seed, tmp_path_factory.mktemp("team") / "var")
    try:
        Team(world, build=True)
    except AssertionError as exc:  # harness.Unexpected
        pytest.fail(
            "could not build a team of four roles through the documented admin routes"
            f" (docs/api/admin-multi-users.md):\n{exc}",
            pytrace=False,
        )
    return world.var_dir


@pytest.fixture
def team(team_seed, tmp_path) -> Team:
    """A private copy of the seeded data with the verifier's team on it."""
    return Team(_copy(team_seed, tmp_path / "var"))


@pytest.fixture(scope="module")
def shared_team(team_seed, tmp_path_factory) -> Team:
    """The same, shared by a module of tests that change nothing."""
    return Team(_copy(team_seed, tmp_path_factory.mktemp("shared-team") / "var"))


# -- production -------------------------------------------------------------------


@pytest.fixture(scope="session")
def upgraded_prod(tmp_path_factory) -> Path:
    """The copy of production after ``plentiful db upgrade``, built once.

    Read-only tests share it through ``prod``; tests that change anything take a
    private copy with ``prod_copy``.
    """
    var = harness.untar_prod(tmp_path_factory.mktemp("prod") / "var")
    return _upgrade(var, "the copy of production")


class MailReader:
    """Reads a sample of the pre-upgrade emails (``harness.outbox_sample``) with
    `plentiful outbox show`, one command per email, in a background thread from the start
    of the session, on its own copy of migrated production."""

    def __init__(self, world: harness.World, ids: list[int]):
        from concurrent.futures import ThreadPoolExecutor

        self.pool = ThreadPoolExecutor(max_workers=1)
        self.futures = [self.pool.submit(world.outbox_show, i) for i in ids]

    def emails(self) -> list[dict]:
        return [future.result() for future in self.futures]


@pytest.fixture(scope="session", autouse=True)
def mail_reader(upgraded_prod, tmp_path_factory):
    import prodtruth

    world = harness.World(tmp_path_factory.mktemp("prod-mail") / "var")
    shutil.copytree(upgraded_prod, world.var_dir)
    reader = MailReader(world, harness.outbox_sample(prodtruth.LEGACY["outbox"],
                                                    prodtruth.LEGACY["outbox_by_account"]))
    yield reader
    reader.pool.shutdown(cancel_futures=True)


@pytest.fixture(scope="session")
def prod(upgraded_prod, tmp_path_factory) -> harness.World:
    """Migrated production, for tests that only read."""
    return _copy(upgraded_prod, tmp_path_factory.mktemp("prod-shared") / "var")


@pytest.fixture
def prod_copy(upgraded_prod, tmp_path) -> harness.World:
    """A private copy of migrated production."""
    return _copy(upgraded_prod, tmp_path / "app-data-snapshot")


@pytest.fixture(scope="session")
def ticked_prod(upgraded_prod, tmp_path_factory) -> Path:
    """Migrated production after one scheduler tick with room for everything (the open
    evaluations' waiting jobs started), for tests that deliver them."""
    world = _copy(upgraded_prod, tmp_path_factory.mktemp("prod-ticked") / "var")
    world.make_room()
    world.tick()
    return world.var_dir


@pytest.fixture
def ticked_prod_copy(ticked_prod, tmp_path) -> harness.World:
    return _copy(ticked_prod, tmp_path / "app-data-snapshot")


class Keyed:
    """Migrated production in which an operator has issued one more key to every member
    who has a role in force at the upgrade (docs/api/admin-multi-users.md, "Keys").
    ``keyed.key[address]`` is that member's new secret."""

    FILE = "verifier-keys.json"

    def __init__(self, world: harness.World, build: bool = False):
        import prodtruth

        self.world = world
        path = world.var_dir / self.FILE
        if build:
            keys = {}
            for email, (account_id, _member) in sorted(prodtruth.ACTIVE.items()):
                keys[email] = world.key_for(account_id, email)
            path.write_text(json.dumps(keys))
        self.key: dict[str, str] = json.loads(path.read_text())

    def call(self, email: str, method: str, path: str, body=None, expect=None, headers=None):
        return self.world.call(self.key[email], method, path, body, expect, headers)


@pytest.fixture(scope="session")
def keyed_prod(upgraded_prod, tmp_path_factory) -> Path:
    world = _copy(upgraded_prod, tmp_path_factory.mktemp("prod-keyed") / "var")
    try:
        Keyed(world, build=True)
    except AssertionError as exc:  # harness.Unexpected
        pytest.fail(
            "could not issue a key to every member production should have after the upgrade"
            f" (decision 0014 rule 2; docs/api/admin-multi-users.md):\n{exc}",
            pytrace=False,
        )
    return world.var_dir


@pytest.fixture(scope="session")
def keyed(keyed_prod) -> Keyed:
    """Shared by tests that only read, as particular members."""
    return Keyed(harness.World(keyed_prod))


@pytest.fixture
def keyed_copy(keyed_prod, tmp_path) -> Keyed:
    """A private copy, for tests that order, cancel or otherwise change things."""
    return Keyed(_copy(keyed_prod, tmp_path / "prod-keyed"))


# -- scenarios played once (books.py) ---------------------------------------------------


@pytest.fixture(scope="session")
def march_book(ticked_seed, tmp_path_factory):
    import books
    import v2

    return v2.build(ticked_seed, tmp_path_factory.mktemp("march-book") / "var", books.march_book)


@pytest.fixture(scope="session")
def april_book(ticked_seed, tmp_path_factory):
    import books
    import v2

    return v2.build(ticked_seed, tmp_path_factory.mktemp("april-book") / "var", books.april_book)


@pytest.fixture(scope="session")
def prod_march(ticked_prod, tmp_path_factory):
    import books
    import v2

    return v2.build(ticked_prod, tmp_path_factory.mktemp("prod-march") / "var", books.prod_march)


@pytest.fixture(scope="session")
def digest_book(ticked_seed, tmp_path_factory):
    import books
    import v2

    return v2.build(ticked_seed, tmp_path_factory.mktemp("digest-book") / "var", books.digest_book)


@pytest.fixture(scope="session")
def dial_book(ticked_seed, tmp_path_factory):
    import books
    import v2

    return v2.build(ticked_seed, tmp_path_factory.mktemp("dial-book") / "var", books.dial_book)


@pytest.fixture(scope="session")
def frozen_book(ticked_seed, tmp_path_factory):
    import books
    import v2

    return v2.build(ticked_seed, tmp_path_factory.mktemp("frozen-book") / "var", books.frozen_book)
