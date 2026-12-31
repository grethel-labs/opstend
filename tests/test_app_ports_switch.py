"""Publishing an application on another port: no copy, no backup, and back where it fails."""

import pytest

from opstend import actions
from opstend.core.jobs import TookBack
from opstend.core.models import Host, Platform, Resources
from opstend.core.store import Store
from opstend.workloads import porting
from opstend.workloads.models import WorkloadState
from test_app_memory import _Says, installed
from test_app_updates import setup


def changed(ops):
    current = ops.running("notes")
    key = porting.offered(current)[0]["key"]
    return current, porting.chosen(current, {key: 9000}), key


async def test_only_the_containers_are_made_anew(monkeypatch):
    log, store, ops = setup(monkeypatch)
    current, target, key = changed(ops)
    await ops.repoint(current, target)
    doc = store.get("workload", "notes")
    assert doc["host_ports"] == {key: 9000} == doc["chosen_ports"] and doc["state"] == "running"
    assert any(":9000:" in x for x in log), "published on the new port"
    assert not any(x.startswith("copy ") for x in log), "the data is not touched"
    assert not store.list("backup")
    assert not doc.get("message"), "the job says it; nothing lingers after a later way back"


async def test_a_port_that_does_not_answer_gives_way_to_the_old_one(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    current, target, _key = changed(ops)
    switch = ops._switch

    async def failing(before, after, *, back=False):
        await switch(before, after, back=back)
        if not back:
            raise RuntimeError("port 9000 does not answer")

    monkeypatch.setattr(ops, "_switch", failing)
    with pytest.raises(TookBack, match="published as before"):
        await ops.repoint(current, target)
    doc = store.get("workload", "notes")
    assert not doc.get("chosen_ports") and not doc["host_ports"] and doc["state"] == "running"


async def test_a_failed_application_only_takes_the_port_down_and_is_not_started(monkeypatch):
    """Its installation is deployed again by the step after this one."""
    w, adapter = installed()
    w.state, w.host_id = WorkloadState.FAILED, "linux:a"
    key = porting.offered(w)[0]["key"]
    store = Store()
    store.put("workload", w.id, w.model_dump(mode="json"))
    store.put("host", "linux:a", Host(id="linux:a", name="a", platform=Platform.LINUX,
                                      address="10.0.0.2", capacity=Resources()).model_dump())  # fmt: skip
    store.put("node", "n", {"id": "n", "host_id": "linux:a", "address": "10.0.0.2:47471"})
    silent = type("M", (), {"runner": _Says("")})()
    live = actions.LiveBackend(store, {}, {}, {"linux:a": silent})

    async def write(entry):
        store.put(entry["kind"], entry["id"], entry["data"])

    live.write = write
    live.vault = type("V", (), {"check": lambda *_: None})()
    monkeypatch.setattr(actions, "running_adapter", lambda *_: adapter)
    params = {"workload": w.id, "settings": {}, "secrets": {}, "failed": True, "ports": {key: 9000}}
    await live.call("workload.configure", params)
    doc = store.get("workload", w.id)
    assert doc["chosen_ports"] == {key: 9000} and doc["state"] == "failed"
