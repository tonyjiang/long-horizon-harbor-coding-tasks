"""Check task packaging, reference patch applicability and committed evidence hashes."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import warnings

from harbor.models.task.task import Task


ROOT = Path(__file__).resolve().parents[1]
TASK_NAMES = ("multi-providers", "multi-currencies", "multi-users")


def check_python_syntax(directory: Path) -> None:
    """Parse Python sources without creating bytecode or importing app modules."""
    for file in directory.rglob("*.py"):
        ast.parse(file.read_text(), filename=str(file))


def check_document_links() -> None:
    """Check local navigation links in the collection and task READMEs."""
    documents = [ROOT / "README.md", ROOT / "evaluations/README.md"]
    documents.extend((ROOT / "docs").glob("*.md"))
    documents.extend((ROOT / "tasks").glob("*/README.md"))
    for file in documents:
        for target in re.findall(r"\]\(([^)]+)\)", file.read_text()):
            if "://" in target or target.startswith("#"):
                continue
            destination = file.parent / target.split("#", 1)[0]
            assert destination.exists(), f"Broken link in {file}: {target}"
    print("Documentation: local navigation links OK")


def check_task(name: str) -> None:
    """Validate a Harbor package, its snapshots and its reference patch."""
    task_dir = ROOT / "tasks" / name
    task = Task(task_dir)
    assert task.short_name == name, f"Unexpected task name: {task.name}"
    check_python_syntax(task_dir)
    snapshot = task_dir / "environment" / "app-data-snapshot"
    assert snapshot.is_dir(), f"Missing snapshot: {snapshot}"
    database = snapshot / "plentiful.db"
    with sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)

    for archive in (task_dir / "tests").glob("*.tar.gz"):
        with tarfile.open(archive) as contents:
            members = contents.getmembers()
            assert members, f"Empty fixture: {archive}"
            for member in members:
                path = PurePosixPath(member.name)
                assert not path.is_absolute() and ".." not in path.parts, archive
                assert not member.issym() and not member.islnk(), archive

    with tarfile.open(task_dir / "tests/app-data-snapshot.tar.gz") as contents:
        for member in contents.getmembers():
            if not member.isfile():
                continue
            relative = PurePosixPath(member.name)
            if relative.parts[0] == "var":
                relative = relative.relative_to("var")
            archived_file = contents.extractfile(member)
            assert archived_file is not None
            assert archived_file.read() == (snapshot / relative).read_bytes(), relative

    for script in [task_dir / "solution/solve.sh", task_dir / "tests/test.sh"]:
        subprocess.run(["bash", "-n", str(script)], check=True)

    patches = list((task_dir / "solution").glob("*.patch"))
    assert len(patches) == 1, f"Expected one reference patch: {name}"
    with tempfile.TemporaryDirectory(prefix=f"harbor-{name}-") as temporary:
        app = Path(temporary) / "app"
        shutil.copytree(task_dir / "environment/app", app)
        subprocess.run(
            ["git", "apply", "--check", str(patches[0])], cwd=app, check=True
        )
        subprocess.run(["git", "apply", str(patches[0])], cwd=app, check=True)
        check_python_syntax(app)
    print(f"{name}: package, snapshot, shell/Python syntax and reference patch OK")


def check_evidence() -> None:
    """Check committed file hashes and the historical reward/count summaries."""
    manifest = json.loads((ROOT / "evaluations/manifest.json").read_text())
    actual_files = {
        str(file.relative_to(ROOT))
        for base in (ROOT / "tasks", ROOT / "evaluations")
        for file in base.rglob("*")
        if file.is_file() and file != ROOT / "evaluations/manifest.json"
    }
    assert actual_files == set(manifest["file_sha256"]), "Artifact inventory changed"
    for relative, expected in manifest["file_sha256"].items():
        actual = hashlib.sha256((ROOT / relative).read_bytes()).hexdigest()
        assert actual == expected, f"Content changed: {relative}"

    for task in manifest["tasks"]:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            checksum = Task(ROOT / task["path"]).checksum
        assert checksum == task["packaged_task_checksum"], task["name"]
        trials = task["historical_trials"]
        models = [trial for trial in trials if trial["role"] == "model"]
        assert len(models) == 3, f"Expected three model attempts: {task['name']}"
        for trial in trials:
            directory = ROOT / trial["path"]
            reward = float((directory / "verifier/reward.txt").read_text())
            assert reward == trial["reward"], directory
            report = json.loads((directory / "verifier/ctrf.json").read_text())
            summary = report["results"]["summary"]
            assert summary["tests"] == trial["tests"], directory
            assert summary["passed"] == trial["passed"], directory
            if trial["role"] == "model":
                trajectory = json.loads((directory / "agent/trajectory.json").read_text())
                assert len(trajectory["steps"]) == trial["trajectory_records"], directory
                agents = sum(step["source"] == "agent" for step in trajectory["steps"])
                assert agents == trial["agent_records"] and agents > 100, directory
    print("Evidence: file hashes, 15 historical trials and trajectory counts OK")


def main() -> None:
    """Run local checks without starting Docker or making model API calls."""
    for name in TASK_NAMES:
        check_task(name)
    check_document_links()
    check_evidence()


if __name__ == "__main__":
    main()
