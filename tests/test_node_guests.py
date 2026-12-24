"""Containers on a node's own machine are managed like any other (#846)."""

import json

import pytest

from opstend.actions import LiveBackend
from opstend.adapters import linux
from opstend.adapters.runner import Result
from opstend.agent import check
from opstend.core.store import Store
from opstend.workloads import volume_owner

HOST = "linux:node-b"


class Podman:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def run(self, argv, check=True, **kw):
        agent_check(argv)
        self.calls.append(argv)
        said = ""
        if argv[1:3] == ["container", "inspect"]:
            made = ["podman", "create", "--name", "app", "--cap-drop=ALL", "--userns=auto",
                    "--security-opt=no-new-privileges", "docker.io/library/alpine:3"]  # fmt: skip
            said = json.dumps(
                {"id": "f" * 64, "command": made, "networks": {}, "restart": "", "ids": None}
            )
        elif argv[1:2] == ["inspect"]:
            said = json.dumps([{"Source": "/var/lib/containers/storage/volumes/v/_data"}])
        return Result(argv, 0, said, "")


agent_check = check


def _backend():
    store = Store()
    store.put("guest", f"{HOST}:podman:app",
              {"id": f"{HOST}:podman:app", "host_id": HOST, "kind": "container",
               "native_id": "app", "name": "app"})  # fmt: skip
    podman = Podman()
    machine = linux.Linux(HOST, "10.0.0.5", podman)  # type: ignore[arg-type]
    return LiveBackend(store, {}, {}, {HOST: machine}), podman


GUEST = {"guest": f"{HOST}:podman:app"}


@pytest.mark.parametrize("action, verb", [("start", "start"), ("shutdown", "stop")])
async def test_a_container_on_a_nodes_own_machine_starts_and_stops(action, verb):
    backend, podman = _backend()
    await backend._call("guest.power", {**GUEST, "action": action})
    assert ["podman", verb, "app"] in podman.calls


async def test_a_container_on_a_nodes_own_machine_is_copied():
    backend, podman = _backend()
    done = await backend._call("guest.clone", {"template": GUEST["guest"], "name": "app-copy"})
    assert done == {"native_id": "app-copy"}
    assert any(c[:4] == ["podman", "create", "--name", "app-copy"] for c in podman.calls)


async def test_a_container_on_a_nodes_own_machine_is_backed_up():
    backend, podman = _backend()
    await backend._call("guest.backup", {**GUEST, "destination": "/srv/backup"})
    assert any(c[0] == "restic" for c in podman.calls)


@pytest.mark.parametrize(
    "action, params, said",
    [
        ("guest.snapshot", {"name": "s"}, "does not support snapshots"),
        ("guest.migrate", {"host": "linux:other"}, "does not support live migration"),
    ],
)
async def test_what_a_container_cannot_do_is_said_as_such(action, params, said):
    backend, _ = _backend()
    with pytest.raises(RuntimeError, match=said):
        await backend._call(action, {**GUEST, **params})


def test_a_volume_that_is_not_the_applications_is_named_in_words():
    said = str(
        volume_owner.explain('{"refused": "request", "volume": "opstend-mqtt-data"}', "broker")
    )
    assert "opstend-mqtt-data" in said and "not made for this application" in said
    assert "{" not in said
