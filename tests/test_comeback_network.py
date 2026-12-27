"""Applying network rules, closing and reopening are one step: what is cut off or fails
leaves the application as it was (#953)."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from opstend import actions
from opstend.adapters.runner import Result
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import comeback
from test_app_updates import Updating, setup
from test_backups import app

NAME = "notes-web"
RULES = {"egress": "none", "lan": False}


class Fails(Updating):
    """The next `times` creations of the web container fail with `error`."""

    times = 0
    error: type[BaseException] | None = None

    async def run(self, argv, **kw):
        if argv[:2] == ["podman", "create"] and NAME in argv and self.times:
            self.times -= 1
            if self.error:
                raise self.error
            return Result(argv, 125, "", "no address left")
        return await super().run(argv, **kw)


def backend_with(monkeypatch, state="running", **machine):
    log, store, ops = setup(monkeypatch)
    runner = Fails(log, "a")
    for name, value in machine.items():
        setattr(runner, name, value)
    shown = type("Linux", (), {"runner": runner})
    backend = actions.LiveBackend(store, {}, {}, {"linux:a": shown()})

    async def write(command):
        store.apply(command)

    backend.write, backend.vault, backend.pull = write, ops.vault, ops.pull
    store.put("workload", "notes", store.get("workload", "notes") | {"state": state})
    return log, store, backend


def params(store):
    doc = store.get("workload", "notes")
    return {
        "workload": "notes",
        "network": {**doc.get("network", {}), **RULES},
        "connections": [],
    }


def rules(store):
    network = store.get("workload", "notes")["network"]
    return {k: network[k] for k in RULES}


async def test_the_new_rules_are_stored_and_the_application_runs_under_them(monkeypatch):
    log, store, backend = backend_with(monkeypatch)
    await backend.call("workload.network", params(store))
    assert rules(store) == RULES
    assert store.get("workload", "notes")["state"] == "running"
    assert [x for x in log if "podman create" in x and NAME in x]
    assert store.list(comeback.KIND) == []


async def test_rules_that_do_not_work_leave_the_old_ones(monkeypatch):
    _log, store, backend = backend_with(monkeypatch, times=1)
    before = store.get("workload", "notes")["network"]
    with pytest.raises(RuntimeError):
        await backend.call("workload.network", params(store))
    assert store.get("workload", "notes")["network"] == before
    assert store.get("workload", "notes")["state"] == "running"
    assert store.list(comeback.KIND) == []


async def test_a_cut_off_change_is_brought_back_with_the_old_rules(monkeypatch):
    log, store, backend = backend_with(monkeypatch, times=1, error=asyncio.CancelledError)
    before = store.get("workload", "notes")["network"]
    with pytest.raises(asyncio.CancelledError):
        await backend.call("workload.network", params(store))
    [left] = store.list(comeback.KIND)
    assert left["was_running"] and left["before"]["network"] == before

    async def quiet(mark):
        return True

    async def tell(mark, why):
        raise AssertionError(why)

    del log[:]
    ops = backend.backup_ops()
    await comeback.settle(store, backend.write, set, set(), quiet, ops.come_back, tell)
    assert store.get("workload", "notes")["network"] == before
    assert store.get("workload", "notes")["state"] == "running"
    assert store.list(comeback.KIND) == []


async def test_a_stopped_application_stays_stopped(monkeypatch):
    log, store, backend = backend_with(monkeypatch, state="stopped")
    await backend.call("workload.network", params(store))
    assert rules(store) == RULES
    assert store.get("workload", "notes")["state"] == "stopped"
    assert not [x for x in log if "podman start" in x]


async def test_closing_off_that_is_cut_off_ends_up_closed(monkeypatch):
    _log, store, backend = backend_with(monkeypatch, times=1, error=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await backend.call("workload.close", {"workload": "notes"})
    [left] = store.list(comeback.KIND)
    ports = [p for s in left["before"]["services"] for p in s["ports"]]
    assert ports and all(p["exposure"] == "internal" for p in ports)


def test_the_rules_are_not_stored_before_the_job_runs():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        w = app(id="station", host_id=rt.fleet().hosts()[0].id)
        rt.store.put("workload", w.id, w)
        before = rt.store.get("workload", w.id)["network"]
        r = client.put(
            "/api/workloads/station/network",
            json={"network": {**before, **RULES}, "connections": []},
        )
        assert r.status_code == 200, r.text
        job = r.json()
        assert [s["action"] for s in job["steps"]] == ["workload.network"]
        assert rt.store.get("workload", "station")["network"] == before


def test_a_failed_application_can_be_deployed_again_unless_its_data_is_half_written():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        w = app(id="station", host_id=rt.fleet().hosts()[0].id, state="running")
        rt.store.put("workload", w.id, w)

        def ask():
            return client.post("/api/workloads/station/actions", json={"action": "deploy"})

        assert ask().status_code == 409
        rt.store.put("workload", w.id, w.model_dump(mode="json") | {"state": "failed"})
        mark = comeback.Mark(
            id=w.id, host_id=w.host_id, before={}, after={}, was_running=True,
            phase=comeback.Phase.WRITING, asks=True,
        )  # fmt: skip
        rt.store.put(comeback.KIND, w.id, mark.model_dump(mode="json"))
        assert ask().status_code == 409
        rt.store.delete(comeback.KIND, w.id)
        r = ask()
        assert r.status_code == 200, r.text
        assert [s["action"] for s in r.json()["steps"]] == ["workload.deploy"]
