"""A person ends a running job (#839)."""

import asyncio

import pytest

from opstend.core import inflight
from opstend.core.audit import AuditLog
from opstend.core.jobs import (
    ActionRegistry,
    Engine,
    FunctionAction,
    Job,
    JobState,
    Refused,
    Step,
    StepState,
)
from opstend.core.store import Store


class Command:
    """One command on a machine, with a limit, that ends when the test says so."""

    timeout = 120.0

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.done = asyncio.Event()

    @inflight.counted
    async def run(self, *, timeout: float = 300) -> None:
        self.started.set()
        await self.done.wait()


class Fleet:
    def __init__(self) -> None:
        self.log: list[str] = []
        self.command = Command()
        self.waiting = asyncio.Event()
        self.stuck_back = False
        registry = ActionRegistry()
        self.add(registry, "do", undo=True)
        self.add(registry, "keeps", undo=False)

        async def wait(p, ctx):  # no command: a plain wait without end
            self.waiting.set()
            await asyncio.Event().wait()
            return {}

        async def command(p, ctx):
            await self.command.run()
            self.log.append("after the command")
            await self.command.run()  # must not start
            return {}

        registry.register(FunctionAction("x.wait", "x", describe=lambda p: "wait", execute=wait))
        registry.register(
            FunctionAction("x.command", "x", describe=lambda p: "command", execute=command)
        )
        self.engine = Engine(Store(), AuditLog(), registry)

    def add(self, registry, name, undo):
        async def run(p, ctx):
            self.log.append(name)
            return {}

        async def back(p, ctx, result):
            self.log.append(f"back {name}")
            if self.stuck_back:
                await asyncio.Event().wait()

        registry.register(
            FunctionAction(
                f"x.{name}", "x", describe=lambda p: name, execute=run, undo=back if undo else None
            )
        )

    async def start(self, *actions: str) -> tuple[Job, asyncio.Task]:
        steps = [Step(action=f"x.{a}") for a in actions]
        job = await self.engine.preview(Job(title="t", category="x", target="y", steps=steps))
        await self.engine.approve(job.id, "admin", job.fingerprint)
        return job, asyncio.create_task(self.engine.run(job.id))


async def test_the_preview_says_what_stays_and_ending_takes_back_the_rest():
    fleet = Fleet()
    job, task = await fleet.start("do", "keeps", "wait", "do")
    await fleet.waiting.wait()
    said = fleet.engine.end_preview(job.id)
    assert said["running"] == ["wait"] and said["not_started"] == ["do"]
    assert said["takes_back"] == ["do"] and said["stays"] == ["keeps"]
    with pytest.raises(Refused):
        await fleet.engine.end(job.id, "anna", "another")
    await fleet.engine.end(job.id, "anna", said["fingerprint"])
    ended = await task
    assert ended.state == JobState.FAILED and ended.ended_by == "anna"
    assert [s.state for s in ended.steps] == [
        StepState.ROLLED_BACK, StepState.DONE, StepState.FAILED, StepState.SKIPPED,
    ]  # fmt: skip
    assert "Ended by anna" in str(ended.message) and "partly stay" in str(ended.message)
    assert fleet.log == ["do", "keeps", "back do"]
    assert any(
        e["action"] == "job.end" and e["actor"] == "anna" for e in fleet.engine.audit.entries()
    )


async def test_a_job_with_a_way_back_for_everything_ends_rolled_back():
    fleet = Fleet()
    job, task = await fleet.start("do", "wait")
    await fleet.waiting.wait()
    await fleet.engine.end(job.id, "anna")
    ended = await task
    assert ended.state == JobState.ROLLED_BACK and "taken back" in str(ended.message)


async def test_it_does_not_end_while_a_command_is_under_way():
    fleet = Fleet()
    job, task = await fleet.start("do", "command")
    await fleet.command.started.wait()
    assert 290 < fleet.engine.end_preview(job.id)["wait_seconds"] <= 300
    await fleet.engine.end(job.id, "anna")
    await asyncio.sleep(0.5)
    now = fleet.engine.get(job.id)
    assert now.state == JobState.RUNNING and "Being ended by anna" in str(now.message)
    assert not task.done() and fleet.log == ["do"]
    fleet.command.done.set()
    ended = await asyncio.wait_for(task, 5)
    assert ended.state == JobState.FAILED or ended.state == JobState.ROLLED_BACK
    assert fleet.log == ["do", "after the command", "back do"]


