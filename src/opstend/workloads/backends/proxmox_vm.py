"""Applications as VMs on a Proxmox VE server (the "proxmox-vm" runtime).

An application of this runtime has a guest of its own: a Debian 13 VM made from the pinned
cloud image, with the application's data on a second disk, joined to the fleet as a
managed node without a vote (`vm.NODE_LABELS`). The application's containers then run
inside it through the Podman backend of that node, so this class *is* the Podman backend
for everything about the units, and adds what only a VM has: making the guest, its power,
its address, backing up and restoring it (the data disk is part of both), and removing it.

Proxmox is reached through its API (`PveApi`, `adapters.proxmox.ProxmoxAdapter`). The few
things the API cannot do for a token (importing the image into a VM, writing the
cloud-init snippet) are one fixed root command on a server that is a node
(`opstend guest-vm`, `proxmox.guest_vm`), as for the Directory's VM.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from opstend.adapters.proxmox import agent_addresses
from opstend.core import inflight
from opstend.core.jobs import JobError
from opstend.i18n import tr
from opstend.logtext import one_line
from opstend.workloads.backends import Traits, vm
from opstend.workloads.models import Workload

log = logging.getLogger("opstend.guests")

NAME = "proxmox-vm"
COMMAND = "guest-vm"
ADDRESS_WAIT_S = 900.0  # the guest agent comes with the first boot's package installation
SHUTDOWN_S = 120


class PveApi(Protocol):
    """The part of `ProxmoxAdapter` this backend uses."""

    async def get(self, path: str, **params: Any) -> Any: ...
    async def post(self, path: str, **data: Any) -> Any: ...
    async def put(self, path: str, **data: Any) -> Any: ...
    async def delete(self, path: str) -> Any: ...
    async def wait_task(self, node: str, upid: str) -> None: ...


@dataclass(frozen=True)
class Guest:
    """The guest of one application."""

    server: str  # the node id of the Proxmox VE server that made it
    pve_node: str  # its name in Proxmox
    vmid: int
    name: str
    mac: str
    address: str
    node: str  # its node in the fleet
    host: str  # its host in the fleet: where the application's units run
    storage: str = ""

    def doc(self) -> dict[str, Any]:
        return {
            "server": self.server, "pve_node": self.pve_node, "vmid": self.vmid,
            "name": self.name, "mac": self.mac, "address": self.address, "node": self.node,
            "host": self.host, "storage": self.storage,
        }  # fmt: skip

    @classmethod
    def from_doc(cls, doc: dict[str, Any]) -> Guest:
        return cls(**{k: doc[k] for k in cls.__dataclass_fields__ if k in doc})


# What the calls of this backend need (a node, `/vms` and the storages): making the VM and
# its disks, its settings and cloud-init, power, the guest agent, backups.
NEEDED = frozenset({
    "VM.Allocate", "VM.Audit", "VM.Config.CDROM", "VM.Config.CPU", "VM.Config.Cloudinit",
    "VM.Config.Disk", "VM.Config.HWType", "VM.Config.Memory", "VM.Config.Network",
    "VM.Config.Options", "VM.PowerMgmt", "VM.Backup", "VM.GuestAgent.Audit",
    "Datastore.AllocateSpace", "Datastore.Audit", "Sys.Audit",
})  # fmt: skip


def lacking_text(lacking: Any) -> str:
    """The plain reason when `lacking` (privileges OpsTend's role lacks) includes some this
    backend needs; "" when none."""
    short = sorted(NEEDED & {str(p) for p in lacking or ()})
    if not short:
        return ""
    return tr(
        "OpsTend's Proxmox VE role lacks {privileges}. Update the role first.",
        privileges=", ".join(short),
    )


def not_offered(*, is_proxmox: bool, has_api: bool, can_write: bool) -> str:
    """Why a VM on this Proxmox VE server is not offered, in plain words; "" when it is."""
    if not is_proxmox:
        return tr("This machine is not a Proxmox VE server.")
    if not has_api:
        return tr("OpsTend has no access to the Proxmox VE API of this server yet.")
    if not can_write:
        return tr("OpsTend's Proxmox VE role is too small to make VMs. Update it first.")
    return ""


def address_of(interfaces: Any, mac: str) -> str:
    """The IPv4 address (without prefix) a guest agent reports for the card with this MAC."""
    for ip in agent_addresses(interfaces).get(mac.lower(), []):
        address = ipaddress.ip_interface(ip).ip
        if not address.is_link_local:
            return str(address)
    return ""


def address_text(why: str, address: str, checked: dict[str, Any]) -> str:
    """What the server's check of a fixed address refused, for a person."""
    if why == "no_gateway":
        return tr("This server has no gateway the virtual machine could use. Name one.")
    if why == "gateway":
        return tr(
            "The gateway {gateway} is not in the network of the address {address}. This "
            "server has {own}: take a free address like it.",
            gateway=checked.get("gateway", ""),
            address=address,
            own=checked.get("own", ""),
        )
    return tr(
        "The address {address} is already in use. Choose a free one and install again.",
        address=address,
    )


# The tag OpsTend gives its VMs (`proxmox.guest_vm.TAG`) and their two disks.
TAG = "opstend-vm"
DISKS = ("scsi0", "scsi1")
CARD = r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}"  # in the settings of its network card


