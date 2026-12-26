"""One network graph across network sources, Proxmox, Linux and VPN.

Network sources (UniFi, SNMP, OPNsense, OpenWrt, MikroTik, Linux routers) know switches,
ports and clients. Proxmox and Linux know bridges, VLAN
tags and guest NICs. VPN and the reverse proxy know tunnels and publications.
OpsTend joins them by MAC address, LLDP and uplink data, so a path can be
followed from a laptop on Wi-Fi through the switch port, the VLAN, the
gateway's firewall, the host's bridge into a container.
"""

from __future__ import annotations

import ipaddress
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from opstend.adapters.base import Bridge
from opstend.core.models import (
    REMOTE_ACCESS,
    Client,
    Device,
    DeviceKind,
    FirewallRule,
    Guest,
    Host,
    Network,
    Publication,
    RuleAction,
    Tunnel,
)
from opstend.i18n import tr


@dataclass
class Edge:
    a: str
    b: str
    kind: str  # cable | wifi | bridge | vnic | vpn | publish | uplink
    label: str = ""
    a_port: int | None = None
    b_port: int | None = None
    vlans: list[int] = field(default_factory=list)
    native_vlan: int | None = None
    speed_mbps: int | None = None
    inferred: bool = False  # from MAC tables rather than LLDP/uplink data


@dataclass
class Vertex:
    id: str
    kind: str  # gateway | switch | ap | host | bridge | guest | client | internet | service
    name: str
    site: str = "default"
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class NetworkGraph:
    vertices: dict[str, Vertex] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    networks: list[Network] = field(default_factory=list)
    firewall: list[FirewallRule] = field(default_factory=list)
    mac_owner: dict[str, str] = field(default_factory=dict)
    # A Linux host that is also a guest of a managed hypervisor: host id -> guest id.
    twins: dict[str, str] = field(default_factory=dict)

    def add(self, v: Vertex) -> None:
        self.vertices.setdefault(v.id, v)

    def connect(self, edge: Edge) -> None:
        if edge.a in self.vertices and edge.b in self.vertices and edge.a != edge.b:
            for e in self.edges:
                if {e.a, e.b} == {edge.a, edge.b} and e.kind == edge.kind:
                    return
            self.edges.append(edge)

    def neighbors(self, vid: str) -> list[tuple[str, Edge]]:
        out = []
        for e in self.edges:
            if e.a == vid:
                out.append((e.b, e))
            elif e.b == vid:
                out.append((e.a, e))
        return out

    def network_for_vlan(self, vlan: int | None) -> Network | None:
        for n in self.networks:
            if n.purpose != REMOTE_ACCESS and (n.vlan or 1) == (vlan or 1):
                return n
        return None

    def network_for_ip(self, ip: str | None) -> Network | None:
        if not ip:
            return None
        try:
            addr = ipaddress.ip_address(ip.split("/")[0])
        except ValueError:
            return None
        for n in self.networks:
            if n.subnet and addr in ipaddress.ip_network(n.subnet, strict=False):
                return n
        return None

    def as_dict(self) -> dict[str, Any]:
        return {
            "vertices": [v.__dict__ for v in self.vertices.values()],
            "edges": [e.__dict__ for e in self.edges],
        }


def _mac(m: str | None) -> str | None:
    return m.lower() if m else None


