"""Whether the node in a machine answers at an address (#923). Behind libvirt's NAT only the
machine's server reaches it, so the server tries: with its own certificate, only for a
machine of its own, only at an address seen on that machine's network card, on the cluster
port. It says yes or no and nothing about the connection: this is no way to look into a
network."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import httpx

from opstend.workloads import guest_door
from opstend.workloads.backends import traits_of
from opstend.workloads.host_forward import CLUSTER_PORT

if TYPE_CHECKING:
    from opstend.runtime import Runtime

FEATURE = "guest-probe"  # in a node's feature list: it tries an address for the leader
PATH = "/cluster/guest-answers"


def _machine(rt: Runtime, node_id: str) -> tuple[str, dict[str, Any]] | None:
    """The application whose machine behind this server is that node."""
    for doc in rt.store.list("workload"):
        guest = doc.get("guest") or {}
        if (
            guest.get("node") == node_id
            and guest.get("server") == rt.config.node.id
            and traits_of(guest.get("kind") or "").behind_server
        ):
            return str(doc["id"]), guest
    return None


async def answers(rt: Runtime, node_id: str, address: str) -> bool:
    """On the machine's server. One probe per machine at a time."""
    found = _machine(rt, node_id)
    if found is None or node_id in rt.probing:
        return False
    workload, guest = found
    old, mac = str(guest.get("address") or ""), str(guest.get("mac") or "")
    if not (old and mac):
        return False
    rt.probing.add(node_id)
    try:
        if address != old:
            seen = await guest_door._ask(
                rt, rt.config.node.id, action="where", workload=workload, mac=mac, target=old
            )
            if address not in seen.get("addresses", []):
                return False
        url = f"https://{address}:{CLUSTER_PORT}"
        return await guest_door._gets_through(rt, node_id, url)
    finally:
        rt.probing.discard(node_id)


async def ask(rt: Runtime, server: str, node_id: str, address: str) -> bool | None:
    """The leader's question to the machine's server. None: it cannot be asked (away, or of
    an earlier version), which says nothing about the address."""
    if server == rt.config.node.id:
        return await answers(rt, node_id, address)
    node = rt.store.get("node", server) or {}
    url = json.loads(rt.store.meta("peers") or "{}").get(server)
    if FEATURE not in (node.get("features") or []) or not url or rt.identity is None:
        return None
    try:
        async with httpx.AsyncClient(
            verify=rt.identity.client_context(server), timeout=30
        ) as client:
            resp = await client.post(f"{url}{PATH}", json={"node": node_id, "address": address})
        resp.raise_for_status()
        return resp.json().get("is") is True
    except (httpx.HTTPError, ValueError):
        return None