def job_line(job_id: str) -> str:
    """The line in a VM's notes that says which job made it (`proxmox.guest_vm`)."""
    return f"Job: {job_id}"


def _is_for(described: str, app: str, fleet: str) -> bool:
    """Whether the description names no other application and no other fleet. A machine of an
    older version names neither."""
    said = [p.strip().partition(" ") for p in described.split(";")[1:]]
    wanted = {"application": app, "fleet": fleet}
    return all(value == wanted[word] for word, _, value in said if wanted.get(word))


class ProxmoxVmBackend(vm.GuestBackend):
    """The Podman backend of the guest's node, plus the guest itself."""

    name: str = NAME
    command = COMMAND
    traits: Traits = Traits(own_machine=True, restarts_crashed=True, replaces_unfinished=True)

    def __init__(
        self,
        api: PveApi | None,
        fleet: vm.Fleet | None,
        *,
        rt: Any = None,
        fleet_id: str = "",
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(fleet)
        self._api, self.rt, self._sleep, self._clock = api, rt, sleep, clock
        self.fleet_id = fleet_id  # what the machines of this fleet say they belong to

    @property
    def api(self) -> PveApi:
        if self._api is None:
            raise JobError(tr("This backend was made without access to Proxmox VE."))
        return self._api

    def unavailable(self, w: Workload, host: Any, store: Any) -> str:
        facts = (host.get("facts") if isinstance(host, dict) else host.facts) or {}
        found = facts.get("proxmox") if isinstance(facts, dict) else getattr(facts, "proxmox", None)
        host_id = str(host["id"] if isinstance(host, dict) else host.id)
        adapter = self.rt.proxmox_adapter_for(host_id) if self.rt is not None else None
        from opstend.proxmox import on_node

        lacking = on_node.lacking(store, host) if store is not None else []
        reason = not_offered(is_proxmox=bool(found), has_api=adapter is not None, can_write=True)
        return reason or lacking_text(lacking)

    # --- the guest -----------------------------------------------------------------

    def makes(self, w: Workload, host: str) -> list[str]:
        return [
            tr(
                "A virtual machine of its own is made for {name} on {host}.",
                name=w.name,
                host=host,
            )
        ]

    async def provision(
        self,
        w: Workload,
        *,
        server: str,
        pve_node: str,
        bridge: str,
        size: vm.Size | None = None,
        storage: str = "",
        address: str = "",
        gateway: str = "",
        nameservers: list[str] | None = None,
        id_range: tuple[int, int] = (0, 0),
        log: Callable[[str], Awaitable[None] | None] | None = None,
        replaces: int = 0,
        mark: dict[str, str] | None = None,
        moving: bool = False,
    ) -> Guest:
        """Make the guest, wait for its address, join it to the fleet. `moving`: for an
        application that goes on running where it is until then."""
        size = size or vm.size_for(w)

        async def find(made: dict[str, Any]) -> str:
            mac = str(made.get("mac") or "")
            return await self.wait_address(pve_node, int(made["vmid"]), mac, moving=moving)

        if replaces:  # before the address is looked at: the left-over VM may hold it
            await self.remove_unfinished(w, server, replaces)
            self._note("workload.vm_delete", w, replaces)
        if address:  # before anything is made
            request = {"action": "check_address", "bridge": bridge, "address": address,
                       "gateway": gateway}  # fmt: skip
            checked = await self.fleet.on_server(server, request, 60)
            if why := checked.get("refused"):
                raise JobError(address_text(str(why), address, checked))
            gateway = str(checked.get("gateway") or gateway)

        done = await self.make_guest(
            w,
            server=server,
            request={
                "bridge": bridge, "address": address, "gateway": gateway,
                "nameservers": nameservers or [], "storage": storage,
                "memory_mb": size.memory_mb, "cores": size.cores, "disk_gb": size.disk_gb,
                "data_gb": size.data_gb, "id_from": id_range[0], "id_to": id_range[1],
                **(mark or {}),
                **({"job": job} if (job := inflight.job_id()) else {}),
            },
            address=address,
            find_address=find,
            log=log,
        )  # fmt: skip
        self._note("workload.vm_create", w, int(done.made["vmid"]))
        return Guest(
            server=server, pve_node=pve_node, vmid=int(done.made["vmid"]), name=done.name,
            mac=str(done.made.get("mac") or ""), address=done.address, node=done.node,
            host=done.host, storage=str(done.made.get("storage") or storage),
        )  # fmt: skip

    def _note(self, action: str, w: Workload, vmid: int) -> None:
        """The log names a VM that is deleted and one that is made each by itself: the
        new one may well get the number of the old one."""
        if audit := getattr(self.rt, "audit", None):
            audit.record("opstend", action, f"workload/{w.id}", detail={"vmid": vmid})

    numbered = True  # a person knows such a machine by its number

    async def machines(self, w: Workload, host_id: str) -> list[vm.Machine]:
        """What the server of `host_id` has under the name of `w`'s machine."""
        from opstend.workloads import guests

        adapter = self.rt.proxmox_adapter_for(host_id)
        if adapter is None:
            raise vm.Unreachable(f"no Proxmox API for {host_id}")
        name, found = vm.guest_name(w), []
        try:
            node = guests.proxmox_place(self.rt, host_id)["pve_node"]
            for r in await adapter.get("/cluster/resources?type=vm"):
                if r.get("name") != name:
                    continue
                vmid, ours = int(r["vmid"]), TAG in str(r.get("tags") or "").split(";")
                config: dict[str, Any] = {}
                if ours:
                    where = f"/nodes/{r.get('node')}/qemu/{vmid}/config"
                    config = await adapter.get(where) or {}
                made = re.search(r"ctime=(\d+)", str(config.get("meta") or ""))
                card = re.search(CARD, str(config.get("net0")))
                sizes = (re.search(r"size=(\d+)G", str(config.get(d) or "")) for d in DISKS)
                notes = str(config.get("description") or "").splitlines()
                # Made by another fleet, or for another application: not one of `w`.
                ours = ours and _is_for(notes[0] if notes else "", w.id, self.fleet_id)
                start = job_line("")
                job = next((n[len(start) :] for n in notes if n.startswith(start)), "")
                found.append(
                    vm.Machine(
                        ref=vmid, here=r.get("node") in (node, None), ours=ours,
                        unfinished=bool(config.get("cicustom")), job=job,
                        since=float(made.group(1)) if made else 0.0,
                        disks_gb=tuple(int(s.group(1)) for s in sizes if s),
                        mac=card.group(0).lower() if card else "",
                    )
                )  # fmt: skip
        except Exception as exc:
            raise vm.Unreachable(str(exc)) from exc
        return found

    async def stopped(self, w: Workload, host_id: str) -> list[int]:
        """The stopped VMs that already carry the name a new one of `w` gets. They may hold
        data (a removal or a move kept them, or a job ended late), so they stay."""
        adapter = self.rt.proxmox_adapter_for(host_id)
        if adapter is None:
            return []
        try:
            found = await adapter.get("/cluster/resources?type=vm")
            name = vm.guest_name(w)
            return sorted(
                int(r["vmid"])
                for r in found
                if r.get("name") == name
                and r.get("status") == "stopped"
                and TAG in str(r.get("tags") or "").split(";")
            )
        except Exception as exc:
            log.info("asking for the machines of %s failed: %s", one_line(w.id), one_line(exc))
            return []

    def ref_of(self, guest: dict[str, Any]) -> str:
        return str(guest.get("vmid") or "")

    async def remove_unfinished(self, w: Workload, server: str, ref: int | str) -> None:
        request = {
            "action": "remove_unfinished", "vmid": int(ref), "name": vm.guest_name(w),
            "app": w.id, "fleet": self.fleet_id,
        }  # fmt: skip
        await self.fleet.on_server(server, request, 1900)  # it may wait for a creation

    async def wait_address(
        self, pve_node: str, vmid: int, mac: str, *, moving: bool = False
    ) -> str:
        """The guest's address, once its guest agent reports one (#379: from the agent,
        not from a guess). The job's page says what is waited for, and after a while what
        the common reasons for no address are."""
        started = self._clock()
        deadline, slow = started + ADDRESS_WAIT_S, started + vm.NOTICE_S
        await inflight.tell(
            tr(
                "The virtual machine is starting. OpsTend waits for its address; on its "
                "first start it installs its packages, which takes some minutes."
            )
        )
        while True:
            with contextlib.suppress(Exception):  # the agent is not up yet: look again
                data = await self.api.get(
                    f"/nodes/{pve_node}/qemu/{vmid}/agent/network-get-interfaces"
                )
                if found := address_of((data or {}).get("result"), mac):
                    return found
            if self._clock() > deadline:
                if moving:
                    raise JobError(
                        tr(
                            "The new VM reported no address and is removed again. The "
                            "application stays in its old place. Common reasons: nobody hands "
                            "out addresses in this network (DHCP), or the VM cannot reach the "
                            "package sources. Check that, then start the move again."
                        )
                    )
                raise JobError(
                    tr(
                        "The new VM reported no address. Common reasons: nobody hands out "
                        "addresses in this network (DHCP), or the VM cannot reach the package "
                        "sources. Give a fixed address or check the network, then install again."
                    )
                )
            if self._clock() > slow:
                slow = float("inf")
                await inflight.tell(
                    tr(
                        "The VM has no address yet. Common reasons: nobody hands out addresses "
                        "in this network (DHCP), or the VM cannot reach the package sources. "
                        "You can cancel; the application stays in its old place."
                    )
                    if moving
                    else tr(
                        "The VM has no address yet. Common reasons: nobody hands out addresses "
                        "in this network (DHCP), or the VM cannot reach the package sources. "
                        "You can cancel and give a fixed address."
                    )
                )
            await self._sleep(5)

    async def deprovision(self, guest: Guest, *, purge: bool) -> bool:
        """Without `purge` the VM is stopped and kept, with its data. With it, the node
        leaves the fleet and the VM and both disks are destroyed. The server stops it for
        that itself, so a VM that does not answer goes too."""
        if not purge:
            try:
                if await self._is_another(guest):
                    return False  # its own is gone, and nothing of that can run or start
                await self.shutdown(guest)
                state = await self.state(guest)
            except Exception as exc:
                if await self._is_gone(exc, guest):
                    return False  # nothing of it can run or start
                raise
            if state != "stopped":
                raise JobError(
                    tr(
                        "The virtual machine {name} is not seen to be off after it was told "
                        "to shut down.",
                        name=guest.name,
                    )
                )
            return not await self.autostart(guest, False)
        await self.fleet.remove_node(guest.node)
        request = {"action": "remove", "vmid": guest.vmid, "name": guest.name, "mac": guest.mac}
        await self.fleet.on_server(guest.server, request, 300)
        return False

    async def _is_another(self, guest: Guest) -> bool:
        """Whether the number was given to another machine since: that one is left alone."""
        config = await self.api.get(f"{self._path(guest)}/config")
        card = re.search(CARD, str((config or {}).get("net0") or ""))
        return bool(guest.mac and card) and card.group(0).lower() != guest.mac.lower()  # type: ignore[union-attr]

    async def _is_gone(self, exc: Exception, guest: Guest) -> bool:
        """Whether the machine is nowhere any more: the server has no such number and
        neither has the cluster. A server says the same of a machine that only moved to
        another one, where it may well run."""
        said = str(exc)
        if f"/{guest.vmid}.conf" not in said or "does not exist" not in said:
            return False
        try:
            found = await self.api.get("/cluster/resources?type=vm")
            return all(int(r["vmid"]) != guest.vmid for r in found)
        except Exception as why:
            log.warning("whether VM %s moved cannot be asked: %s", guest.vmid, one_line(why))
            return False

    # --- power ---------------------------------------------------------------------

    def _path(self, guest: Guest) -> str:
        return f"/nodes/{guest.pve_node}/qemu/{guest.vmid}"

    async def state(self, guest: Guest) -> str:
        current = await self.api.get(f"{self._path(guest)}/status/current")
        return str((current or {}).get("status") or "unknown")

    async def autostart(self, guest: Guest, start: bool) -> bool:
        """Whether the VM starts with its server (Proxmox VE's "start at boot")."""
        try:
            await self.api.put(f"{self._path(guest)}/config", onboot=int(start))
        except Exception as exc:
            log.warning(
                "onboot of VM %s stays as it was: %s",
                one_line(getattr(guest, "vmid", "")),
                one_line(exc),
            )
            return False
        return True

    async def boot(self, guest: Guest) -> None:
        if await self.state(guest) != "running":
            await self.api.wait_task(
                guest.pve_node, await self.api.post(f"{self._path(guest)}/status/start")
            )

    async def shutdown(self, guest: Guest) -> None:
        if await self.state(guest) == "running":
            upid = await self.api.post(
                f"{self._path(guest)}/status/shutdown", timeout=SHUTDOWN_S, forceStop=1
            )
            await self.api.wait_task(guest.pve_node, upid)

    # --- the data ------------------------------------------------------------------

    async def backup(self, guest: Guest, storage: str) -> str:
        """A Proxmox backup of the whole guest, which holds the data disk. Returns its
        volume id."""
        started = int(time.time()) - 1
        upid = await self.api.post(
            f"/nodes/{guest.pve_node}/vzdump", vmid=guest.vmid, storage=storage,
            mode="snapshot", compress="zstd",
        )  # fmt: skip
        await self.api.wait_task(guest.pve_node, upid)
        found = await self.api.get(
            f"/nodes/{guest.pve_node}/storage/{storage}/content", vmid=guest.vmid,
            content="backup",
        )  # fmt: skip
        fresh = [c for c in found or [] if int(c.get("ctime") or 0) >= started]
        if not fresh:
            raise JobError(tr("The backup of the VM was made, but it cannot be found."))
        return str(max(fresh, key=lambda c: int(c.get("ctime") or 0))["volid"])

    async def restore(self, guest: Guest, volid: str) -> None:
        """Put a backup back over the guest (stopped first), both disks, and start it."""
        await self.shutdown(guest)
        upid = await self.api.post(
            f"/nodes/{guest.pve_node}/qemu", vmid=guest.vmid, archive=volid, force=1
        )
        await self.api.wait_task(guest.pve_node, upid)
        await self.boot(guest)


# What names a machine by more than its number. A server that does not know the action, or
# one of the fields, refuses the request before it does anything.
IDENTIFIED = ("look", "remove", "remove_unfinished")


class TooOld(JobError):
    """A server's OpsTend does not know how to make sure which machine is meant. It is not
    asked for less then: it would go by the number alone."""


REACH_S = 20.0  # one try of the server to connect to the new machine


async def _answers(address: str, port: int) -> bool:
    """Whether a try to connect from this node gets to the machine; a refusal does too."""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(address, port), 5)
    except ConnectionRefusedError:
        return True
    except (OSError, TimeoutError):
        return False
    writer.close()
    return True


