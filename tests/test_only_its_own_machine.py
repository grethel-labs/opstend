"""OpsTend deletes and stops only the virtual machine that is meant: never one known by its
number alone, one of a runtime this version does not have, or one that says it is another
application's or another fleet's. What cannot be made sure changes nothing."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from opstend import directory_vm
from opstend.core.jobs import JobError, Untouched
from opstend.core.store import Store
from opstend.proxmox import guest_vm
from opstend.workloads import guests, relocate, relocate_job, runtime_resume
from opstend.workloads.backends import proxmox_vm
from opstend.workloads.models import Workload
from test_guest_vm import Fleet, backend, provision
from test_relocate import Pulls, sides
from test_remove_vm_app import MAC, World, held, proxmox, snippets
from test_runtime_resume import change

OTHER = "bc:24:11:ff:ff:ff"
FLEET, FOREIGN = "aa:11", "bb:22"


# --- a runtime of a later version -------------------------------------------------------


@pytest.mark.parametrize("where", ["application", "machine", "old copy"])
async def test_what_a_later_version_made_is_left_alone(monkeypatch, where):
    world = World(monkeypatch)
    doc = world.doc()
    if where == "old copy":
        held(world)
        record = world.store.get(relocate.KIND, "mqtt")
        record["before"] = {**record["before"], "runtime": "later"}
        world.store.put(relocate.KIND, "mqtt", record)
    elif where == "application":
        world.store.put("workload", "mqtt", {**doc, "runtime": "later"})
    else:
        world.store.put("workload", "mqtt", {**doc, "guest": {**doc["guest"], "kind": "later"}})
    with pytest.raises(Untouched, match="does not know"):
        await world.remove()
    assert world.untouched()


@pytest.mark.parametrize("op", ["make", "boot", "unmake"])
async def test_no_step_with_such_a_machine_is_begun(monkeypatch, op):
    world = World(monkeypatch)
    world.store.put("workload", "mqtt", {**world.doc(), "runtime": "later"})
    with pytest.raises(Untouched, match="does not know"):
        await guests.action(world.rt, op, {"workload": "mqtt", "host": "linux:a", "purge": True})
    assert world.untouched()


# --- a server of an earlier version ------------------------------------------------------


async def nothing(*_: Any, **__: Any) -> str:
    return ""


class Moving:
    """A running Podman application that moves into a virtual machine and fails there."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.world = world = World(monkeypatch)
        world.put(runtime="", host_id="linux:a", guest=None)
        self.log: list[str] = []
        old, new = sides(self.log, "podman create")
        self.old = True  # its server's OpsTend does not know "look"
        real = world.on_server

        async def on_server(rt, server, request, timeout, command):
            if self.old:
                raise JobError("The server refused: invalid request: action")
            return await real(rt, server, request, timeout, command)

        async def closed(*_: Any) -> dict[str, Any]:
            return {}

        monkeypatch.setattr(directory_vm, "on_server", on_server)
        monkeypatch.setattr(relocate_job.guest_reach, "kept_closed", closed)
        for name in ("ports_can_be_kept", "_keep_ports", "out_of_reach_text"):
            monkeypatch.setattr(relocate_job, name, nothing)
        monkeypatch.setattr(relocate_job.secretstore, "makes_ready", nothing)
        monkeypatch.setattr(relocate, "keep_reach", nothing)
        monkeypatch.setattr(
            relocate_job, "side_of", lambda rt, host: (new if host == "linux:vm" else old, None)
        )
        world.rt.vault, world.rt.pull_volume = None, Pulls(self.log)
        self.job = relocate_job.Relocate(world.rt)
        monkeypatch.setattr(self.job, "_offered", lambda _w: {})

    async def run(self) -> None:
        ctx = SimpleNamespace(log=self.log.append, job=SimpleNamespace(id="j1"))
        await self.job.run({"workload": "mqtt", "runtime": "proxmox-vm"}, ctx)

    async def clean_up(self) -> None:
        await relocate_job.Clean(self.world.rt).run({"workload": "mqtt"}, None)


async def left_and_cleaned_up(moving: Moving) -> None:
    world = moving.world
    with pytest.raises(JobError, match="still there on server") as failed:
        await moving.run()
    assert "Clean up" in str(failed.value)
    doc = world.doc()
    assert doc["state"] == "running" and not doc.get("guest") and "Clean up" in doc["message"]
    assert world.vm is not None
    record = world.store.get(relocate.KIND, "mqtt")
    assert record["state"] == "left" and record["guest"]["name"] == "vm-mqtt"
    # Not while the server cannot say which one it is; then it goes, and only it.
    with pytest.raises(Untouched, match="Update OpsTend on server first"):
        await moving.clean_up()
    assert world.vm is not None and world.store.get(relocate.KIND, "mqtt")["state"] == "left"
    moving.old = False
    await moving.clean_up()
    assert world.vm is None and world.store.get("node", "n-vm") is None
    assert world.store.get(relocate.KIND, "mqtt")["state"] == "back"
    assert world.doc()["state"] == "running" and not world.doc()["message"]


