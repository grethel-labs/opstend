"""The fingerprint of a job stands for what it acts on and what its preview said (#620).

Found on two lab systems: "Restart" of one application and "Start" of another carried the
same fingerprint, because `workload.power` named no facts and only the action's name was
hashed. An application stopped, removed or moved after the preview changed nothing.
"""

from datetime import UTC, datetime

import pytest

from opstend import actions, settings_change
from opstend.config import Config
from opstend.core.audit import AuditLog
from opstend.core.jobs import (
    ActionRegistry,
    Engine,
    FunctionAction,
    Job,
    JobError,
    JobState,
    Refused,
    Step,
)
from opstend.core.store import Store
from opstend.runtime import Runtime


class Params(dict):
    """Parameters that have a value for whatever an action reads."""

    def __missing__(self, key):
        return "x"


def job(action, params, target="workload/a"):
    return Job(
        title="t", category="power", target=target, steps=[Step(action=action, params=params)]
    )


def power(workload="a", action="start"):
    return job("workload.power", {"workload": workload, "action": action})


@pytest.fixture
def engine():
    store = Store()
    for wid in ("a", "b"):
        store.put("workload", wid, {
            "id": wid, "name": wid.upper(), "state": "running", "host_id": "linux:one",
            "services": [{"name": "web", "image": "example/web:1"}],
        })  # fmt: skip
    store.put("node", "n1", {"id": "n1", "name": "n1", "version": "1.0.0", "state": "healthy"})
    store.put("guest", "g", {"id": "g", "name": "g", "host_id": "pve:one", "state": "running",
                             "snapshots": [{"name": "s", "created_at": "2026-12-01T00:00:00Z"}]})  # fmt: skip
    registry = ActionRegistry()
    actions.register(registry, store, actions.DemoBackend(store, delay=0))
    return Engine(store, AuditLog(), registry)


def change(engine, kind, oid, **fields):
    engine.store.put(kind, oid, {**engine.store.get(kind, oid), **fields})


def shape(action):
    """The parameters without which an action cannot name its facts; most need none here."""
    group = next((g for g in settings_change.GROUPS.values() if g.action == action), None)
    empty = {"subject": "", "set": {}, "private": {}, "secrets": {}, "clear": []}
    if action == "workload.run_action":  # a command the demo's application has
        return {"workload": "advisories", "command": "status"}
    return {"group": group.key, **empty} if group else {}


def test_jobs_with_different_parameters_differ_for_every_registered_action():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    same = []
    for name in rt.registry.names():
        prints = set()
        for value in ("one", "two"):
            made = job(name, {})
            made.steps[0].params = Params(shape(name), told_apart=value)
            prints.add(rt.engine._fingerprint(made))
        if len(prints) != 2:
            same.append(name)
    assert not same, f"these jobs cannot be told apart: {same}"


async def test_power_jobs_of_two_applications_and_two_operations_differ(engine):
    made = [
        await engine.preview(power(workload, action))
        for workload in ("a", "b")
        for action in ("start", "stop", "restart")
    ]
    assert len({j.fingerprint for j in made}) == len(made)


@pytest.mark.parametrize(
    "changed",
    [
        {"state": "stopped"},
        {"state": "removed"},
        {"host_id": "linux:two"},
        {"services": [{"name": "web", "image": "example/web:2"}]},
    ],
    ids=["stopped", "removed", "moved", "updated"],
)
async def test_an_application_that_changed_makes_its_power_job_stale(engine, changed):
    made = await engine.preview(power(action="restart"))
    change(engine, "workload", "a", **changed)
    with pytest.raises(Refused, match="Create a new preview"):
        await engine.approve(made.id, "anna", made.fingerprint)
    assert engine.get(made.id).state == JobState.CANCELLED


async def test_an_application_that_is_gone_makes_its_power_job_stale(engine):
    made = await engine.preview(power(action="stop"))
    engine.store.delete("workload", "a")
    with pytest.raises(Refused):
        await engine.approve(made.id, "anna", made.fingerprint)


