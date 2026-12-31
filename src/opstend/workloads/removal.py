"""Removing an application with its data when it, or the old copy kept from a move, is in a
machine of its own (#930). Everything that could stand in the way is checked before the first
deletion; after that every step may be run again, wherever an earlier job stopped."""

from __future__ import annotations

from typing import Any

from opstend.core.host_names import display_name
from opstend.core.jobs import Untouched
from opstend.core.models import Host
from opstend.core.store import Store
from opstend.i18n import said, tr, trn
from opstend.workloads import aside, backends, guest_reach, guests, relocate, relocate_job
from opstend.workloads.backends import libvirt_vm, proxmox_vm, runtime_of, traits_of
from opstend.workloads.models import Environment, Workload, WorkloadState


def old_copy(store: Store, w: Workload) -> relocate.Relocation | None:
    """The record of the copy of `w` that a move left behind, while it is held."""
    record = relocate_job.record_of(store, w.id)
    if record is None or record.state != relocate.State.HELD:
        return None
    if w.host_id == record.from_host and runtime_of(w) == record.from_runtime:
        return None  # the copy that runs: a way back cut off between its two notes
    return record


def where(store: Store, host_id: str) -> str:
    doc = store.get("host", host_id)
    return display_name(store, Host.model_validate(doc)) if doc else host_id


def goes(store: Store, workload_id: str, purge: bool, backups: bool) -> list[str]:
    """What removing the application takes and what stays, from what the store says: no
    server is asked, so the preview works with a dead one."""
    doc = store.get("workload", workload_id)
    if doc is None:
        return []
    w = Workload.model_validate(doc)
    volumes = sorted({v.name for s in w.services for v in s.volumes})
    copies = sum(1 for b in store.list("backup") if b.get("workload_id") == w.id)
    keys = len(set(w.secrets.values()))
    machine = str((w.guest or {}).get("name") or "")
    sandbox = w.environment == Environment.SANDBOX
    out: list[str] = []
    if purge:
        if volumes:
            out.append(tr("Its data folders go: {names}.", names=", ".join(volumes)))
        if kept_copies := sum(1 for e in aside.entries(store) if e["application"] == w.id):
            out.append(
                trn(
                    "{count} copy of its data kept from before a restore goes too.",
                    "{count} copies of its data kept from before a restore go too.",
                    count=kept_copies,
                )
            )
        if copies and backups:
            out.append(
                trn(
                    "{count} backup of it on your machines goes; copies outside the fleet stay.",
                    "{count} backups of it on your machines go; copies outside the fleet stay.",
                    count=copies,
                )
            )
        elif copies:
            out.append(
                trn("{count} backup of it stays.", "{count} backups of it stay.", count=copies)
            )
        if keys and backups:
            out.append(trn("{count} password or key goes.", "{count} passwords or keys go.",
                           count=keys))  # fmt: skip
        elif keys:
            out.append(tr("Its passwords and keys stay, so that the backups can be used."))
        if copies and not backups:
            out.append(
                tr(
                    "To use them, install an application named {name} again, then restore a "
                    "backup.",
                    name=w.name,
                )
            )
        if machine:
            out.append(
                tr(
                    "Its virtual machine {machine} goes, with its entry as a node and a host.",
                    machine=machine,
                )
            )
        if w.address:
            out.append(tr("Its address {address} is free again.", address=w.address))
    else:
        if volumes:
            out.append(tr("Its data folders stay: {names}.", names=", ".join(volumes)))
        if machine:
            out.append(tr("Its virtual machine {machine} stays, switched off.", machine=machine))
        if copies:
            out.append(
                trn("{count} backup of it stays.", "{count} backups of it stay.", count=copies)
            )
        if keys:
            out.append(tr("Its passwords and keys stay."))
        if (volumes or machine) and not sandbox:
            out.append(
                tr(
                    "To get back to it, open Applications, then Kept data, or install an "
                    "application named {name} again.",
                    name=w.name,
                )
            )
    names = sorted(
        str(p.get("hostname"))
        for p in store.list("publication")
        if p.get("workload_id") == w.id and p.get("hostname")
    )
    if names:
        out.append(tr("These names no longer lead to it: {names}.", names=", ".join(names)))
    if w.state != WorkloadState.REMOVED and any(s.ports for s in w.services):
        out.append(tr("The firewall rules OpsTend made for its ports are removed."))
    return out


