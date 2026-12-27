"""A task of a job that a later leader has taken over touches nothing any more (#953).

It may still be waiting on the node that led before: its way back must not remove or
start anything, as the application may live where the task would put things back."""

import asyncio
import contextlib
from types import SimpleNamespace

import pytest

from opstend.cluster.consensus import RaftNode, Role
from opstend.core import inflight
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, Job, JobState, Step
from opstend.core.store import Store
from opstend.workloads import move
from test_move import Host, workload


class Machine(Host):
    run = inflight.counted(Host.run)  # as every runner that reaches a machine


class Moving:
    """A move as a job, cut off in the middle of one of its two copies."""

    def __init__(self, hang: str) -> None:
        self.log: list[str] = []
        self.writes: list[str] = []
        self.term, self.leader, self.quorum = 1, True, True
        self.hanging = asyncio.Event()
        self.answer = asyncio.Event()
        self.failure: Exception | None = None
        registry = ActionRegistry()

        async def pull(target, volume, source, export, import_):
            if ("previous" in export) == (hang == "final"):
                self.hanging.set()
                await self.answer.wait()
                if self.failure:
                    raise self.failure
            return {"manifest": {"started": 1, "files": {}}, "bytes": 10}

        async def moved(p, ctx):
            w = workload(address="10.0.0.60/24")
            await move.move(
                w,
                w.model_copy(update={"host_id": "linux:b"}),
                move.Side("linux:a", "node-a", "10.0.0.1", Machine(self.log, "a")),
                move.Side("linux:b", "node-b", "10.0.0.2", Machine(self.log, "b")),
                [],
                {},
                None,
                pull,
                settle=0,
            )
            return {}

        registry.register(FunctionAction("x.move", "x", describe=lambda p: "move", execute=moved))
        self.store = Store()

        async def write(command):
            self.writes.append(command["kind"])
            if command["op"] == "put":
                self.store.put(command["kind"], command["id"], command["data"])
            else:
                self.store.delete(command["kind"], command["id"])

        self.engine = Engine(
            self.store,
            AuditLog(),
            registry,
            term=lambda: self.term,
            is_leader=lambda: self.leader,
            unrivalled=lambda: self.quorum,
            writer=write,
        )

    async def start(self) -> tuple[Job, asyncio.Task]:
        job = Job(
            title="j",
            category="deploy",
            target="t",
            steps=[Step(title="move", action="x.move", effect="move")],
        )
        await self.engine.preview(job)
        await self.engine.approve(job.id, "ann")
        task = asyncio.create_task(self.engine.run(job.id))
        await asyncio.wait_for(self.hanging.wait(), 2)
        return job, task

    def mark(self) -> tuple[int, int]:
        return len(self.log), len(self.writes)

    def since(self, mark) -> tuple[list[str], list[str]]:
        return self.log[mark[0] :], self.writes[mark[1] :]


def taken_over(fleet: Moving) -> None:
    fleet.term, fleet.leader = 2, False


async def over(task: asyncio.Task) -> None:
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)


@pytest.mark.parametrize("hang", ["first", "final"])
@pytest.mark.parametrize("how", ["cancelled", "time limit", "service stop"])
async def test_a_task_of_a_job_taken_over_runs_no_command_and_writes_nothing(hang, how):
    fleet = Moving(hang)
    _job, task = await fleet.start()
    taken_over(fleet)
    before = fleet.mark()
    if how == "time limit":
        fleet.failure = TimeoutError("the copy took too long")
        fleet.answer.set()
    else:
        task.cancel()
        if how == "service stop":  # asked again while it goes down
            await asyncio.sleep(0)
            task.cancel()
    await over(task)
    assert task.done()
    assert fleet.since(before) == ([], [])


async def test_a_task_that_goes_on_after_the_takeover_runs_nothing_either():
    fleet = Moving("first")
    _job, task = await fleet.start()
    taken_over(fleet)
    before = fleet.mark()
    fleet.answer.set()  # the copy came through after all
    await over(task)
    assert fleet.since(before) == ([], [])


async def test_a_new_term_of_the_same_node_counts_as_taken_over():
    fleet = Moving("final")
    _job, task = await fleet.start()
    fleet.term = 3
    before = fleet.mark()
    task.cancel()
    await over(task)
    assert fleet.since(before) == ([], [])


