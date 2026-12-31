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
import functools
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from opstend.adapters.runner import Runner
from opstend.cluster.enrollment import ClusterCA
from opstend.core import inflight
from opstend.core.jobs import JobError
from opstend.i18n import tr
from opstend.libvirt_vm import parse_domifaddr
from opstend.logtext import one_line
from opstend.workloads.backends import Can, Traits, vm
from opstend.workloads.backends.podman import no_gateway
from opstend.workloads.backends.proxmox_vm import RuntimeFleet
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


log = logging.getLogger("opstend.guests")


async def containers_ready(runner: Runner, host_name: str) -> None:
    """The server passes a machine's cluster port on with a container of its own, so a
    plain KVM host gets Podman first, before anything of a machine exists."""
    from opstend.workloads import manager, prep_diagnostics

    run = functools.partial(
        runner.run, [manager.OPSTEND, "prepare-containers"], check=False, timeout=900
    )
    done = await manager._when_free(run, host_name)
    if done.code:
        raise JobError(prep_diagnostics.message(done.code, host_name))


class ServerFleet(RuntimeFleet):
    """`Fleet` for a machine behind libvirt's NAT: whichever node leads, the server that
    runs the machine does its first setup (`opstend libvirt-vm`), with the one-off key and
    the join token on standard input. Once the node has joined, the server passes its
    cluster port on to it (`guest_door`)."""

    def __init__(self, rt: Any, leaving: str = "") -> None:
        super().__init__(rt, command=COMMAND, leaving=leaving)
        self._server = self._name = ""

    async def on_server(
        self, server: str, request: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        if request.get("action") == "create":
            from opstend.workloads import guest_door

            if not guest_door.can(self.rt.store, server):
                name = str((self.rt.store.get("node", server) or {}).get("name") or server)
                raise JobError(tr("Update OpsTend on {host} first.", host=name))
            self._server, self._name = server, str(request.get("name") or "")
        return await super().on_server(server, request, timeout)

    async def _set_up(
        self, action: str, address: str, host_key: str, private: str, timeout: float, **more: Any
    ) -> None:
        request = {
            "action": action, "name": self._name, "address": address,
            "host_key_public": host_key, "setup_private": private, **more,
        }  # fmt: skip
        await self.on_server(self._server, request, timeout)

    async def first_boot(self, address: str, host_key: str, private: str) -> None:
        await self._set_up("first-boot", address, host_key, private, 900)

    async def cut_off(self, server: str, address: str, name: str) -> str:
        return ""  # the first start ran on the server itself, whichever node leads

    async def join(self, name: str, address: str, host_key: str, private: str) -> dict[str, Any]:
        from opstend.onboarding import linux
        from opstend.workloads import guest_door

        before = (self.rt.node_by_name(name) or {}).get("id")  # an earlier node's name
        token = await self.rt.join_token(job=inflight.job_id())
        try:
            await self._set_up(
                "install", address, host_key, private, 2000,
                join=token, labels=list(vm.NODE_LABELS),
            )  # fmt: skip
            # The fleet learns what runs there only once it can reach the machine: the
            # port comes first, then the wait for the host to report in.
            joined = await linux._wait_for_record(self.rt, name)
            await guest_door.open_new(self.rt, str(joined["id"]), self._server, address)
            node = await linux._wait_for_node(self.rt, name)
        except BaseException:
            await inflight.to_the_end(self._take_back(name, before, token))
            raise
        return {"node_id": node["id"], "host_id": node["host_id"]}

    async def _take_back(self, name: str, before: str | None, token: str) -> None:
        """A setup that broke off leaves no token that still works and no node behind."""
        done = {"op": "delete", "kind": "join_token", "id": ClusterCA.secret_hash(token)}
        with contextlib.suppress(Exception):  # it runs out by itself (30 minutes)
            await self.rt.write(done)
        node = self.rt.node_by_name(name)
        if node and node.get("id") != before:
            try:
                await self.rt.remove_node(str(node["id"]))
            except Exception as exc:
                log.warning("removing the node %s failed: %s", one_line(node["id"]), one_line(exc))

    async def drop_setup_login(self, address: str, host_key: str, private: str) -> None:
        await self._set_up("drop-login", address, host_key, private, 180)


class LibvirtVmBackend(vm.GuestBackend):
    """The Podman backend of the guest's node, plus the guest itself."""

    name: str = NAME
    traits: Traits = Traits(own_machine=True, behind_server=True, restarts_crashed=True)

    def why_not(self, what: Can, name: str) -> str:
        if what == Can.FIXED_ADDRESS:
            return tr(
                "A fixed address is not possible for this virtual machine: it is behind "
                "libvirt's network, where other computers would not reach it. Leave the address "
                "empty, or run {name} as a container.",
                name=name,
            )
        if what == Can.OWN_GATEWAY:
            return no_gateway()
        if what == Can.PUBLISH_UDP:
            return tr(
                "OpsTend cannot pass a UDP port on to a virtual machine on libvirt yet. To "
                "publish one, install {name} with Podman or in a virtual machine on Proxmox VE.",
                name=name,
            )
        return super().why_not(what, name)

    def __init__(
        self,
        fleet: vm.Fleet | None,
        runner_for: Callable[[str], Runner] | None,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        rt: Any = None,
    ) -> None:
        super().__init__(fleet)
        self._rt = rt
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
        mark: dict[str, str] | None = None,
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
                **(mark or {}),
                **({"job": job} if (job := inflight.job_id()) else {}),
            },
            find_address=find,
            log=log,
        )
        return Guest(
            server=server, name=done.name, domain=str(done.made.get("domain") or ""),
            mac=str(done.made.get("mac") or ""), address=done.address, node=done.node,
            host=done.host,
        )  # fmt: skip

    numbered = False  # a machine is known by its name
    command = COMMAND

    async def machines(self, w: Workload, host_id: str) -> list[vm.Machine]:
        """What the server of `host_id` has under the name of `w`'s machine."""
        from opstend.workloads import lost

        rt = self._rt
        server = next((n for n in rt.store.list("node") if n.get("host_id") == host_id), None)
        if server is None:
            raise vm.Unreachable(f"no node on {host_id}")
        request = {"action": "look", "name": vm.guest_name(w)}
        try:
            there = await self.fleet.on_server(str(server["id"]), request, 120)
        except Exception as exc:
            raise vm.Unreachable(str(exc)) from exc
        if not there.get("exists"):
            return []
        ours = bool(there.get("ours")) and (there.get("app"), there.get("fleet")) == (
            w.id, lost.fleet_id(rt),
        )  # fmt: skip
        return [
            vm.Machine(
                ref=str(there.get("mac") or ""), ours=ours,
                unfinished=bool(there.get("unfinished")), job=str(there.get("job") or ""),
                since=float(there.get("at") or 0), mac=str(there.get("mac") or ""),
                disks_gb=tuple(int(there[k]) for k in ("disk_gb", "data_gb") if there.get(k)),
            )
        ]  # fmt: skip

    async def stopped(self, w: Workload, host_id: str) -> list[int]:
        """None beside a new one: a name is there once, and a creation says it is taken."""
        return []

    def ref_of(self, guest: dict[str, Any]) -> str:
        return str(guest.get("mac") or "")

    async def remove_unfinished(self, w: Workload, server: str, ref: int | str) -> None:
        from opstend.workloads import lost

        request = {
            "action": "remove_unfinished", "name": vm.guest_name(w), "mac": str(ref),
            "app": w.id, "fleet": lost.fleet_id(self._rt),
        }  # fmt: skip
        await self.fleet.on_server(server, request, 1900)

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

    async def deprovision(self, guest: Guest, *, purge: bool) -> bool:
        """Without `purge` the guest is stopped and kept, with its data. With it, the node
        leaves the fleet and the guest and its disks are destroyed."""
        if not purge:
            await self.shutdown(guest)
            return not await self.autostart(guest, False)
        await self.fleet.remove_node(guest.node)
        request = {"action": "remove", "name": guest.name, "mac": guest.mac}
        await self.fleet.on_server(guest.server, request, 300)
        return False

    # --- power ---------------------------------------------------------------------

    async def state(self, guest: Guest) -> str:
        res = await self.runner_for(guest.server).run(
            ["virsh", "domstate", guest.domain], check=False
        )
        return res.stdout.strip() if res.code == 0 else "unknown"

    async def autostart(self, guest: Guest, start: bool) -> bool:
        """Whether the machine starts with its server. A server that cannot switch it (an
        older OpsTend) is left as it was."""
        if self.fleet is None:
            return False
        try:
            await self.fleet.on_server(
                guest.server, {"action": "autostart", "name": guest.name, "start": start}, 60
            )
        except Exception as exc:
            log.warning(
                "autostart of %s stays as it was: %s",
                one_line(getattr(guest, "name", "")),
                one_line(exc),
            )
            return False
        return True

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

    return LibvirtVmBackend(RuntimeFleet(rt, command=COMMAND), rt.runner_for, rt=rt)


__all__ = ["Guest", "LibvirtVmBackend", "backend", "not_offered", "parse_domifaddr"]
