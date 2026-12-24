"""A publication and whatever else works on the public entry never run at the same time
(#717): the job that comes second waits and says what it waits for.
"""

import asyncio
from datetime import UTC, datetime, time
from types import SimpleNamespace

import pytest

from opstend import i18n
from opstend.cluster.consensus import Role
from opstend.config import Config
from opstend.core.jobs import FunctionAction, Job, Step
from opstend.core.policy import Autonomy, Category, Policy
from opstend.core.windows import DAYS, Window
from opstend.runtime import Runtime
from test_entry_service import entry

PUBLISH, BACKUP, OTHER = "publication.publish", "workload.backup", "test.other"
APPLY = "entry.apply"


@pytest.fixture
def lead():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.store.put("workload", "entry", entry())
    ran: list[tuple[str, str]] = []  # title and what the job said when it started
    gates: dict[str, asyncio.Event] = {}

    async def execute(params, ctx):
        ran.append((ctx.job.title, ctx.job.message))
        await gates.setdefault(ctx.job.title, asyncio.Event()).wait()
        return {}

    for name in (PUBLISH, BACKUP, OTHER, APPLY):
        rt.registry._actions[name] = FunctionAction(
            name, "x", describe=lambda p: "x", execute=execute
        )
    rt.raft.role, rt.raft.term = Role.LEADER, 7

    async def put(command):
        rt.store.apply(command)

    rt.engine._writer = put

    async def add(title, action, target, **params):
        step = Step(action=action, params=params)
        job = Job(title=title, category="x", target=target, steps=[step])
        job = await rt.engine.preview(job)
        job = await rt.engine.approve(job.id, "admin", job.fingerprint)
        return job.id

    async def rounds(n=10):
        for _ in range(n):
            await rt.dispatch()
            await asyncio.sleep(0.005)

    async def end(title):
        gates.setdefault(title, asyncio.Event()).set()
        await rounds()

    def started():
        return [title for title, _ in ran]

    later = datetime.now(UTC).hour
    closed, opened = (
        Window(days=list(DAYS), start=time((later + shift) % 24, 0), duration_minutes=minutes,
               timezone="UTC")
        for shift, minutes in ((6, 60), (-1, 180))
    )  # fmt: skip

    async def policy(**changes):
        autonomy = {**Policy().autonomy, Category.PATCH: Autonomy.AUTO}
        await rt.save_policy(Policy(autonomy=autonomy, window=opened).model_copy(update=changes))

    async def by_policy(title, action, category, target="workload/entry"):
        """A job the policy approved itself."""
        params = {"workload": "entry"} if action == BACKUP else {}
        step = Step(action=action, params=params)
        job = Job(title=title, category=category, target=target, steps=[step])
        return (await rt.engine.preview(job, auto_approve=True)).id

    written: list[str] = []
    retime = rt.engine.retime

    async def counted(job_id, not_before, message=""):
        written.append(str(message))
        return await retime(job_id, not_before, message)

    rt.engine.retime = counted
    return SimpleNamespace(
        rt=rt, ran=ran, add=add, rounds=rounds, end=end, started=started,
        policy=policy, by_policy=by_policy, written=written, closed=closed,
    )  # fmt: skip


def publish(lead, title, app):
    return lead.add(title, PUBLISH, f"workload/{app}", publication=f"pub-{app}")


def backup(lead):
    return lead.add("Back up Public entry", BACKUP, "workload/entry", workload="entry")


async def test_publishing_waits_for_the_backup_of_the_entry_and_says_so(lead):
    await backup(lead)
    await lead.rounds()
    waiting = await publish(lead, "Publish media", "media")
    await lead.rounds()
    assert lead.started() == ["Back up Public entry"]
    job = lead.rt.engine.get(waiting)
    assert job.message == "Waits until “Back up Public entry” is done."
    token = i18n.current.set("de")
    try:
        assert "Back up Public entry" in str(i18n.stored(job.message, job.i18n["message"]))
    finally:
        i18n.current.reset(token)
    await lead.rounds()
    assert lead.rt.engine.get(waiting).updated_at == job.updated_at, "written once"
    await lead.end("Back up Public entry")
    assert lead.ran[-1] == ("Publish media", ""), "nothing is left of the wait"


