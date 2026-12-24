"""An update of OpsTend waits for jobs its restart would cut off, and gives up rather than
cutting them off (#583).

Seen on two nodes: a rollout and a change of the AI model ran at the same time; only luck
kept the restart from ending the model change half-way.
"""

import asyncio
from types import SimpleNamespace

import pytest

from opstend import actions
from opstend.cluster.consensus import Role
from opstend.config import Config
from opstend.core.jobs import FunctionAction, Job, JobState, Step, StepState, Untouched
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.updates import selfupdate

SLOW = "test.slow"  # does not carry on after a restart
UPDATE = "opstend.self_update"


@pytest.fixture
def lead(tmp_path, monkeypatch):
    """A leading node whose own machine can announce a restart."""
    data, root = tmp_path / "data", tmp_path / "opt"
    data.mkdir()
    root.mkdir()
    rt = Runtime(Config(data_dir=str(data)), demo=True, demo_delay=0.0)
    rt.raft.role, rt.raft.leader_id = Role.LEADER, rt.config.node.id
    real = selfupdate.announced
    monkeypatch.setattr(selfupdate, "announced", lambda: real(root))

    async def put(command):
        rt.store.apply(command)

    rt.engine._writer = put
    monkeypatch.setattr(rt, "write", put)
    for doc in rt.store.list("job"):  # the demo's own
        rt.store.delete("job", doc["id"])
    release = asyncio.Event()

    async def slow(params, ctx):
        await release.wait()
        return {}

    rt.registry.register(FunctionAction(SLOW, "deploy", describe=lambda p: "x", execute=slow))
    rt.registry._actions[UPDATE] = FunctionAction(
        UPDATE, "upgrade", describe=lambda p: "x", execute=slow
    )

    async def add(title, *steps, target="workload/a"):
        made = await rt.engine.preview(
            Job(title=title, category="deploy", target=target, steps=list(steps))
        )
        return await rt.engine.approve(made.id, "admin")

    async def rounds(n=5):
        for _ in range(n):
            await rt._watch_restart()
            await rt.dispatch()
            await asyncio.sleep(0.005)

    return SimpleNamespace(
        rt=rt, root=root, data=data, add=add, rounds=rounds, release=release,
        get=lambda j: rt.engine.get(j.id),
    )  # fmt: skip


async def test_a_held_job_says_what_it_waits_for_and_starts_afterwards(lead):
    selfupdate.announce(lead.root, "9.9.9", 300)
    await lead.rounds(1)
    held = await lead.add("Deploy", Step(action=SLOW))
    await lead.rounds()
    assert lead.get(held).state == JobState.SCHEDULED
    assert "after OpsTend has restarted" in lead.get(held).message
    written = lead.get(held).updated_at
    await lead.rounds()
    assert lead.get(held).updated_at == written, "said once, not every round"

    (lead.root / selfupdate.ANNOUNCED).unlink()  # the update gave up
    await lead.rounds()
    assert lead.get(held).state == JobState.RUNNING
    assert lead.get(held).message == ""
    lead.release.set()
    await lead.rounds()


async def test_a_held_job_the_policy_approved_says_so_too(lead):
    selfupdate.announce(lead.root, "9.9.9", 300)
    await lead.rounds(1)
    made = await lead.rt.engine.preview(
        Job(title="Deploy", category="restart", target="workload/a", steps=[Step(action=SLOW)]),
        auto_approve=True,
    )
    await lead.rounds()
    assert "after OpsTend has restarted" in lead.get(made).message
    written = lead.get(made).updated_at
    await lead.rounds()
    assert lead.get(made).updated_at == written


async def test_a_rollout_does_not_wait_for_itself(lead):
    """Its later steps may be ones a restart would cut off (the firmware of a switch); they
    have not begun, so the rollout carries on with them afterwards."""
    rollout = await lead.add(
        "Rollout",
        Step(action=UPDATE, params={"node": lead.rt.config.node.id, "version": "9.9.9"}),
        Step(action="network.device_upgrade", params={"device": "d"}),
        target="fleet",
    )
    other = await lead.add("Change the model", Step(action=SLOW))
    await lead.rounds()
    assert [j["title"] for j in lead.rt._cut_off_by_restart()] == ["Change the model"]
    assert lead.rt.engine.survives_restart(lead.get(rollout))
    assert not lead.rt.engine.survives_restart(lead.get(other))
    lead.release.set()
    await lead.rounds()


def test_a_step_that_began_is_not_run_again_after_a_restart():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    job = Job(title="r", category="upgrade", target="fleet", steps=[
        Step(action=UPDATE, state=StepState.DONE),
        Step(action="network.device_upgrade", state=StepState.RUNNING),
    ])  # fmt: skip
    assert not rt.engine.survives_restart(job)


async def test_a_job_with_another_update_step_is_never_held_up_by_itself(lead):
    """Whatever else it holds: waiting for itself, it would never be done."""
    odd = await lead.add(
        "Odd",
        Step(action=UPDATE, params={"node": lead.rt.config.node.id, "version": "9.9.9"}),
        Step(action=SLOW),
    )
    await lead.rounds()
    assert lead.get(odd).state == JobState.RUNNING
    assert lead.rt._cut_off_by_restart() == []
    lead.release.set()
    await lead.rounds()


async def test_a_withdrawn_restart_is_told_to_the_web_app(lead):
    events = lead.rt.subscribe()
    selfupdate.announce(lead.root, "9.9.9", 300)
    await lead.rt._watch_restart()
    (lead.root / selfupdate.ANNOUNCED).unlink()
    await lead.rt._watch_restart()
    await lead.rt._watch_restart()
    seen = [events.get_nowait() for _ in range(events.qsize())]
    assert [e["version"] for e in seen if e["type"] == "restart"] == ["9.9.9", None]


