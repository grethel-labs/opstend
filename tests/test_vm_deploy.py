"""The VM runtimes in the install flow: `workloads/guests.py` and the guest steps of the
deploy and remove actions (#306, P4)."""

import asyncio
import contextlib
from types import SimpleNamespace
from typing import Any

import pytest

from opstend import actions
from opstend.adapters.runner import Result
from opstend.core.jobs import JobError
from opstend.core.models import Host, Node, NodeState, Platform
from opstend.core.store import Store
from opstend.workloads import guests, manager, relocate_job
from opstend.workloads.backends import libvirt_vm
from opstend.workloads.backends import proxmox_vm as pv
from opstend.workloads.models import Workload
from test_guest_vm import Api, Fleet

ALL = {p: 1 for p in pv.NEEDED}


class PermApi(Api):
    """The permissions of OpsTend's role on `/vms`, as Proxmox answers them."""

    def __init__(self, have: dict[str, int] | None = None, **kw: Any) -> None:
        super().__init__(**kw)
        self.have = ALL if have is None else have

    async def get(self, path: str, **params: Any) -> Any:
        if path.startswith("/access/permissions"):
            return {"/vms": self.have}
        return await super().get(path, **params)


def world(api: Api, fleet: Fleet, monkeypatch, joined: bool = True):
    store = Store(":memory:")
    store.put("host", "linux:pve", Host(id="linux:pve", name="pve1", platform=Platform.LINUX,
                                        address="10.0.0.1"))  # fmt: skip
    store.put("node", "node-pve", Node(id="node-pve", name="pve1", address="10.0.0.1",
                                       host_id="linux:pve", state=NodeState.HEALTHY))  # fmt: skip
    store.put(
        "bridge", "b1", {"id": "b1", "host_id": "linux:pve", "name": "vmbr9", "address": None}
    )
    store.put("bridge", "b2", {"id": "b2", "host_id": "linux:pve", "name": "vmbr0", "address": "10.0.0.1"})  # fmt: skip
    if joined:  # a node that reported has its machine recorded
        store.put("host", "host-vm", Host(id="host-vm", name="vm-adminer", platform=Platform.LINUX,
                                          address="10.0.0.9"))  # fmt: skip
    w = Workload(id="adminer", name="Adminer", runtime="proxmox-vm", host_id="linux:pve")
    store.put("workload", w.id, w)
    rt = SimpleNamespace(
        store=store,
        machines={"host-vm": object()} if joined else {},
        proxmox_adapter_for=lambda host_id: api,
        runner_for=lambda node: None,
        host_runner=lambda host_id: None,
    )
    monkeypatch.setattr(pv, "RuntimeFleet", lambda rt, **kw: fleet)
    monkeypatch.setattr(pv.ProxmoxVmBackend, "_sleep", staticmethod(lambda s: asyncio.sleep(0)),
                        raising=False)  # fmt: skip
    return rt, w


async def test_a_guest_is_made_on_the_hosts_own_bridge(monkeypatch):
    api, fleet = PermApi(), Fleet()
    rt, w = world(api, fleet, monkeypatch)
    made = await guests.make(rt, w, "linux:pve")
    assert made["host"] == "host-vm" and made["guest"]["kind"] == "proxmox-vm"
    create = fleet.calls[0][3]
    assert create["bridge"] == "vmbr0" and fleet.calls[0][1] == "node-pve"
    assert made["guest"]["vmid"] == 9700 and made["guest"]["pve_node"] == "pve1"


async def test_a_role_that_cannot_make_vms_is_refused_with_the_privileges_named(monkeypatch):
    short = {p: 1 for p in pv.NEEDED - {"VM.Allocate", "VM.Backup"}}
    api, fleet = PermApi(short), Fleet()
    rt, w = world(api, fleet, monkeypatch)
    with pytest.raises(JobError, match=r"VM\.Allocate, VM\.Backup"):
        await guests.make(rt, w, "linux:pve")
    assert fleet.calls == []  # nothing was made


async def test_a_guest_that_joined_but_never_answers_is_taken_away(monkeypatch):
    api, fleet = PermApi(), Fleet()
    rt, w = world(api, fleet, monkeypatch, joined=False)
    monkeypatch.setattr(guests, "JOIN_WAIT_S", 0.05)
    with pytest.raises(JobError, match="agent"):
        await guests.make(rt, w, "linux:pve")
    steps = [c[2] if c[0] == "server" else c[0] for c in fleet.calls]
    assert steps[-2:] == ["remove_node", "remove"]  # the node first, then the VM


