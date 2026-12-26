"""Applications as VMs with libvirt/KVM on a Linux host (the "libvirt-vm" runtime).

The same shape as `proxmox_vm`: a guest of its own (Debian 13, pinned image, cloud-init),
the data on a second disk, a managed node without a vote, the application's containers
inside it through the Podman backend. A host without KVM offers containers only
(`not_offered`). The fixed root command that makes and removes the guest is
`opstend libvirt-vm` (`opstend.libvirt_vm`); power is `virsh`, which the agent allows.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from opstend.adapters.runner import Runner
from opstend.core.jobs import JobError
from opstend.i18n import tr
from opstend.libvirt_vm import parse_domifaddr
from opstend.workloads.backends import vm
from opstend.workloads.backends.proxmox_vm import remove_on_server
from opstend.workloads.models import Workload

NAME = "libvirt-vm"
COMMAND = "libvirt-vm"
ADDRESS_WAIT_S = 900.0
STOP_WAIT_S = 120.0


@dataclass(frozen=True)
class Guest:
    """The guest of one application."""

    server: str  # the node id of the host that runs it
    name: str
    domain: str
    mac: str
    address: str
    node: str
    host: str

    def doc(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_doc(cls, doc: dict[str, Any]) -> Guest:
        return cls(**{k: doc[k] for k in cls.__dataclass_fields__ if k in doc})


# The package that brings each missing tool, by package manager (`adapters.linux`).
PACKAGES = {
    "qemu-img": {"apt": "qemu-utils", "*": "qemu-img"},
    "seed-tool": {"apt": "genisoimage", "pacman": "libisoburn", "*": "xorriso"},
}


def not_offered(
    *, libvirt: bool, kvm: bool, missing: list[str] | None = None, manager: str = ""
) -> str:
    """Why a VM on this host is not offered, in plain words; "" when it is. A host without
    KVM offers containers only."""
    if not kvm:
        return tr("This machine has no KVM (hardware virtualisation), so it runs containers only.")
    if not libvirt:
        return tr("libvirt is not installed on this machine.")
    if packages := [
        PACKAGES[tool].get(manager) or PACKAGES[tool]["*"]
        for tool in missing or []
        if tool in PACKAGES
    ]:
        return tr(
            "Software for virtual machines is missing on this machine. Install first: {packages}.",
            packages=", ".join(packages),
        )
    return ""


class LibvirtVmBackend(vm.GuestBackend):
    """The Podman backend of the guest's node, plus the guest itself."""

    name: str = NAME

    def __init__(
        self,
        fleet: vm.Fleet | None,
        runner_for: Callable[[str], Runner] | None,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(fleet)
        self._runner_for, self._sleep, self._clock = runner_for, sleep, clock

    def runner_for(self, server: str) -> Runner:
        if self._runner_for is None:
            raise JobError(tr("This backend was made without access to the hosts."))
        return self._runner_for(server)

    def unavailable(self, w: Workload, host: Any, store: Any) -> str:
        facts = (host.get("facts") if isinstance(host, dict) else host.facts) or {}
        get = facts.get if isinstance(facts, dict) else lambda k: getattr(facts, k, None)
        tags = (host.get("tags") if isinstance(host, dict) else host.tags) or []
        return not_offered(
            libvirt=bool(get("libvirt")),
            kvm=bool(get("kvm")),
            missing=get("vm_missing"),
            manager=next((t[4:] for t in tags if t.startswith("pkg=")), ""),
        )

    async def provision(
        self,
        w: Workload,
        *,
        server: str,
        network: str = "default",
        size: vm.Size | None = None,
        log: Callable[[str], Awaitable[None] | None] | None = None,
    ) -> Guest:
        size = size or vm.size_for(w)
        name = vm.guest_name(w)

        async def find(made: dict[str, Any]) -> str:
            return await self.wait_address(server, name)

        done = await self.make_guest(
            w,
            server=server,
            request={
                "network": network,
                "memory_mb": size.memory_mb,
                "cores": size.cores,
                "disk_gb": size.disk_gb,
                "data_gb": size.data_gb,
            },
            find_address=find,
            log=log,
        )
        return Guest(
            server=server, name=done.name, domain=str(done.made.get("domain") or ""),
            mac=str(done.made.get("mac") or ""), address=done.address, node=done.node,
            host=done.host,
        )  # fmt: skip

    async def wait_address(self, server: str, name: str) -> str:
        deadline = self._clock() + ADDRESS_WAIT_S
        while True:
            with contextlib.suppress(Exception):  # the guest is not up yet: look again
                out = await self.fleet.on_server(server, {"action": "address", "name": name}, 60)
                if found := str(out.get("address") or ""):
                    return found
            if self._clock() > deadline:
                raise JobError(tr("The new VM reports no address."))
            await self._sleep(5)

    async def deprovision(self, guest: Guest, *, purge: bool) -> None:
        """Without `purge` the guest is stopped and kept, with its data. With it, the node
        leaves the fleet and the guest and its disks are destroyed."""
        if not purge:
            await self.shutdown(guest)
            return
        await self.fleet.remove_node(guest.node)
        request = {"action": "remove", "name": guest.name, "mac": guest.mac}
        await remove_on_server(self.fleet, guest.server, request)

    # --- power ---------------------------------------------------------------------

    async def state(self, guest: Guest) -> str:
        res = await self.runner_for(guest.server).run(
            ["virsh", "domstate", guest.domain], check=False
        )
        return res.stdout.strip() if res.code == 0 else "unknown"

    async def boot(self, guest: Guest) -> None:
        if await self.state(guest) != "running":
            await self.runner_for(guest.server).run(["virsh", "start", guest.domain])

    async def shutdown(self, guest: Guest) -> None:
        if await self.state(guest) != "running":
            return
        runner = self.runner_for(guest.server)
        await runner.run(["virsh", "shutdown", guest.domain])
        deadline = self._clock() + STOP_WAIT_S
        while await self.state(guest) != "shut off":
            if self._clock() > deadline:
                await runner.run(["virsh", "destroy", guest.domain])
                break
            await self._sleep(2)

    # --- the data ------------------------------------------------------------------

    async def backup(self, guest: Guest) -> str:
        """Copy both disks of the stopped guest; returns the backup's name."""
        out = await self.fleet.on_server(
            guest.server, {"action": "backup", "name": guest.name}, 1800
        )
        return str(out["backup"])

    async def restore(self, guest: Guest, backup: str) -> None:
        await self.shutdown(guest)
        await self.fleet.on_server(
            guest.server, {"action": "restore", "name": guest.name, "backup": backup}, 1800
        )
        await self.boot(guest)


def backend(context: dict[str, Any]) -> LibvirtVmBackend:
    """For the runtime registry. `context["rt"]` gives it the fleet and the hosts' runners."""
    rt = context.get("rt")
    if rt is None:
        return LibvirtVmBackend(None, None)
    from opstend.workloads.backends.proxmox_vm import RuntimeFleet

    return LibvirtVmBackend(RuntimeFleet(rt, command=COMMAND), rt.runner_for)


__all__ = ["Guest", "LibvirtVmBackend", "backend", "not_offered", "parse_domifaddr"]
