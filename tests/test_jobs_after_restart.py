"""What a restart, or another leader, does to the order of jobs (#743).

Found on a lab system: the job behind an interrupted one started before that was taken up,
saw its target half made, and said that nothing was to be done.
"""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest

from opstend import notify
from opstend.cluster.consensus import NotLeader, Role
from opstend.config import Config
from opstend.core.jobs import RESUMABLE, FunctionAction, Job, JobState, Step, StepState
from opstend.runtime import STUCK_ROUNDS, Runtime

GOES_ON = sorted(RESUMABLE)[0]  # an action that carries on after a restart
ENDS = "test.other"


@pytest.fixture
def lead():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    ran: list[str] = []
    release = asyncio.Event()
    release.set()

    async def execute(params, ctx):
        ran.append(ctx.job.title)
        await release.wait()
        return {}

    for name in (GOES_ON, ENDS):
        rt.registry._actions[name] = FunctionAction(
            name, "x", describe=lambda p: "x", execute=execute
        )
    rt.raft.role, rt.raft.term = Role.LEADER, 7

    async def put(command):
        rt.store.apply(command)

    rt.engine._writer = put

    async def add(title, target="host/a", action=ENDS, interrupted=False):
        job = Job(title=title, category="x", target=target, steps=[Step(action=action)])
        job = await rt.engine.preview(job)
        job = await rt.engine.approve(job.id, "admin", job.fingerprint)
        if interrupted:  # as the leader before left it: running, in an earlier term
            job.steps[0].state = StepState.RUNNING
            job.state, job.term = JobState.RUNNING, 6
            rt.store.put("job", job.id, job)
        return job.id

    async def rounds(n=30):
        for _ in range(n):
            await rt.dispatch()
            await asyncio.sleep(0.005)

    return SimpleNamespace(rt=rt, ran=ran, add=add, rounds=rounds, release=release)


async def test_a_target_stays_taken_until_the_interrupted_job_is_taken_up(lead):
    await lead.add("older, waits")
    await lead.add("elsewhere", "host/b")
    await lead.add("interrupted", action=GOES_ON, interrupted=True)
    await lead.rounds(5)
    assert lead.ran == ["elsewhere"], "another target is not held up"
    await lead.rt._adopt_jobs()
    await lead.rounds()
    assert lead.ran == ["elsewhere", "interrupted", "older, waits"]


async def test_several_interrupted_jobs_all_go_before_what_waits(lead):
    for host in "ab":
        await lead.add(f"waits {host}", f"host/{host}")
    for host in "ab":
        await lead.add(f"interrupted {host}", f"host/{host}", GOES_ON, interrupted=True)
    await lead.rounds(5)
    assert lead.ran == []
    await lead.rt._adopt_jobs()
    await lead.rounds()
    assert lead.ran[:2] == ["interrupted a", "interrupted b"]
    assert sorted(lead.ran[2:]) == ["waits a", "waits b"]


async def test_an_interrupted_job_without_a_place_keeps_its_target(lead, monkeypatch):
    monkeypatch.setattr("opstend.runtime.MAX_PERSONAL", 1)
    lead.release.clear()
    await lead.add("holds the place", "host/b", GOES_ON, interrupted=True)
    await lead.add("interrupted", "host/a", GOES_ON, interrupted=True)
    waits = Job(title="waits", category="x", target="host/a", steps=[Step(action=ENDS)])
    await lead.rt.engine.preview(waits, auto_approve=True)  # another kind of place is free
    await lead.rt._adopt_jobs()
    await lead.rounds(5)
    assert lead.ran == ["holds the place"]
    lead.release.set()
    await lead.rounds()
    assert lead.ran == ["holds the place", "interrupted", "waits"]


async def test_an_interrupted_job_that_waits_for_one_target_keeps_the_others(lead, monkeypatch):
    """A copy under test uses one of its targets for now; the other is still half made."""
    busy = {"host/copy"}
    monkeypatch.setattr(lead.rt.reviews, "touching", lambda: busy)
    touches = lead.rt._touches
    monkeypatch.setattr(
        lead.rt,
        "_touches",
        lambda job: touches(job) | ({"host/copy"} if job.title == "interrupted" else set()),
    )
    await lead.add("waits")
    await lead.add("interrupted", action=GOES_ON, interrupted=True)
    await lead.rt._adopt_jobs()
    await lead.rounds(5)
    assert lead.ran == []
    busy.clear()
    await lead.rounds()
    assert lead.ran == ["interrupted", "waits"]


async def test_what_does_not_go_on_ends_and_frees_its_target(lead):
    left = await lead.add("interrupted", interrupted=True)
    await lead.add("waits")
    await lead.rounds(5)
    assert lead.ran == []
    await lead.rt._adopt_jobs()
    await lead.rounds()
    assert lead.rt.engine.get(left).state == JobState.FAILED
    assert lead.ran == ["waits"]


async def test_a_job_that_cannot_be_taken_up_ends_and_holds_nobody_up(lead, monkeypatch):
    broken = await lead.add("broken", action=GOES_ON, interrupted=True)
    await lead.add("waits")
    await lead.add("interrupted", "host/b", GOES_ON, interrupted=True)
    taken_up = lead.rt.engine._abandoned

    async def fails(job):
        if job.id == broken:
            raise RuntimeError("the action does not know its parameters any more")
        await taken_up(job)

    monkeypatch.setattr(lead.rt.engine, "_abandoned", fails)
    await lead.rt._adopt_jobs()
    ended = lead.rt.engine.get(broken)
    assert ended.state == JobState.FAILED and ended.steps[0].state == StepState.FAILED
    assert "Check the target" in str(ended.message)
    await lead.rounds()
    assert sorted(lead.ran) == ["interrupted", "waits"]