async def test_boot_unmake_and_purge(monkeypatch):
    api, fleet = PermApi(), Fleet()
    rt, w = world(api, fleet, monkeypatch)
    made = await guests.make(rt, w, "linux:pve")
    w = w.model_copy(update={"guest": made["guest"]})
    rt.store.put("workload", w.id, w)
    api.status = "stopped"
    await guests.action(rt, "boot", {"workload": w.id})
    assert api.status == "running"
    fleet.calls.clear()
    await guests.action(rt, "unmake", {"workload": w.id})
    assert api.status == "stopped" and fleet.calls == []  # kept, with its data
    await guests.action(rt, "unmake", {"workload": w.id, "purge": True})
    steps = [c[0] if c[0] != "server" else c[2] for c in fleet.calls]
    assert set(steps[:-2]) == {"look"}  # which one it is, before anything goes
    assert steps[-2:] == ["remove_node", "remove"]
    with pytest.raises(JobError):
        await guests.action(rt, "nothing", {"workload": w.id})
    with pytest.raises(JobError, match="no application"):
        await guests.action(rt, "boot", {"workload": "ghost"})


def test_the_stored_scan_says_which_privileges_the_role_lacks():
    class Rt:
        proxmox_adapter_for = staticmethod(lambda host_id: object())

    host = {"id": "h", "facts": {"proxmox": "9.3"}}
    b = pv.backend({"rt": Rt()})
    assert b.unavailable(Workload(id="a", name="a"), host, None) == ""
    assert "VM.Allocate" in pv.lacking_text(["VM.Allocate", "Sys.Console"])
    assert "Sys.Console" not in pv.lacking_text(["VM.Allocate", "Sys.Console"])
    assert pv.lacking_text(["Sys.Console"]) == ""


def test_unavailable_reads_the_scan_of_the_role(monkeypatch):
    from opstend.proxmox import on_node

    class Rt:
        proxmox_adapter_for = staticmethod(lambda host_id: object())

    monkeypatch.setattr(on_node, "lacking", lambda store, host: ["VM.PowerMgmt"])
    host = {"id": "h", "facts": {"proxmox": "9.3"}}
    reason = pv.backend({"rt": Rt()}).unavailable(Workload(id="a", name="a"), host, object())
    assert "VM.PowerMgmt" in reason


# --- the deploy and remove actions -----------------------------------------------------


class Machine:
    def __init__(self, name: str, log: list[str]) -> None:
        self.runner = SimpleNamespace(run=self.run)
        self.name, self.log = name, log

    async def run(self, argv, **kw):
        self.log.append(f"{self.name}: {' '.join(argv[:3])}")
        return Result(argv, 0, "", "")


def live(
    monkeypatch,
    *,
    state: str = "draft",
    guest: dict | None = None,
    fail: bool = False,
    runtime: str = "proxmox-vm",
    ports: list | None = None,
):
    log: list[str] = []
    store = Store(":memory:")
    for host_id, name in (("linux:pve", "pve1"), ("host-vm", "vm-adminer")):
        store.put("host", host_id, Host(id=host_id, name=name, platform=Platform.LINUX,
                                        address="10.0.0.9"))  # fmt: skip
    service = {"name": "web", "image": "docker.io/library/adminer:5", "ports": ports or []}
    w = Workload(id="adminer", name="Adminer", runtime=runtime, host_id="linux:pve",
                 state=state, guest=guest, services=[service])  # fmt: skip
    if guest:
        w = w.model_copy(update={"host_id": "host-vm"})
    store.put("workload", w.id, w)
    machines = {"linux:pve": Machine("pve", log), "host-vm": Machine("vm", log)}
    backend = actions.LiveBackend(store, {}, {}, machines)

    async def save(doc):
        store.put("workload", doc["id"], doc)

    backend._save_workload = save

    async def write(op):
        return None

    backend.write = write

    async def guests_op(op, params):
        log.append(f"guests {op} {params.get('purge', '')}".strip())
        if fail and op == "make":
            raise JobError("no VM")
        return {"host": "host-vm", "guest": {"kind": "proxmox-vm", "vmid": 9700}}

    backend.guests = guests_op
    return backend, store, log


async def test_deploying_a_vm_application_makes_the_guest_first(monkeypatch):
    backend, store, log = live(monkeypatch)
    with contextlib.suppress(Exception):  # the stand-in machines may not satisfy every check
        await backend._workload("workload.deploy", {"workload": "adminer", "host": "linux:pve"})
    assert log[0] == "guests make"
    doc = store.get("workload", "adminer")
    assert doc["host_id"] == "host-vm" and doc["guest"]["vmid"] == 9700
    assert not any(line.startswith("pve:") for line in log)  # nothing ran on the server


