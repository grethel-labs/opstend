"""Removing an application with its data when it, or the old copy kept from a move, is in a
machine of its own (#930): all is checked before the first deletion, a machine that does not
answer still goes when it is provably this application's, and the job may be run again after
it stopped anywhere."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any

import pytest

from opstend import actions, directory_vm, libvirt_vm
from opstend.adapters.runner import Result
from opstend.cluster import retire
from opstend.core.jobs import JobError, Untouched
from opstend.core.models import Host, Node, NodeState, Platform
from opstend.core.store import Store
from opstend.proxmox import guest_vm
from opstend.workloads import guest_reach, guests, relocate
from opstend.workloads.models import Workload

MAC = "bc:24:11:00:00:01"


def service(volume: str) -> dict[str, Any]:
    return {
        "name": "broker",
        "image": "docker.io/library/eclipse-mosquitto:2",
        "volumes": [{"name": volume, "path": "/data"}],
    }


class World:
    """A server, the machine of one application on it, and what was done to them."""

    def __init__(self, monkeypatch, runtime: str = "proxmox-vm") -> None:
        self.log: list[str] = []
        self.fail: set[str] = set()  # steps that break once
        self.down = False  # the machine does not answer
        self.vm: dict[str, Any] | None = {"ours": True, "name": "vm-mqtt", "mac": MAC}
        self.volumes = {"opstend-mqtt-data"}  # of the old copy on the server
        self.store = Store(":memory:")
        for host, name, node in (("linux:a", "server", "n-a"), ("linux:vm", "vm-mqtt", "n-vm")):
            self.store.put("host", host, Host(id=host, name=name, platform=Platform.LINUX,
                                              address="10.0.0.9"))  # fmt: skip
            self.store.put("node", node, Node(id=node, name=name, address="10.0.0.9",
                                              host_id=host, state=NodeState.HEALTHY))  # fmt: skip
        self.runtime = runtime
        guest: dict[str, Any] = {
            "server": "n-a", "node": "n-vm", "host": "linux:vm", "kind": runtime,
            "name": "vm-mqtt", "mac": MAC, "address": "10.0.0.50",
        }  # fmt: skip
        if runtime == "proxmox-vm":
            guest.update(vmid=9700, pve_node="pve1", storage="")
        else:
            guest.update(domain="opstend-vm-mqtt")
        self.guest = guest
        self.put(runtime=runtime, host_id="linux:vm", guest=guest)

        monkeypatch.setattr(directory_vm, "on_server", self.on_server)
        monkeypatch.setattr(guest_reach, "side_of", self.side_of)

        self.rt = SimpleNamespace(
            store=self.store,
            write=self.write,
            removal_plan=self.removal_plan,
            remove_node=self.remove_node,
            proxmox_adapter_for=lambda host_id: self.api(),
            runner_for=lambda node: self.runner("server"),
        )
        self.machines = {"linux:a": SimpleNamespace(runner=self.runner("server"))}
        self.machines["linux:vm"] = SimpleNamespace(runner=self.runner("vm"))
        self.backend = actions.LiveBackend(self.store, {}, {}, self.machines)
        self.backend.write = self.write

        async def save(doc):
            self.store.put("workload", doc["id"], doc)

        self.backend._save_workload = save
        self.backend.guests = partial(guests.action, self.rt)

        async def purge(wl):
            self.step("purge")
            return {"backups_deleted": 0}

        self.backend.backup_ops = lambda job_id=None: SimpleNamespace(purge=purge)

    def api(self) -> Any:
        async def get(path, **params):
            return {"status": "stopped"}

        return SimpleNamespace(get=get)

    def put(self, **kw: Any) -> None:
        kw.setdefault("services", [service("data")])
        w = Workload(id="mqtt", name="MQTT", state="running", has_data=True, **kw)
        self.store.put("workload", w.id, w)

    def step(self, name: str) -> None:
        if name in self.fail:
            self.fail.remove(name)
            raise RuntimeError(f"broke at {name}")
        self.log.append(name)

    async def write(self, op: dict[str, Any]) -> None:
        if op["op"] == "delete":
            self.store.delete(op["kind"], op["id"])
        elif op["op"] == "put":
            self.store.put(op["kind"], op["id"], op["data"])

    def runner(self, where: str) -> Any:
        async def run(argv, **kw):
            if where == "vm" and (self.down or self.vm is None):
                raise RuntimeError("All connection attempts failed")
            if argv[:3] == ["podman", "volume", "rm"]:
                self.step(f"{where}: volume rm")
                if where == "server":
                    self.volumes.discard(argv[-1])
            label = "" if argv[:2] != ["podman", "volume"] else "mqtt"
            return Result(argv, 0, label, "")

        return SimpleNamespace(run=run)

    def side_of(self, rt, host_id):
        side = relocate.Side(host_id, "n-a", "10.0.0.9", self.runner("server"), ())
        return side, SimpleNamespace(name="server")

    def removal_plan(self, node_id: str, leaving: str = "") -> dict[str, list[str]]:
        return retire.plan(self.store, node_id, ["n-a"], "n-a", leaving=leaving)

    async def remove_node(self, node_id: str, leaving: str = "") -> None:
        found = self.removal_plan(node_id, leaving)
        if found["blockers"]:
            raise RuntimeError(" ".join(found["blockers"]))
        self.step("remove node")
        await retire.forget(self.store, self.write, node_id, leaving=leaving)
        self.machines.pop("linux:vm", None)

    async def on_server(self, rt, server, request, timeout, command):
        if request["action"] == "look":
            return {"exists": False} if self.vm is None else {"exists": True, **self.vm}
        assert request["action"] == "remove"
        self.step("remove machine")
        if self.vm and self.vm["name"] == request["name"]:
            self.vm = None
        return {"removed": True}

    async def remove(self, purge: bool = True) -> dict[str, Any]:
        return await self.backend._workload("workload.remove", {"workload": "mqtt", "purge": purge})

    def doc(self) -> dict[str, Any]:
        return self.store.get("workload", "mqtt")

    def untouched(self) -> bool:
        return (
            self.vm is not None
            and self.store.get("node", "n-vm") is not None
            and self.doc()["state"] == "running"
            and not self.log
        )


@pytest.mark.parametrize("runtime", ["proxmox-vm", "libvirt-vm"])
async def test_the_application_and_its_machine_go(monkeypatch, runtime):
    world = World(monkeypatch, runtime)
    out = await world.remove()
    assert world.vm is None and world.store.get("node", "n-vm") is None
    doc = world.doc()
    assert doc["state"] == "removed" and not doc["guest"] and not doc["has_data"]
    assert "purge" in world.log and "note" not in out


@pytest.mark.parametrize("state", [NodeState.HEALTHY, NodeState.DOWN])
async def test_a_machine_that_does_not_answer_goes_and_the_result_says_so(monkeypatch, state):
    world = World(monkeypatch)
    world.down = True
    node = world.store.get("node", "n-vm")
    world.store.put("node", "n-vm", {**node, "state": state})
    out = await world.remove()
    assert world.vm is None and world.doc()["state"] == "removed"
    assert "did not answer" in out["note"]


async def test_deleting_kept_data_does_not_call_its_machine_unresponsive(monkeypatch):
    """A kept machine is switched off on purpose."""
    world = World(monkeypatch)
    world.down = True
    world.store.put("workload", "mqtt", {**world.doc(), "state": "removed"})
    out = await world.remove()
    assert world.vm is None and "did not answer" not in out.get("note", "")


async def test_a_machine_that_does_not_answer_is_still_kept_without_delete_data(monkeypatch):
    world = World(monkeypatch)
    world.down = True
    with pytest.raises(RuntimeError, match="connection"):
        await world.remove(purge=False)
    assert world.vm is not None


@pytest.mark.parametrize(
    "found",
    [
        {"ours": False, "name": "vm-mqtt", "mac": MAC},
        {"ours": True, "name": "vm-mqtt", "mac": "bc:24:11:ff:ff:ff"},
    ],
)
async def test_nothing_goes_when_the_machine_cannot_be_shown_to_be_its_own(monkeypatch, found):
    world = World(monkeypatch)
    world.vm = found
    with pytest.raises(Untouched, match="Nothing was deleted"):
        await world.remove()
    assert world.untouched()


async def test_another_machine_under_the_old_number_is_left_alone(monkeypatch):
    world = World(monkeypatch)
    world.vm = {"ours": True, "name": "vm-other", "mac": "bc:24:11:ff:ff:ff"}
    await world.remove()
    assert world.vm["name"] == "vm-other" and world.doc()["state"] == "removed"


async def test_nothing_goes_while_another_application_runs_in_the_machine(monkeypatch):
    world = World(monkeypatch)
    world.store.put("workload", "other", Workload(id="other", name="Other", state="running",
                                                  host_id="linux:vm"))  # fmt: skip
    with pytest.raises(Untouched, match="Other"):
        await world.remove()
    assert world.untouched()


async def test_nothing_goes_when_the_server_cannot_be_asked(monkeypatch):
    world = World(monkeypatch)

    async def away(*a):
        raise RuntimeError("server away")

    monkeypatch.setattr(directory_vm, "on_server", away)
    with pytest.raises(Untouched, match="server away"):
        await world.remove()
    assert world.untouched()


@pytest.mark.parametrize("broken", ["remove node", "remove machine", "purge"])
async def test_the_job_finishes_when_it_is_run_again(monkeypatch, broken):
    world = World(monkeypatch)
    world.fail.add(broken)
    with pytest.raises(RuntimeError, match="broke"):
        await world.remove()
    await world.remove()
    assert world.vm is None and world.store.get("node", "n-vm") is None
    assert world.doc()["state"] == "removed" and not world.doc()["guest"]


# --- the old copy kept from a move ------------------------------------------------------


def held(world: World, **kw: Any) -> None:
    before = world.doc()
    before.update(runtime="podman", host_id="linux:a", guest=None, **kw)
    at = (datetime.now(UTC) - timedelta(days=3, hours=1)).isoformat()
    record = relocate.Relocation(
        workload="mqtt", from_runtime="podman", to_runtime=world.runtime, from_host="linux:a",
        to_host="linux:vm", state=relocate.State.HELD, switched_at=at, before=before,
    )  # fmt: skip
    world.store.put(relocate.KIND, "mqtt", record.model_dump(mode="json"))


async def test_delete_data_takes_the_old_copy_with_it(monkeypatch):
    world = World(monkeypatch)
    held(world)
    await world.remove()
    assert not world.volumes and world.store.get(relocate.KIND, "mqtt") is None


async def test_keeping_data_keeps_the_old_copy_and_says_where(monkeypatch):
    world = World(monkeypatch)
    held(world)
    out = await world.remove(purge=False)
    assert world.volumes and world.store.get(relocate.KIND, "mqtt")
    assert "server" in out["note"]


def test_the_question_names_the_old_copy(monkeypatch):
    world = World(monkeypatch)
    held(world)
    say = actions.descriptions(world.store)["workload.remove"][1]
    text = str(say({"workload": "mqtt", "purge": True}))
    since = world.store.get(relocate.KIND, "mqtt")["switched_at"][:10]
    assert ". This also deletes the old copy" in text and f"server since {since}." in text
    assert "old copy" not in str(say({"workload": "mqtt", "purge": False}))


async def test_nothing_goes_while_another_entry_uses_a_volume_of_the_old_copy(monkeypatch):
    world = World(monkeypatch)
    held(world, services=[service("cache-data")])
    # "opstend-mqtt-cache-data" is also what an application "mqtt-cache" calls its volume.
    world.store.put("workload", "mqtt-cache", Workload(
        id="mqtt-cache", name="Other", state="running", host_id="linux:a",
        services=[service("data")],
    ))  # fmt: skip
    with pytest.raises(Untouched, match="Other"):
        await world.remove()
    assert world.untouched()


@pytest.mark.parametrize("broken", ["server: volume rm", "purge"])
async def test_the_old_copy_goes_when_the_job_is_run_again(monkeypatch, broken):
    world = World(monkeypatch)
    held(world)
    world.fail.add(broken)
    with pytest.raises(RuntimeError, match="broke"):
        await world.remove()
    await world.remove()
    assert not world.volumes and world.store.get(relocate.KIND, "mqtt") is None
    assert world.doc()["state"] == "removed"


# --- what the server is asked -----------------------------------------------------------


def test_the_server_says_what_holds_a_number():
    run, _ = proxmox({"tags": guest_vm.TAG, "name": "vm-mqtt", "mac": MAC})
    found = guest_vm.handle(guest_vm.Request(action="look", vmid=100), run)
    assert found == {
        "exists": True, "ours": True, "name": "vm-mqtt", "mac": MAC,
        "node": "a", "here": "a", "protected": False,
    }  # fmt: skip
    assert guest_vm.handle(guest_vm.Request(action="look", vmid=101), run) == {"exists": False}


def test_the_server_leaves_a_machine_of_another_name_alone(monkeypatch, tmp_path):
    """Without a recorded network card the name decides."""
    snippets(monkeypatch, tmp_path)
    run, calls = proxmox({"tags": guest_vm.TAG, "name": "vm-other", "mac": MAC})
    guest_vm.handle(guest_vm.Request(action="remove", vmid=100, name="vm-mqtt"), run)
    assert not any(c[0] == "qm" for c in calls)
    guest_vm.handle(guest_vm.Request(action="remove", vmid=100, name="vm-other"), run)
    assert ["qm", "destroy"] in [c[:2] for c in calls]


def test_the_libvirt_server_says_whether_the_guest_is_there():
    def run(argv, **kw):
        if argv[1] == "list":
            return "opstend-vm-mqtt\n"
        if argv[1] == "desc":
            return libvirt_vm.MARK
        return f" vnet0 network default virtio {MAC}\n"

    look = partial(libvirt_vm.handle, run=run)
    found = look(libvirt_vm.Request(action="look", name="vm-mqtt"))
    assert found == {"exists": True, "ours": True, "name": "vm-mqtt", "mac": MAC}
    assert look(libvirt_vm.Request(action="look", name="vm-none")) == {"exists": False}


# --- from the review of #937 ------------------------------------------------------------


async def test_cleaning_up_never_takes_the_machine_an_application_is_recorded_on(monkeypatch):
    """The way back and "remove what is left" go through the same step; only a removal of
    the application may leave it out of the count."""
    world = World(monkeypatch)
    w = Workload.model_validate(world.doc())
    with pytest.raises(RuntimeError, match="Applications still run on it"):
        await guests.unmake(world.rt, w, world.guest, purge=True)
    assert world.vm is not None and world.store.get("node", "n-vm")


async def test_a_machine_that_is_still_there_afterwards_fails_the_job(monkeypatch):
    world = World(monkeypatch)

    async def stubborn(rt, server, request, timeout, command):
        if request["action"] == "look":
            return {"exists": True, **world.vm}
        raise RuntimeError("the machine is still there")

    monkeypatch.setattr(directory_vm, "on_server", stubborn)
    with pytest.raises(RuntimeError, match="still there"):
        await world.remove()
    assert world.doc()["guest"] and world.doc()["state"] != "removed"


@pytest.mark.parametrize(
    "found, why",
    [({"node": "other", "here": "pve1"}, "other"), ({"protected": True}, "protection")],
)
async def test_nothing_goes_when_the_server_could_not_destroy_it(monkeypatch, found, why):
    world = World(monkeypatch)
    world.vm = {**world.vm, **found}
    with pytest.raises(Untouched, match=why):
        await world.remove()
    assert world.untouched()


async def test_an_entry_removed_with_its_data_kept_still_counts_as_using_a_volume(monkeypatch):
    world = World(monkeypatch)
    held(world, services=[service("cache-data")])
    world.store.put("workload", "mqtt-cache", Workload(
        id="mqtt-cache", name="Other", state="removed", has_data=True, host_id="linux:a",
        services=[service("data")],
    ))  # fmt: skip
    with pytest.raises(Untouched, match="Other"):
        await world.remove()
    assert world.untouched()


def proxmox(vm: dict[str, Any] | None, *, survives: bool = False):
    """A Proxmox VE server with one VM under number 100."""
    state = {"vm": vm}
    calls: list[list[str]] = []

    def run(argv, **kw):
        calls.append(argv)
        if argv[:3] == ["pvesh", "get", "/cluster/resources"]:
            v = state["vm"]
            return json.dumps([{"vmid": 100, "node": "a", "type": "qemu", **v}] if v else [])
        if argv[:2] == ["pvesh", "get"]:
            v = state["vm"]
            return json.dumps({"net0": f"virtio={v['mac'].upper()}", **v.get("config", {})})
        if argv[:2] == ["qm", "destroy"] and not survives:
            state["vm"] = None
        return "a" if argv == ["hostname"] else ""

    return run, calls


def snippets(monkeypatch, tmp_path) -> Any:
    monkeypatch.setattr(guest_vm.shared, "files_storage", lambda run: ("local", tmp_path))
    path = guest_vm.snippet_path(tmp_path, 100)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    return path


def test_a_renamed_machine_is_destroyed_by_its_network_card(monkeypatch, tmp_path):
    snippets(monkeypatch, tmp_path)
    run, calls = proxmox({"tags": guest_vm.TAG, "name": "renamed", "mac": MAC})
    ask = guest_vm.Request(action="remove", vmid=100, name="vm-mqtt", mac=MAC)
    guest_vm.handle(ask, run)
    assert ["qm", "destroy"] in [c[:2] for c in calls]


def test_the_server_reports_a_machine_it_could_not_destroy(monkeypatch, tmp_path):
    path = snippets(monkeypatch, tmp_path)
    run, _ = proxmox({"tags": guest_vm.TAG, "name": "vm-mqtt", "mac": MAC}, survives=True)
    ask = guest_vm.Request(action="remove", vmid=100, name="vm-mqtt", mac=MAC)
    with pytest.raises(RuntimeError, match="still there"):
        guest_vm.handle(ask, run)
    assert path.exists()


def test_the_start_file_of_another_machine_under_the_number_stays(monkeypatch, tmp_path):
    path = snippets(monkeypatch, tmp_path)
    run, calls = proxmox({"tags": guest_vm.TAG, "name": "vm-other", "mac": "aa:00:00:00:00:01"})
    guest_vm.handle(guest_vm.Request(action="remove", vmid=100, name="vm-mqtt", mac=MAC), run)
    assert path.exists() and not any(c[0] == "qm" for c in calls)


def test_the_server_says_where_a_machine_is_and_whether_it_is_protected(monkeypatch):
    vm = {"tags": guest_vm.TAG, "name": "vm-mqtt", "mac": MAC, "config": {"protection": 1}}
    run, _ = proxmox(vm)
    found = guest_vm.handle(guest_vm.Request(action="look", vmid=100), run)
    assert found["node"] == "a" and found["here"] == "a" and found["protected"]


@pytest.mark.parametrize("mac, goes", [(MAC, True), ("aa:00:00:00:00:01", False)])
def test_the_libvirt_server_destroys_only_its_own_and_says_when_it_stays(
    monkeypatch, tmp_path, mac, goes
):
    monkeypatch.setattr(libvirt_vm, "POOL", tmp_path)
    calls: list[str] = []

    def run(argv, **kw):
        calls.append(argv[1])
        if argv[1] == "list":
            return "opstend-vm-mqtt\n"  # undefine does nothing here
        if argv[1] == "desc":
            return libvirt_vm.MARK
        return f" vnet0 network default virtio {MAC}\n"

    ask = libvirt_vm.Request(action="remove", name="vm-mqtt", mac=mac)
    if goes:
        with pytest.raises(RuntimeError, match="still there"):
            libvirt_vm.handle(ask, run)
    else:
        libvirt_vm.handle(ask, run)
    assert ("undefine" in calls) == goes


@pytest.mark.parametrize("runtime", ["proxmox-vm", "libvirt-vm"])
async def test_a_server_too_old_to_say_which_machine_is_meant_is_not_asked_for_less(
    monkeypatch, runtime
):
    """It would go by the number or the name alone. Refused before anything is changed."""
    world = World(monkeypatch, runtime)
    asked: list[str] = []

    async def older(rt, server, request, timeout, command):
        asked.append(request["action"])
        field = "action" if request["action"] == "look" else "mac"
        raise JobError(f"The server refused: invalid request: {field}")

    monkeypatch.setattr(directory_vm, "on_server", older)
    with pytest.raises(Untouched, match="Update OpsTend on server first"):
        await world.remove()
    assert world.untouched() and asked == ["look"]
    # The way back of a move and "Clean up" ask nobody before.
    world.put(runtime=world.runtime, host_id="linux:a", guest=world.guest)
    w = Workload.model_validate(world.doc())
    with pytest.raises(Untouched, match="Update OpsTend on server first"):
        await guests.unmake(world.rt, w, world.guest, purge=True)
    params = {"workload": "mqtt", "purge": True}
    with pytest.raises(Untouched, match="Update OpsTend on server first"):
        await guests.action(world.rt, "unmake", params)
    assert world.untouched() and set(asked) == {"look"}


async def test_any_other_refusal_of_the_server_is_not_asked_again(monkeypatch):
    world = World(monkeypatch)
    world.put(runtime=world.runtime, host_id="linux:a", guest=world.guest)  # not there yet
    w = Workload.model_validate(world.doc())
    asked: list[str] = []

    async def refuses(rt, server, request, timeout, command):
        asked.append(request["action"])
        if request["action"] == "look":
            return {"exists": True, **(world.vm or {})}
        raise JobError("VM 9700 is still there after removing it")

    monkeypatch.setattr(directory_vm, "on_server", refuses)
    with pytest.raises(JobError, match="still there"):
        await guests.unmake(world.rt, w, world.guest, purge=True)
    assert asked == ["look", "remove"]


@pytest.mark.parametrize(("rounds", "state"), [(2, "healthy"), (99, "healthy"), (99, "offline")])
async def test_removing_with_the_data_is_not_done_while_backups_are_still_there(
    monkeypatch, rounds, state
):
    world = World(monkeypatch, "libvirt-vm")
    node = world.store.get("node", "n-a")
    world.store.put("node", "n-a", {**node, "state": state})
    world.store.put("backup-purge", "mqtt", {"id": "mqtt", "pending": ["n-a"]})
    asked = []

    async def finish_purges(only="", **kw):
        asked.append(only)
        if len(asked) >= rounds:
            world.store.put("backup-purge", "mqtt", {"id": "mqtt", "pending": []})

    async def no_wait(seconds):
        pass

    monkeypatch.setattr(actions.asyncio, "sleep", no_wait)
    world.backend.backup_ops = lambda job_id=None: SimpleNamespace(finish_purges=finish_purges)
    found = await world.backend._emptied("mqtt", {"machines_later": ["n-a"]})
    if rounds == 2:
        assert asked == ["mqtt", "mqtt"] and found == {"machines_later": []}
    else:
        assert found["machines_later"] == ["n-a"] and "server" in str(found[actions.NOTE])
        assert bool(asked) is (state == "healthy")  # a machine that is away is not waited for
        assert len(asked) <= actions.PURGE_WAIT_ROUNDS
