"""Before a self-update restarts the service, the web app hears of it."""

import asyncio
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.updates import selfupdate


def test_an_announced_restart_reaches_the_web_app(tmp_path, monkeypatch):
    rt = Runtime(Config(data_dir=str(tmp_path)), demo=True, demo_delay=0.0)
    root, real = tmp_path, selfupdate.announced
    monkeypatch.setattr(selfupdate, "announced", lambda: real(root))
    with TestClient(build_app(rt)) as client:
        events = rt.subscribe()
        asyncio.run(rt._watch_restart())
        assert client.get("/api/session").json()["restart"] is None

        selfupdate.announce(root, "9.9.9", 10)
        asyncio.run(rt._watch_restart())
        told = client.get("/api/session").json()["restart"]
        assert told["version"] == "9.9.9"
        at = datetime.fromisoformat(told["at"])
        assert timedelta(0) < at - datetime.now(UTC) <= timedelta(seconds=10)
        seen = [events.get_nowait() for _ in range(events.qsize())]
        assert {"type": "restart", **told} in seen
        # Said once, not every round.
        asyncio.run(rt._watch_restart())
        assert events.qsize() == 0

        (root / selfupdate.ANNOUNCED).unlink()
        asyncio.run(rt._watch_restart())
        assert client.get("/api/session").json()["restart"] is None


async def test_while_a_restart_is_announced_jobs_it_would_break_wait(tmp_path, monkeypatch):
    """The leader starts no job during the announcement that the restart would cut off,
    and lists those running, so that the update lets them finish first. Jobs that carry
    on by themselves after a restart (such as the update itself) still start."""
    from opstend.cluster.consensus import Role
    from opstend.core import jobs
    from opstend.core.jobs import FunctionAction, Job, JobState, Step

    data = tmp_path / "data"
    data.mkdir()
    rt = Runtime(Config(data_dir=str(data)), demo=True, demo_delay=0.0)
    rt.raft.role = Role.LEADER

    async def put(command):
        rt.store.apply(command)

    rt.engine._writer = put
    monkeypatch.setattr(rt, "write", put)
    monkeypatch.setattr(jobs, "RESUMABLE", frozenset({"test.resumes"}))
    root, real = tmp_path / "opt", selfupdate.announced
    root.mkdir()
    monkeypatch.setattr(selfupdate, "announced", lambda: real(root))
    release = asyncio.Event()

    async def slow(params, ctx):
        await release.wait()
        return {}

    async def quick(params, ctx):
        return {}

    rt.registry.register(
        FunctionAction("test.slow", "deploy", describe=lambda p: "x", execute=slow)
    )
    rt.registry.register(
        FunctionAction("test.resumes", "deploy", describe=lambda p: "x", execute=quick)
    )

    async def job(title, action, target):
        made = await rt.engine.preview(
            Job(title=title, category="deploy", target=target, steps=[Step(action=action)])
        )
        return await rt.engine.approve(made.id, "admin")

    def state(j):
        return rt.engine.get(j.id).state

    running = await job("Back up files", "test.slow", "workload/a")
    await rt.dispatch()
    await asyncio.sleep(0)
    assert state(running) == JobState.RUNNING

    selfupdate.announce(root, "9.9.9", 300)
    await rt._watch_restart()
    assert rt.restart_announced["jobs"] == 1
    assert selfupdate.running_jobs(data / selfupdate.HOLDS) == ["Back up files"]

    held = await job("Deploy b", "test.slow", "workload/b")
    resumes = await job("Update", "test.resumes", "workload/c")
    await rt.dispatch()
    await asyncio.sleep(0.05)
    assert state(held) == JobState.SCHEDULED, "would be cut off: waits for the restart"
    assert state(resumes) == JobState.SUCCEEDED

    release.set()
    await asyncio.sleep(0.05)
    assert state(running) == JobState.SUCCEEDED
    await rt._watch_restart()
    assert "jobs" not in rt.restart_announced
    assert selfupdate.running_jobs(data / selfupdate.HOLDS) == []

    (root / selfupdate.ANNOUNCED).unlink()
    await rt._watch_restart()
    assert not (data / selfupdate.HOLDS).exists()
    await rt.dispatch()
    await asyncio.sleep(0.05)
    assert state(held) == JobState.SUCCEEDED


async def test_the_new_process_does_not_repeat_the_announcement_it_restarted_for(
    tmp_path, monkeypatch
):
    """Regression (lab): the updater removes the announcement only once the new version
    answers. Meanwhile the new process read it, started the jobs held for the restart
    and then said it waited for them."""
    data = tmp_path / "data"
    data.mkdir()
    rt = Runtime(Config(data_dir=str(data)), demo=True, demo_delay=0.0)
    root, real = tmp_path / "opt", selfupdate.announced
    root.mkdir()
    monkeypatch.setattr(selfupdate, "announced", lambda: real(root))
    selfupdate.announce(root, "9.9.9", 0, at=rt.started_at - timedelta(seconds=1))
    await rt._watch_restart()
    assert rt.restart_announced is None, "not said again"
    assert rt.restart_finishing, "but jobs that need the agent still wait for its restart"
    (root / selfupdate.ANNOUNCED).unlink()
    await rt._watch_restart()
    assert not rt.restart_finishing
