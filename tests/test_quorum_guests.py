"""What takes a virtual machine or container away is held to the same rule as restarting a
computer: enough controllers are left to decide (#988), also when a Proxmox server is named
by the identifier of its Proxmox node (#987).
"""

from types import SimpleNamespace

import pytest

from opstend import actions, hostpower
from opstend.core.jobs import ActionRegistry
from opstend.core.store import Store

VOTERS = ["a", "b", "c"]
REFUSED = "1 of 2"


class Backend:
    interrupt = None
    reversible: frozenset[str] = frozenset()

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.voters = lambda: VOTERS

    async def call(self, action, params):
        self.sent.append(action)
        return {}


def fleet(third: str = "down", kind: str = "vm") -> Store:
    """Controller `a` runs in the virtual machine `guest` on the Proxmox server `pve`."""
    store = Store()
    for name, address, mac in (("a", "10.0.0.11", "aa"), ("b", "10.0.0.12", "bb"),
                               ("c", "10.0.0.13", "cc"), ("pve", "10.0.0.2", "ee")):  # fmt: skip
        store.put("host", f"linux:{name}", {
            "id": f"linux:{name}", "name": name, "platform": "linux", "address": address,
            "macs": [mac], "facts": {"proxmox": "9"} if name == "pve" else {},
        })  # fmt: skip
    store.put("host", "pve:x:node:pve", {
        "id": "pve:x:node:pve", "name": "pve", "platform": "proxmox", "address": "10.0.0.2",
    })  # fmt: skip
    store.put("guest", "pve:x/1", {
        "id": "pve:x/1", "host_id": "pve:x:node:pve", "kind": kind, "native_id": "1",
        "name": "guest", "nics": [{"name": "net0", "mac": "aa"}],
    })  # fmt: skip
    for name, state in (("a", "healthy"), ("b", "healthy"), ("c", third)):
        store.put(
            "node", name, {"id": name, "host_id": f"linux:{name}", "state": state, "voter": True}
        )
    return store


TAKES_AWAY = [
    ("vm", "guest.power", {"action": "stop"}),
    ("vm", "guest.power", {"action": "shutdown"}),
    ("vm", "guest.power", {"action": "reboot"}),
    ("vm", "guest.power", {"action": "suspend"}),
    ("vm", "guest.snapshot_rollback", {"name": "s"}),
    ("lxc", "guest.migrate", {"host": "pve:x:node:other"}),
]
STAYS = [
    ("vm", "guest.power", {"action": "start"}),
    ("vm", "guest.power", {"action": "resume"}),
    ("vm", "guest.migrate", {"host": "pve:x:node:other"}),  # moved while it runs
]


def action(store: Store, name: str):
    backend = Backend()
    registry = ActionRegistry()
    actions.register(registry, store, backend)  # type: ignore[arg-type]
    return registry.get(name), backend


CONTEXT = SimpleNamespace(job=SimpleNamespace(id="job"))


@pytest.mark.parametrize(("kind", "name", "params"), TAKES_AWAY)
async def test_it_is_said_in_the_preview_and_refused_right_before(kind, name, params):
    step, backend = action(fleet(kind=kind), name)
    params = {"guest": "pve:x/1", **params}
    assert REFUSED in str(await step.preview(params, CONTEXT))
    with pytest.raises(Exception, match=REFUSED):
        await step.run(params, CONTEXT)
    assert backend.sent == []


@pytest.mark.parametrize(("kind", "name", "params"), TAKES_AWAY)
async def test_with_enough_controllers_left_it_is_done(kind, name, params):
    step, backend = action(fleet("healthy", kind), name)
    params = {"guest": "pve:x/1", **params}
    assert REFUSED not in str(await step.preview(params, CONTEXT))
    await step.run(params, CONTEXT)
    assert backend.sent == [name]


@pytest.mark.parametrize(("kind", "name", "params"), STAYS)
async def test_what_leaves_it_running_is_not_held_back(kind, name, params):
    step, backend = action(fleet(kind=kind), name)
    await step.run({"guest": "pve:x/1", **params}, CONTEXT)
    assert backend.sent == [name]


def test_the_identifier_of_the_proxmox_node_names_the_computer_it_is():
    store = fleet()
    store.put("node", "a", {**store.get("node", "a"), "host_id": "linux:pve"})
    with pytest.raises(hostpower.RebootRefused, match=REFUSED):
        hostpower.check_quorum(store, "pve:x:node:pve", VOTERS)