async def test_a_node_without_a_majority_waits_before_it_puts_anything_back():
    fleet = Moving("final")
    _job, task = await fleet.start()
    fleet.quorum = False  # cut off, and no later term heard of yet
    before = fleet.mark()
    fleet.failure = TimeoutError("lost")
    fleet.answer.set()
    await asyncio.sleep(0.2)
    assert fleet.since(before)[0] == []
    taken_over(fleet)  # back in touch: another one led meanwhile
    await over(task)
    assert fleet.since(before) == ([], [])


async def test_a_majority_back_in_the_same_term_lets_the_way_back_run():
    fleet = Moving("final")
    job, task = await fleet.start()
    fleet.quorum = False
    fleet.failure = TimeoutError("lost")
    fleet.answer.set()
    await asyncio.sleep(0.2)
    fleet.quorum = True
    await over(task)
    assert any("a: podman start" in line for line in fleet.log)
    assert fleet.engine.get(job.id).state == JobState.FAILED


async def test_a_person_ending_the_move_still_gets_it_taken_back():
    fleet = Moving("final")
    job, task = await fleet.start()
    before = fleet.mark()
    await fleet.engine.end(job.id, "ann")
    await over(task)
    commands = fleet.since(before)[0]
    assert any("a: podman start" in line for line in commands)
    assert fleet.engine.get(job.id).state == JobState.FAILED


async def test_commands_of_the_way_back_carry_the_key_of_the_job():
    seen: list[str] = []

    async def way() -> None:
        seen.append(inflight.key())

    commands = inflight.Commands(key="k1")
    token = inflight.CURRENT.set(commands)
    try:
        await inflight.to_the_end(way())
    finally:
        inflight.CURRENT.reset(token)
    assert seen == ["k1"]


async def test_bringing_back_stops_as_well_once_another_node_leads():
    """What a leader does outside a job (`comeback`) is held to its term the same way."""
    log: list[str] = []
    term = [1]
    machine = Machine(log, "a")
    with inflight.led(leads=lambda: term[0] == 1, heard=lambda: True):
        await machine.run(["podman", "start", "x"])
        term[0] = 2
        assert inflight.deposed()
        with pytest.raises(asyncio.CancelledError):
            await machine.run(["podman", "rm", "x"])
    assert log == ["a: podman start x"] and not inflight.deposed()


async def test_being_taken_over_ends_that_round_but_not_the_task_around_it():
    log: list[str] = []
    with inflight.led(leads=lambda: False, heard=lambda: True):
        await Machine(log, "a").run(["podman", "rm", "x"])
    assert not log  # and here the background loop goes on
    assert asyncio.current_task().cancelling() == 0


async def test_the_engine_tells_which_of_its_tasks_another_leader_overtook():
    fleet = Moving("first")
    job, task = await fleet.start()
    assert not fleet.engine.taken_over(job.id)
    fleet.term = 3  # led again here, after another node did
    assert fleet.engine.taken_over(job.id) and not fleet.engine.taken_over("unknown")
    before = fleet.mark()
    task.cancel()  # what the runtime then does, so that nothing waits for it
    await over(task)
    assert fleet.since(before) == ([], [])
    assert not fleet.engine.taken_over(job.id)


@pytest.mark.parametrize(
    ("voters", "weak", "unheard", "rival"),
    [
        (["me"], None, [], False),  # one node
        (["me", "b"], None, ["b"], False),  # the other of two is down: nobody else can lead
        (["me", "b"], "b", ["b"], False),  # the one with half a vote is down
        (["me", "b"], "me", ["b"], True),  # the one with the full vote may lead by itself
        (["me", "b", "c"], None, ["b"], False),
        (["me", "b", "c"], None, ["b", "c"], True),  # cut off: the two may have gone on
    ],
)
def test_whether_another_node_could_lead_without_this_one(voters, weak, unheard, rival):
    now = [1000.0]
    node = RaftNode.__new__(RaftNode)
    node.id, node.role = "me", Role.LEADER
    node.voters, node.weak = voters, weak
    node.config = SimpleNamespace(silent_after=10.0)
    node.clock = lambda: now[0]
    node._heard = {v: now[0] for v in voters if v not in unheard}
    assert node.rival_possible is rival


async def test_a_refused_way_back_is_said_once_per_job(caplog):
    commands = inflight.Commands(job="abc123", leads=lambda: False)
    token = inflight.CURRENT.set(commands)
    try:
        for _ in range(3):

            async def way() -> None:
                raise AssertionError("must not run")

            with pytest.raises(asyncio.CancelledError):
                await inflight.to_the_end(way())
    finally:
        inflight.CURRENT.reset(token)
    said = [r.message for r in caplog.records if "another node leads" in r.message]
    assert len(said) == 1 and "abc123" in said[0]