def fails_once(lead, monkeypatch) -> list[str]:
    """The replicated write refuses the next command for a moment."""
    put, refused = lead.rt.engine._writer, []

    async def once(command):
        if not refused:
            refused.append(command["id"])
            raise NotLeader(None)
        await put(command)

    monkeypatch.setattr(lead.rt.engine, "_writer", once)
    return refused


async def test_a_write_that_fails_once_leaves_the_job_for_the_next_round(lead, monkeypatch):
    left = await lead.add("interrupted", action=GOES_ON, interrupted=True)
    await lead.add("waits")
    refused = fails_once(lead, monkeypatch)
    await lead.rt._adopt_jobs()
    assert refused == [left]
    assert lead.rt.engine.get(left).state == JobState.RUNNING
    await lead.rounds(5)
    assert lead.ran == [], "its target stays taken"
    await lead.rt._adopt_jobs()
    await lead.rounds()
    assert lead.ran == ["interrupted", "waits"]


async def test_a_job_that_ends_with_its_node_ends_also_after_a_write_failed(lead, monkeypatch):
    left = await lead.add("interrupted", interrupted=True)
    fails_once(lead, monkeypatch)
    await lead.rt._adopt_jobs()
    await lead.rt._adopt_jobs()
    ended = lead.rt.engine.get(left)
    assert ended.state == JobState.FAILED and "Check the target" in str(ended.message)


async def test_while_the_write_fails_no_other_job_gets_the_target(lead, monkeypatch):
    left = await lead.add("interrupted", action=GOES_ON, interrupted=True)
    await lead.add("waits")
    put = lead.rt.engine._writer

    async def down(_command):
        raise NotLeader(None)

    monkeypatch.setattr(lead.rt.engine, "_writer", down)
    for _ in range(3):
        await lead.rt._adopt_jobs()
    monkeypatch.setattr(lead.rt.engine, "_writer", put)
    await lead.rounds(5)
    assert lead.ran == [] and lead.rt.engine.get(left).state == JobState.RUNNING
    await lead.rt._adopt_jobs()
    await lead.rounds()
    assert lead.ran == ["interrupted", "waits"]


async def test_an_error_of_the_job_itself_still_ends_it(lead, monkeypatch):
    broken = await lead.add("broken", action=GOES_ON, interrupted=True)

    def unknown(_job):
        raise KeyError("the parameters this action needs are not there")

    monkeypatch.setattr(lead.rt.engine, "survives_restart", unknown)
    await lead.rt._adopt_jobs()
    assert lead.rt.engine.get(broken).state == JobState.FAILED


async def test_an_error_after_the_write_is_not_taken_for_a_failed_write(lead, monkeypatch):
    left = await lead.add("interrupted", action=GOES_ON, interrupted=True)

    def listener(_job):
        raise RuntimeError("a page that went away")

    monkeypatch.setattr(lead.rt.engine, "_listeners", [listener])
    with pytest.raises(RuntimeError, match="went away"):
        await lead.rt.engine.adopt(left)
    assert lead.rt.engine.get(left).state == JobState.SCHEDULED


async def test_a_takeover_that_never_gets_written_is_told_once_and_then_goes(lead, monkeypatch):
    """#779: the job stays as it is, and somebody hears of it: once, with the job and why."""
    rt = lead.rt
    left = await lead.add("Restart the wiki", action=GOES_ON, interrupted=True)
    put = rt.engine._writer

    async def down(_command):
        raise RuntimeError("the majority did not answer")

    async def write(command):
        rt.store.apply(command)

    sent: list[str] = []

    async def deliver(channel, message, token=None, transport=None):
        sent.append(f"{message['title']} {message['message']}")

    monkeypatch.setattr(rt.engine, "_writer", down)
    monkeypatch.setattr(rt, "write", write)
    monkeypatch.setattr(notify, "deliver", deliver)
    monkeypatch.setattr(notify, "SETTLE", timedelta(0))
    rt.store.set_meta(notify.CONFIG, notify.Channel(enabled=True, topic="t").model_dump_json())
    for _ in range(STUCK_ROUNDS - 1):
        await rt._adopt_jobs()
    assert not rt.incidents, "one bad moment is no news"
    for _ in range(3):
        await rt._adopt_jobs()
        await rt._notify()
    [incident] = rt.incidents
    assert incident["state"] == "needs_operator" and incident["job_id"] == left
    assert "Restart the wiki" in incident["title"]
    assert "the majority did not answer" in incident["detail"]
    assert len(sent) == 1, sent
    assert rt.engine.get(left).state == JobState.RUNNING
    monkeypatch.setattr(rt.engine, "_writer", put)
    await rt._adopt_jobs()
    assert not rt.incidents


async def test_the_message_is_not_repeated_while_nothing_can_be_stored(lead, monkeypatch):
    rt = lead.rt
    await lead.add("Restart the wiki", action=GOES_ON, interrupted=True)

    async def down(_command):
        raise NotLeader(None)

    sent: list[str] = []

    async def deliver(channel, message, token=None, transport=None):
        sent.append(message["title"])

    monkeypatch.setattr(rt.engine, "_writer", down)
    monkeypatch.setattr(rt, "write", down)
    monkeypatch.setattr(notify, "deliver", deliver)
    monkeypatch.setattr(notify, "SETTLE", timedelta(0))
    rt.store.set_meta(notify.CONFIG, notify.Channel(enabled=True, topic="t").model_dump_json())
    for _ in range(STUCK_ROUNDS):
        await rt._adopt_jobs()
    for _ in range(3):
        with pytest.raises(NotLeader):
            await rt._notify()
    assert len(sent) == 1, sent
