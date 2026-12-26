"""Network sources at run time: which there are, reading them all, and what each reported.

The contract is in `opstend.network.sources`. Sources come from three places:

- the configuration file of the node that leads (`integrations.network`, and the
  deprecated `integrations.unifi`);
- the web app (kind `network_source` in the replicated store; secrets sealed);
- Linux machines OpsTend manages that a person marked as routers (kind
  `network_module`, so every node knows);
- every Proxmox system OpsTend uses: its firewall, read only (`proxmox-firewall`).

The leader reads every source at once, merges what they report (`sources.merge`) and
replaces the devices, networks, clients, firewall rules and port forwards in the store.
A source that does not answer keeps what it reported last while this node leads. What
each source last did is kept in the store (meta `network_sources`), so any node can
show it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from opstend.core.host_names import name_of, node_names
from opstend.i18n import tr
from opstend.network.router import SOURCE, LinuxRouter
from opstend.network.sources import NetworkSource, SourceSnapshot, problem_of
from opstend.network.sources import registry as source_types
from opstend.network.sources.merge import Report, merge
from opstend.network.sources.proxmox_firewall import SOURCE as PROXMOX
from opstend.network.sources.proxmox_firewall import ProxmoxFirewall

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.network")

KIND = "network_module"  # Linux routers
STORED = "network_source"  # sources added in the web app
STATUS = "network_sources"  # meta: what each source last did
KINDS = ("device", "network", "client", "firewall", "forward")
TIMEOUT = 90.0


def routers(rt: Runtime) -> list[dict[str, Any]]:
    return [d for d in rt.store.list(KIND) if d.get("kind") == SOURCE]


def router_for(rt: Runtime, host_id: str) -> LinuxRouter:
    host = rt.store.get("host", host_id) or {}
    machine = rt.machines.get(host_id)
    if machine is None:
        raise RuntimeError(f"no managed Linux machine {host_id}")
    # Named as OpsTend names the host: the machine may report another name (#787).
    name = name_of(rt.store, host_id)
    return LinuxRouter(
        host_id,
        name,
        str(host.get("address", "")),
        machine.runner,
        site=str(host.get("site") or "default"),
    )


def sources(rt: Runtime) -> list[NetworkSource]:
    """Every source this node can read, in merge order (see `registry.RANK`)."""
    if not rt.demo:
        rt.integrations.refresh_network(rt.store.list(STORED), rt.vault.reveal)
    found: list[NetworkSource] = list(rt.integrations.sources().values())
    for doc in routers(rt):
        try:
            found.append(router_for(rt, doc["host_id"]))
        except RuntimeError as exc:
            log.warning("router %s: %s", doc["host_id"], exc)
    found += [ProxmoxFirewall(pve, _site_of(rt, pve.cluster)) for pve in rt.integrations.proxmox]
    return sorted(found, key=lambda s: (source_types.RANK.get(s.type, 9), s.id))


def _site_of(rt: Runtime, cluster: str) -> str:
    """The site of a Proxmox system, as it was added."""
    for doc in rt.store.list("integration"):
        if doc.get("type") == "proxmox" and doc.get("cluster") == cluster:
            return str(doc.get("site") or "default")
    known = rt.integrations.configured.get(f"pve:{cluster}:") or {}
    return str(known.get("site") or "default")


def origin_of(rt: Runtime, source: NetworkSource) -> str:
    if source.type == SOURCE:
        return "router"
    if source.type == PROXMOX:
        return "proxmox"
    return "app" if source.id in rt.integrations.stored_network else "file"


async def _read(source: NetworkSource) -> tuple[SourceSnapshot | None, Exception | None]:
    try:
        return await asyncio.wait_for(source.snapshot(), TIMEOUT), None
    except Exception as exc:  # reported per source; the others go on
        log.warning("network source %s: %s", source.id, exc)
        return None, exc


def _counts(snap: SourceSnapshot) -> dict[str, int]:
    return {
        "devices": len(snap.devices), "networks": len(snap.networks),
        "clients": len(snap.clients), "leases": len(snap.leases),
        "firewall": len(snap.firewall), "forwards": len(snap.forwards),
        "tunnels": len(snap.tunnels),
    }  # fmt: skip


async def collect(rt: Runtime, snapshot: dict[str, dict[str, Any]]) -> None:
    """Read every source, merge, and put the result into the leader's snapshot."""
    found = sources(rt)
    if not found and not any(rt.store.list(k) for k in KINDS):
        return
    last: dict[str, SourceSnapshot] = rt.integrations.last_network
    results = await asyncio.gather(*(_read(s) for s in found))
    reports: list[Report] = []
    before = json.loads(rt.store.meta(STATUS) or "{}")
    status: dict[str, dict[str, Any]] = {}
    now = datetime.now(UTC).isoformat()
    # Taken over from the deprecated key `integrations.unifi` of the configuration file.
    deprecated = {f"conf-{source_types.slug(u.name)}" for u in rt.config.integrations.unifi}
    for source, (snap, exc) in zip(found, results, strict=True):
        if snap is not None:
            last[source.id] = snap
        used = snap or last.get(source.id)
        if used is not None:
            reports.append(Report(source.id, source.type, source.site, used))
        entry = {
            "id": source.id, "type": source.type, "name": source.name, "site": source.site,
            "origin": origin_of(rt, source), "ok": exc is None,
            "problem": problem_of(exc).value if exc is not None else None,
            "gaps": list(snap.gaps) if snap is not None else [],
            "capabilities": sorted(source.actions),
            "counts": _counts(used) if used is not None else {},
            "kept": exc is not None and used is not None,
            "deprecated_key": "integrations.unifi" if source.id in deprecated else None,
        }  # fmt: skip
        if source.type == SOURCE:
            entry["host_id"] = getattr(source, "host_id", None)
        if isinstance(source, ProxmoxFirewall):
            entry["cluster"] = source.pve.cluster
        if source.type == "unifi":
            entry["official"] = getattr(source, "official", False)
        old = before.get(source.id) or {}
        same = {k: v for k, v in old.items() if k != "since"} == entry
        entry["since"] = old.get("since") if same and old.get("since") else now
        status[source.id] = entry
    merged = merge(reports)
    snapshot.update(merged.docs())
    if status != before:
        await rt.write({"op": "meta", "key": STATUS, "value": json.dumps(status, sort_keys=True)})


