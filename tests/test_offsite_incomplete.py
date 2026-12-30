"""A copy that misses files is never offered as the backup (real restic)."""

import shutil
import subprocess
from pathlib import Path

import pytest

from opstend.workloads import offsite, transfer
from test_offsite_verify import repo  # noqa: F401

pytestmark = pytest.mark.skipif(shutil.which("restic") is None, reason="needs restic")

BACKUP = "0123456789ab"


def push(repo, unreadable=True):  # noqa: F811
    folder = Path(transfer.backup_directory("notes", BACKUP))
    (folder / "data").mkdir(parents=True, exist_ok=True)
    (folder / "data" / "a").write_text("kept " * 100)
    closed = folder / "data" / "b"
    closed.unlink(missing_ok=True)
    closed.write_text("lost " * 100)
    if unreadable:
        closed.chmod(0)
    record = {"id": BACKUP, "workload_id": "notes"}
    return offsite.push(repo, {"workload": "notes", "backup": BACKUP, "record": record})


def all_snapshots(repo):  # noqa: F811
    import json

    return json.loads(repo("snapshots", "--json").stdout or "[]") or []


def only_adding(repo):  # noqa: F811
    """The location takes new data and removes nothing. restic before 0.17 says nothing
    of a removal it could not make, so it ends well here."""

    def run(argv, **kw):
        if "forget" in argv:
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.run(argv, **kw)

    repo.run = run


def test_an_incomplete_copy_is_removed_at_once(repo):  # noqa: F811
    with pytest.raises(offsite.OffsiteError, match="incomplete"):
        push(repo)
    assert all_snapshots(repo) == []


def test_where_nothing_can_be_removed_the_location_itself_says_which_one_is_incomplete(
    repo,  # noqa: F811
):
    only_adding(repo)
    with pytest.raises(offsite.OffsiteError, match="stays"):
        push(repo)
    stayed = [s for s in all_snapshots(repo) if f"backup={BACKUP}" in s["tags"]]
    assert len(stayed) == 1
    # Read from the location alone, as after losing every machine.
    assert repo.snapshots() == [] and repo.snapshots("app=notes") == []
    with pytest.raises(offsite.OffsiteError) as refused:
        offsite._chosen(
            repo,
            {"snapshot": stayed[0]["id"], "expect": {"workload": "notes", "backup": BACKUP}},
        )
    assert refused.value.kind == "gone"


def test_the_complete_copy_made_later_is_the_only_one(repo):  # noqa: F811
    only_adding(repo)
    with pytest.raises(offsite.OffsiteError):
        push(repo)
    done = push(repo, unreadable=False)
    assert [s["snapshot"] for s in repo.snapshots()] == [done["snapshot"]]


def test_tidying_removes_an_incomplete_copy_that_stayed_and_never_keeps_it(repo):  # noqa: F811
    whole = [push(repo, unreadable=False)["snapshot"] for _ in range(2)]
    only_adding(repo)
    with pytest.raises(offsite.OffsiteError):
        push(repo)
    repo.run = subprocess.run  # it can remove again
    # The newest two are always kept: counted among them, it would cost a whole one.
    offsite.forget(repo, {"workload": "notes", "keep": {"daily": 1}})
    left = [s["id"] for s in all_snapshots(repo) if f"backup={BACKUP}" in s["tags"]]
    assert sorted(left) == sorted(whole)