async def test_the_backup_of_the_entry_waits_for_a_publication(lead):
    await publish(lead, "Publish media", "media")
    await lead.rounds()
    waiting = await backup(lead)
    await lead.rounds()
    assert lead.started() == ["Publish media"]
    assert "Publish media" in lead.rt.engine.get(waiting).message
    await lead.end("Publish media")
    assert lead.started() == ["Publish media", "Back up Public entry"]


async def test_publications_of_two_applications_go_one_after_the_other(lead):
    await publish(lead, "Publish media", "media")
    await publish(lead, "Publish wiki", "wiki")
    await lead.add("Elsewhere", OTHER, "host/b")
    await lead.rounds()
    assert sorted(lead.started()) == ["Elsewhere", "Publish media"], "another target goes on"
    await lead.end("Publish media")
    assert "Publish wiki" in lead.started()


BEHIND = "Waits until “Publish media” is done."


async def waiting_behind_a_publication(lead, title, action, category):
    """A job of the policy that waits for a publication of a person."""
    await lead.policy()
    await publish(lead, "Publish media", "media")
    await lead.rounds()
    job = await lead.by_policy(title, action, category)
    await lead.rounds()
    assert lead.rt.engine.get(job).message == BEHIND
    return job


async def test_the_wait_is_written_once_and_cleared_once(lead):
    job = await waiting_behind_a_publication(lead, "Back up", BACKUP, "backup")
    await lead.rounds()
    assert lead.written == [BEHIND]
    await lead.end("Publish media")
    await lead.rounds()
    assert lead.written == [BEHIND, ""]
    assert lead.ran[-1] == ("Back up", "")
    assert lead.rt.engine.get(job).message == ""


async def test_a_job_moved_to_the_maintenance_window_no_longer_says_it_waits(lead):
    job = await waiting_behind_a_publication(lead, "Patch", APPLY, "patch")
    await lead.policy(window=lead.closed)
    await lead.rounds()
    moved = lead.rt.engine.get(job)
    assert moved.message == "" and moved.not_before == lead.closed.next_open()[0]
    assert lead.written == [BEHIND, ""], "nothing more is written while it waits for the window"


async def test_the_kill_switch_is_said_instead_of_the_wait(lead):
    job = await waiting_behind_a_publication(lead, "Back up", BACKUP, "backup")
    await lead.policy(kill_switch=True)
    await lead.rounds()
    assert "kill switch" in lead.rt.engine.get(job).message
    assert len(lead.written) == 2, "the wait, then the switch, and nothing each round"


async def test_an_announced_restart_is_said_instead_of_the_wait(lead):
    job = await waiting_behind_a_publication(lead, "Back up", BACKUP, "backup")
    lead.rt.restart_announced = True
    await lead.rounds()
    assert "restarted" in lead.rt.engine.get(job).message
    assert len(lead.written) == 2


async def test_the_wait_goes_when_it_is_over_and_something_else_holds_the_job(lead):
    await lead.policy()
    # The one place for automatic jobs is taken by something that has nothing to do with it.
    await lead.by_policy("Long", OTHER, "restart", target="host/c")
    await lead.rounds()
    await publish(lead, "Publish media", "media")
    await lead.rounds()
    job = await lead.by_policy("Load again", APPLY, "restart")
    await lead.rounds()
    assert lead.rt.engine.get(job).message == BEHIND
    await lead.end("Publish media")
    await lead.rounds()
    assert "Load again" not in lead.started()
    assert lead.rt.engine.get(job).message == ""
    assert lead.written == [BEHIND, ""]