def _router_type() -> dict[str, Any]:
    return {
        "type": SOURCE, "label": tr("Linux router"),
        "standard": tr("iproute2 JSON, the dnsmasq lease file, nftables"),
        "reads": sorted(LinuxRouter.reads), "actions": sorted(LinuxRouter.actions),
        "fields": [], "official": True,
        "tested": tr("Tested in the lab on a Debian 13 machine routing between two VLANs."),
        "https": False,
    }  # fmt: skip


def _proxmox_type() -> dict[str, Any]:
    return {
        "type": PROXMOX, "label": tr("Proxmox firewall"),
        "standard": tr("Proxmox VE API, /cluster/firewall and the firewall of each node and guest"),
        "reads": sorted(ProxmoxFirewall.reads), "actions": [], "fields": [], "official": True,
        "tested": tr(
            "Tested on a lab Proxmox VE 9.2.2 and against answers recorded there."
        ),
        "https": True,
    }  # fmt: skip


# What `GET /api/network/modules` called the changes before network sources.
_OLD_CAPABILITIES = {SOURCE: ["block_between"], "unifi": []}


def legacy(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The list as the deprecated `GET /api/network/modules` gave it: a Linux router by the
    id of its machine, a UniFi controller of the configuration file as `unifi:<site>`,
    with the capability names of before. The fields of network sources come on top;
    sources that did not exist before keep their new ids."""
    out = []
    for entry in entries:
        entry = dict(entry)
        if entry["type"] == SOURCE and entry.get("host_id"):
            entry["id"] = entry["host_id"]
        elif entry["type"] == "unifi" and entry.get("origin") == "file":
            entry["id"] = f"unifi:{entry.get('site') or 'default'}"
        if entry["type"] in _OLD_CAPABILITIES:
            entry["capabilities"] = _OLD_CAPABILITIES[entry["type"]]
        out.append(entry)
    return out


def overview(rt: Runtime) -> list[dict[str, Any]]:
    """Every network source: what it is, what it reads and can change, how it went."""
    kinds = {k: v.as_dict() for k, v in source_types.types().items()}
    kinds[SOURCE] = _router_type()
    kinds[PROXMOX] = _proxmox_type()
    status: dict[str, dict[str, Any]] = json.loads(rt.store.meta(STATUS) or "{}")
    stored = {d["id"]: d for d in rt.store.list(STORED)}
    hosts = {h["id"]: h.get("name", h["id"]) for h in rt.store.list("host")}
    hosts.update(node_names(rt.store.list("node")))
    # Proxmox systems: those of this node, those added in the app, and those another
    # node reads (from its configuration file), known by their machines.
    clusters = {p.cluster for p in rt.integrations.proxmox}
    clusters |= {
        str(d.get("cluster")) for d in rt.store.list("integration") if d.get("type") == "proxmox"
    }
    clusters |= {
        str(h.get("cluster")) for h in rt.store.list("host") if h.get("platform") == "proxmox"
    }
    out: dict[str, dict[str, Any]] = {}
    for sid, entry in status.items():
        if entry.get("origin") == "app" and sid not in stored:
            continue  # removed since
        if entry.get("origin") == "router" and not any(
            d["host_id"] == entry.get("host_id") for d in routers(rt)
        ):
            continue
        if entry.get("origin") == "proxmox" and entry.get("cluster") not in clusters:
            continue  # the Proxmox system was removed since
        out[sid] = dict(entry)
    for sid, doc in stored.items():
        out.setdefault(sid, {
            "id": sid, "type": doc["type"], "name": doc["name"], "site": doc.get("site"),
            "origin": "app", "ok": None, "problem": None, "gaps": [], "counts": {},
        })  # fmt: skip
        out[sid]["address"] = (doc.get("values") or {}).get("url") or (doc.get("values") or {}).get(
            "address"
        )
        for key in ("capabilities", "official"):
            if key in doc:
                out[sid].setdefault(key, doc[key])
    for doc in routers(rt):
        sid = f"{SOURCE}:{doc['host_id']}"
        out.setdefault(sid, {
            "id": sid, "type": SOURCE, "origin": "router", "host_id": doc["host_id"],
            "site": "default", "ok": None, "problem": None, "gaps": [], "counts": {},
        })  # fmt: skip
        out[sid]["name"] = hosts.get(doc["host_id"], doc["host_id"])
    for entry in out.values():
        kind = kinds.get(entry["type"], {})
        entry["kind"] = entry["type"]  # what earlier versions called it
        entry.setdefault("capabilities", kind.get("actions", []))
        entry["about"] = {k: kind.get(k) for k in ("label", "standard", "reads", "actions",
                                                    "tested", "official")}  # fmt: skip
        entry["about"]["actions"] = entry["capabilities"]
        if "official" in entry:
            entry["about"]["official"] = entry["official"]
    order = {t: i for i, t in enumerate((*source_types.TYPES, SOURCE, PROXMOX))}
    return sorted(out.values(), key=lambda e: (order.get(e["type"], 9), str(e.get("name"))))
