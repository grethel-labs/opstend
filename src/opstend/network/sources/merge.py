"""Join what several network sources report into one picture.

Rules, in this order:

- **Devices** are the same when they share a MAC address (their own or one of `macs`),
  an LLDP chassis id or, at the same site, a management address. The source of the
  highest priority (`registry.RANK`: controllers, then routers and firewalls, then
  SNMP) gives the id, the name and the ports; the others fill what it
  does not know, and LLDP neighbours they see on a port of the same name.
- **Networks** are the same when they have the same subnet at the same site; a VLAN a
  switch reports without a subnet joins the network of that site with the same VLAN id.
- **Clients** are the same when they have the same MAC address. A MAC address that
  belongs to a device is not a client. Where a client is attached comes from the source
  that sees it on an edge port (no LLDP neighbour, not an uplink): a switch reached
  through another switch sees the client only on its uplink.
- **DHCP leases** give clients their address and name when no other source does; a
  lease without a client becomes one. A client then belongs to the network whose subnet
  holds its address, or else to the network of its VLAN.
- Firewall rules, port forwards and VPN tunnels are kept as each source reports them.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field

from opstend.core.models import (
    REMOTE_ACCESS,
    Client,
    Device,
    DeviceKind,
    FirewallRule,
    Health,
    Network,
    PortForward,
    Tunnel,
)
from opstend.network.sources import SourceSnapshot, norm_mac


@dataclass
class Report:
    """One source's snapshot, with who reported it."""

    source_id: str
    source_type: str
    site: str
    snapshot: SourceSnapshot


@dataclass
class Merged:
    devices: list[Device] = field(default_factory=list)
    networks: list[Network] = field(default_factory=list)
    clients: list[Client] = field(default_factory=list)
    firewall: list[FirewallRule] = field(default_factory=list)
    forwards: list[PortForward] = field(default_factory=list)
    tunnels: list[Tunnel] = field(default_factory=list)

    def docs(self) -> dict[str, dict[str, dict[str, object]]]:
        """The store kinds this replaces, by id."""
        return {
            "device": {d.id: d.model_dump(mode="json") for d in self.devices},
            "network": {n.id: n.model_dump(mode="json") for n in self.networks},
            "client": {c.mac: c.model_dump(mode="json") for c in self.clients},
            "firewall": {r.id: r.model_dump(mode="json") for r in self.firewall},
            "forward": {f.id: f.model_dump(mode="json") for f in self.forwards},
            "tunnel": {t.id: t.model_dump(mode="json") for t in self.tunnels},
        }


