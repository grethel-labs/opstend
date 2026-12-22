"""`apply` when an application starts: after its checks pass, never before, and a
failure fails the start with the software's words."""

import json

import pytest

from opstend.adapters.runner import Result
from opstend.workloads import manager
from opstend.workloads.catalog import Adapter
from test_ports import CATALOG, Machine, backend_with


def gitea_with_apply():
    data = CATALOG["gitea"].model_dump(mode="json")
    data["actions"] = [*data.get("actions", []), {
        "id": "set-name", "label": "Set the site name", "service": "server",
        "command": ["set-name"],
        "input": {"type": "object", "properties": {"value": {"type": "string"}}},
    }]  # fmt: skip
    for setting in data["settings"]:
        if setting["name"] == "app_name":
            setting["apply"] = {"action": "set-name"}
    adapter = Adapter.model_validate(data)
    w = adapter.instantiate("git", "Gitea", {"app_name": "Our forge"}, {})
    w.host_id = "linux:solo"
    return w


@pytest.mark.parametrize("refuse", [False, True])
async def test_a_start_passes_the_value_on_after_the_checks(monkeypatch, refuse):
    machine = Machine()
    original = machine.run
    seen: list[str] = []

    async def run(argv, **kwargs):
        if '--entrypoint=["set-name"]' in argv:
            seen.append(json.loads(kwargs["input_data"])["value"])
            if refuse:
                return Result(argv, 1, json.dumps({"format": 1, "error": "read-only"}), "")
            return Result(argv, 0, json.dumps({"format": 1, "data": {}}), "")
        if argv[1:3] == ["run", "--rm"]:
            seen.append("check")
            return Result(argv, 0, "OK\n200", "")
        return await original(argv, **kwargs)

    async def no_wait(_seconds):
        pass

    machine.run = run
    monkeypatch.setattr(manager.asyncio, "sleep", no_wait)
    w = gitea_with_apply()
    backend, store = backend_with(machine, w)
    params = {"workload": w.id, "host": w.host_id}
    if refuse:
        with pytest.raises(RuntimeError, match="read-only"):
            await backend.call("workload.deploy", params)
        assert store.get("workload", w.id)["state"] == "failed"
    else:
        await backend.call("workload.deploy", params)
        assert store.get("workload", w.id)["state"] == "running"
    assert seen[-1] == "Our forge" and "check" in seen[: seen.index("Our forge")]


@pytest.mark.parametrize("what", ["start", "restart", "stop"])
async def test_the_start_button_passes_the_value_on_too(what):
    """A stopped application started again by a person gets its value as well; a stop
    passes nothing on."""
    machine = Machine()
    original = machine.run
    seen: list[str] = []

    async def run(argv, **kwargs):
        if '--entrypoint=["set-name"]' in argv:
            seen.append(json.loads(kwargs["input_data"])["value"])
            return Result(argv, 0, json.dumps({"format": 1, "data": {}}), "")
        return await original(argv, **kwargs)

    machine.run = run
    w = gitea_with_apply()
    backend, _store = backend_with(machine, w)
    await backend.call("workload.power", {"workload": w.id, "action": what})
    assert seen == ([] if what == "stop" else ["Our forge"])


async def test_a_start_that_cannot_pass_the_value_on_still_says_it_runs():
    """Started from stopped, the containers run even when the value cannot be passed on:
    the application is recorded as running (no longer kept stopped) and shows why the
    step failed."""
    machine = Machine()
    original = machine.run

    async def run(argv, **kwargs):
        if '--entrypoint=["set-name"]' in argv:
            return Result(argv, 1, json.dumps({"format": 1, "error": "read-only"}), "")
        return await original(argv, **kwargs)

    machine.run = run
    w = gitea_with_apply()
    backend, store = backend_with(machine, w)
    store.put(
        "workload", w.id, {**store.get("workload", w.id), "state": "stopped", "keep_stopped": True}
    )
    with pytest.raises(RuntimeError, match="read-only"):
        await backend.call("workload.power", {"workload": w.id, "action": "start"})
    doc = store.get("workload", w.id)
    assert doc["state"] == "running" and doc["keep_stopped"] is False
    assert "read-only" in doc["message"]
