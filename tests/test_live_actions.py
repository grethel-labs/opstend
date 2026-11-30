"""What works only in the demo must be known, refused early and listed in the roadmap.

Regression: self-management was marked done although parts of it only ran in the
demo. An action counts as working only when the live backend carries it out.
"""

import json

import pytest

from opstend import actions
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, Job, JobError, Step
from opstend.core.store import Store


class Params(dict):
    def __missing__(self, key):
        return "x"


def live():
    store = Store()
    backend = actions.LiveBackend(store, {}, {}, {})
    registry = ActionRegistry()
    actions.register(registry, store, backend)
    return store, backend, registry


async def test_the_list_of_demo_only_actions_is_exact(monkeypatch):
    async def instant(_seconds):
        return None

    monkeypatch.setattr(actions.asyncio, "sleep", instant)
    _, backend, registry = live()
    missing = set()
    for name in registry.names():
        try:
            await backend.call(name, Params())
        except Exception as exc:  # missing hosts and objects are expected
            if "not available on live systems" in str(exc) or "needs a port profile" in str(exc):
                missing.add(name)
    assert missing <= actions.NOT_YET_LIVE, (
        f"say so in NOT_YET_LIVE: {missing - actions.NOT_YET_LIVE}"
    )
    # Everything listed really is missing: remove it from the list once it works.
    works = actions.NOT_YET_LIVE - missing - {"unifi.port_vlans", "unifi.firewall_block"}
    assert not works, f"these work now: {works}"


async def test_real_systems_refuse_them_before_anybody_approves():
    store, _, registry = live()
    engine = Engine(store, AuditLog(), registry)
    for name in sorted(actions.NOT_YET_LIVE):
        job = Job(
            title="t", category="power", target="x", steps=[Step(action=name, params=Params())]
        )
        with pytest.raises(JobError, match="cannot do this on real systems yet"):
            await engine.preview(job)
    assert not engine.list()


async def test_moving_roles_off_a_dead_node_is_confirmed(monkeypatch):
    """Regression (found in the lab): every node failure left a failed job behind."""

    async def instant(_seconds):
        return None

    monkeypatch.setattr(actions.asyncio, "sleep", instant)
    store, backend, _ = live()
    plan = {"assignments": {"controller": ["node-a", "node-b"], "web": ["node-a"]}}
    store.set_meta("placement", json.dumps(plan))
    assert await backend.call("cluster.replace_node", {"node": "node-b"}) == {}
    with pytest.raises(RuntimeError, match="still assigned"):
        await backend.call("cluster.replace_node", {"node": "node-a"})


def test_every_action_on_an_application_is_carried_out_by_someone():
    """Regression (found in the lab): an action missing from the list fell through the
    live handler, which did nothing and reported success.
    """
    from opstend import actions
    from opstend.core.store import Store

    declared = {n for n in actions.descriptions(Store()) if n.startswith("workload.")}
    handled = set(actions.BACKUP_ACTIONS) | set(actions.WORKLOAD_ACTIONS)
    assert declared - set(actions.NOT_YET_LIVE) == handled


async def test_copying_outside_reaches_the_storage_code_and_unknown_actions_fail(monkeypatch):
    import pytest

    from opstend import actions
    from opstend.core.store import Store

    called = []

    class Ops:
        def record(self, backup):
            return type("B", (), {"workload_id": "notes"})()

        async def push_outside(self, backup):
            called.append(backup)
            return {"snapshot": "x"}

    backend = actions.LiveBackend(Store(), {}, {}, {})
    monkeypatch.setattr(backend, "backup_ops", lambda: Ops())

    async def tested(*a):
        return None

    monkeypatch.setattr(actions, "mark_tested", tested)
    params = {"workload": "notes", "backup": "b1"}
    assert await backend.call("workload.offsite_push", params) == {"snapshot": "x"}
    assert called == ["b1"]
    with pytest.raises(RuntimeError, match="nothing on this system"):
        await backend.call("workload.something_new", {"workload": "notes"})