def question(store: Store, workload_id: str) -> str:
    """What "delete data" also takes: the old copy, with its place and age; "" without."""
    doc = store.get("workload", workload_id)
    record = old_copy(store, Workload.model_validate(doc)) if doc else None
    if record is None:
        return ""
    return tr(
        "This also deletes the old copy from before the move, kept on {host} since {date}.",
        host=where(store, record.from_host),
        date=(record.switched_at or record.started_at)[:10],
    )


async def check(rt: Any, w: Workload) -> dict[str, Any]:
    """Refuse before anything is deleted. Says whether `w` runs in a machine that goes with
    it (`machine`) and whether an old copy goes too (`old`)."""
    machine = bool(w.guest) and not guests.also_on(rt, w, w.guest or {})
    if machine:
        await _machine(rt, w, w.guest or {})
    record = old_copy(rt.store, w)
    if record is not None:
        await _old(rt, w, record)
    return {"machine": machine, "old": record is not None}


async def _machine(rt: Any, w: Workload, guest: dict[str, Any]) -> None:
    """The machine `guest` may go only when nothing else runs in it and it is shown, by its
    record here and by what its server says of it, to be the one made for `w`."""
    guests.refuse_unknown(w, guest)
    node = rt.store.get("node", str(guest.get("node") or ""))
    if node is not None:
        if node.get("host_id") != guest.get("host"):
            raise Untouched(_foreign(w, guest))
        blockers = rt.removal_plan(node["id"], leaving=w.id)["blockers"]
        if blockers:
            raise Untouched(
                tr(
                    "Nothing was deleted: the virtual machine of {name} cannot be removed yet. "
                    "{why}",
                    name=w.name,
                    why=" ".join(blockers),
                )
            )
    await on_its_server(rt, w, guest)


def _foreign(w: Workload, guest: dict[str, Any]) -> str:
    return tr(
        "Nothing was deleted: the virtual machine {machine} cannot be shown to be the one "
        "OpsTend made for {name}. Look at it on its server.",
        machine=str(guest.get("vmid") or guest.get("domain") or ""),
        name=w.name,
    )


async def on_its_server(rt: Any, w: Workload, guest: dict[str, Any]) -> None:
    """Ask the server of the machine `guest` before anything of it is deleted: refused where
    it cannot be shown to be the one made for `w`, or where the server cannot say."""
    numbered = guest.get("vmid") is not None  # so it is known on Proxmox VE, by its name else
    request = (
        {"action": "look", "vmid": guest["vmid"]}
        if numbered
        else {"action": "look", "name": guest.get("name")}
    )
    command = proxmox_vm.COMMAND if numbered else libvirt_vm.COMMAND
    try:
        fleet = proxmox_vm.RuntimeFleet(rt, command=command)
        found = await fleet.on_server(str(guest.get("server") or ""), request, 120)
    except proxmox_vm.TooOld as exc:
        raise Untouched(tr("Nothing was deleted. {why}", why=said(exc, 300))) from exc
    except Exception as exc:
        raise Untouched(
            tr(
                "Nothing was deleted: the server of the virtual machine of {name} could not "
                "be asked about it: {why}",
                name=w.name,
                why=said(exc, 200),
            )
        ) from exc
    if not found.get("exists"):
        return  # already gone, by an earlier job or by hand
    mac = str(guest.get("mac") or "").lower()
    same_mac = bool(mac) and found.get("mac") == mac
    same_name = found.get("name") == guest.get("name")
    if found.get("ours") and (same_mac or (not mac and same_name)):
        _destroyable(w, guest, found)
        return
    if found.get("ours") and not mac and _renamed(rt, w, guest, found):
        raise Untouched(
            tr(
                "Nothing was deleted: the virtual machine {machine} is now called {now}, not "
                "{was}, so it cannot be told whether it is still that of {name}. If it is, "
                "name it {was} again on its server and remove {name} once more. Or remove "
                "{name} without its data and delete the machine on its server yourself.",
                machine=str(guest.get("vmid") or guest.get("domain") or ""),
                now=str(found.get("name") or ""),
                was=str(guest.get("name") or ""),
                name=w.name,
            )
        )
    if not same_name and not same_mac:
        return  # another machine has its number now: that one is left alone
    raise Untouched(_foreign(w, guest))


