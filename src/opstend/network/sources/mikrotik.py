"""A MikroTik router or switch (RouterOS v7) as a network source, through its REST API.

Interface: the **RouterOS REST API** (https://help.mikrotik.com/docs/spaces/ROS/pages/47579162/REST+API),
HTTPS with HTTP Basic authentication of a dedicated user in a group with the `read`,
`api` and `rest-api` policies. Read only, `GET` on these menus:

| Menu | What OpsTend takes |
| --- | --- |
| `/rest/system/identity`, `/rest/system/resource` | name, model (board), RouterOS version |
| `/rest/interface` | Ethernet ports with state, MAC address and errors |
| `/rest/interface/vlan`, `/rest/interface/bridge/vlan`, `/rest/interface/bridge/port` | VLANs; which bridge port carries which VLAN, tagged or not, and its native VLAN |
| `/rest/interface/bridge/host` | MAC addresses learned on bridge ports (where clients are) |
| `/rest/ip/neighbor` | neighbours on ports (LLDP, CDP, MNDP) |
| `/rest/ip/address` | the router's subnets |
| `/rest/ip/route` (default routes only) | the way out, which is not one of the router's networks |
| `/rest/ip/arp`, `/rest/ip/dhcp-server/lease` | addresses of clients, DHCP leases |
| `/rest/interface/wifi/registration-table` | wireless clients (only where the WiFi package is installed) |
| `/rest/ip/firewall/filter`, `/rest/ip/firewall/nat` | filter rules of the `forward` chain; port forwards (`dst-nat`) |

RouterOS gives every value as text (`"true"`, `"1500"`); lists are comma separated.
"""

from __future__ import annotations

import contextlib
import ipaddress
import re
from typing import Any

import httpx

from opstend.core.models import (
    Client,
    Device,
    DeviceKind,
    FirewallRule,
    Health,
    Lldp,
    Network,
    Observed,
    Port,
    PortForward,
    RuleAction,
)
from opstend.network.sources import (
    Lease,
    Problem,
    Read,
    ReadOnly,
    SourceError,
    SourceSnapshot,
    norm_mac,
)
from opstend.network.sources.http import check, client


def _true(value: Any) -> bool:
    return str(value).lower() in ("true", "yes")


def _list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value]
    return [v.strip() for v in str(value or "").split(",") if v.strip()]


def _vids(value: Any) -> list[int]:
    out: list[int] = []
    for part in _list(value):
        if "-" in part:
            lo, _, hi = part.partition("-")
            if lo.isdigit() and hi.isdigit() and int(hi) - int(lo) < 4096:
                out += range(int(lo), int(hi) + 1)
        elif part.isdigit():
            out.append(int(part))
    return out


def _int(value: Any) -> int:
    text = re.sub(r"[^0-9-]", "", str(value or "").split("@")[0])
    try:
        return int(text)
    except ValueError:
        return 0


