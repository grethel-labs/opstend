"""Ending a job stops what may be stopped, and a restart keeps the target taken (#881)."""

import asyncio

import pytest

from opstend.adapters.runner import Result
from opstend.core import inflight
from opstend.core.audit import AuditLog
from opstend.core.jobs import (
    COMMANDS,
    ActionRegistry,
    Engine,
    FunctionAction,
    Job,
    JobState,
    Step,
)
from opstend.core.store import Store


class Machine:
    """A node with one command, which it can or cannot stop."""

    machine = "node-b"
    timeout = 600.0

    def __init__(self, *, able: bool = True) -> None:
        self.able = able
        self.marked = False
        self.running: list[bool] = []
        self.asked: list[tuple[str, bool]] = []
        self.sealed: list[str] = []
        self.started = asyncio.Event()
        self.done = asyncio.Event()
        self.ran = 0
        self.stopped = False
        self.code = 0

    @inflight.counted
    async def run(self, argv=(), *, timeout: float = 300) -> Result:
        self.ran += 1
        self.marked = inflight.is_stoppable()
        self.key = inflight.key()
        self.running = [self.marked]
        self.started.set()
        await self.done.wait()
        self.running = []
        return Result([], -15 if self.stopped else self.code, "", "", self.stopped)

    async def commands(self, key: str, stop: bool = False, seal: bool = False) -> list[bool] | None:
        if seal:
            self.sealed.append(key)
        if not self.able:
            return None
        self.asked.append((key, stop))
        if stop and self.marked and self.running:
            self.stopped = True
            self.running = []
            self.done.set()
        return list(self.running)


def engine(
    machine: Machine,
    *,
    stoppable: bool,
    store: Store | None = None,
    term: int = 1,
    more: bool = False,
) -> Engine:
    async def work(p, ctx):
        with inflight.stoppable(stoppable):
            await machine.run()
            if more:  # a later command of the step
                await machine.run()
        return {}

    registry = ActionRegistry()
    registry.register(FunctionAction("x.work", "x", describe=lambda p: "work", execute=work))
    made = Engine(store or Store(), AuditLog(), registry, term=lambda: term)
    made.runner_of = lambda node: machine
    return made


async def submit(made: Engine) -> Job:
    wanted = Job(title="t", category="x", target="y", steps=[Step(action="x.work")])
    job = await made.preview(wanted)
    await made.approve(job.id, "anna", job.fingerprint)
    return job


async def start(made: Engine, machine: Machine):
    job = await submit(made)
    task = asyncio.create_task(made.run(job.id))
    await machine.started.wait()
    return made.get(job.id), task


async def test_ending_stops_a_command_that_may_be_cut_off():
    machine = Machine()
    made = engine(machine, stoppable=True)
    job, task = await start(made, machine)
    assert await made.how_it_ends(job.id) == "stops"
    await made.end(job.id, "anna")
    ended = await asyncio.wait_for(task, 5)
    assert ended.state in (JobState.FAILED, JobState.ROLLED_BACK) and ended.ended_by == "anna"
    assert (machine.key, True) in machine.asked
    assert made.store.get(COMMANDS, job.id) is None  # the key goes with the job


async def test_every_other_command_is_waited_for():
    machine = Machine()
    made = engine(machine, stoppable=False)
    job, task = await start(made, machine)
    assert await made.how_it_ends(job.id) == "protected"
    await made.end(job.id, "anna")
    await asyncio.sleep(0.5)
    assert not task.done() and not any(stop for _, stop in machine.asked)
    machine.done.set()
    await asyncio.wait_for(task, 5)


async def test_a_machine_that_cannot_stop_is_waited_for():
    machine = Machine(able=False)
    made = engine(machine, stoppable=True)
    job, task = await start(made, machine)
    assert await made.how_it_ends(job.id) == "unable"
    await made.end(job.id, "anna")
    await asyncio.sleep(0.5)
    assert not task.done()
    machine.done.set()
    await asyncio.wait_for(task, 5)


async def restarted(machine: Machine, *, stoppable: bool):
    """A job under way, then a new engine on the same store: what a restart leaves."""
    store = Store()
    before = engine(machine, stoppable=stoppable, store=store)
    job, task = await start(before, machine)
    made = engine(machine, stoppable=stoppable, store=store, term=2)
    return made, job, task


async def test_after_a_restart_the_job_waits_until_the_command_is_gone():
    machine = Machine()
    made, job, task = await restarted(machine, stoppable=False)
    assert await made.hold(job.id)
    held = made.get(job.id)
    assert held.state == JobState.RUNNING and "before the restart" in held.message
    machine.running = []
    assert not await made.hold(job.id)
    task.cancel()


