"""The guest of an application that has a machine of its own (`backends.Traits`).

Installing such an application first makes the guest (`make`): a VM on the host the person
chose, joined to the fleet as a managed node without a vote. The application then goes to
that node and is deployed there like any other, through the Podman backend. The guest's
description is kept on the application (`Workload.guest`), so that removing the
application can take the guest away as well (`unmake`, with the data when purging).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, TypedDict
from urllib.parse import urlencode

from opstend.cluster import follow
from opstend.core import inflight
from opstend.core.jobs import JobError, Untouched
from opstend.i18n import tr
from opstend.proxmox import on_node
from opstend.workloads import lost
from opstend.workloads.backends import known, libvirt_vm, proxmox_vm, vm
from opstend.workloads.models import Workload

log = logging.getLogger("opstend.guests")

if TYPE_CHECKING:
    from opstend.runtime import Runtime

JOIN_WAIT_S = 180.0


def _server_node(rt: Runtime, host_id: str) -> str:
    for node in rt.store.list("node"):
        if node.get("host_id") == host_id:
            return str(node["id"])
    raise JobError(tr("{node} is not a node OpsTend manages.", node=host_id))


def _bridge(rt: Runtime, host_id: str) -> str:
    """The bridge of the host's own network: one that has an address, `vmbr0` first."""
    found = [b for b in rt.store.list("bridge") if b.get("host_id") == host_id and b.get("address")]
    found.sort(key=lambda b: b.get("name") != "vmbr0")
    if not found:
        raise JobError(tr("This server has no bridge to put the VM on."))
    return str(found[0]["name"])


def refuse_unknown(w: Workload, guest: dict[str, Any] | None = None) -> None:
    """Of what a newer version made, this one cannot tell what the machine is, so it neither
    starts, stops nor deletes it."""
    for runtime in (w.runtime, str((guest or {}).get("kind") or "")):
        if not known(runtime):
            raise Untouched(
                tr(
                    "Nothing was changed: {name} runs in “{runtime}”, which this version of "
                    "OpsTend does not know. Update OpsTend on every node, then try again.",
                    name=w.name,
                    runtime=runtime,
                )
            )


def backend_of(rt: Runtime, w: Workload) -> Any:
    """The backend of the application's kind of virtual machine."""
    refuse_unknown(w)
    build = proxmox_vm.backend if w.runtime == "proxmox-vm" else libvirt_vm.backend
    return build({"rt": rt, "fleet_id": lost.fleet_id(rt)})


def size_of(w: Workload) -> vm.Size:
    return vm.size_for(w)


async def _machine_ready(rt: Runtime, host_id: str) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + JOIN_WAIT_S
    # Its machine is recorded a little after its agent answers, and moving needs both.
    while host_id not in rt.machines or rt.store.get("host", host_id) is None:
        if loop.time() > deadline:
            raise JobError(tr("The new VM joined, but OpsTend cannot reach its agent yet."))
        await asyncio.sleep(2)


async def check_role(adapter: Any) -> None:
    """Refuse, with the privileges named, when OpsTend's role cannot do what making a VM
    needs (read from the Proxmox API for the whole `/vms` tree)."""
    try:
        got = await adapter.get("/access/permissions?" + urlencode({"path": "/vms"}))
    except Exception:  # not readable: the first call that needs a privilege says so
        return
    have = got.get("/vms") if isinstance(got, dict) else None
    if not isinstance(have, dict):
        return
    if reason := proxmox_vm.lacking_text(proxmox_vm.NEEDED - {k for k, v in have.items() if v}):
        raise JobError(reason)


class Place(TypedDict):
    pve_node: str


def proxmox_place(rt: Runtime, host_id: str) -> Place:
    """`pve_node`: the Proxmox node of the server on `host_id`, by the name its API knows.
    The Linux host itself may be the node."""
    host = rt.store.get("host", host_id) or {}
    own = on_node.node_of(rt.store, host_id)
    return Place(pve_node=str(host.get("name") or "") if own is None else own[1])


