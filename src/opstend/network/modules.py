"""Network modules: one interface for what OpsTend reads from and changes in a network.

A module gives a snapshot in OpsTend's own models (devices with ports, networks,
clients, firewall rules) and says which changes it can make (`capabilities`). Two exist:

- **UniFi** (`opstend.adapters.unifi`): a UniFi Network controller. Reads; its changes
  are not yet tried on real UniFi hardware and are shown as not possible.
- **Linux router** (`opstend.network.router`): a Linux machine OpsTend manages that
  routes between networks. Reads, and blocks or allows traffic between its networks.

Which Linux machines are routers is kept in the replicated store (kind
`network_module`), so every node knows; the leader reads them with the rest of the
inventory.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Protocol

from opstend.network.router import SOURCE, LinuxRouter

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.network")

KIND = "network_module"
KINDS = ("device", "network", "client", "firewall")


class NetworkModule(Protocol):
    kind: str
    capabilities: frozenset[str]

    async def snapshot(self) -> dict[str, Any]: ...


def routers(rt: Runtime) -> list[dict[str, Any]]:
    return [d for d in rt.store.list(KIND) if d.get("kind") == SOURCE]


def router_for(rt: Runtime, host_id: str) -> LinuxRouter:
    host = rt.store.get("host", host_id) or {}
    machine = rt.machines.get(host_id)
    if machine is None:
        raise RuntimeError(f"no managed Linux machine {host_id}")
    return LinuxRouter(
        host_id,
        str(host.get("name", host_id)),
        str(host.get("address", "")),
        machine.runner,
        site=str(host.get("site") or "default"),
    )


async def collect(rt: Runtime, snapshot: dict[str, dict[str, Any]]) -> None:
    """Add what every router reports to the leader's snapshot (in place)."""
    found = routers(rt)
    stale = any(d.get("source") == SOURCE for k in KINDS for d in rt.store.list(k))
    if not found and not stale:
        return
    for kind in KINDS:
        # Without UniFi these kinds hold only what routers report.
        snapshot.setdefault(kind, {})
    for doc in found:
        try:
            snap = await router_for(rt, doc["host_id"]).snapshot()
        except Exception as exc:
            log.warning("router %s: %s", doc["host_id"], exc)
            continue
        for device in snap["devices"]:
            snapshot["device"][device.id] = device.model_dump(mode="json")
        for net in snap["networks"]:
            snapshot["network"][net.id] = net.model_dump(mode="json")
        for client in snap["clients"]:
            snapshot["client"][client.mac] = client.model_dump(mode="json")
        for rule in snap["firewall"]:
            snapshot["firewall"][rule.id] = rule.model_dump(mode="json")


def overview(rt: Runtime) -> list[dict[str, Any]]:
    """Every network module and what it can change."""
    out = [
        {"id": f"unifi:{site}", "kind": "unifi", "name": f"UniFi ({site})", "capabilities": []}
        for site in sorted(rt.integrations.unifi)
    ]
    hosts = {h["id"]: h.get("name", h["id"]) for h in rt.store.list("host")}
    for doc in routers(rt):
        out.append(
            {
                "id": doc["id"],
                "kind": SOURCE,
                "host_id": doc["host_id"],
                "name": hosts.get(doc["host_id"], doc["host_id"]),
                "capabilities": sorted(LinuxRouter.capabilities),
            }
        )
    return out