async def test_ending_again_stops_a_way_back_that_hangs():
    fleet = Fleet()
    fleet.stuck_back = True
    job, task = await fleet.start("do", "wait")
    await fleet.waiting.wait()
    await fleet.engine.end(job.id, "anna")
    while "back do" not in fleet.log:
        await asyncio.sleep(0.01)
    await fleet.engine.end(job.id, "anna")
    ended = await asyncio.wait_for(task, 5)
    assert ended.state == JobState.FAILED
    assert "before everything was taken back" in str(ended.message)


async def test_a_job_nothing_runs_ends_and_frees_its_target():
    fleet = Fleet()
    job = await fleet.engine.preview(
        Job(title="t", category="x", target="y", steps=[Step(action="x.do")])
    )
    with pytest.raises(Refused):
        fleet.engine.end_preview(job.id)
    job.state, job.steps[0].state = JobState.RUNNING, StepState.RUNNING
    fleet.engine.store.put("job", job.id, job)
    ended = await fleet.engine.end(job.id, "anna")
    assert ended.state == JobState.FAILED and "Ended by anna" in str(ended.message)


async def test_a_job_being_ended_does_not_carry_on_after_a_restart(monkeypatch):
    fleet = Fleet()
    monkeypatch.setattr(fleet.engine.registry, "carries_on", lambda step: True)
    job = await fleet.engine.preview(
        Job(title="t", category="x", target="y", steps=[Step(action="x.do")])
    )
    job.state, job.ended_by = JobState.RUNNING, "anna"
    fleet.engine.store.put("job", job.id, job)
    assert (await fleet.engine.adopt(job.id)).state == JobState.FAILED


async def test_a_stopping_service_is_not_swallowed_by_a_job_being_ended():
    fleet = Fleet()
    job, task = await fleet.start("do", "command")
    await fleet.command.started.wait()
    await fleet.engine.end(job.id, "anna")
    task.cancel()  # the service stops while the command is still under way
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert fleet.engine.get(job.id).state == JobState.RUNNING, "the next leader says how it ended"
    assert fleet.log == ["do"], "nothing is taken back while stopping"


async def test_a_stopping_service_also_stops_the_way_back():
    fleet = Fleet()
    fleet.stuck_back = True
    job, task = await fleet.start("do", "wait")
    await fleet.waiting.wait()
    await fleet.engine.end(job.id, "anna")
    while "back do" not in fleet.log:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)


async def test_a_job_that_finishes_while_being_ended_is_saved_as_done(monkeypatch):
    fleet = Fleet()

    async def one(p, ctx):
        await fleet.command.run()
        return {}

    fleet.engine.registry.register(
        FunctionAction("x.one", "x", describe=lambda p: "one", execute=one)
    )
    save = fleet.engine._save

    async def slow(job):
        if job.state == JobState.SUCCEEDED:
            await asyncio.sleep(0.6)  # longer than the watcher looks
        await save(job)

    monkeypatch.setattr(fleet.engine, "_save", slow)
    job, task = await fleet.start("one")
    await fleet.command.started.wait()
    await fleet.engine.end(job.id, "anna")
    fleet.command.done.set()
    assert (await asyncio.wait_for(task, 5)).state == JobState.SUCCEEDED
    assert fleet.engine.get(job.id).state == JobState.SUCCEEDED


async def test_a_job_that_is_just_starting_can_be_ended(monkeypatch):
    fleet = Fleet()
    save, gate, saving = fleet.engine._save, asyncio.Event(), asyncio.Event()

    async def slow(job):
        first = job.state == JobState.RUNNING and not saving.is_set()
        await save(job)
        if first:
            saving.set()
            await gate.wait()

    monkeypatch.setattr(fleet.engine, "_save", slow)
    job, task = await fleet.start("do")
    await saving.wait()
    await fleet.engine.end(job.id, "anna")
    await asyncio.sleep(0.5)
    gate.set()
    await asyncio.wait_for(task, 5)
    assert fleet.engine.get(job.id).state == JobState.FAILED
    assert fleet.log == [], "no step started"
