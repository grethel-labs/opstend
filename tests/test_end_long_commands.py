"""Two long commands end with their job (#895): the copy outside the fleet and the scan."""

import asyncio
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
    ignore = "trap '' TERM; " if stubborn else ""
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
            state = open(f"/proc/{pid}/stat").read().rpartition(")")[2].split()[0]  # noqa: SIM115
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