async def make(
    rt: Runtime,
    w: Workload,
    host_id: str,
    log: Any = None,
    *,
    static: bool = False,
    replaces: int = 0,
) -> dict[str, Any]:
    """Make the guest of `w` on `host_id`; returns `{"host": <guest's host>, "guest": doc}`.
    With `static` (a first installation) the machine gets the application's fixed address
    as its own; a move keeps passing it on as an additional one. `replaces`: the number of
    an unfinished VM of this application that the server removes first."""
    refuse_unknown(w)
    server = _server_node(rt, host_id)
    mark = lost.mark_for(rt, server, w.id)
    guest: proxmox_vm.Guest | libvirt_vm.Guest
    try:
        if w.runtime == "proxmox-vm":
            adapter = rt.proxmox_adapter_for(host_id)
            if adapter is None:
                raise JobError(
                    tr("OpsTend has no access to the Proxmox VE API of this server yet.")
                )
            await check_role(adapter)
            pve = proxmox_vm.ProxmoxVmBackend(
                adapter, proxmox_vm.RuntimeFleet(rt), rt=rt, fleet_id=lost.fleet_id(rt)
            )
            guest = await pve.provision(
                w,
                server=server,
                **proxmox_place(rt, host_id),
                bridge=_bridge(rt, host_id),
                address=(w.address or "") if static else "",
                gateway=w.gateway if static else "",
                replaces=replaces,
                log=log,
                mark=mark,
                moving=not static,
            )
        else:
            name = str((rt.store.get("node", server) or {}).get("name") or server)
            await libvirt_vm.containers_ready(rt.runner_for(server), name)
            lv = libvirt_vm.LibvirtVmBackend(libvirt_vm.ServerFleet(rt), rt.runner_for, rt=rt)
            guest = await lv.provision(w, server=server, log=log, mark=mark)
    except BaseException as exc:
        if left := getattr(exc, "left", None):
            it = _begun(rt, w, host_id, left.get("vmid") or 0, str(left.get("mac") or ""))
            exc.left_guest = it  # type: ignore[attr-defined]
        raise
    try:
        await _machine_ready(rt, guest.host)
    except BaseException as exc:
        try:
            await inflight.to_the_end(unmake(rt, w, {**guest.doc(), "kind": w.runtime}, purge=True))
        except Exception as inner:
            log.warning("removing the guest of %s failed: %s", w.id, inner)
            exc.left_behind = True  # type: ignore[attr-defined]
            exc.left_guest = {**guest.doc(), "kind": w.runtime}  # type: ignore[attr-defined]
        raise
    await inflight.tell("")
    return {"host": guest.host, "guest": {**guest.doc(), "kind": w.runtime}}


async def begun_by(rt: Runtime, w: Workload, host_id: str, job: str) -> dict[str, Any] | None:
    """The machine `job` made for `w` on this server and never handed over: its record, as
    `make` would have returned it. None: there is none, or it is not certain which."""
    from opstend.workloads import declined

    if not job:
        return None
    found = await declined.machines(rt, w.model_dump(mode="json"), host_id) or []
    its = [m for m in found if m.ours and m.here and m.job == job]
    if len(its) != 1 or not its[0].mac:
        return None
    return _begun(rt, w, host_id, its[0].ref, its[0].mac)


def _begun(rt: Runtime, w: Workload, host_id: str, ref: int | str, mac: str) -> dict[str, Any]:
    """The record of a machine that was made for `w` and never handed over."""
    name = vm.guest_name(w)
    guest = {
        "server": _server_node(rt, host_id), "name": name, "mac": mac, "address": "",
        "node": f"node-{name}", "host": f"linux:{name}", "kind": w.runtime,
    }  # fmt: skip
    if not backend_of(rt, w).numbered:
        return {**guest, "domain": name}
    place = proxmox_place(rt, host_id)
    return {**guest, "vmid": int(ref), "pve_node": place["pve_node"], "storage": ""}