class RuntimeFleet:
    """`Fleet` on the running OpsTend node: the fixed command on the server, the SSH join
    and the node's removal, as the Directory's VM does them."""

    def __init__(
        self,
        rt: Any,
        job_id: str = "",
        title: str = "",
        command: str = COMMAND,
        leaving: str = "",
    ) -> None:
        self.rt, self.job_id, self.title, self.command = rt, job_id, title, command
        self.leaving = leaving  # the application being removed with its machine

    async def on_server(
        self, server: str, request: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        from opstend import directory_vm

        try:
            return await directory_vm.on_server(self.rt, server, request, timeout, self.command)
        except JobError as exc:
            if request["action"] in IDENTIFIED and "invalid request: " in str(exc):
                node = self.rt.store.get("node", server) or {}
                raise TooOld(
                    tr(
                        "Update OpsTend on {server} first, then try again: its version cannot "
                        "make sure which virtual machine is meant.",
                        server=str(node.get("name") or server),
                    )
                ) from exc
            # An OpsTend there that does not know the job yet refuses the whole request
            # before it does anything: ask again without it.
            if "job" not in request or "invalid request: job" not in str(exc):
                raise
        request = {k: v for k, v in request.items() if k != "job"}
        return await directory_vm.on_server(self.rt, server, request, timeout, self.command)

    async def first_boot(self, address: str, host_key: str, private: str) -> None:
        from opstend import directory_vm

        await directory_vm.first_boot(address, host_key, private)

    async def cut_off(self, server: str, address: str, name: str) -> str:
        """Said only of what was seen: this node's own try to connect goes nowhere, and
        the server's opens. A server that cannot be asked raises."""
        from opstend import directory_vm

        leader = self.rt.config.node.id
        if server == leader or await _answers(address, 22):
            return ""
        wanted = {"targets": [{"address": address, "port": 22}]}
        there = await directory_vm.on_server(self.rt, server, wanted, REACH_S, "reach-probe")
        key = f"{address}:22"  # `reach.answer`: why none opened, "" where one did
        if there.get(key) != "":
            return ""
        return tr(
            "{leader} cannot reach the virtual machine of {name}: only {server}, the server it "
            "runs on, does. Give {leader} a way into the machine's network, then try again.",
            leader=str((self.rt.store.get("node", leader) or {}).get("name") or leader),
            name=name,
            server=str((self.rt.store.get("node", server) or {}).get("name") or server),
        )

    async def join(self, name: str, address: str, host_key: str, private: str) -> dict[str, Any]:
        from opstend.onboarding import linux
        from opstend.onboarding.tasks import Progress, Task

        request = linux.LinuxRequest(
            address=address, host_key=host_key, user=vm.SETUP_USER, private_key=private,
            name=name, labels=vm.NODE_LABELS, job=inflight.job_id(),
        )  # fmt: skip
        progress = Progress(
            Task(id=self.job_id, kind="linux", title=self.title), lambda _task: None
        )
        return dict(await self.rt.host_changes.run_install(request, progress))

    async def drop_setup_login(self, address: str, host_key: str, private: str) -> None:
        from opstend import directory_vm

        await directory_vm.drop_setup_login(address, host_key, private)

    async def remove_node(self, node_id: str) -> None:
        if self.rt.store.get("node", node_id) is None:
            return  # an earlier job got this far
        if self.leaving:
            await self.rt.remove_node(node_id, leaving=self.leaving)
        else:
            await self.rt.remove_node(node_id)


def backend(context: dict[str, Any]) -> ProxmoxVmBackend:
    """For the runtime registry. `context["rt"]` (the running `Runtime`) gives it the
    Proxmox API of a host and the fleet; without it the backend can still run the units of
    a guest that exists (they are Podman's) but offers no new VM."""
    rt, fleet_id = context.get("rt"), str(context.get("fleet_id") or "")
    fleet = RuntimeFleet(rt) if rt is not None else None
    return ProxmoxVmBackend(None, fleet, rt=rt, fleet_id=fleet_id)
