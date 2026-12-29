"""What works only in the demo must be known, refused early and listed in the roadmap.

Regression: self-management was marked done although parts of it only ran in the
demo. An action counts as working only when the live backend carries it out.
"""

import json

import pytest

from opstend import actions, i18n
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


async def test_the_list_of_demo_only_actions_is_exact():
    _, backend, registry = live()
    # This empty backend has no controller to return a vote. Mocking sleep alone
    # makes host.update_vote_back spin until the real three-minute deadline.
    backend.vote_patience = 0
    missing = set()
    for name in {actions.canonical(n) for n in registry.names()}:
        try:
            await backend.call(name, Params())
        except Exception as exc:  # missing hosts and objects are expected
            if "not available on live systems" in str(exc) or "needs a port profile" in str(exc):
                missing.add(name)
    assert missing <= actions.NOT_YET_LIVE, (
        f"say so in NOT_YET_LIVE: {missing - actions.NOT_YET_LIVE}"
    )
    # Everything listed really is missing: remove it from the list once it works.
    works = actions.NOT_YET_LIVE - missing
    assert not works, f"these work now: {works}"


async def test_network_changes_go_to_a_source_that_declares_them():
    """UniFi is one source among several: a change goes to a source of the device that can
    make it, and is refused already in the preview when none can."""
    from opstend.network.sources import Action, ReadOnly

    class Source(ReadOnly):
        def __init__(self, sid, actions_):
            self.id, self.type, self.name, self.site = sid, "test", sid, "default"
            self.actions = frozenset(actions_)
            self.done = []

        async def act(self, action, target, params):
            self.done.append((action, target["id"]))
            return {}

    snmp, unifi = Source("snmp-a", []), Source("unifi-a", [Action.DEVICE_RESTART])
    store = Store()
    store.put("device", "d1", {"id": "d1", "name": "sw", "mac": "aa:bb:cc:00:00:01",
                               "sources": ["snmp-a", "unifi-a"], "site": "x"})  # fmt: skip
    store.put("device", "d2", {"id": "d2", "name": "old", "mac": "aa:bb:cc:00:00:02",
                               "sources": ["snmp-a"], "site": "x"})  # fmt: skip
    backend = actions.LiveBackend(store, {}, lambda: {"snmp-a": snmp, "unifi-a": unifi}, {})
    registry = ActionRegistry()
    actions.register(registry, store, backend)
    engine = Engine(store, AuditLog(), registry)
    # The earlier name still works and runs the same action.
    for name in ("network.device_restart", "unifi.device_restart"):
        assert await backend.call(actions.canonical(name), {"device": "d1"}) == {}
    assert unifi.done == [(Action.DEVICE_RESTART, "d1")] * 2
    job = Job(title="t", category="power", target="d2",
              steps=[Step(action="network.device_restart", params={"device": "d2"})])  # fmt: skip
    with pytest.raises(JobError, match="No network source of old"):
        await engine.preview(job)


async def test_real_systems_refuse_them_before_anybody_approves():
    store, _, registry = live()
    engine = Engine(store, AuditLog(), registry)
    for name in sorted(actions.NOT_YET_LIVE):
        job = Job(
            title="t", category="power", target="x", steps=[Step(action=name, params=Params())]
        )
        with pytest.raises(JobError) as refused:
            await engine.preview(job)
        assert str(refused.value) == actions.not_live_because(name)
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

        async def push_outside(self, backup, location, state_only=False):
            called.append((backup, location, state_only) if state_only else (backup, location))
            return {"snapshot": "x"}

    store = Store()
    store.put("storage_location", "l1", {"id": "l1", "name": "NAS", "kind": "s3"})
    store.set_meta("storage_rules", json.dumps({"backup": {"targets": [{"location": "l1"}]}}))
    backend = actions.LiveBackend(store, {}, {}, {})
    monkeypatch.setattr(backend, "backup_ops", lambda: Ops())

    async def tested(*a):
        return None

    monkeypatch.setattr(actions, "mark_tested", tested)
    params = {"workload": "notes", "backup": "b1"}
    assert await backend.call("workload.offsite_push", params) == {"snapshot": "x"}
    assert called == [("b1", "l1")], "a job from before locations: the first target"
    # OpsTend's own state alone: the backup is outside already
    await backend.call("workload.offsite_push", {**params, "state_only": True})
    assert called[-1] == ("b1", "l1", True)
    with pytest.raises(RuntimeError, match="nothing on this system"):
        await backend.call("workload.something_new", {"workload": "notes"})


def test_a_fix_real_systems_cannot_do_says_why_instead_of_offering_a_button(monkeypatch):
    """The 1.0 rule: no action only the demo can do is offered; it is shown as not
    possible, with the reason and what to do instead.
    """
    from fastapi.testclient import TestClient

    from opstend.api.app import build_app
    from opstend.api.auth import hash_password
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["accept-language"] = "en"
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        demo = client.get("/api/network").json()["insights"]
        fixes = [i["fix"] for i in demo if i["fix"]]
        assert fixes and not any("unavailable" in f for f in fixes)
        user = {"id": "ada", "name": "Ada", "role": "admin", "password": hash_password("pw" * 8),
                "lang": "de"}  # fmt: skip
        rt.store.put("user", "ada", user)
        assert client.post(
            "/api/session", json={"username": "ada", "password": "pw" * 8}
        ).is_success
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        live = client.get("/api/network").json()["insights"]
        rt.demo = True
    for i in live:
        fix = i["fix"]
        if fix and fix["action"] in actions.NOT_YET_LIVE:
            # In the reader's language (German here), with what to do instead.
            assert fix["unavailable"] in i18n.catalog("de").values()
        elif fix:
            assert "unavailable" not in fix
    assert any(i["fix"] and "unavailable" in i["fix"] for i in live)
    assert actions.not_live_because("nothing.real").startswith("OpsTend cannot do this")


async def test_a_copy_outside_knows_its_job_so_it_can_say_how_it_is_going(monkeypatch):
    from types import SimpleNamespace

    from opstend import actions
    from opstend.core.jobs import ActionRegistry
    from opstend.core.store import Store

    store, registry, seen = Store(), ActionRegistry(), []
    backend = actions.LiveBackend(store, {}, {}, {})

    async def call(action, params):
        seen.append(params)
        return {}

    monkeypatch.setattr(backend, "call", call)
    actions.register(registry, store, backend)
    ctx = SimpleNamespace(job=SimpleNamespace(id="job1"))
    await registry.get("workload.offsite_push")._execute({"backup": "b1"}, ctx)
    assert seen == [{"backup": "b1", "job": "job1"}]
