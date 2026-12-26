"""Two long commands end with their job (#895): the copy outside the fleet and the scan."""

import asyncio
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from opstend.workloads import offsite


def test_an_ended_copy_starts_nothing_new(tmp_path):
    ending = offsite.Ending()
    ending.asked = True
    done = ending.run(["touch", str(tmp_path / "made")], capture_output=True)
    assert done.returncode == 130 and not (tmp_path / "made").exists()


@pytest.mark.parametrize("stubborn", [False, True])
def test_a_program_of_an_ended_copy_ends_also_when_it_ignores_it(tmp_path, stubborn):
    """A process of its own: the signals and the alarm must not touch this one."""
    ignore = "trap '' INT TERM; " if stubborn else ""
    script = f"""
import os, signal, sys, threading, time
from opstend.workloads import offsite
offsite.END_WITHIN = 0.5
ending = offsite.Ending()
signal.signal(signal.SIGTERM, ending.ask)
signal.signal(signal.SIGALRM, ending.kill)
threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGTERM)).start()
threading.Timer(0.7, os.kill, (os.getpid(), signal.SIGTERM)).start()
started = time.monotonic()
done = ending.run(["sh", "-c", "{ignore}sleep 60 & echo $! > {tmp_path}/pid; wait"],
                  capture_output=True, text=True, timeout=30)
print(done.returncode != 0, time.monotonic() - started < 10)
"""
    said = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=True
    )
    assert said.stdout.split() == ["True", "True"], said.stderr
    pid = int((tmp_path / "pid").read_text())
    for _ in range(50):
        try:
            state = open(f"/proc/{pid}/stat").read().rpartition(")")[2].split()[0]
        except FileNotFoundError:
            return
        if state == "Z" or not stubborn:
            return  # a TERM of the whole group (the agent) ends a child that does not ignore it
        time.sleep(0.1)
    os.kill(pid, signal.SIGKILL)
    pytest.fail("the program it started runs on")


async def test_a_renewed_token_is_kept_when_the_copy_is_ended(monkeypatch):
    from opstend.adapters.runner import Result
    from opstend.core import inflight
    from opstend.workloads import outside

    asked: list[bool] = []

    class Stopped:
        @inflight.counted
        async def run(self, argv, **kw):
            asked.append(inflight.is_stoppable())
            said = '{"refused": "", "remote": "renewed-token"}'
            return Result(argv, 1, said, "ended", True)

    token = inflight.CURRENT.set(inflight.Commands())
    try:
        with pytest.raises(outside.Failed) as failed:
            await outside.call(Stopped(), b"{}", stop=True)
    finally:
        inflight.CURRENT.reset(token)
    assert failed.value.stopped and failed.value.remote == "renewed-token"
    assert "renewed-token" not in str(failed.value)
    with pytest.raises(asyncio.CancelledError):
        token = inflight.CURRENT.set(inflight.Commands())
        try:
            await outside.call(Stopped(), b"{}")  # not asked to stop: as before
        finally:
            inflight.CURRENT.reset(token)
    assert asked == [True, False]


SCAN = "opstend-scan-0123456789abcdef"


@pytest.mark.parametrize(
    "argv, name",
    [
        (["podman", "run", "--rm", f"--name={SCAN}", "img"], SCAN),
        (["podman", "run", "img", f"--name={SCAN}"], ""),  # an argument of the container
        (["podman", "run", "--name=notes-app", "img"], ""),
        (["podman", "run", f"--name={SCAN}x", "img"], ""),
        (["podman", "rm", f"--name={SCAN}"], ""),
    ],
)
def test_only_a_scanner_is_removed_by_its_name(argv, name):
    from opstend import agent_rules

    assert agent_rules.scan_container(argv) == name


async def test_stopping_a_scan_removes_exactly_its_container(tmp_path, monkeypatch):
    from opstend import agent_commands
    from opstend.adapters.runner import Result, Runner

    removed: list[list[str]] = []

    async def run(self, argv, **kw):
        removed.append(argv)
        return Result(argv, 0, "", "")

    monkeypatch.setattr(Runner, "run", run)
    registry = agent_commands.Registry(tmp_path / "commands.json", grace=0.1)
    process = subprocess.Popen(["/bin/sleep", "30"], start_new_session=True)
    try:
        registry.add("job", process.pid, True, 60, container=SCAN)
        assert json.loads((tmp_path / "commands.json").read_text())
        await registry.stop("job")
    finally:
        process.kill()
        process.wait()
    assert removed and all(
        c == ["podman", "rm", "--force", "--ignore", "--time=0", SCAN] for c in removed
    )