class _Groups:
    """Union-find over items that share a key."""

    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def join(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            # The earlier item stays the root: it has the higher priority.
            self.parent[max(ra, rb)] = min(ra, rb)


def _device_keys(d: Device, site: str) -> list[str]:
    keys = [f"mac:{m}" for m in (norm_mac(x) for x in [d.mac, *d.macs]) if m]
    if d.chassis_id:
        keys.append(f"chassis:{d.chassis_id.lower()}")
    if d.address:
        keys.append(f"ip:{site}:{d.address}")
    return keys


def _merge_devices(reports: list[Report]) -> list[Device]:
    items: list[Device] = []
    for r in reports:
        for d in r.snapshot.devices:
            d = d.model_copy(deep=True)
            d.mac = norm_mac(d.mac) or d.mac.lower()
            d.macs = [m for m in (norm_mac(x) for x in d.macs) if m and m != d.mac]
            d.site = r.site if d.site in ("", "default") else d.site
            d.sources = d.sources or [r.source_id]
            if d.uplink_mac:
                d.uplink_mac = norm_mac(d.uplink_mac)
            items.append(d)
    groups = _Groups(len(items))
    first: dict[str, int] = {}
    for i, d in enumerate(items):
        for key in _device_keys(d, d.site):
            if key in first:
                groups.join(first[key], i)
            else:
                first[key] = i
    members: dict[int, list[Device]] = {}
    for i, d in enumerate(items):
        members.setdefault(groups.find(i), []).append(d)
    return [_join_devices(group) for _, group in sorted(members.items())]


def _join_devices(group: list[Device]) -> Device:
    base = group[0]
    for other in group[1:]:
        for name in (
            "model", "address", "firmware", "upgrade_to", "uplink_mac", "uplink_port",
            "poe_budget_watts", "chassis_id", "observed",
        ):  # fmt: skip
            if not getattr(base, name) and getattr(other, name):
                setattr(base, name, getattr(other, name))
        if DeviceKind(base.kind) == DeviceKind.OTHER:
            base.kind = other.kind
        if Health(base.health) == Health.UNKNOWN:
            base.health = other.health
        if not base.ports:
            base.ports = other.ports
        else:
            by_name = {p.name: p for p in base.ports}
            for port in other.ports:
                mine = by_name.get(port.name)
                if mine is not None and mine.lldp is None and port.lldp is not None:
                    mine.lldp = port.lldp
        for mac in [other.mac, *other.macs]:
            if mac and mac != base.mac and mac not in base.macs:
                base.macs.append(mac)
        base.sources += [s for s in other.sources if s not in base.sources]
    return base


def _net_key(n: Network, site: str) -> str | None:
    if n.subnet:
        try:
            return f"{site}:{ipaddress.ip_network(n.subnet, strict=False)}"
        except ValueError:
            return f"{site}:{n.subnet}"
    return None


def _merge_networks(reports: list[Report]) -> tuple[list[Network], dict[str, str]]:
    """The networks, and which id each folded network now has."""
    kept: dict[str, Network] = {}
    site_of: dict[str, str] = {}
    renamed: dict[str, str] = {}
    later: list[tuple[str, Network]] = []
    for r in reports:
        for n in r.snapshot.networks:
            n = n.model_copy(deep=True)
            n.source = n.source or r.source_type
            n.source_id = n.source_id or r.source_id
            key = _net_key(n, r.site)
            if key is None:
                later.append((r.site, n))
                continue
            if key in kept:
                base = kept[key]
                renamed[n.id] = base.id
                for name in ("vlan", "gateway", "dhcp_start", "dhcp_stop"):
                    if getattr(base, name) is None and getattr(n, name) is not None:
                        setattr(base, name, getattr(n, name))
                continue
            kept[key] = n
            site_of[n.id] = r.site
    out = list(kept.values())
    for site, n in later:
        same = next(
            (
                k
                for k in out
                if site_of.get(k.id) == site
                and (k.vlan or 1) == (n.vlan or 1)
                and REMOTE_ACCESS not in (k.purpose, n.purpose)
            ),
            None,
        )
        if same is not None:
            renamed[n.id] = same.id
            continue
        out.append(n)
        site_of[n.id] = site
    return out, renamed


def _network_of(ip: str | None, networks: list[Network]) -> Network | None:
    if not ip:
        return None
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return None
    for n in networks:
        if not n.subnet:
            continue
        try:
            if addr in ipaddress.ip_network(n.subnet, strict=False):
                return n
        except ValueError:
            continue
    return None


def _merge_clients(
    reports: list[Report], devices: list[Device], networks: list[Network], renamed: dict[str, str]
) -> list[Client]:
    owner: dict[str, Device] = {}
    for d in devices:
        for mac in [d.mac, *d.macs]:
            owner[mac] = d
    addresses = {d.address for d in devices if d.address}

    def edge(c: Client) -> bool:
        dev = owner.get(c.device_mac or "")
        if dev is None:
            return False
        if not c.wired:
            return True
        port = next((p for p in dev.ports if p.index == c.port), None)
        return port is None or (port.lldp is None and not port.is_uplink)

    found: dict[str, Client] = {}
    attached: dict[str, bool] = {}
    for r in reports:
        for c in r.snapshot.clients:
            found_mac = norm_mac(c.mac)
            if found_mac is None or found_mac in owner:
                continue
            mac = found_mac
            c = c.model_copy(deep=True)
            c.mac = mac
            c.sources = c.sources or [r.source_id]
            if c.device_mac:
                dev = owner.get(norm_mac(c.device_mac) or "")
                c.device_mac = dev.mac if dev else norm_mac(c.device_mac)
            if c.network_id in renamed:
                c.network_id = renamed[c.network_id]
            base = found.get(mac)
            if base is None:
                found[mac] = c
                attached[mac] = edge(c)
                continue
            for name in ("name", "ip", "network_id", "vlan", "guest_id", "last_seen"):
                if getattr(base, name) is None and getattr(c, name) is not None:
                    setattr(base, name, getattr(c, name))
            better = edge(c) and not attached[mac]
            if c.device_mac and (base.device_mac is None or better):
                base.device_mac, base.port, base.wired = c.device_mac, c.port, c.wired
                base.signal_dbm = c.signal_dbm if not c.wired else None
                attached[mac] = edge(c)
            base.sources += [s for s in c.sources if s not in base.sources]
        for lease in r.snapshot.leases:
            leased = norm_mac(lease.mac)
            if leased is None or leased in owner:
                continue
            mac = leased
            client = found.setdefault(mac, Client(mac=mac, sources=[]))
            attached.setdefault(mac, False)
            client.ip = client.ip or lease.ip
            client.name = client.name or lease.hostname
            if r.source_id not in client.sources:
                client.sources.append(r.source_id)
    out = []
    for c in found.values():
        if c.ip in addresses:
            continue  # the management address of a device
        if c.network_id is None:
            net = _network_of(c.ip, networks) or next(
                (n for n in networks if c.vlan is not None and n.vlan == c.vlan and n.subnet),
                None,
            )
            if net is not None:
                c.network_id = net.id
                c.vlan = c.vlan if c.vlan is not None else net.vlan
        out.append(c)
    return out


def merge(reports: list[Report]) -> Merged:
    """One picture of the network from the reports."""
    from opstend.network.sources.registry import RANK

    reports = sorted(reports, key=lambda r: RANK.get(r.source_type, 9))
    devices = _merge_devices(reports)
    networks, renamed = _merge_networks(reports)
    clients = _merge_clients(reports, devices, networks, renamed)
    firewall: list[FirewallRule] = []
    forwards: list[PortForward] = []
    tunnels: list[Tunnel] = []
    for r in reports:
        for rule in r.snapshot.firewall:
            rule = rule.model_copy()
            rule.source = rule.source or r.source_type
            rule.source_id = rule.source_id or r.source_id
            rule.src = renamed.get(rule.src, rule.src)
            rule.dst = renamed.get(rule.dst, rule.dst)
            firewall.append(rule)
        for fwd in r.snapshot.forwards:
            fwd = fwd.model_copy()
            fwd.source = fwd.source or r.source_type
            fwd.source_id = fwd.source_id or r.source_id
            forwards.append(fwd)
        for tunnel in r.snapshot.tunnels:
            tunnel = tunnel.model_copy()
            tunnel.source = tunnel.source or r.source_type
            tunnel.source_id = tunnel.source_id or r.source_id
            tunnels.append(tunnel)
    return Merged(devices, networks, clients, firewall, forwards, tunnels)
