"""Nothing old is removed from a repository that does not pass its check (#1128)."""

import os
import shutil
import subprocess

import pytest

from opstend.workloads import offsite

pytestmark = pytest.mark.skipif(shutil.which("restic") is None, reason="needs restic")

KEEP_ONE = ["--host", offsite.HOST_TAG, "--tag", "app=notes", "--group-by", "host",
            "--keep-last", "1"]  # fmt: skip


def repository(tmp_path):
    restic = offsite.Restic(str(tmp_path / "repo"), {"RESTIC_PASSWORD": "test-only"}, [])
    restic("init")
    (tmp_path / "data").mkdir()
    return restic


def copy(restic, tmp_path, name: str) -> set:
    """One more snapshot with a new file; the packs it added."""
    before = set((tmp_path / "repo" / "data").rglob("*"))
    (tmp_path / "data" / name).write_bytes(os.urandom(1_000_000))
    restic(
        "backup", "--host", offsite.HOST_TAG, "--tag", "opstend,app=notes", str(tmp_path / "data")
    )
    return {p for p in set((tmp_path / "repo" / "data").rglob("*")) - before if p.is_file()}


def count(restic) -> int:
    return restic("snapshots", "--compact").stdout.count("app=notes")


def test_a_sound_repository_is_thinned_out(tmp_path):
    restic = repository(tmp_path)
    copy(restic, tmp_path, "a")
    copy(restic, tmp_path, "b")
    assert offsite.thin(restic, KEEP_ONE) is None
    assert count(restic) == 1


def test_a_damaged_repository_keeps_every_copy(tmp_path):
    restic = repository(tmp_path)
    copy(restic, tmp_path, "a")
    max(copy(restic, tmp_path, "b"), key=lambda p: p.stat().st_size).unlink()  # its data
    copy(restic, tmp_path, "c")
    why = offsite.thin(restic, KEEP_ONE)
    assert why and why["kind"] == "damaged", why
    assert "Fatal" in why["reason"], "what restic found, not how far it got"
    assert count(restic) == 3


@pytest.mark.parametrize(
    "said",
    [
        "unable to create lock in backend: repository is already locked exclusively by PID 5",
        "Load(<data/1234>) failed: dial tcp 10.0.0.1:22: i/o timeout\nFatal: repository contains errors",
        "subprocess ssh: Connection closed by remote host",
    ],
)
def test_a_lock_or_a_lost_connection_is_not_damage_and_removes_nothing(said, monkeypatch):
    calls = []

    def run(argv, **_):
        calls.append(argv)
        if "check" in argv:
            return subprocess.CompletedProcess(argv, 1, "", said)
        return subprocess.CompletedProcess(argv, 0, '[{"remove": [{"id": "x"}]}]', "")

    ticks = iter(range(0, 10**7, 600))  # no waiting for a lock that stays
    monkeypatch.setattr(offsite, "_sleep", lambda _: None)
    monkeypatch.setattr(offsite, "_clock", lambda: next(ticks))
    why = offsite.thin(offsite.Restic("repo", {}, [], run), KEEP_ONE)
    assert why and why["kind"] == "unchecked", why
    assert not any("--prune" in argv for argv in calls)


def test_nothing_to_remove_costs_no_check(tmp_path):
    restic = repository(tmp_path)
    copy(restic, tmp_path, "a")
    seen = []
    run = restic.run
    restic.run = lambda argv, **kw: (seen.append(argv), run(argv, **kw))[1]
    assert offsite.thin(restic, KEEP_ONE) is None
    assert not any("check" in argv for argv in seen)
    assert offsite.thin(restic, KEEP_ONE, held=True) is None  # held before: looked again
    assert any("check" in argv for argv in seen)


def test_a_check_that_runs_out_of_time_is_not_damage_and_removes_nothing():
    calls = []

    def run(argv, **_):
        calls.append(argv)
        if "check" in argv:
            raise subprocess.TimeoutExpired(argv, 1)
        return subprocess.CompletedProcess(argv, 0, '[{"remove": [{"id": "x"}]}]', "")

    why = offsite.thin(offsite.Restic("repo", {}, [], run), KEEP_ONE)
    assert why and why["kind"] == "unchecked", why
    assert not any("--prune" in argv for argv in calls)
