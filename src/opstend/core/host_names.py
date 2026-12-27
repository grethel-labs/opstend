"""The name a host is shown under.

A machine reports its own name (its hostname), which is often a provider's label. When
an OpsTend node runs on it, people named that node when they joined it: the host is then
shown under the node's name, and the machine's own name stays a detail (`hostname`).
Worked out when read, so a node that is renamed later renames its host at once.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from opstend.cluster import addresses
from opstend.core.store import Store

if TYPE_CHECKING:  # the models read endpoints, and endpoints name hosts
    from opstend.core.models import Host


def node_names(nodes: Iterable[Any]) -> dict[str, str]:
    """Host id -> the name of the node that runs on it (nodes as models or documents)."""
    out: dict[str, str] = {}
    for n in nodes:
        doc = n if isinstance(n, dict) else n.model_dump()
        if doc.get("host_id") and doc.get("name"):
            out[str(doc["host_id"])] = str(doc["name"])
    return out


def named(hosts: list[Host], nodes: Iterable[Any]) -> list[Host]:
    """The hosts as people know them: a node's host under the node's name, with the
    machine's own name kept in `hostname`."""
    by_host = node_names(nodes)
    out = []
    for h in hosts:
        name = by_host.get(h.id)
        if name and name != h.name:
            h = h.model_copy(update={"name": name, "hostname": h.hostname or h.name})
        out.append(h)
    return out


def name_of(store: Store, host_id: str) -> str:
    """The name of a host by its id, for a title or a sentence; the id if nothing else."""
    doc = store.get("host", host_id) or {}
    return node_names(store.list("node")).get(host_id) or str(doc.get("name") or host_id)


def display_name(store: Store, host: Host) -> str:
    """The name of the node on `host` if one runs there, else the host's own name."""
    return node_names(store.list("node")).get(host.id) or host.name


def shown(store: Store, host: Host) -> Host:
    """One host as people know it (`named`), for code that works on it and tells of it:
    under its node's name, and at the address that node was followed to (#923), which the
    machine itself may not have reported yet."""
    nodes = store.list("node")
    found = named([host], nodes)[0]
    for n in nodes:
        if n.get("host_id") == host.id:
            if new := addresses.of(store, str(n["id"]), ""):
                return found.model_copy(update={"address": new})
    return found