def build(
    *,
    devices: list[Device],
    clients: list[Client],
    networks: list[Network],
    firewall: list[FirewallRule],
    hosts: list[Host],
    guests: list[Guest],
    bridges: list[Bridge],
    tunnels: list[Tunnel] | None = None,
    publications: list[Publication] | None = None,
    host_macs: dict[str, list[str]] | None = None,
) -> NetworkGraph:
    g = NetworkGraph(networks=list(networks), firewall=list(firewall))
    kind = {
        DeviceKind.GATEWAY: "gateway",
        DeviceKind.SWITCH: "switch",
        DeviceKind.ACCESS_POINT: "ap",
        DeviceKind.OTHER: "device",
    }
    by_mac: dict[str, Device] = {}
    for d in devices:
        g.add(
            Vertex(
                d.id,
                kind[DeviceKind(d.kind)],
                d.name,
                d.site,
                {
                    "model": d.model,
                    "ip": d.address,
                    "health": d.health,
                    "firmware": d.firmware,
                    "upgrade_to": d.upgrade_to,
                    "macs": sorted({m.lower() for m in [d.mac, *d.macs] if m}),
                },
            )
        )
        for mac in [d.mac, *d.macs, *([d.chassis_id] if d.chassis_id else [])]:
            by_mac[mac] = d
            g.mac_owner[mac] = d.id
    if any(DeviceKind(d.kind) == DeviceKind.GATEWAY for d in devices):
        g.add(Vertex("internet", "internet", "Internet"))
    for h in hosts:
        g.add(
            Vertex(
                h.id,
                "host",
                h.name,
                h.site,
                {"platform": h.platform, "health": h.health, "address": h.address},
            )
        )
    for mac_list_host, macs in (host_macs or {}).items():
        for m in macs:
            g.mac_owner[m.lower()] = mac_list_host
    for b in bridges:
        bid = f"{b.host_id}/{b.name}"
        g.add(
            Vertex(
                bid,
                "bridge",
                b.name,
                data={"vlan_aware": b.vlan_aware, "address": b.address, "host": b.host_id},
            )
        )
        g.connect(Edge(b.host_id, bid, "bridge"))
        if b.mac:
            g.mac_owner[b.mac.lower()] = b.host_id
    for gu in guests:
        g.add(
            Vertex(
                gu.id,
                "guest",
                gu.name,
                data={"kind": gu.kind, "state": gu.state, "host": gu.host_id},
            )
        )
        for nic in gu.nics:
            if nic.mac:
                g.mac_owner[nic.mac.lower()] = gu.id
            target = f"{gu.host_id}/{nic.bridge}" if nic.bridge else gu.host_id
            if target not in g.vertices:
                target = gu.host_id
            g.connect(
                Edge(
                    gu.id,
                    target,
                    "vnic",
                    label=nic.name,
                    vlans=[nic.vlan] if nic.vlan else [],
                    native_vlan=nic.vlan,
                )
            )

    # One machine known twice: managed as a Linux host and seen as a guest of a hypervisor.
    for h in hosts:
        same = [
            gu
            for gu in guests
            if gu.host_id != h.id and any(h.address in nic.ips for nic in gu.nics if h.address)
        ] or [
            gu
            for gu in guests
            if gu.host_id != h.id
            and gu.name.lower() == h.name.lower()
            and not any(nic.ips for nic in gu.nics)
        ]
        if len(same) == 1:
            g.twins[h.id] = same[0].id

    # Device uplinks: the most reliable source.
    for d in devices:
        if d.uplink_mac and d.uplink_mac in by_mac:
            parent = by_mac[d.uplink_mac]
            local = next((p for p in d.ports if p.is_uplink), None)
            remote = next((p for p in parent.ports if p.index == d.uplink_port), None)
            g.connect(
                Edge(
                    parent.id,
                    d.id,
                    "cable",
                    a_port=d.uplink_port,
                    b_port=local.index if local else None,
                    speed_mbps=(remote.speed_mbps if remote else None)
                    or (local.speed_mbps if local else None),
                    vlans=remote.tagged_vlans if remote else [],
                    native_vlan=remote.native_vlan if remote else None,
                    label=f"P{d.uplink_port}" if d.uplink_port else "",
                )
            )
        if DeviceKind(d.kind) == DeviceKind.GATEWAY:
            g.connect(Edge("internet", d.id, "uplink", label="WAN"))

    # LLDP neighbors identify hosts (and other devices) on switch ports.
    claimed: set[tuple[str, int]] = set()
    for d in devices:
        for p in d.ports:
            if not p.lldp:
                continue
            owner = g.mac_owner.get(p.lldp.chassis)
            if owner is None:
                owner = next((h.id for h in hosts if p.lldp.name and h.name == p.lldp.name), None)
            if owner and owner != d.id:
                g.connect(
                    Edge(
                        d.id,
                        owner,
                        "cable",
                        a_port=p.index,
                        label=f"P{p.index}",
                        speed_mbps=p.speed_mbps,
                        vlans=p.tagged_vlans,
                        native_vlan=p.native_vlan,
                    )
                )
                claimed.add((d.id, p.index))

    # Clients: wired ones sit on a switch port, wireless ones on an AP.
    for c in clients:
        owner = g.mac_owner.get(c.mac)
        if c.device_mac not in by_mac:
            continue
        dev = by_mac[c.device_mac]
        if owner and g.vertices[owner].kind in ("guest", "host"):
            # A guest seen on a switch port reveals which port its host uses.
            host_id = g.vertices[owner].data.get("host", owner)
            if (
                c.wired
                and c.port is not None
                and (dev.id, c.port) not in claimed
                and host_id in g.vertices
            ):
                port = next((p for p in dev.ports if p.index == c.port), None)
                g.connect(
                    Edge(
                        dev.id,
                        host_id,
                        "cable",
                        a_port=c.port,
                        label=f"P{c.port}",
                        speed_mbps=port.speed_mbps if port else None,
                        vlans=port.tagged_vlans if port else [],
                        native_vlan=port.native_vlan if port else None,
                        inferred=True,
                    )
                )
                claimed.add((dev.id, c.port))
            continue
        cid = f"client:{c.mac}"
        g.add(
            Vertex(
                cid,
                "client",
                c.name or c.mac,
                data={"ip": c.ip, "vlan": c.vlan, "signal": c.signal_dbm},
            )
        )
        g.connect(
            Edge(
                dev.id,
                cid,
                "cable" if c.wired else "wifi",
                a_port=c.port,
                label=f"P{c.port}"
                if c.wired and c.port
                else (f"{c.signal_dbm} dBm" if c.signal_dbm else "Wi-Fi"),
                native_vlan=c.vlan,
            )
        )

    for t in tunnels or []:
        g.connect(Edge(t.a_host, t.b_host, "vpn", label=t.name))
    for pub in publications or []:
        if pub.state != "live" or not pub.proxy_host:
            continue  # withdrawn, or served by a reverse proxy OpsTend does not know
        sid = f"service:{pub.service_id}"
        g.add(Vertex(sid, "service", pub.hostname, data={"public": pub.public}))
        g.connect(Edge(pub.proxy_host, sid, "publish", label=pub.hostname))
    return g