async def test_a_failed_guest_stops_the_deploy_before_anything_runs(monkeypatch):
    backend, store, log = live(monkeypatch, fail=True)
    with pytest.raises(JobError, match="no VM"):
        await backend._workload("workload.deploy", {"workload": "adminer", "host": "linux:pve"})
    assert log == ["guests make"]
    assert store.get("workload", "adminer")["host_id"] == "linux:pve"


async def test_deploying_again_boots_a_stopped_guest_and_makes_no_second_one(monkeypatch):
    backend, _, log = live(monkeypatch, state="stopped", guest={"kind": "proxmox-vm"})
    with contextlib.suppress(Exception):
        await backend._workload("workload.deploy", {"workload": "adminer", "host": "host-vm"})
    assert log[0] == "guests boot" and "guests make" not in log


async def test_removing_keeps_the_guest_and_purging_takes_it_away(monkeypatch):
    backend, store, log = live(monkeypatch, state="running", guest={"kind": "proxmox-vm"})
    await backend._workload("workload.remove", {"workload": "adminer"})
    assert log[-1] == "guests unmake False"
    assert store.get("workload", "adminer")["guest"]  # still there: its data is kept
    log.clear()
    await backend._workload("workload.remove", {"workload": "adminer", "purge": True})
    assert log[-1] == "guests unmake True"
    assert not store.get("workload", "adminer").get("guest")
    # the application's own containers went first, inside the guest
    assert any(line.startswith("vm:") for line in log[:-1])


async def test_a_container_application_never_touches_the_guest_steps(monkeypatch):
    backend, store, log = live(monkeypatch, state="running")
    store.put("workload", "adminer", Workload(id="adminer", name="A", state="running",
                                              host_id="linux:pve"))  # fmt: skip
    await backend._workload("workload.remove", {"workload": "adminer", "purge": True})
    assert not any(line.startswith("guests") for line in log)


async def test_a_port_taken_on_the_libvirt_server_is_said_before_a_machine_is_made(monkeypatch):
    backend, store, log = live(
        monkeypatch, runtime="libvirt-vm", ports=[{"container": 8080, "exposure": "lan"}]
    )

    async def refused(w, host, runner, others):
        assert host.id == "linux:pve"
        return "port 8080 is used by something else"

    monkeypatch.setattr(manager, "port_refusal", refused)
    with pytest.raises(RuntimeError, match="8080"):
        await backend._workload(
            "workload.deploy", {"workload": "adminer", "host": "linux:pve", "fresh": True}
        )
    assert "guests make" not in log
    assert store.get("workload", "adminer")["state"] == "failed"


async def test_a_machine_that_is_started_again_is_waited_for_until_it_answers(monkeypatch):
    """Its record is there from before: the deployment that follows must not reach for
    an agent that is still starting."""
    api, fleet = PermApi(), Fleet()
    rt, w = world(api, fleet, monkeypatch)
    made = await guests.make(rt, w, "linux:pve")
    rt.store.put("workload", w.id, w.model_copy(update={"guest": made["guest"]}))
    asked: list[list[str]] = []

    class Booting:
        async def run(self, argv, **kw):
            asked.append(argv)
            if len(asked) < 3:
                raise ConnectionError("All connection attempts failed")

    async def at_once(_seconds):
        return None

    rt.host_runner = lambda host_id: Booting()
    monkeypatch.setattr(relocate_job.asyncio, "sleep", at_once)
    await guests.action(rt, "boot", {"workload": w.id})
    assert len(asked) == 3


@pytest.mark.parametrize("runtime", ["proxmox-vm", "libvirt-vm"])
async def test_a_machine_that_never_answers_after_its_start_is_said_so(monkeypatch, runtime):
    api, fleet = PermApi(), Fleet()
    rt, w = world(api, fleet, monkeypatch)
    made = await guests.make(rt, w, "linux:pve")
    guest = {**made["guest"], "kind": runtime}
    w = w.model_copy(update={"runtime": runtime, "guest": guest})
    rt.store.put("workload", w.id, w)

    async def booted(self, guest):
        return None

    class Silent:
        async def run(self, argv, **kw):
            raise ConnectionError("All connection attempts failed")

    monkeypatch.setattr(libvirt_vm.LibvirtVmBackend, "boot", booted)
    monkeypatch.setattr(pv.ProxmoxVmBackend, "boot", booted)
    monkeypatch.setattr(libvirt_vm.Guest, "from_doc", lambda doc: doc)
    monkeypatch.setattr(relocate_job, "BOOT_WAIT_S", 0)
    rt.host_runner = lambda host_id: Silent()
    with pytest.raises(JobError, match="did not answer after it was started again"):
        await guests.action(rt, "boot", {"workload": w.id})
