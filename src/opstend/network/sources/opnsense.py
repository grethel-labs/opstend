"""An OPNsense firewall as a network source, through its official REST API.

Interface: the **OPNsense API** (https://docs.opnsense.org/development/api.html), HTTP
Basic authentication with an API key and secret of a dedicated user, JSON answers. Read
only; these calls, as documented for OPNsense 26.7:

| Call | What OpsTend takes |
| --- | --- |
| `GET /api/diagnostics/system/system_information` | name and version |
| `GET /api/interfaces/overview/interfaces_info` | interfaces: device, MAC, state, media, IPv4 addresses, VLAN tag |
| `GET /api/interfaces/vlan_settings/search_item` | VLANs, also those not assigned to an interface |
| `GET /api/diagnostics/interface/get_arp` | the ARP table: MAC, address, host name |
| `GET /api/diagnostics/interface/get_ndp` | the NDP table (IPv6 neighbours) |
| `GET /api/kea/leases4/search`, `GET /api/dnsmasq/leases/search` | DHCP leases of Kea or Dnsmasq, whichever runs |
| `GET /api/firewall/alias/search_item` | aliases, to name the networks in rules |
| `GET /api/firewall/filter/search_rule` | filter rules (since 26.1 also those made in the GUI) |
| `GET /api/firewall/d_nat/search_rule` | port forwards (destination NAT) |

A call the user may not make (403) or the system does not have (404) leaves that part
empty and is reported as a gap.
"""

from __future__ import annotations

import ipaddress
import re
from datetime import UTC, datetime
from typing import Any

import httpx