# --- reachability ----------------------------------------------------------


def l2_path(g: NetworkGraph, src: str, dst: str, vlan: int | None) -> list[str] | None:
    """Layer-2 path that carries `vlan` end to end, or None."""
    want = vlan or 1
    queue: deque[tuple[list[str], str]] = deque([([src], "")])
    seen = {src}
    while queue:
        path, came_by = queue.popleft()
        here = path[-1]
        if here == dst:
            return path
        for nxt, e in g.neighbors(here):
            if nxt in seen or e.kind in ("vpn", "publish", "uplink"):
                continue
            if came_by == "bridge" and e.kind == "bridge" and g.vertices[here].kind == "host":
                continue  # a host does not switch between its own bridges
            carries = (
                (not e.vlans and e.native_vlan is None)
                or want in e.vlans
                or (e.native_vlan or 1) == want
            )
            if e.kind in ("bridge", "wifi"):
                carries = True
            if not carries:
                continue
            seen.add(nxt)
            queue.append(([*path, nxt], e.kind))
    return None


def firewall_decision(
    g: NetworkGraph, src: Network | None, dst: Network | None, port: int | None = None
) -> tuple[bool, str]:
    if src is None or dst is None:
        return True, tr("unknown network; no rule applied")
    if src.id == dst.id:
        return True, tr("same network")
    for rule in sorted(g.firewall, key=lambda r: r.order):
        if not rule.enabled:
            continue
        if rule.src not in ("any", f"net:{src.name}") or rule.dst not in ("any", f"net:{dst.name}"):
            continue
        if rule.ports and port is not None and str(port) not in rule.ports.split(","):
            continue
        allowed = RuleAction(rule.action) == RuleAction.ALLOW
        return allowed, tr("rule '{name}' ({action})", name=rule.name, action=rule.action)
    if src.isolated or dst.isolated:
        return False, (
            tr("the source network is isolated")
            if src.isolated
            else tr("the target network is isolated")
        )
    return True, tr("default: routed between internal networks")


@dataclass
class PathExplanation:
    reachable: bool
    hops: list[str]
    steps: list[str]
    # False when OpsTend lacks the knowledge to check the whole way: `reachable` is then
    # what follows from the part it knows, not a statement about the network.
    known: bool = True


ENDPOINTS = ("host", "guest", "client")
NETWORK_DEVICES = ("switch", "gateway", "ap")


def reaches_network(g: NetworkGraph, start: str) -> bool:
    """Whether OpsTend knows any switch, access point or gateway this machine hangs on.
    A host with only its own VMs and containers attached does not count."""
    seen = {start}
    todo = [start]
    while todo:
        here = todo.pop()
        if g.vertices[here].kind in NETWORK_DEVICES:
            return True
        for nxt, e in g.neighbors(here):
            if nxt not in seen and e.kind not in ("vpn", "publish", "uplink"):
                seen.add(nxt)
                todo.append(nxt)
    return False


def resolve(g: NetworkGraph, wanted: str) -> list[str]:
    """The vertices a person or a model means by `wanted`: an id, the last part of an id,
    or a name in any case. Machines win over the bridges and switches that share a name.
    Empty when nothing matches; more than one when the name is not unique.
    """
    if wanted in g.vertices:
        return [wanted]
    text = wanted.strip().lower()
    if not text:
        return []
    found = [
        v
        for v in g.vertices.values()
        if text in (v.id.lower(), v.name.lower(), v.id.lower().rsplit(":", 1)[-1])
    ]
    machines = [v for v in found if v.kind in ENDPOINTS]
    ids = sorted(v.id for v in (machines or found))
    twins = {g.twins[i] for i in ids if i in g.twins}
    return [i for i in ids if i not in twins]