def parse(
    sid: str,
    site: str,
    identity: dict[str, Any],
    resource: dict[str, Any],
    interfaces: list[dict[str, Any]],
    vlan_ifaces: list[dict[str, Any]],
    bridge_vlans: list[dict[str, Any]],
    bridge_ports: list[dict[str, Any]],
    hosts: list[dict[str, Any]],
    neighbors: list[dict[str, Any]],
    addresses: list[dict[str, Any]],
    arp: list[dict[str, Any]],
    leases: list[dict[str, Any]],
    wireless: list[dict[str, Any]],
    filters: list[dict[str, Any]],
    nat: list[dict[str, Any]],
    routes: list[dict[str, Any]] | None = None,
) -> SourceSnapshot:
    """The answers as OpsTend's models. Pure, for tests."""
    ether = sorted(
        (i for i in interfaces if i.get("type") == "ether"), key=lambda i: str(i.get("name"))
    )
    index = {str(i["name"]): n + 1 for n, i in enumerate(ether)}
    native = {str(p.get("interface")): _int(p.get("pvid")) or 1 for p in bridge_ports}
    tagged: dict[str, list[int]] = {}
    for bv in bridge_vlans:
        if _true(bv.get("disabled")):
            continue
        for name in _list(bv.get("current-tagged") or bv.get("tagged")):
            tagged.setdefault(name, []).extend(_vids(bv.get("vlan-ids")))
    lldp: dict[str, Lldp] = {}
    stations: set[str] = set()  # ports whose neighbour is an end device, not a switch
    for n in neighbors:
        port = str(n.get("interface", "")).split(",")[0]
        mac = norm_mac(n.get("mac-address"))
        if port in index and mac and port not in lldp:  # the first neighbour of a port
            lldp[port] = Lldp(
                chassis=mac, port=str(n.get("interface-name") or ""), name=n.get("identity") or None
            )
            caps = set(_list(n.get("system-caps-enabled")))
            if caps and not caps & {
                "bridge",
                "router",
                "wlan-ap",
                "repeater",
                "docsis-cable-device",
            }:
                stations.add(port)
    ports = [
        Port(
            index=index[str(i["name"])],
            name=str(i["name"]),
            up=_true(i.get("running")) and not _true(i.get("disabled")),
            native_vlan=native.get(str(i["name"])),
            tagged_vlans=sorted(set(tagged.get(str(i["name"]), []))),
            profile=str(i.get("comment") or "") or None,
            rx_errors=_int(i.get("rx-error")),
            tx_errors=_int(i.get("tx-error")),
            lldp=lldp.get(str(i["name"])),
        )
        for i in ether
    ]
    macs: list[str] = []
    for i in [*(x for x in interfaces if x.get("type") == "bridge"), *ether]:
        mac = norm_mac(i.get("mac-address"))
        if mac and mac not in macs:
            macs.append(mac)
    own = macs[0] if macs else ""
    version = str(resource.get("version", "")).split(" ")[0]
    device = Device(
        id=f"mikrotik:{own}",
        name=str(identity.get("name") or "MikroTik"),
        kind=DeviceKind.GATEWAY,
        mac=own,
        model=str(resource.get("board-name") or ""),
        firmware=version,
        health=Health.OK,
        ports=ports,
        site=site,
        macs=macs[1:],
        observed=Observed(source="routeros-rest"),
    )

    vlan_of = {str(v.get("name")): _int(v.get("vlan-id")) for v in vlan_ifaces}
    # The way out: interfaces of active default routes ("10.0.0.1%ether1"), and the
    # interface whose subnet holds such a gateway.
    gateways: list[ipaddress.IPv4Address] = []
    way_out: set[str] = set()
    for r in routes or []:
        if str(r.get("dst-address")) != "0.0.0.0/0" or not _true(r.get("active", "true")):
            continue
        hop = str(r.get("immediate-gw") or "")
        if "%" in hop:
            way_out.add(hop.split("%", 1)[1])
        with contextlib.suppress(ValueError):
            gateways.append(ipaddress.IPv4Address(str(r.get("gateway") or "").split("%")[0]))
    networks: list[Network] = []
    net_of_iface: dict[str, str] = {}
    for a in addresses:
        if _true(a.get("disabled")) or _true(a.get("dynamic")):
            continue  # a dynamic address comes from a DHCP client: the way out
        try:
            iface = ipaddress.IPv4Interface(str(a.get("address")))
        except ValueError:
            continue
        name = str(a.get("interface") or "")
        if name in way_out or any(gw in iface.network for gw in gateways):
            way_out.add(name)
            continue
        net = Network(
            id=f"{sid}:{name}:{iface.network}",
            name=name,
            vlan=vlan_of.get(name) or None,
            subnet=str(iface.network),
            gateway=str(iface.ip),
            source="mikrotik",
            source_id=sid,
        )
        networks.append(net)
        net_of_iface.setdefault(name, net.name)
    known = {n.vlan for n in networks if n.vlan}
    for name, vid in vlan_of.items():
        if vid and vid not in known:
            known.add(vid)
            networks.append(
                Network(
                    id=f"{sid}:vlan{vid}", name=name, vlan=vid, source="mikrotik", source_id=sid
                )
            )

    clients: dict[str, Client] = {}
    for h in hosts:
        mac = norm_mac(h.get("mac-address"))
        port = str(h.get("on-interface") or h.get("interface") or "")
        # A port with an LLDP neighbour leads to another device: what it learned there
        # is behind that device. A neighbour that is an end device (a server running
        # lldpd says "station-only") is itself the client on that port.
        behind = port in lldp and not (port in stations and lldp[port].chassis == mac)
        if mac is None or _true(h.get("local")) or mac in macs or port not in index or behind:
            continue
        vid = _int(h.get("vid"))
        clients[mac] = Client(
            mac=mac, device_mac=own or None, port=index[port], wired=True,
            vlan=None if vid in (0, 1) else vid,
        )  # fmt: skip
    for w in wireless:
        mac = norm_mac(w.get("mac-address"))
        if mac is None:
            continue
        c = clients.setdefault(mac, Client(mac=mac))
        c.wired, c.device_mac, c.port = False, own or None, None
        signal = _int(w.get("signal") or w.get("signal-strength"))
        c.signal_dbm = signal or None
    for row in arp:
        mac = norm_mac(row.get("mac-address"))
        if mac is None or mac in macs or not _true(row.get("complete", "true")):
            continue
        if str(row.get("interface") or "") in way_out:
            continue  # a neighbour on the way out, not a client
        c = clients.setdefault(mac, Client(mac=mac))
        c.ip = c.ip or str(row.get("address") or "") or None
    out_leases = [
        Lease(mac=mac, ip=str(row["address"]), hostname=row.get("host-name") or None)
        for row in leases
        if (mac := norm_mac(row.get("mac-address")))
        and row.get("address")
        and str(row.get("status", "bound")) == "bound"
    ]

    subnets = {n.subnet: n.name for n in networks if n.subnet}

    def ref(address: Any, iface: Any) -> str:
        if iface and str(iface) in net_of_iface:
            return f"net:{net_of_iface[str(iface)]}"
        text = str(address or "")
        return f"net:{subnets[text]}" if text in subnets else text or "any"

    rules = [
        FirewallRule(
            id=f"{sid}:{f.get('.id') or n}",
            name=str(f.get("comment") or f"{f.get('chain')} #{n + 1}"),
            action=RuleAction.ALLOW if f.get("action") in ("accept", "fasttrack-connection")
            else RuleAction.DROP,
            src=ref(f.get("src-address"), f.get("in-interface")),
            dst=ref(f.get("dst-address"), f.get("out-interface")),
            protocol=str(f.get("protocol") or "any"),
            ports=str(f.get("dst-port") or "") or None,
            enabled=not _true(f.get("disabled")),
            order=n,
            source="mikrotik",
            source_id=sid,
        )
        for n, f in enumerate(filters)
        if f.get("chain") == "forward"
        and f.get("action") in ("accept", "drop", "reject", "fasttrack-connection")
        and not f.get("connection-state")
    ]  # fmt: skip
    forwards = [
        PortForward(
            id=f"{sid}:{f.get('.id') or n}",
            name=str(f.get("comment") or ""),
            protocol=str(f.get("protocol") or "tcp"),
            interface=str(f.get("in-interface") or f.get("in-interface-list") or ""),
            external_port=str(f.get("dst-port") or ""),
            target=str(f.get("to-addresses") or ""),
            target_port=str(f.get("to-ports") or f.get("dst-port") or ""),
            enabled=not _true(f.get("disabled")),
            source="mikrotik",
            source_id=sid,
        )
        for n, f in enumerate(nat)
        if f.get("chain") == "dstnat" and f.get("action") == "dst-nat"
    ]
    return SourceSnapshot(
        devices=[device],
        networks=networks,
        clients=list(clients.values()),
        leases=out_leases,
        firewall=rules,
        forwards=forwards,
    )