def server_host(rt: Runtime, guest: dict[str, Any]) -> str:
    """The host of the server that made this guest."""
    node = rt.store.get("node", str(guest.get("server") or "")) or {}
    return str(node.get("host_id") or "")


def also_on(rt: Runtime, w: Workload, guest: dict[str, Any]) -> list[str]:
    """The names of other applications whose record names the same machine. A removed
    sandbox of `w` itself does not count: nothing of it runs there."""
    host = guest.get("host")
    return sorted(
        str(x.get("name") or x["id"])
        for x in rt.store.list("workload")
        if x["id"] != w.id
        and host
        and (x.get("guest") or {}).get("host") == host
        and not (x.get("sandbox_of") == w.id and x.get("state") == "removed")
    )


async def unmake(
    rt: Runtime,
    w: Workload,
    guest: dict[str, Any],
    *,
    purge: bool,
    leaving: bool = False,
    still_starts: list[str] | None = None,
) -> list[str]:
    """Stop the guest of `w`; with `purge`, take it and its data away and let its node go.
    A machine another application's record names too is neither stopped nor deleted:
    returns those applications' names (none when it was done). With `leaving`,
    `w` is being removed and does not keep the machine's node in the fleet; every other
    caller is refused while `w` is recorded on it."""
    refuse_unknown(w, guest)
    if others := also_on(rt, w, guest):
        return others
    if purge:  # before its node leaves the fleet
        from opstend.workloads import removal

        await removal.on_its_server(rt, w, guest)
    if guest.get("kind") == "proxmox-vm" or w.runtime == "proxmox-vm":
        # Deleting goes through the server itself, so it needs no API access.
        adapter = None if purge else _any_adapter(rt, guest)
        fleet = proxmox_vm.RuntimeFleet(rt, leaving=w.id if leaving else "")
        pve = proxmox_vm.ProxmoxVmBackend(adapter, fleet, rt=rt)
        on = await pve.deprovision(proxmox_vm.Guest.from_doc(guest), purge=purge)
    else:
        lv = libvirt_vm.LibvirtVmBackend(
            proxmox_vm.RuntimeFleet(
                rt, command=libvirt_vm.COMMAND, leaving=w.id if leaving else ""
            ),
            rt.runner_for,
        )
        on = await lv.deprovision(libvirt_vm.Guest.from_doc(guest), purge=purge)
    if on and still_starts is not None:
        still_starts.append(w.id)
    return []


def _any_adapter(rt: Runtime, guest: dict[str, Any]) -> Any:
    """The Proxmox API of the server that holds the guest (by its node)."""
    node = rt.store.get("node", str(guest.get("server") or "")) or {}
    adapter = rt.proxmox_adapter_for(str(node.get("host_id") or ""))
    if adapter is None:
        raise JobError(tr("OpsTend has no access to the Proxmox VE API of this server yet."))
    return adapter


async def discard_machine(rt: Runtime, w: Workload, ref: int | str) -> None:
    """Delete the VM a failed installation left unfinished and discard its draft. The
    server looks at the VM once more, under the lock its creation holds (#966)."""
    from opstend.workloads import declined

    doc = rt.store.get("workload", w.id)
    if not declined.never_started(doc) or w.guest:
        raise JobError(
            tr("{name} was installed in the meantime. Nothing was deleted.", name=w.name)
        )
    server = _server_node(rt, str(w.host_id))
    backend = backend_of(rt, w)
    try:
        await backend.remove_unfinished(w, server, ref)
    except JobError as exc:
        if "is not an unfinished VM" not in str(exc):
            raise
        raise JobError(
            tr(
                "Virtual machine {vmid} is not an unfinished one of {name} any more, so "
                "nothing was deleted. Look at it on the server.",
                vmid=ref if backend.numbered else vm.guest_name(w),
                name=w.name,
            )
        ) from exc
    rt.audit.record("opstend", "workload.vm_delete", f"workload/{w.id}", detail={"vmid": ref})
    await declined.discard(rt, w.id)


