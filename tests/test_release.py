"""The next version: from Conventional Commits, or named with `Release-As:`."""

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

GIT = shutil.which("git") or "git"

ROOT = Path(__file__).resolve().parent.parent


def load(tmp_path: Path):
    spec = importlib.util.spec_from_file_location("release", ROOT / "scripts" / "release.py")
    assert spec and spec.loader
    release = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(release)
    release.ROOT = tmp_path
    return release


def commit(repo: Path, message: str) -> None:
    run = lambda *a: subprocess.run([GIT, *a], cwd=repo, check=True, capture_output=True)  # noqa: E731
    (repo / "f").write_text(message)
    run("add", "f")
    run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run([GIT, "init", "-q"], cwd=tmp_path, check=True)
    commit(tmp_path, "feat: start")
    subprocess.run([GIT, "tag", "v0.33.0"], cwd=tmp_path, check=True)
    return tmp_path


def next_release(repo: Path, capsys: pytest.CaptureFixture[str]) -> dict:
    load(repo).main()
    return json.loads(capsys.readouterr().out)


def test_a_feature_bumps_the_minor_version(repo, capsys):
    commit(repo, "feat(x): something new")
    assert next_release(repo, capsys)["version"] == "0.34.0"


def test_release_as_names_1_0_with_its_notes(repo, capsys):
    commit(repo, "fix: last fix")
    commit(repo, "chore(release): 1.0.0\n\nRelease-As: 1.0.0")
    (repo / "docs" / "releases").mkdir(parents=True)
    (repo / "docs" / "releases" / "1.0.0.md").write_text("# OpsTend 1.0\n\nWhat it is.\n")
    out = next_release(repo, capsys)
    assert out["release"] is True and out["version"] == "1.0.0"
    assert out["notes"].startswith("# OpsTend 1.0") and "- last fix" in out["notes"]


def test_release_as_never_goes_back(repo, capsys):
    commit(repo, "docs: x\n\nRelease-As: 0.2.0")
    assert next_release(repo, capsys)["release"] is False


def test_after_1_0_a_breaking_change_makes_2_0(repo, capsys):
    subprocess.run([GIT, "tag", "v1.4.2"], cwd=repo, check=True)
    commit(repo, "feat!: drop the old way")
    assert next_release(repo, capsys)["version"] == "2.0.0"