async def test_a_start_is_stale_when_someone_else_stopped_the_application_since(engine):
    """Its preview names who stopped it, and why."""

    def stopped(jid, minute, reason):
        at = datetime(2026, 12, 1, 10, minute, tzinfo=UTC).isoformat()
        done = power(action="stop")
        engine.store.put("job", jid, {
            **done.model_dump(mode="json"), "id": jid, "state": "succeeded", "reason": reason,
            "requested_by": "otto", "updated_at": at})  # fmt: skip

    change(engine, "workload", "a", state="stopped", keep_stopped=True)
    stopped("first", 0, "a test")
    made = await engine.preview(power())
    assert "a test" in made.steps[0].effect
    stopped("second", 5, "its data is broken")
    with pytest.raises(Refused):
        await engine.approve(made.id, "anna", made.fingerprint)


async def test_a_job_whose_target_did_not_change_stays_approvable(engine):
    """Also after the job was stored and read again, and while the application only passes
    through states the preview says nothing about."""
    made = await engine.preview(power(action="restart"))
    change(engine, "workload", "a", state="backing-up", message="Backing up")
    change(engine, "workload", "b", state="stopped")
    assert (await engine.approve(made.id, "anna", made.fingerprint)).state == JobState.SCHEDULED


async def test_parameters_count_as_they_are_stored():
    """A time or a set reads differently once stored; the approval must not fail over it."""
    registry = ActionRegistry()

    async def execute(params, ctx):
        return {}

    registry.register(FunctionAction("x", "power", describe=lambda p: "x", execute=execute))
    engine = Engine(Store(), AuditLog(), registry)
    made = await engine.preview(
        job("x", {"at": datetime(2026, 12, 1, tzinfo=UTC), "of": {"a"}, "n": {1: 2}})
    )
    assert (await engine.approve(made.id, "anna", made.fingerprint)).approved_by == "anna"


@pytest.mark.parametrize(
    ("action", "params", "kind", "oid", "changed"),
    [
        ("workload.move", {"workload": "a", "host": "linux:two"}, "workload", "a", {"host_id": "linux:three"}),
        ("workload.remove", {"workload": "a", "purge": True}, "workload", "a", {"host_id": "linux:two"}),
        ("workload.close", {"workload": "a"}, "workload", "a", {"state": "stopped"}),
        ("workload.backup", {"workload": "a"}, "workload", "a", {"state": "stopped"}),
        ("guest.migrate", {"guest": "g", "host": "pve:two"}, "guest", "g", {"host_id": "pve:three"}),
        ("guest.snapshot_delete", {"guest": "g", "name": "s"}, "guest", "g",
         {"snapshots": [{"name": "s", "created_at": "2026-12-02T00:00:00Z"}]}),
        ("opstend.self_update", {"node": "n1", "version": "1.2.0"}, "node", "n1", {"version": "1.1.0"}),
        ("cluster.replace_node", {"node": "n1"}, "node", "n1", {"state": "left"}),
    ],
)  # fmt: skip
async def test_a_preview_that_depends_on_its_target_goes_stale_with_it(
    engine, action, params, kind, oid, changed
):
    made = await engine.preview(job(action, params))
    assert engine.preview_matches(made)
    change(engine, kind, oid, **changed)
    with pytest.raises(JobError):
        await engine.approve(made.id, "anna", made.fingerprint)


async def test_a_job_previewed_before_an_update_of_opstend_asks_for_a_new_preview(engine):
    """Its fingerprint was made another way: refused with the reason, never left waiting."""
    made = await engine.preview(power())
    engine.store.put(
        "job", made.id, {**engine.store.get("job", made.id), "fingerprint": "66957295b3afe313"}
    )
    with pytest.raises(Refused, match="Create a new preview"):
        await engine.approve(made.id, "anna", "66957295b3afe313")
    assert engine.get(made.id).state == JobState.CANCELLED