class Mikrotik(ReadOnly):
    """A RouterOS v7 device (see the module docstring for the menus)."""

    type = "mikrotik"
    reads = frozenset(
        {Read.DEVICES, Read.PORTS, Read.LINKS, Read.CLIENTS, Read.NETWORKS, Read.FIREWALL,
         Read.PORT_FORWARDS, Read.DHCP_LEASES}
    )  # fmt: skip

    def __init__(
        self,
        source_id: str,
        name: str,
        url: str,
        username: str,
        password: str,
        *,
        cert_pem: str | None = None,
        site: str = "default",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.id, self.name, self.site = source_id, name, site
        self._client = client(url, cert_pem, auth=(username, password), transport=transport)

    async def _get(self, path: str) -> Any:
        return check(await self._client.get(f"/rest{path}"))

    async def _list(self, gaps: list[str], read: Read | None, path: str) -> list[dict[str, Any]]:
        try:
            found = await self._get(path)
        except SourceError as exc:
            if exc.problem not in (Problem.PERMISSION, Problem.ANSWER):
                raise
            if read is not None and read.value not in gaps:
                gaps.append(read.value)
            return []
        return [x for x in found if isinstance(x, dict)] if isinstance(found, list) else []

    async def snapshot(self) -> SourceSnapshot:
        gaps: list[str] = []
        identity = await self._get("/system/identity")
        resource = await self._get("/system/resource")
        interfaces = await self._list(gaps, Read.PORTS, "/interface")
        parts = {
            "vlan": (Read.NETWORKS, "/interface/vlan"),
            "bvlan": (Read.PORTS, "/interface/bridge/vlan"),
            "bport": (Read.PORTS, "/interface/bridge/port"),
            "hosts": (Read.CLIENTS, "/interface/bridge/host"),
            "neighbors": (Read.LINKS, "/ip/neighbor"),
            "addresses": (Read.NETWORKS, "/ip/address"),
            "arp": (Read.CLIENTS, "/ip/arp"),
            "leases": (Read.DHCP_LEASES, "/ip/dhcp-server/lease"),
            "filters": (Read.FIREWALL, "/ip/firewall/filter"),
            "nat": (Read.PORT_FORWARDS, "/ip/firewall/nat"),
        }
        got = {key: await self._list(gaps, read, path) for key, (read, path) in parts.items()}
        # Without the WiFi package the menu does not exist: nothing to report.
        wireless = await self._list([], None, "/interface/wifi/registration-table")
        # Only to tell the way out; without it every subnet is listed.
        routes = await self._list([], None, "/ip/route?dst-address=0.0.0.0/0")
        snap = parse(
            self.id, self.site, identity if isinstance(identity, dict) else {},
            resource if isinstance(resource, dict) else {}, interfaces, got["vlan"],
            got["bvlan"], got["bport"], got["hosts"], got["neighbors"], got["addresses"],
            got["arp"], got["leases"], wireless, got["filters"], got["nat"], routes,
        )  # fmt: skip
        snap.gaps = gaps
        return snap

    async def close(self) -> None:
        await self._client.aclose()