def _renamed(rt: Any, w: Workload, guest: dict[str, Any], found: dict[str, Any]) -> bool:
    """Of a machine with another name, where no network card is on record: whether it may
    still be that of `w`. Not when it says whose it is, or is recorded for another one."""
    if app := found.get("app"):
        return bool(app == w.id)
    where = ("server", "vmid")
    return not any(
        x["id"] != w.id and all((x.get("guest") or {}).get(k) == guest.get(k) for k in where)
        for x in rt.store.list("workload")
    )


def _destroyable(w: Workload, guest: dict[str, Any], found: dict[str, Any]) -> None:
    """What would let the server refuse to destroy the VM, said while nothing is gone."""
    machine = str(guest.get("vmid") or guest.get("domain") or "")
    node, here = str(found.get("node") or ""), str(found.get("here") or "")
    if node and here and node != here:
        raise Untouched(
            tr(
                "Nothing was deleted: the virtual machine {machine} of {name} is now on the "
                "Proxmox VE node {node}. Move it back to {here} in Proxmox VE, then remove "
                "{name} again.",
                machine=machine,
                name=w.name,
                node=node,
                here=here,
            )
        )
    if found.get("protected"):
        raise Untouched(
            tr(
                "Nothing was deleted: protection is switched on for the virtual machine "
                "{machine} of {name}. Switch it off in Proxmox VE, then remove {name} again.",
                machine=machine,
                name=w.name,
            )
        )


def _volumes(w: Workload) -> set[str]:
    return {f"opstend-{w.id}-{v.name}" for s in w.services for v in s.volumes}


async def _old(rt: Any, w: Workload, record: relocate.Relocation) -> None:
    before = Workload.model_validate(record.before)
    guests.refuse_unknown(before, before.guest)
    if traits_of(before.runtime).own_machine and before.guest:
        if not guests.also_on(rt, before, before.guest):
            await _machine(rt, before, before.guest)
        return
    if rt.store.get("host", record.from_host) is None:
        return  # its host left the fleet: there is nothing OpsTend could delete
    wanted = _volumes(before)
    others = sorted(
        str(x.get("name") or x["id"])
        for x in rt.store.list("workload")
        if x["id"] != w.id
        and x.get("host_id") == record.from_host
        and x.get("state") != "draft"
        and (x.get("state") != "removed" or x.get("has_data"))  # its data is kept
        and wanted & _volumes(Workload.model_validate(x))
    )
    if others:
        raise Untouched(
            tr(
                "Nothing was deleted: {names} uses the same data as the old copy of {name}.",
                names=", ".join(others),
                name=w.name,
            )
        )
    try:
        side, _host = guest_reach.side_of(rt, record.from_host)
        await side.runner.run(["cat", "/etc/os-release"], timeout=20)
    except Exception as exc:
        raise Untouched(
            tr(
                "Nothing was deleted: the old copy of {name} on {host} cannot be reached: {why}",
                name=w.name,
                host=where(rt.store, record.from_host),
                why=said(exc, 200),
            )
        ) from exc


async def drop_old(rt: Any, w: Workload) -> None:
    """Delete the held old copy of `w` with its data, then its record."""
    record = old_copy(rt.store, w)
    if record is None:
        return
    before = Workload.model_validate(record.before)
    if traits_of(before.runtime).own_machine and before.guest:
        await guests.unmake(rt, before, before.guest, purge=True, leaving=True)
    elif rt.store.get("host", record.from_host) is not None:
        side, _host = guest_reach.side_of(rt, record.from_host)
        await relocate.clean_up_old(before, backends.backend_for(before), side)
    await rt.write({"op": "delete", "kind": relocate.KIND, "id": w.id})
