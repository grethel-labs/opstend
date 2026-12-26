"""Creating data volumes without `volume create --ignore`, which Podman 4.3 (Debian 12)
does not know (#918)."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from opstend import actions
from opstend.adapters.runner import Result
from opstend.agent_rules import check
from opstend.core.models import Host as Machine
from opstend.core.store import Store
from opstend.workloads import manager, requirements
from opstend.workloads.catalog import load_builtin
from opstend.workloads.plan import Command

VOLUME = "opstend-gitea-data"


class Podman43:
    """A host whose Podman answers as 4.3 does; `labels`: the volumes it has."""

    def __init__(self, labels=None, broken=""):
        self.labels = dict(labels or {})
        self.broken = broken
        self.calls = []

    async def run(self, argv, **_kw):
        self.calls.append(argv)
        if "--ignore" in argv:
            return Result(argv, 125, "", "Error: unknown flag: --ignore")
        if argv[:3] == ["podman", "volume", "create"]:
            if self.broken:
                return Result(argv, 125, "", self.broken)
            if argv[-1] in self.labels:
                said = f"Error: volume with name {argv[-1]} already exists: volume already exists"
                return Result(argv, 125, "", said)
            self.labels[argv[-1]] = argv[argv.index("--label") + 1].split("=")[1]
        if argv[:3] == ["podman", "volume", "inspect"]:
            return Result(argv, 0, self.labels[argv[3]] + "\n", "")
        return Result(argv, 0, "", "")


def step(own_of=None):
    made = Command(
        ["podman", "volume", "create", "--label", "opstend.workload=gitea", VOLUME],
        "Create data volume data",
    )
    return replace(made, own_of=own_of)


async def test_the_volume_is_created():
    host = Podman43()
    await manager.execute([step()], host, None)
    assert host.labels == {VOLUME: "gitea"}


@pytest.mark.parametrize("label", ["gitea", "", "other"])
async def test_an_application_opstend_already_runs_keeps_whatever_volume_is_there(label):
    host = Podman43({VOLUME: label})
    await manager.execute([step()], host, None)
    assert host.labels == {VOLUME: label}


async def test_a_new_installation_takes_the_volume_an_earlier_try_of_its_own_left():
    host = Podman43({VOLUME: "gitea"})
    await manager.execute([step(own_of="gitea")], host, None)


@pytest.mark.parametrize("label", ["", "other"])
async def test_a_new_installation_does_not_take_somebody_elses_volume(label):
    host = Podman43({VOLUME: label})
    with pytest.raises(RuntimeError, match="already has a volume named"):
        await manager.execute([step(own_of="gitea")], host, None)
    assert host.labels == {VOLUME: label}
    assert not [c for c in host.calls if "rm" in c]
    for argv in host.calls:
        check(argv[0], argv[1:])  # the agent of a node carries out every one of them


async def test_any_other_failure_is_said():
    host = Podman43(broken="Error: no space left on device")
    with pytest.raises(RuntimeError, match="no space left"):
        await manager.execute([step()], host, None)


@pytest.mark.parametrize("fresh", [True, False])
async def test_only_the_job_of_a_new_installation_refuses_it(fresh, monkeypatch):
    """The application's data volume is on the host and carries no label."""
    w = load_builtin()["gitea"].instantiate("gitea", "Gitea", {}, {})
    w.host_id = "linux:a"

    async def nothing(*_):  # the host of this test says nothing about ports or memory
        return None

    monkeypatch.setattr(manager, "port_refusal", nothing)
    monkeypatch.setattr(requirements, "verify", nothing)
    name = f"opstend-gitea-{w.services[0].volumes[0].name}"
    store = Store()
    store.put(
        "host",
        "linux:a",
        Machine(
            id="linux:a", name="a", kind="linux", platform="linux", address="10.0.0.9"
        ).model_dump(mode="json"),
    )
    store.put("workload", w.id, w.model_dump(mode="json"))
    host = Podman43({name: ""})
    backend = actions.LiveBackend(store, {}, {}, {"linux:a": SimpleNamespace(runner=host)})

    async def write(entry):
        store.put(entry["kind"], entry["id"], entry["data"])

    backend.write = write
    params = {"workload": w.id, "host": "linux:a", "fresh": fresh}
    try:
        await backend.call("workload.deploy", params)
        said = ""
    except Exception as exc:  # the host answers nothing else, so a later step may fail
        said = str(exc)
    assert ("already has a volume named" in said) is fresh


@pytest.mark.parametrize(("has_data", "gone"), [(False, False), (True, True)])
async def test_removing_with_data_leaves_a_volume_that_never_was_the_applications(has_data, gone):
    w = load_builtin()["gitea"].instantiate("gitea", "Gitea", {}, {})
    w.has_data = has_data
    name = f"opstend-gitea-{w.services[0].volumes[0].name}"
    host = Podman43({name: ""})
    await manager.remove(w, host, purge=True)
    assert (["podman", "volume", "rm", "-f", name] in host.calls) is gone


async def test_removing_a_failed_installation_deletes_its_own_volumes():
    w = load_builtin()["gitea"].instantiate("gitea", "Gitea", {}, {})
    name = f"opstend-gitea-{w.services[0].volumes[0].name}"
    host = Podman43({name: "gitea"})
    await manager.remove(w, host, purge=True)
    assert ["podman", "volume", "rm", "-f", name] in host.calls


@pytest.mark.parametrize("state", ["failed", "running"])
async def test_trying_a_failed_installation_again_still_refuses_it(state, monkeypatch):
    w = load_builtin()["gitea"].instantiate("gitea", "Gitea", {}, {})
    w.host_id = "linux:a"
    name = f"opstend-gitea-{w.services[0].volumes[0].name}"
    store = Store()
    store.put(
        "host",
        "linux:a",
        Machine(
            id="linux:a", name="a", kind="linux", platform="linux", address="10.0.0.9"
        ).model_dump(mode="json"),
    )
    store.put("workload", w.id, {**w.model_dump(mode="json"), "state": state})
    host = Podman43({name: ""})
    backend = actions.LiveBackend(store, {}, {}, {"linux:a": SimpleNamespace(runner=host)})

    async def write(entry):
        store.put(entry["kind"], entry["id"], entry["data"])

    backend.write = write
    try:
        await backend.call("workload.deploy", {"workload": w.id, "host": "linux:a"})
        said = ""
    except Exception as exc:  # the host answers nothing else, so a later step may fail
        said = str(exc)
    assert ("already has a volume named" in said) is (state == "failed")


async def test_a_stored_secret_is_replaced_on_podman_4_3_too():
    """`secret exists` came after 4.3: asked that way, a secret that is there looks
    absent, and storing it again fails with "secret name in use"."""

    class Host(Podman43):
        async def run(self, argv, **_kw):
            self.calls.append(argv)
            if argv[:3] == ["podman", "secret", "exists"]:
                return Result(argv, 125, "", "Error: unrecognized command `podman secret exists`")
            check(argv[0], argv[1:])
            return Result(argv, 0, "abc\n", "")

    host = Host()
    plan = [Command(["podman", "secret", "create", "s", "-"], "Store", stdin_text="x", creates="s")]
    await manager.execute(plan, host, SimpleNamespace())
    assert ["podman", "secret", "rm", "s"] in host.calls
