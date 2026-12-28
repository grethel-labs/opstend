"""A copy outside whose process ends without a word (killed, out of memory) still says
what happened."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest

from opstend.selfmanage import backups as planner
from opstend.workloads import offsite, outside
from opstend.workloads.backups import Backup
from test_backups import app
from test_dr_verify import Runner, ops

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


class Silent:
    async def run(self, argv, **_):
        return type("R", (), {"code": -9, "stdout": "", "stderr": ""})()


class SilentNode(Runner):
    async def run(self, argv, input_data=None, **kw):
        return await Silent().run(argv)


async def test_an_end_without_a_word_is_said():
    with pytest.raises(outside.Failed) as failed:
        await outside.call(Silent(), b"{}")
    assert "without saying why" in str(failed.value)


def waiting(tries: int | None, minutes: int) -> bool:
    """Whether a copy that failed so long ago is still left alone."""
    last = {"state": "failed", "at": (NOW - timedelta(minutes=minutes)).isoformat()}
    if tries:
        last["tries"] = tries
    record = Backup(
        id="0123456789ab", workload_id="notes", name="Notes", state="complete", kind="manual",
        host_id="linux:a", stored_on="linux:a", node_id="a", created_at=NOW,
        outside={"l1": last},
    )  # fmt: skip
    found = planner.propose(
        [app().model_dump(mode="json")],
        [record.model_dump(mode="json")],
        NOW,
        "UTC",
        str,
        backup_targets=[("l1", "cellar", {"a"})],
    )
    [copy] = [p for p in found if p.key == "copy:notes:l1"]
    return not copy.steps


def test_a_copy_that_was_cut_off_is_tried_again_soon_with_a_growing_pause():
    assert waiting(1, 9) and not waiting(1, 11)
    assert waiting(3, 39) and not waiting(3, 41)
    assert waiting(20, 119) and not waiting(20, 121)


def test_a_copy_the_storage_refused_waits_as_before():
    assert waiting(None, 300) and not waiting(None, 361)


def locked(pid: int, host: str) -> str:
    return (
        "Fatal: unable to create lock in backend: repository is already locked by "
        f"PID {pid} on {host} by root (UID 0, GID 0)\n"
        "lock was created at 2026-12-28 21:02:47, the `unlock` command can be used\n"
    )


def gone() -> int:
    ran = subprocess.Popen([sys.executable, "-c", "pass"])
    ran.wait()
    return ran.pid


def commands(said: str) -> list[str]:
    calls: list[str] = []

    def run(argv, **_):
        command = next(a for a in argv[1:] if a in ("forget", "unlock"))
        calls.append(command)
        failed = command == "forget" and calls.count("forget") == 1
        return subprocess.CompletedProcess(argv, int(failed), "", said if failed else "")

    offsite.Restic("repo", {}, [], run=run)("forget")
    return calls


def test_the_lock_of_a_run_that_died_is_removed_while_waiting(monkeypatch):
    monkeypatch.setattr(offsite, "_sleep", lambda _s: None)
    assert commands(locked(gone(), socket.gethostname())) == ["forget", "unlock", "forget"]


@pytest.mark.parametrize("holder", ["another machine", "a living run"])
def test_a_lock_that_may_be_alive_is_left_alone(holder, monkeypatch):
    """Also an old looking one of another machine: its clock may be wrong."""
    monkeypatch.setattr(offsite, "_sleep", lambda _s: None)
    said = (
        locked(gone(), "another-machine")
        if holder == "another machine"
        else locked(os.getpid(), socket.gethostname())
    )
    assert commands(said) == ["forget", "forget"]


def test_a_lock_that_stays_ends_the_wait(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(offsite, "_clock", lambda: clock[0])
    monkeypatch.setattr(offsite, "_sleep", lambda s: clock.__setitem__(0, clock[0] + s))

    def run(argv, **_):
        clock[0] += 120  # what restic itself waits
        return subprocess.CompletedProcess(argv, 1, "", locked(7, "another-machine"))

    with pytest.raises(offsite.OffsiteError, match="already locked"):
        offsite.Restic("repo", {}, [], run=run)("forget")
    assert clock[0] < offsite.LOCK_MINUTES * 60 + 300


async def test_the_record_of_a_cut_off_copy_counts_the_tries():
    made, _ = ops(SilentNode())
    record = made.record("0123456789ab")
    record.outside = {}
    await made.save(record)
    for tries in (1, 2):
        with pytest.raises(outside.Failed):
            await made.push_outside(record.id, location_id="l1")
        assert made.record(record.id).outside["l1"]["tries"] == tries