async def action(rt: Runtime, op: str, params: dict[str, Any]) -> dict[str, Any]:
    if op == "follow":
        await follow.apply(rt, params, params["by"])
        return {}
    if op == "port":  # about a node, not an application: its server's firewall is opened
        from opstend.workloads import guest_door

        await guest_door.reconcile(rt, approved=frozenset({params["node"]}))
        return {"state": guest_door.state(rt.store, params["node"], rt.raft.leader_id or "")}
    doc = rt.store.get("workload", params["workload"])
    if doc is None:
        raise JobError(tr("There is no application {id}.", id=params["workload"]))
    w = Workload.model_validate(params.get("definition") or doc)
    if op in ("make", "boot", "unmake", "discard_machine", "removal", "drop_old"):
        refuse_unknown(w, w.guest)
    if op == "forward":  # the host passes its ports on to the machine as they are now
        from opstend.workloads import guest_reach

        await guest_reach.reach(rt, w, backend_ready=not params.get("later"))
        return {"guest": w.guest}
    if op == "discard_machine":
        await discard_machine(rt, w, params["vmid"])
        return {}
    if op == "begun":
        return {"guest": await begun_by(rt, w, str(params["host"]), str(params["job"]))}
    if op == "make":
        return await make(
            rt, w, str(params["host"]), static=bool(params.get("static")),
            replaces=int(params.get("replaces") or 0),
        )  # fmt: skip
    if op == "boot":
        if w.guest:
            if w.sandbox_of and (others := also_on(rt, w, w.guest)):
                raise JobError(
                    tr(
                        "Nothing was started: this sandbox points at the virtual machine of "
                        "{names}. Remove the sandbox and start a new one.",
                        names=", ".join(others),
                    )
                )
            if w.runtime == "proxmox-vm":
                pve = proxmox_vm.ProxmoxVmBackend(_any_adapter(rt, w.guest), None, rt=rt)
                await pve.autostart(proxmox_vm.Guest.from_doc(w.guest), True)
                await pve.boot(proxmox_vm.Guest.from_doc(w.guest))
            else:
                fleet = proxmox_vm.RuntimeFleet(rt, command=libvirt_vm.COMMAND)
                lv = libvirt_vm.LibvirtVmBackend(fleet, rt.runner_for)
                await lv.autostart(libvirt_vm.Guest.from_doc(w.guest), True)
                await lv.boot(libvirt_vm.Guest.from_doc(w.guest))
            await _machine_ready(rt, str(w.guest["host"]))
            # Its record is there from before: what follows needs its agent to answer.
            from opstend.workloads import relocate_job

            if runner := rt.host_runner(str(w.guest["host"])):
                # For relocate_job.BOOT_WAIT_S at most.
                await relocate_job.await_machine(rt, w.guest, runner, w.name)
        return {}
    if op == "shared":  # the sandbox entries that name this application's machine
        sandboxes = {
            str(x.get("name") or x["id"])
            for x in rt.store.list("workload")
            if x.get("environment") == "sandbox"
        }
        found = also_on(rt, w, w.guest) if w.guest else []
        return {"shared": [name for name in found if name in sandboxes]}
    if op == "unreach":  # the server passes nothing on to the machine any more
        if w.guest:
            from opstend.workloads import guest_reach

            await guest_reach.unreach(rt, w)
        return {}
    if op == "unmake":
        if w.guest:
            from opstend.workloads import guest_reach, removal

            purge = bool(params.get("purge"))
            if purge and not also_on(rt, w, w.guest):  # before its ports are closed
                await removal.on_its_server(rt, w, w.guest)
            await guest_reach.unreach(rt, w)
            on: list[str] = []
            keep = {} if purge else {"still_starts": on}  # only a kept machine can
            shared = await unmake(rt, w, w.guest, purge=purge, leaving=purge, **keep)
            return {"shared": shared, **({"starts": True} if on else {})}
        return {}
    if op in ("removal", "drop_old"):
        from opstend.workloads import removal  # it asks this module

        if op == "removal":
            return await removal.check(rt, w)
        await removal.drop_old(rt, w)
        return {}
    raise JobError(f"unknown guest operation {op}")
