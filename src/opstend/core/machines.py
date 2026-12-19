"""One machine, known twice.

A Proxmox server OpsTend also runs on is two documents in the store: the Linux host the
agent reports (devices, updates, Podman, the OpsTend node) and the Proxmox node the
Proxmox API reports (cluster, storage, VMs and LXC). Each source keeps writing its own
document. People and Zorec must see ONE machine, so everything that reads the fleet reads
it through this module (`state.Fleet`):

- the Linux host stays the machine (actions run through the agent), under its id;
- the Proxmox node id stays an alias that resolves to it;
- what Proxmox reports rides along in `Host.proxmox`; nothing is dropped.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from opstend.core.models import Guest, Health, Host, ProxmoxSide, Usage

_RANK = {
    Health.OK: 0,
    Health.MAINTENANCE: 1,
    Health.UNKNOWN: 2,
    Health.WARNING: 3,
    Health.CRITICAL: 4,
}


def _names(doc: dict[str, Any]) -> set[str]:
    return {str(doc.get(k) or "").lower() for k in ("name", "hostname")} - {""}


def pairs(hosts: Iterable[dict[str, Any]]) -> dict[str, str]:
    """Proxmox node id -> id of the Linux host that is the same machine: the same address,
    and either the Linux host runs Proxmox VE (`facts.proxmox`) or both have the same name.
    A node without such a host, and a Linux host without Proxmox, stay as they are."""
    docs = sorted(hosts, key=lambda d: str(d.get("id")))
    linux: dict[str, list[dict[str, Any]]] = {}
    for d in docs:
        if d.get("platform") == "linux" and d.get("address"):
            linux.setdefault(str(d["address"]), []).append(d)
    out: dict[str, str] = {}
    for d in docs:
        if d.get("platform") != "proxmox":
            continue
        found = [
            lx
            for lx in linux.get(str(d.get("address") or ""), [])
            if ((lx.get("facts") or {}).get("proxmox") or "") or (_names(lx) & _names(d))
        ]
        found.sort(key=lambda lx: not ((lx.get("facts") or {}).get("proxmox") or ""))
        if found:
            out[str(d["id"])] = str(found[0]["id"])
    return out


def _worst(a: Health, b: Health) -> Health:
    return a if _RANK[Health(a)] >= _RANK[Health(b)] else b


def _usage(a: Usage, b: Usage) -> Usage:
    return Usage(
        **{
            k: getattr(a, k) if getattr(a, k) is not None else getattr(b, k)
            for k in Usage.model_fields
        }
    )


def merge(hosts: list[Host], same: dict[str, str]) -> list[Host]:
    """The hosts with every Proxmox node that is a Linux host folded into that host."""
    if not same:
        return hosts
    nodes = {h.id: h for h in hosts if h.id in same}
    out = []
    for h in hosts:
        if h.id in same:
            continue
        mine = [nodes[p] for p, lx in same.items() if lx == h.id and p in nodes]
        if mine:
            h = _fold(h, mine[0], [n.id for n in mine])
        out.append(h)
    return out


def _fold(h: Host, p: Host, ids: list[str]) -> Host:
    cap = h.capacity.model_copy(
        update={
            k: getattr(p.capacity, k)
            for k in ("cpu_cores", "memory_mb", "disk_gb", "gpu")
            if not getattr(h.capacity, k)
        }
    )
    side = ProxmoxSide(
        id=p.id,
        cluster=p.cluster,
        version=p.version,
        health=p.health,
        capacity=p.capacity,
        usage=p.usage,
        managed_by=p.managed_by,
        observed=p.observed,
    )
    return h.model_copy(
        update={
            "cluster": h.cluster or p.cluster,
            "health": _worst(h.health, p.health),
            "capacity": cap,
            "usage": _usage(h.usage, p.usage),
            "tags": sorted({*h.tags, *p.tags}),
            "macs": sorted({*h.macs, *p.macs}),
            "devices": h.devices or p.devices,
            "managed_by": h.managed_by or p.managed_by,
            "os": h.os or p.os,
            "aliases": ids,
            "proxmox": side,
        }
    )


def regroup(guests: list[Guest], same: dict[str, str]) -> list[Guest]:
    """Guests of a Proxmox node that is a Linux host as well belong to that host; the
    node they run on stays in `hypervisor`."""
    return [
        g.model_copy(update={"host_id": same[g.host_id], "hypervisor": g.host_id})
        if g.host_id in same
        else g
        for g in guests
    ]


def resolve(host_id: str, same: dict[str, str]) -> str:
    """The id a host is known under now: an old Proxmox node id leads to its machine."""
    return same.get(host_id, host_id)