async def test_the_preview_names_the_jobs_in_the_way(lead):
    here = lead.rt.config.node.id
    running = await lead.add("Change the model", Step(action=SLOW))
    await lead.rounds()
    await lead.add("Deploy", Step(action=SLOW), target="workload/b")
    await lead.add("Reboot", Step(action="host.reboot", params={"host": "h"}), target="host/h")

    said = lead.rt.backend.in_the_way(here)
    assert ([str(x) for x in said[0]], [str(x) for x in said[1]]) == (
        ["Change the model"], ["Deploy"])  # fmt: skip
    # Jobs run on the leader: the restart of another node is in nobody's way.
    assert lead.rt.backend.in_the_way("node-other") == ([], [])

    registry = lead.rt.registry
    fresh = type(registry)()  # the action as OpsTend registers it
    actions.register(fresh, lead.rt.store, lead.rt.backend)
    registry._actions[UPDATE] = fresh.get(UPDATE)
    made = await lead.rt.engine.preview(
        Job(title="Rollout", category="upgrade", target="fleet",
            steps=[Step(action=UPDATE, params={"node": here, "version": "9.9.9"})]))  # fmt: skip
    effect = made.steps[0].effect
    assert "30 minutes" in effect and "Change the model" in effect and "Deploy" in effect
    assert "Reboot" not in effect
    assert lead.get(running).state == JobState.RUNNING
    lead.release.set()
    await lead.rounds()


# -- the step that updates a node -------------------------------------------


def two_nodes():
    store = Store()
    for name in ("a", "b"):
        store.put("node", f"node-{name}", {
            "id": f"node-{name}", "name": name, "version": "1.0.0", "state": "healthy",
            "features": ["self-update"],
        })  # fmt: skip
    backend = actions.LiveBackend(store, {}, {}, {})
    backend.update_every, backend.update_patience = 0.001, 0.05
    return store, backend


async def test_the_second_node_waits_while_the_first_is_new_already():
    """The leader's restart waits longer than a node may take to update: the step waits
    along, says for which job, and is done once the node runs the new version."""
    store, backend = two_nodes()
    said: list[str] = []
    started: list[str] = []
    waiting = [["Change the model"]] * 100 + [[]] * 5  # far beyond `update_patience`

    async def start(node_id, version):
        started.append(node_id)
        if node_id == "node-a":
            store.put("node", node_id, {**store.get("node", node_id), "version": version})
        return {"code": 0}

    def waits(node_id):
        if node_id != "node-b":
            return None
        if waiting:
            return waiting.pop(0)
        store.put("node", node_id, {**store.get("node", node_id), "version": "1.1.0"})
        return None

    async def progress(job, text):
        if not said or said[-1] != text:
            said.append(text)

    backend.node_update, backend.restart_waits, backend.progress = start, waits, progress
    for node in ("node-a", "node-b"):
        done = await backend.call(UPDATE, {"node": node, "version": "1.1.0", "job": "j"})
        assert done == {"updated": True}
    assert started == ["node-a", "node-b"]
    assert "Change the model" in said[0] and said[-1] == "" and len(said) == 2


async def test_after_the_limit_the_node_is_untouched_and_the_job_says_why():
    store, backend = two_nodes()

    async def start(node_id, version):
        store.put("node", node_id, {**store.get("node", node_id), "update_result": {
            "version": version, "ok": False, "at": "2030", "message": "x",
            "jobs": ["Change the model"]}})  # fmt: skip
        return {"code": 0}

    backend.node_update = start
    with pytest.raises(Untouched, match=r"stays on its version.*Change the model"):
        await backend.call(UPDATE, {"node": "node-b", "version": "1.1.0"})
    assert store.get("node", "node-b")["version"] == "1.0.0"


async def test_an_approved_rollout_goes_on_after_its_first_node_changed(lead):
    """The version of a node counts in the approval; the rollout itself changes it."""
    rt = lead.rt
    fresh = type(rt.registry)()
    actions.register(fresh, rt.store, rt.backend)
    rt.registry._actions[UPDATE] = fresh.get(UPDATE)
    for name in ("a", "b"):
        rt.store.put("node", f"node-{name}", {
            "id": f"node-{name}", "name": name, "address": "10.0.0.1", "version": "1.0.0",
            "state": "healthy"})  # fmt: skip
    ran: list[str] = []

    async def call(action, p):
        ran.append(p["node"])
        rt.store.put(
            "node", p["node"], {**rt.store.get("node", p["node"]), "version": p["version"]}
        )
        return {"updated": True}

    async def confirmed(action, p, result):
        return True

    rt.backend.call, rt.backend.verify = call, confirmed
    job = await lead.add("Rollout", *(
        Step(action=UPDATE, params={"node": f"node-{n}", "version": "1.1.0"}) for n in ("a", "b")
    ), target="fleet")  # fmt: skip
    await lead.rounds()
    assert ran == ["node-a", "node-b"]
    assert lead.get(job).state == JobState.SUCCEEDED


def test_what_a_node_says_about_jobs_in_the_way_is_cut_to_size():
    from opstend.cluster.node import _update_result

    told = {"version": "1.1.0", "ok": False, "at": "2030", "message": "m"}
    assert "jobs" not in _update_result(told)
    found = _update_result({**told, "jobs": ["a\nb", "x" * 999, *["y"] * 99]})
    assert len(found["jobs"]) <= 20 and "\n" not in found["jobs"][0]
    assert len(found["jobs"][1]) <= 200
    assert "jobs" not in _update_result({**told, "jobs": "nonsense"})