from opstend.core.models import (
    Client,
    Device,
    DeviceKind,
    FirewallRule,
    Health,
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

ALL = {"current": 1, "rowCount": -1}  # every row of a search in one answer
SPEED = re.compile(r"(\d+)(?:base|G?baseT)", re.IGNORECASE)


def _rows(answer: Any) -> list[dict[str, Any]]:
    if isinstance(answer, dict):
        rows = answer.get("rows", [])
        return [r for r in rows if isinstance(r, dict)]
    if isinstance(answer, list):
        return [r for r in answer if isinstance(r, dict)]
    return []


def _speed(media: str) -> int | None:
    found = SPEED.search(media or "")
    if not found:
        return None
    value = int(found.group(1))
    return value * 1000 if "gbase" in found.group(0).lower() else value


def _vlan(value: Any) -> int | None:
    try:
        vid = int(str(value))
    except ValueError:
        return None
    return vid if 1 <= vid <= 4094 else None


def parse(
    sid: str,
    site: str,
    info: dict[str, Any],
    interfaces: list[dict[str, Any]],
    vlans: list[dict[str, Any]],
    arp: list[dict[str, Any]],
    ndp: list[dict[str, Any]],
    leases: list[dict[str, Any]],
    aliases: list[dict[str, Any]],
    rules: list[dict[str, Any]],
    forwards: list[dict[str, Any]],
) -> SourceSnapshot:
    """The answers as OpsTend's models. Pure, for tests."""
    networks: list[Network] = []
    names: dict[str, str] = {}  # interface identifier (lan, opt1) -> network name
    ports: list[Port] = []
    macs: list[str] = []
    way_out: set[str] = set()  # devices of interfaces with a gateway (WAN)
    for row in interfaces:
        mac = norm_mac(row.get("macaddr"))
        if mac and mac not in macs:
            macs.append(mac)
        ident = str(row.get("identifier") or "")
        descr = str(row.get("description") or ident.upper())
        if ident:
            names[ident] = descr
        tag = _vlan(row.get("vlan_tag")) if row.get("vlan_tag") is not None else None
        # A network card; loopback, VLAN and other virtual interfaces are no ports.
        # Older versions do not say `is_physical`.
        physical = row.get("is_physical")
        if physical is None:
            physical = not tag and "_vlan" not in str(row.get("device"))
        if physical and row.get("device"):
            ports.append(
                Port(
                    index=len(ports) + 1,
                    name=str(row.get("device")),
                    up=row.get("status") == "up",
                    speed_mbps=_speed(str(row.get("media", ""))),
                    profile=descr if ident else None,
                )
            )
        if row.get("gateways") and row.get("device"):
            way_out.add(str(row["device"]))
        if not ident or row.get("gateways"):
            continue  # not assigned, or the way out (WAN)
        for entry in row.get("ipv4") or []:
            try:
                iface = ipaddress.ip_interface(str(entry.get("ipaddr", "")))
            except ValueError:
                continue
            if iface.ip.is_loopback:
                continue
            networks.append(
                Network(
                    id=f"{sid}:{ident}",
                    name=descr,
                    vlan=tag,
                    subnet=str(iface.network),
                    gateway=str(iface.ip),
                    source="opnsense",
                    source_id=sid,
                )
            )
            break
    known = {n.vlan for n in networks if n.vlan}
    for row in vlans:
        tag = _vlan(row.get("tag"))
        if tag and tag not in known:
            known.add(tag)
            networks.append(
                Network(
                    id=f"{sid}:vlan{tag}",
                    name=str(row.get("descr") or f"VLAN {tag}"),
                    vlan=tag,
                    source="opnsense",
                    source_id=sid,
                )
            )

    versions = info.get("versions") or []
    version = str(versions[0]) if versions else ""
    found = re.search(r"(\d+\.\d+(?:\.\d+)?)", version)
    own = macs[0] if macs else ""
    device = Device(
        id=f"opnsense:{own}",
        name=str(info.get("name") or "OPNsense").split(".")[0],
        kind=DeviceKind.GATEWAY,
        mac=own,
        model="OPNsense",
        firmware=found.group(1) if found else version,
        health=Health.OK,
        ports=ports,
        site=site,
        macs=macs[1:],
        observed=Observed(source="opnsense-api"),
    )

    # Clients: what the firewall sees on its own networks, not the neighbours on the
    # way out (the provider's router and others on the WAN).
    clients: dict[str, Client] = {}
    for row in arp:
        mac = norm_mac(row.get("mac"))
        if mac is None or mac in macs or str(row.get("intf") or "") in way_out:
            continue
        clients[mac] = Client(mac=mac, ip=row.get("ip") or None, name=row.get("hostname") or None)
    for row in ndp:
        mac = norm_mac(row.get("mac"))
        if mac is None or mac in macs or mac in clients or str(row.get("intf") or "") in way_out:
            continue
        try:  # a link-local address (fe80::…%vtnet0) says nothing about where a client is
            ip6 = ipaddress.IPv6Address(str(row.get("ip") or "").split("%")[0])
        except ValueError:
            continue
        clients[mac] = Client(mac=mac, ip=None if ip6.is_link_local else str(ip6))

    out_leases = []
    for row in leases:
        mac = norm_mac(row.get("hwaddr"))
        ip = str(row.get("address") or "")
        if mac is None or not ip or ":" in ip:
            continue  # IPv6 leases are named by DUID, not MAC
        expire = row.get("expire")
        out_leases.append(
            Lease(
                mac=mac,
                ip=ip,
                hostname=row.get("hostname") or None,
                expires=datetime.fromtimestamp(int(str(expire)), UTC)
                if str(expire or "").isdigit()
                else None,
            )
        )

    subnets = {n.subnet: n.name for n in networks if n.subnet}
    alias_net: dict[str, str] = {}
    for a in aliases:
        content = [c for c in str(a.get("content", "")).split("\n") if c.strip()]
        if len(content) == 1 and content[0] in subnets:
            alias_net[str(a.get("name"))] = subnets[content[0]]

    def ref(value: Any, label: Any = None) -> str:
        text = str(value or "any")
        if text in ("any", ""):
            return "any"
        if text in names:
            return f"net:{names[text]}"
        if text in alias_net:
            return f"net:{alias_net[text]}"
        if text in subnets:
            return f"net:{subnets[text]}"
        # OPNsense's own name for what it means, for example "WAN address" for `wanip`
        return str(label or text)

    out_rules = []
    for i, r in enumerate(rules):
        uuid = str(r.get("uuid") or i)
        action = str(r.get("action", "")).lower()
        if r.get("is_automatic") or action not in ("pass", "block", "reject"):
            continue  # rules OPNsense makes itself (anti-lockout, DHCP, default deny)
        out_rules.append(
            FirewallRule(
                id=f"{sid}:{uuid}",
                name=str(r.get("description") or r.get("descr") or uuid),
                action=RuleAction.ALLOW if action == "pass" else RuleAction.DROP,
                src=ref(r.get("source_net"), r.get("%source_net")),
                dst=ref(r.get("destination_net"), r.get("%destination_net")),
                protocol=str(r.get("protocol") or "any").lower(),
                ports=str(r.get("destination_port") or "") or None,
                enabled=str(r.get("enabled", "1")) == "1",
                order=int(str(r.get("sequence") or i))
                if str(r.get("sequence") or i).isdigit()
                else i,
                source="opnsense",
                source_id=sid,
            )
        )

    out_forwards = [
        PortForward(
            id=f"{sid}:{f.get('uuid') or i}",
            name=str(f.get("descr") or ""),
            protocol=str(f.get("protocol") or "tcp").lower(),
            interface=str(f.get("interface") or ""),
            external_port=str(f.get("destination.port") or ""),
            target=str(f.get("target") or ""),
            target_port=str(f.get("local-port") or f.get("destination.port") or ""),
            enabled=str(f.get("disabled", "0")) != "1",
            source="opnsense",
            source_id=sid,
        )
        for i, f in enumerate(forwards)
        # automatic rules (anti-lockout) and "no redirect" rules forward nothing
        if not f.get("is_automatic") and str(f.get("nordr", "0")) != "1" and f.get("target")
    ]
    return SourceSnapshot(
        devices=[device],
        networks=networks,
        clients=list(clients.values()),
        leases=out_leases,
        firewall=out_rules,
        forwards=out_forwards,
    )


class Opnsense(ReadOnly):
    """An OPNsense firewall (see the module docstring for the calls)."""

    type = "opnsense"
    reads = frozenset(
        {Read.DEVICES, Read.PORTS, Read.CLIENTS, Read.NETWORKS, Read.FIREWALL,
         Read.PORT_FORWARDS, Read.DHCP_LEASES}
    )  # fmt: skip

    def __init__(
        self,
        source_id: str,
        name: str,
        url: str,
        key: str,
        secret: str,
        *,
        cert_pem: str | None = None,
        site: str = "default",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.id, self.name, self.site = source_id, name, site
        self._client = client(url, cert_pem, auth=(key, secret), transport=transport)

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return check(await self._client.get(path, params=params))

    async def _optional(self, gaps: list[str], read: Read, path: str) -> list[dict[str, Any]]:
        try:
            return _rows(await self._get(path, ALL))
        except SourceError as exc:
            if exc.problem in (Problem.PERMISSION, Problem.ANSWER):
                if read.value not in gaps:
                    gaps.append(read.value)
                return []
            raise

    async def snapshot(self) -> SourceSnapshot:
        gaps: list[str] = []
        info = await self._get("/api/diagnostics/system/system_information")
        interfaces = _rows(await self._get("/api/interfaces/overview/interfaces_info", ALL))
        vlans = await self._optional(
            gaps, Read.NETWORKS, "/api/interfaces/vlan_settings/search_item"
        )
        arp = await self._optional(gaps, Read.CLIENTS, "/api/diagnostics/interface/get_arp")
        ndp = await self._optional(gaps, Read.CLIENTS, "/api/diagnostics/interface/get_ndp")
        leases: list[dict[str, Any]] = []
        failed = 0
        for path in ("/api/kea/leases4/search", "/api/dnsmasq/leases/search"):
            missing: list[str] = []
            leases += await self._optional(missing, Read.DHCP_LEASES, path)
            failed += bool(missing)
        if failed == 2:  # usually one of the two DHCP servers runs; neither answered
            gaps.append(Read.DHCP_LEASES.value)
        aliases = await self._optional(gaps, Read.FIREWALL, "/api/firewall/alias/search_item")
        rules = await self._optional(gaps, Read.FIREWALL, "/api/firewall/filter/search_rule")
        forwards = await self._optional(gaps, Read.PORT_FORWARDS, "/api/firewall/d_nat/search_rule")
        snap = parse(
            self.id, self.site, info if isinstance(info, dict) else {}, interfaces, vlans,
            arp, ndp, leases, aliases, rules, forwards,
        )  # fmt: skip
        snap.gaps = gaps
        return snap

    async def close(self) -> None:
        await self._client.aclose()
