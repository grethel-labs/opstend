"""Two preparations of one computer do not meet in the package manager (#1009)."""

from __future__ import annotations

import asyncio
import fcntl
import subprocess
import sys
from pathlib import Path

import pytest

from opstend.adapters.runner import Result
from opstend.core import inflight
from opstend.workloads import hostprep, manager, offsite
from opstend.workloads.plan import OPSTEND, Command

BUSY = hostprep.PackageFailure.BUSY


@pytest.fixture(autouse=True)
def quiet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hostprep, "PREPARE_LOCK", tmp_path / "lock")
    monkeypatch.setattr(hostprep, "BUSY_PAUSE", 0.01)
    monkeypatch.setattr(hostprep, "in_use", lambda: False)


def _only(tool: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hostprep.shutil, "which", lambda name: name == tool or None)


def test_a_second_preparation_touches_nothing(monkeypatch: pytest.MonkeyPatch):
    _only("apt-get", monkeypatch)
    ran: list[list[str]] = []
    monkeypatch.setattr(hostprep, "_run", ran.append)
    with hostprep.PREPARE_LOCK.open("a") as first:
        fcntl.flock(first, fcntl.LOCK_EX)
        with pytest.raises(hostprep.PackagePreparationError) as said:
            hostprep.install(["podman"])
    assert said.value.failure == BUSY and ran == []
    hostprep.install(["podman"])  # the first one is gone: so is its lock
    assert ran


def test_dpkg_in_use_is_waited_for_before_anything_runs(monkeypatch: pytest.MonkeyPatch):
    _only("apt-get", monkeypatch)
    monkeypatch.setattr(hostprep, "in_use", lambda: True)
    monkeypatch.setattr(hostprep, "_run", lambda argv: pytest.fail("ran"))
    with pytest.raises(hostprep.PackagePreparationError) as said:
        hostprep.install(["podman"])
    assert said.value.failure == BUSY


@pytest.mark.parametrize(
    ("tool", "failing", "code", "said"),
    [
        ("apt-get", "update", 100, "E: Could not get lock /var/lib/apt/lists/lock. It is held"),
        ("apt-get", "install", 100, "E: Unable to acquire the dpkg frontend lock"),
        ("apk", "add", 99, "ERROR: Unable to lock database: Resource temporarily unavailable"),
        ("pacman", "-S", 1, "error: failed to init transaction (unable to lock database)"),
        ("dnf", "install", 1, "Failed to obtain the transaction lock (logged in as: root)."),
        ("dnf", "install", 1, "error: can't create transaction lock on /var/lib/rpm/.rpm.lock"),
        ("zypper", "install", 7, "System management is locked by the application with pid 12"),
    ],
)
def test_each_package_manager_that_is_busy_is_no_failure(
    monkeypatch: pytest.MonkeyPatch, tool: str, failing: str, code: int, said: str
):
    _only(tool, monkeypatch)

    def run(argv: list[str]) -> None:
        if failing in argv:
            raise subprocess.CalledProcessError(code, argv, stderr=said.encode())

    monkeypatch.setattr(hostprep, "_run", run)
    with pytest.raises(hostprep.PackagePreparationError) as raised:
        hostprep.install(["podman"])
    assert raised.value.failure == BUSY


def test_a_caller_without_a_job_waits_and_gives_up(monkeypatch: pytest.MonkeyPatch):
    answers = [BUSY, BUSY, None]

    def call() -> str:
        if failure := answers.pop(0):
            raise hostprep.PackagePreparationError(failure)
        return "done"

    assert hostprep.patiently(call) == "done"
    answers = [BUSY]
    with pytest.raises(hostprep.PackagePreparationError):
        hostprep.patiently(call, limit=0)


class Host:
    def __init__(self, codes: list[int]) -> None:
        self.codes, self.ran = codes, 0

    async def run(self, argv: list[str], **_: object) -> Result:
        self.ran += 1
        return Result(argv, self.codes.pop(0) if len(self.codes) > 1 else self.codes[0], "", "")


PREPARE = [Command([OPSTEND, "prepare-containers"], "prepare")]


def _job() -> tuple[inflight.Commands, list[str]]:
    said: list[str] = []

    async def say(text: str) -> None:
        said.append(text)

    return inflight.Commands(say=say), said


async def test_the_job_says_what_it_waits_for_and_goes_on():
    commands, said = _job()
    token = inflight.CURRENT.set(commands)
    try:
        host = Host([int(BUSY), int(BUSY), 0])
        await manager.execute(PREPARE, host, None, host_name="nas")  # type: ignore[arg-type]
    finally:
        inflight.CURRENT.reset(token)
    assert host.ran == 3 and "nas" in said[0] and said[1:] == [""]


async def test_the_wait_has_an_end_and_says_why(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(hostprep, "LOCK_WAIT_S", 0.05)
    with pytest.raises(RuntimeError, match="still installing"):
        await manager.execute(PREPARE, Host([int(BUSY)]), None, host_name="nas")  # type: ignore[arg-type]


async def test_a_waiting_job_can_be_ended():
    host = Host([int(BUSY)])
    task = asyncio.create_task(manager.execute(PREPARE, host, None))  # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_a_writer_holding_the_rpm_lock_is_seen(tmp_path: Path):
    """dnf 5 does not say it: found in a Fedora container, where the install failed at
    once with "Rpm transaction failed"."""
    lock = tmp_path / ".rpm.lock"
    lock.write_text("")
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import fcntl,sys,time\nf=open(sys.argv[1],'a')\n"
            "fcntl.lockf(f,fcntl.LOCK_EX)\nprint('held',flush=True)\ntime.sleep(60)",
            str(lock),
        ],
        stdout=subprocess.PIPE,
    )
    try:
        assert holder.stdout and holder.stdout.readline()
        assert hostprep.rpm_writing((lock,))
    finally:
        holder.kill()
        holder.wait()
    assert not hostprep.rpm_writing((lock, tmp_path / "none"))


@pytest.mark.parametrize(
    ("failure", "said"),
    [
        (hostprep.PackageFailure.BUSY, "another program is installing"),
        (hostprep.PackageFailure.NO_MANAGER, "no known package manager"),
        (hostprep.PackageFailure.REPOSITORY_ACCESS, "package sources"),
    ],
)
def test_restic_that_is_not_added_says_the_real_reason(
    monkeypatch: pytest.MonkeyPatch, failure: hostprep.PackageFailure, said: str
):
    def fails(wanted: list[str]) -> str:
        raise hostprep.PackagePreparationError(failure)

    monkeypatch.setattr(offsite.shutil, "which", lambda name: None)
    monkeypatch.setattr(offsite.hostprep, "install", fails)
    monkeypatch.setattr(offsite, "RESTIC_WAIT_S", 0)
    with pytest.raises(offsite.OffsiteError, match=said):
        offsite.ensure_restic()