def explain(g: NetworkGraph, src: str, dst: str, port: int | None = None) -> PathExplanation:
    """Explain in words how (or why not) `src` reaches `dst`. Both may be ids or names."""
    for wanted in (src, dst):
        found = resolve(g, wanted)
        if not found:
            return PathExplanation(
                False, [], [tr("OpsTend knows no system called {name}.", name=wanted)]
            )
        if len(found) > 1:
            return PathExplanation(
                False,
                [],
                [
                    tr(
                        "Several systems are called {name}. Use one of these ids: {ids}",
                        name=wanted,
                        ids=", ".join(found[:6]),
                    )
                ],
            )
    src, dst = resolve(g, src)[0], resolve(g, dst)[0]

    def vlan_and_net(vid: str) -> tuple[int | None, Network | None]:
        v = g.vertices[vid]
        if v.kind == "client":
            net = g.network_for_ip(v.data.get("ip"))
            if net is None or net.purpose != REMOTE_ACCESS:  # dialled in: its address says it
                net = g.network_for_vlan(v.data.get("vlan")) or net
            return (net.vlan if net else v.data.get("vlan")), net
        if v.kind == "guest":
            for _, e in g.neighbors(vid):
                if e.kind == "vnic":
                    net = g.network_for_vlan(e.native_vlan)
                    return e.native_vlan, net
        if v.kind == "host":
            net = g.network_for_ip(v.data.get("address"))
            return (net.vlan if net else None), net
        return None, None

    svlan, snet = vlan_and_net(src)
    dvlan, dnet = vlan_and_net(dst)
    # The links of a machine known twice hang on its guest.
    a, b = g.twins.get(src, src), g.twins.get(dst, dst)

    def hops(path: list[str]) -> list[str]:
        return [*([src] if a != src else []), *path, *([dst] if b != dst else [])]

    steps: list[str] = []
    if (svlan or 1) == (dvlan or 1):
        path = l2_path(g, a, b, svlan)
        if path:
            steps.append(tr("same VLAN {vlan}: switched directly", vlan=svlan or 1))
            return PathExplanation(True, hops(path), steps)

    def unknown(name: str) -> PathExplanation:
        return PathExplanation(
            False,
            [],
            [
                tr(
                    "OpsTend does not know how {name} is connected, so it cannot check the way",
                    name=name,
                )
            ],
            known=False,
        )

    blind = [v for v in (a, b) if not reaches_network(g, v)]
    if blind:
        # OpsTend knows the machine but not its switches: say what follows from the
        # networks alone, and that the way itself is unchecked.
        if snet is None or dnet is None:
            return unknown(g.vertices[src if snet is None else dst].name)
        if snet is dnet:
            steps.append(tr("both are in the network {network}", network=snet.name))
        else:
            allowed, why = firewall_decision(g, snet, dnet, port)
            steps.append(tr("gateway: {why}", why=why))
            if not allowed:
                return PathExplanation(False, [], steps)
        steps.append(tr("OpsTend does not know the switches on the way"))
        return PathExplanation(True, [], steps, known=False)
    if (svlan or 1) == (dvlan or 1):
        if (svlan is None and snet is None) or (dvlan is None and dnet is None):
            return unknown(g.vertices[src if (svlan is None and snet is None) else dst].name)
        return PathExplanation(
            False, [], [tr("no link carries VLAN {vlan} between them", vlan=svlan or 1)]
        )
    gw = next((v.id for v in g.vertices.values() if v.kind == "gateway"), None)
    if gw is None:
        return PathExplanation(False, [], [tr("different VLANs and no gateway known")], known=False)
    first = l2_path(g, a, gw, svlan)
    if not first:
        return PathExplanation(
            False, [], [tr("source cannot reach the gateway in VLAN {vlan}", vlan=svlan or 1)]
        )
    steps.append(
        tr(
            "VLAN {vlan} ({network}) to the gateway",
            vlan=svlan or 1,
            network=snet.name if snet else "?",
        )
    )
    allowed, why = firewall_decision(g, snet, dnet, port)
    steps.append(tr("gateway: {why}", why=why))
    if not allowed:
        return PathExplanation(False, first, steps)
    second = l2_path(g, gw, b, dvlan)
    if not second:
        steps.append(tr("no link carries VLAN {vlan} to the target", vlan=dvlan or 1))
        return PathExplanation(False, first, steps)
    steps.append(
        tr(
            "VLAN {vlan} ({network}) to the target",
            vlan=dvlan or 1,
            network=dnet.name if dnet else "?",
        )
    )
    return PathExplanation(True, hops(first + second[1:]), steps)