async def test_after_a_restart_a_stoppable_command_of_a_failing_job_is_stopped():
    machine = Machine()
    made, job, task = await restarted(machine, stoppable=True)
    assert not await made.hold(job.id)
    assert machine.stopped
    task.cancel()


async def test_a_machine_that_cannot_say_holds_the_target_until_the_time_limit():
    machine = Machine(able=False)
    made, job, task = await restarted(machine, stoppable=True)
    assert await made.hold(job.id)
    record = made.store.get(COMMANDS, job.id)
    record["machines"] = {"node-b": 1}  # its latest end has passed
    made.store.put(COMMANDS, job.id, record)
    assert not await made.hold(job.id)
    task.cancel()


async def test_a_person_who_asks_again_frees_the_target():
    machine = Machine()
    made, job, task = await restarted(machine, stoppable=False)
    assert await made.how_it_ends(job.id) == "leftover"
    seen = made.end_preview(job.id)["fingerprint"]
    first = await made.end(job.id, "anna", seen, release=True)
    assert first.state == JobState.RUNNING and first.ended_by == "anna"
    second = await made.end(job.id, "ben", made.end_preview(job.id)["fingerprint"], release=True)
    assert second.state == JobState.FAILED
    released = [e for e in made.audit.entries() if e["action"] == "job.end.release"]
    assert [e["actor"] for e in released] == ["ben"]
    task.cancel()


async def test_without_the_warning_asking_again_frees_nothing():
    """Ending for an update of OpsTend calls `end` too: it never releases."""
    machine = Machine()
    made, job, task = await restarted(machine, stoppable=False)
    await made.end(job.id, "anna")
    assert (await made.end(job.id, "anna")).state == JobState.RUNNING
    task.cancel()


async def test_commands_are_not_written_one_by_one():
    machine = Machine()
    machine.done.set()
    writes = []
    store = Store()

    async def write(command):
        writes.append(f"{command['op']}:{command.get('kind')}")
        store.apply(command)

    async def work(p, ctx):
        for _ in range(20):
            await machine.run()
        return {}

    registry = ActionRegistry()
    registry.register(FunctionAction("x.work", "x", describe=lambda p: "work", execute=work))
    made = Engine(store, AuditLog(), registry, writer=write)
    job = await submit(made)
    await made.run(job.id)
    assert (
        writes.count("put:job_commands") + writes.count("delete:job_commands") <= 4
    )  # the key, the machine, perhaps a later end, gone


async def test_only_the_leader_of_a_later_term_speaks_of_a_leftover():
    """A follower is asked for the preview too while the job runs on the leader."""
    machine = Machine()
    store = Store()
    leading = engine(machine, stoppable=True, store=store)
    job, task = await start(leading, machine)
    other = engine(machine, stoppable=True, store=store)
    assert await other.how_it_ends(job.id) == "none"
    machine.done.set()
    await task


@pytest.mark.parametrize(
    ("code", "said"),
    [(0, "finished without an error"), (1, "with an error"), (124, "Check the target")],
)
async def test_an_ended_job_says_how_the_command_it_waited_for_came_out(code, said):
    machine = Machine()
    made = engine(machine, stoppable=False, more=True)
    job, task = await start(made, machine)
    await made.end(job.id, "anna")
    machine.code = code
    machine.done.set()
    ended = await asyncio.wait_for(task, 5)
    assert ended.state == JobState.FAILED and said in ended.message
    # The rest of the step is missing whatever the one command did.
    assert "may partly stay" in ended.message and "Check the target" in ended.message


async def test_a_node_that_is_down_holds_no_target():
    """The leading server dies in the middle of a job: its command holds nothing once
    OpsTend counts it as down."""
    machine = Machine(able=False)
    made, job, task = await restarted(machine, stoppable=False)
    assert await made.hold(job.id)
    made.is_gone = lambda node: node == "node-b"
    assert not await made.hold(job.id)
    task.cancel()


async def test_machines_are_asked_together_so_one_that_is_off_delays_no_other():
    machine = Machine()
    made, job, task = await restarted(machine, stoppable=False)
    record = made.store.get(COMMANDS, job.id)
    record["machines"]["node-off"] = record["machines"]["node-b"]
    made.store.put(COMMANDS, job.id, record)
    together = asyncio.Barrier(2)

    class Slow:
        async def commands(self, key, stop=False):
            await asyncio.wait_for(together.wait(), 2)  # only passes if both are asked
            return []

    made.runner_of = lambda node: Slow()
    assert not await made.still_running(job)
    task.cancel()


async def test_taking_over_a_job_seals_its_key_where_it_ran_commands():
    """The leader before may be alive and go on: from here its commands are refused (#953)."""
    machine = Machine()
    made, job, task = await restarted(machine, stoppable=False)
    await made.hold(job.id)
    assert machine.sealed == [machine.key]
    task.cancel()
