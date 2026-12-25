"""The count of a job's running commands (#839): it changes nothing about a command."""

import asyncio
import contextlib

import pytest

from opstend.adapters.runner import Runner
from opstend.agent import AgentRunner
from opstend.cluster.remote import ClusterRunner
from opstend.core import inflight


class Probe:
    timeout = 120.0

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.ran: list[str] = []

    @inflight.counted
    async def run(self, argv: str, *, timeout: float | None = None) -> str:
        self.ran.append(argv)
        await self.gate.wait()
        if argv == "boom":
            raise ValueError("boom")
        return f"ran {argv}"


@pytest.fixture
def job():
    commands = inflight.Commands()
    token = inflight.CURRENT.set(commands)
    yield commands
    inflight.CURRENT.reset(token)


async def test_a_command_counts_while_it_runs_with_its_time_limit(job):
    probe = Probe()
    task = asyncio.create_task(probe.run("secret-value", timeout=600))
    await asyncio.sleep(0)
    assert len(job.until) == 1 and 590 < job.longest() <= 600
    assert "secret-value" not in repr(job)
    probe.gate.set()
    assert await task == "ran secret-value"
    assert not job.until and job.longest() == 0


async def test_an_error_and_a_cancel_pass_through_and_leave_no_count(job):
    probe = Probe()
    probe.gate.set()
    with pytest.raises(ValueError, match="boom"):
        await probe.run("boom")
    assert not job.until
    probe.gate.clear()
    task = asyncio.create_task(probe.run("x"))
    await asyncio.sleep(0)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert task.cancelled() and not job.until


async def test_no_new_command_starts_for_a_job_being_ended(job):
    probe = Probe()
    job.stop = True
    with pytest.raises(asyncio.CancelledError):
        await probe.run("x")
    assert not probe.ran


async def test_without_a_job_a_command_runs_as_before():
    probe = Probe()
    probe.gate.set()
    assert await probe.run("x") == "ran x"


@pytest.mark.parametrize(
    "run",
    [Runner.run, AgentRunner.run, ClusterRunner.run, ClusterRunner.run_with_secret],
    ids=["local", "agent", "node", "node with a secret"],
)
def test_every_way_to_a_machine_is_counted(run):
    assert run.__wrapped__.__name__ == run.__name__


async def test_the_local_runner_counts_and_still_answers(job):
    result = await Runner().run(["uname", "-s"])
    assert result.code == 0 and not job.until