async def test_a_failed_move_leaves_the_machine_and_the_application_comes_back(monkeypatch):
    moving = Moving(monkeypatch)
    node = moving.world.store.get("node", "n-vm")
    moving.world.store.put("node", "n-vm", {**node, "labels": {"role": "guest-vm"}})

    async def make(rt, w, host_id, **_):
        return {"host": "linux:vm", "guest": moving.world.guest}

    monkeypatch.setattr(guests, "make", make)
    await left_and_cleaned_up(moving)
    starts = [i for i, x in enumerate(moving.log) if x.startswith("a: podman start")]
    stops = [i for i, x in enumerate(moving.log) if x.startswith("a: podman stop")]
    assert not stops or starts[-1] > stops[-1], moving.log


async def test_a_machine_that_was_only_begun_gets_its_clean_up_too(monkeypatch):
    moving = Moving(monkeypatch)
    world = moving.world
    world.store.delete("node", "n-vm")  # it never joined
    monkeypatch.setattr(guests, "check_role", nothing)
    monkeypatch.setattr(guests, "_server_node", lambda rt, host: "n-a")
    monkeypatch.setattr(guests, "_bridge", lambda rt, host: "vmbr0")
    monkeypatch.setattr(guests, "proxmox_place", lambda rt, host: {"pve_node": "pve1"})

    async def provision(self, w, **_):
        error = JobError("no address")
        error.left_behind = True  # type: ignore[attr-defined]
        error.left = {"vmid": 9700, "mac": MAC}  # type: ignore[attr-defined]
        raise error

    monkeypatch.setattr(proxmox_vm.ProxmoxVmBackend, "provision", provision)
    await left_and_cleaned_up(moving)


async def test_a_cut_off_move_comes_back_although_the_machine_stays(monkeypatch):
    store, world, found = change(monkeypatch, running=set())
    found = found.model_copy(update={"after": {**found.after, "guest": {"host": "linux:vm"}}})

    async def refuse(op, params):
        raise Untouched("Nothing was deleted. Update OpsTend on a first.")

    world.guests = refuse
    await runtime_resume.settle(world, found)
    assert world.running == {"linux:a"}
    record = store.get(relocate.KIND, "notes")
    assert record["state"] == "left" and record["never_used"] is True
    message = store.get("workload", "notes")["message"]
    assert "Clean up" in message and "Update OpsTend" in message


def test_a_machine_that_could_not_be_taken_back_is_named():
    class Old(Fleet):
        async def on_server(self, server, request, timeout):
            answer = await super().on_server(server, request, timeout)
            if request["action"] == "remove":
                raise proxmox_vm.TooOld("Update OpsTend first.")
            return answer

    fleet = Old("join")
    with pytest.raises(JobError, match="vm-adminer is still on its server") as failed:
        provision(backend(fleet=fleet))
    assert failed.value.left["vmid"] == 9700  # type: ignore[attr-defined]


def test_what_was_just_made_is_taken_back_by_its_name_and_card():
    fleet = Fleet("join")
    with pytest.raises(JobError) as failed:
        provision(backend(fleet=fleet))
    request = fleet.calls[-1][3]
    assert request["action"] == "remove" and request["vmid"] == 9700
    assert request["name"] == "vm-adminer" and request["mac"]
    assert "still on its server" not in str(failed.value)


# --- whose machine it is -----------------------------------------------------------------


def described(*, app: str = "", fleet: str = "") -> str:
    return guest_vm.description(guest_vm.Request(action="create", app=app, fleet=fleet))


WHOSE = [
    ("", "", True),  # of an older version: it names neither
    ("mqtt", FLEET, True),
    ("mqtt", FOREIGN, False),
    ("other", FLEET, False),
]


@pytest.mark.parametrize(("app", "fleet", "its"), WHOSE)
async def test_only_a_machine_of_this_application_and_fleet_is_offered(app, fleet, its):
    async def get(path: str, **_: Any) -> Any:
        if not path.endswith("/config"):
            return [{"vmid": 100, "name": "vm-mqtt", "node": "a", "tags": guest_vm.TAG}]
        return {"description": described(app=app, fleet=fleet), "cicustom": "user=x"}

    adapter = SimpleNamespace(get=get)
    rt = SimpleNamespace(proxmox_adapter_for=lambda _host: adapter,
                         store=Store(":memory:"),
)  # fmt: skip
    pve = proxmox_vm.ProxmoxVmBackend(None, None, rt=rt, fleet_id=FLEET)
    w = Workload(id="mqtt", name="MQTT", runtime="proxmox-vm", host_id="linux:a")
    found = await pve.machines(w, "linux:a")
    assert [m.ours for m in found] == [its]