@pytest.mark.parametrize("old_agent", [False, True])
async def test_the_scan_runs_under_a_name_and_without_one_for_an_older_agent(old_agent):
    from opstend.adapters.runner import Result
    from opstend.core import inflight
    from opstend.security import isolated

    seen: list[tuple[list[str], bool]] = []

    class Host:
        async def run(self, argv, **kw):
            seen.append((argv, inflight.is_stoppable()))
            if old_agent and any(a.startswith("--name=") for a in argv):
                raise PermissionError("the scanner is not run with --name")
            return Result(argv, 0, "{}", "")

    mode = isolated.SBOM
    done = await isolated._scan_run(
        Host(), lambda name: isolated.scan_command("trivy", mode, image_id="a" * 64, name=name)
    )
    assert done[0] == 0 and len(seen) == (2 if old_agent else 1)
    assert seen[0][1] and any(a.startswith("--name=opstend-scan-") for a in seen[0][0])


async def test_the_scans_volume_goes_also_when_its_job_was_ended():
    from opstend.adapters.runner import Result
    from opstend.core import inflight
    from opstend.security import isolated

    ran: list[list[str]] = []

    class Host:
        @inflight.counted
        async def run(self, argv, **kw):
            ran.append(argv)
            return Result(argv, 0, "", "")

    token = inflight.CURRENT.set(inflight.Commands(stop=True))
    try:
        await isolated._clear(Host(), ["podman", "volume", "rm", "--force", "v"], 60)
    finally:
        inflight.CURRENT.reset(token)
    assert ran == [["podman", "volume", "rm", "--force", "v"]]


def test_the_agent_takes_the_named_scan():
    from opstend import agent_rules
    from opstend.security import images, isolated

    argv = isolated.scan_command(images.TRIVY, isolated.SBOM, image_id="a" * 64, name=SCAN)
    agent_rules.check(argv[0], argv[1:])
    with pytest.raises(PermissionError):
        agent_rules.check(argv[0], [a.replace(SCAN, "notes-app") for a in argv[1:]])


# restic in miniature, as measured with 0.16.4: it takes its lock away on SIGINT only,
# and only while the program that carries it to the storage still runs.
_LOCKING = """
import pathlib, signal, subprocess, sys, time
here = pathlib.Path(sys.argv[1])
transport = subprocess.Popen(["sleep", "60"])
def interrupted(*_):
    time.sleep(0.3)
    if transport.poll() is None:
        (here / "lock").unlink()
        transport.kill()
    sys.exit(130)
signal.signal(signal.SIGINT, interrupted)
(here / "lock").touch()
time.sleep(60)
"""


def test_an_ended_copy_leaves_no_lock_at_the_storage(tmp_path):
    """The agent ends the whole group of the command (`agent_commands.Registry.signal`)."""
    script = """
import os, signal, sys, threading
from opstend.workloads import offsite
ending = offsite.Ending()
signal.signal(signal.SIGTERM, ending.ask)
signal.signal(signal.SIGALRM, ending.kill)
threading.Timer(1.5, os.killpg, (os.getpgrp(), signal.SIGTERM)).start()
print(ending.run([sys.executable, "-c", sys.argv[2], sys.argv[1]], capture_output=True,
                 text=True, timeout=30).returncode)
"""
    said = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), _LOCKING],
        capture_output=True, text=True, timeout=60, check=False, start_new_session=True,
    )  # fmt: skip
    assert said.stdout.split() == ["130"], said.stderr
    assert not (tmp_path / "lock").exists()


def test_a_program_of_the_copy_does_not_outlive_a_killed_command(tmp_path):
    """A time limit kills the command's group; restic is in one of its own."""
    script = """
import sys
from opstend.workloads import offsite
offsite.Ending().run(["sh", "-c", "echo $$ > " + sys.argv[1] + "; exec sleep 60"])
"""
    command = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path / "pid")], start_new_session=True
    )
    for _ in range(100):
        if (tmp_path / "pid").exists() and (tmp_path / "pid").read_text().strip():
            break
        time.sleep(0.1)
    pid = int((tmp_path / "pid").read_text())
    os.killpg(command.pid, signal.SIGKILL)
    command.wait()
    for _ in range(50):
        try:
            if open(f"/proc/{pid}/stat").read().rpartition(")")[2].split()[0] == "Z":
                return
        except FileNotFoundError:
            return
        time.sleep(0.1)
    os.kill(pid, signal.SIGKILL)
    pytest.fail("the program it started runs on")