@pytest.mark.parametrize(("app", "fleet", "its"), WHOSE)
def test_the_server_deletes_only_an_unfinished_machine_of_who_asks(
    monkeypatch, tmp_path, app, fleet, its
):
    snippets(monkeypatch, tmp_path)
    config = {"cicustom": "user=x", "description": described(app=app, fleet=fleet)}
    run, calls = proxmox({"tags": guest_vm.TAG, "name": "vm-mqtt", "mac": MAC, "config": config})
    ask = guest_vm.Request(
        action="remove_unfinished", vmid=100, name="vm-mqtt", app="mqtt", fleet=FLEET
    )
    if its:
        guest_vm.handle(ask, run)
    else:
        with pytest.raises(RuntimeError, match="not an unfinished VM of vm-mqtt"):
            guest_vm.handle(ask, run)
    assert (["qm", "destroy"] in [c[:2] for c in calls]) is its


@pytest.mark.parametrize("unfinished", [True, False])
def test_a_number_alone_is_enough_only_before_the_first_start(monkeypatch, tmp_path, unfinished):
    """As a leader of an earlier version takes back what it has just made."""
    snippets(monkeypatch, tmp_path)
    config = {"cicustom": "user=x"} if unfinished else {}
    run, calls = proxmox({"tags": guest_vm.TAG, "name": "vm-mqtt", "mac": MAC, "config": config})
    ask = guest_vm.Request(action="remove", vmid=100)
    if unfinished:
        guest_vm.handle(ask, run)
    else:
        with pytest.raises(RuntimeError, match="was not said: not removed"):
            guest_vm.handle(ask, run)
    assert (["qm", "destroy"] in [c[:2] for c in calls]) is unfinished


def test_the_installer_still_removes_the_machine_it_made(monkeypatch, tmp_path):
    """`core_guest` calls this step on its own server, with the number it was just given."""
    snippets(monkeypatch, tmp_path)
    run, calls = proxmox({"tags": guest_vm.TAG, "name": "opstend", "mac": MAC})
    guest_vm.remove(guest_vm.Request(action="remove", vmid=100), run)
    assert ["qm", "destroy"] in [c[:2] for c in calls]


# --- a record without a network card -----------------------------------------------------


def without_card(world: World, **found: Any) -> None:
    doc = world.doc()
    world.store.put("workload", "mqtt", {**doc, "guest": {**doc["guest"], "mac": ""}})
    world.vm = {"ours": True, "name": "vm-mqtt", "mac": MAC, **found}


async def test_without_a_card_on_record_name_and_mark_decide(monkeypatch):
    world = World(monkeypatch)
    without_card(world)
    await world.remove()
    assert world.vm is None and world.doc()["state"] == "removed"

    world = World(monkeypatch)
    without_card(world, ours=False)
    with pytest.raises(Untouched, match="cannot be shown"):
        await world.remove()
    assert world.untouched()


async def test_a_renamed_machine_without_a_card_on_record_has_two_ways_out(monkeypatch):
    world = World(monkeypatch)
    without_card(world, name="broker")
    with pytest.raises(Untouched, match="now called broker, not vm-mqtt") as refused:
        await world.remove()
    assert "without its data" in str(refused.value) and world.untouched()

    # Its name back: it goes.
    world.vm = {**(world.vm or {}), "name": "vm-mqtt"}
    await world.remove()
    assert world.vm is None and world.doc()["state"] == "removed"

    # Or without the data, the machine by hand, and then what is left of the application.
    world = World(monkeypatch)
    without_card(world, name="broker")
    await world.remove(purge=False)
    assert world.vm is not None and world.doc()["state"] == "removed" and world.doc()["has_data"]
    world.vm = None
    await world.remove()
    doc = world.doc()
    assert not doc["guest"] and not doc["has_data"] and world.store.get("node", "n-vm") is None


async def test_one_that_says_it_is_another_applications_is_left_alone(monkeypatch):
    world = World(monkeypatch)
    without_card(world, name="broker", app="other")
    await world.remove()
    assert world.vm is not None and world.doc()["state"] == "removed"


# --- stopping it -------------------------------------------------------------------------


@pytest.mark.parametrize(("card", "stopped"), [(MAC, True), (OTHER, False)])
def test_another_machine_under_the_number_is_not_shut_down(card, stopped):
    state = {"status": "running"}
    calls: list[str] = []

    async def get(path: str, **_: Any) -> Any:
        return state if path.endswith("/current") else {"net0": f"virtio={card.upper()},bridge=b"}

    async def post(path: str, **_: Any) -> str:
        calls.append(path)
        state["status"] = "stopped"
        return "upid"

    async def put(path: str, **_: Any) -> None:
        calls.append(path)

    api = SimpleNamespace(get=get, post=post, put=put, wait_task=nothing)
    guest = proxmox_vm.Guest.from_doc({
        "server": "n-a", "pve_node": "a", "vmid": 100, "name": "vm-mqtt", "mac": MAC,
        "address": "", "node": "n-vm", "host": "linux:vm", "storage": "",
    })  # fmt: skip
    still = asyncio.run(backend(api, Fleet()).deprovision(guest, purge=False))
    assert not still and bool(calls) is stopped
