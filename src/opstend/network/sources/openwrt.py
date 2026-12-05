"""An OpenWrt router or access point as a network source, through ubus over HTTP.

Interface: **ubus over HTTP**, the JSON-RPC 2.0 path LuCI itself uses (`POST /ubus`,
served by uhttpd with rpcd; https://openwrt.org/docs/techref/ubus). OpsTend signs in
with `session login` as a dedicated rpcd account whose ACL allows only these calls:

| Object, method | What OpsTend takes |
| --- | --- |
| `system board` | host name, model, OpenWrt version |
| `network.device status` | devices: Ethernet ports with carrier and speed, bridges and their members, VLAN devices |
| `network.interface dump` | interfaces with IPv4 addresses (networks); one with a default route is the way out and not listed |
| `uci get` (`network`, type `bridge-vlan`) | which bridge port carries which VLAN, tagged or not (DSA) |
| `luci-rpc getDHCPLeases` | DHCP leases |
| `luci-rpc getHostHints` | addresses and names of the machines the router knows |
| `iwinfo devices`, `iwinfo assoclist` | wireless clients with their signal |

Read only. A call the ACL does not allow leaves that part empty and is reported as a
gap.
"""

from __future__ import annotations

import ipaddress
import itertools
from typing import Any

import httpx

from opstend.core.models import Client, Device, DeviceKind, Health, Network, Observed, Port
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

NO_SESSION = "00000000000000000000000000000000"
# ubus status codes (libubus): what a call answers instead of 0
PERMISSION_DENIED, NOT_FOUND, NO_DATA = 6, 4, 5


def _speed(value: Any) -> int | None:
    text = str(value or "").rstrip("FHfh")
    return int(text) if text.isdigit() and int(text) > 0 else None


def _vid(name: str) -> int | None:
    tail = name.rsplit(".", 1)[-1] if "." in name else ""
    return int(tail) if tail.isdigit() and 1 <= int(tail) <= 4094 else None


def parse(
    sid: str,
    site: str,
    board: dict[str, Any],
    devices: dict[str, Any],
    interfaces: list[dict[str, Any]],
    bridge_vlans: dict[str, Any],
    leases: dict[str, Any],
    hints: dict[str, Any],
    stations: dict[str, list[dict[str, Any]]],
) -> SourceSnapshot:
    """The answers as OpenWrt's models. Pure, for tests."""
    ethernet = sorted(
        n for n, d in devices.items() if isinstance(d, dict) and d.get("devtype") == "ethernet"
    )
    index = {name: i + 1 for i, name in enumerate(ethernet)}
    native: dict[str, int] = {}
    tagged: dict[str, list[int]] = {}
    for section in (bridge_vlans.get("values") or {}).values():
        vid = int(str(section.get("vlan", "0"))) if str(section.get("vlan", "")).isdigit() else 0
        if not vid:
            continue
        for member in section.get("ports") or []:
            name, _, flags = str(member).partition(":")
            if "t" in flags:
                tagged.setdefault(name, []).append(vid)
            if "*" in flags or ("t" not in flags and name not in native):
                native[name] = vid
    ports = [
        Port(
            index=index[name],
            name=name,
            up=bool(devices[name].get("carrier")),
            speed_mbps=_speed(devices[name].get("speed")) if devices[name].get("carrier") else None,
            native_vlan=native.get(name),
            tagged_vlans=sorted(tagged.get(name, [])),
            rx_errors=int((devices[name].get("statistics") or {}).get("rx_errors", 0)),
            tx_errors=int((devices[name].get("statistics") or {}).get("tx_errors", 0)),
        )
        for name in ethernet
    ]
    macs: list[str] = []
    for name in ["br-lan", *sorted(devices)]:
        mac = norm_mac((devices.get(name) or {}).get("macaddr"))
        if mac and mac not in macs:
            macs.append(mac)
    own = macs[0] if macs else ""
    release = board.get("release") or {}
    device = Device(
        id=f"openwrt:{own}",
        name=str(board.get("hostname") or "OpenWrt"),
        kind=DeviceKind.GATEWAY,
        mac=own,
        model=str(board.get("model") or ""),
        firmware=" ".join(
            x for x in (str(release.get("version", "")), str(release.get("revision", ""))) if x
        ),
        health=Health.OK,
        ports=ports,
        site=site,
        macs=macs[1:],
        observed=Observed(source="openwrt-ubus"),
    )

    networks = []
    way_out: list[ipaddress.IPv4Network] = []
    for iface in interfaces:
        name = str(iface.get("interface", ""))
        if name == "loopback" or not iface.get("up"):
            continue
        out = any(r.get("mask") == 0 for r in iface.get("route") or [])  # a default route
        for addr in iface.get("ipv4-address") or []:
            try:
                net = ipaddress.IPv4Interface(f"{addr['address']}/{addr['mask']}")
            except (KeyError, ValueError):
                continue
            if out:
                way_out.append(net.network)  # the way out, not a network of this router
                continue
            l3 = str(iface.get("l3_device") or iface.get("device") or "")
            networks.append(
                Network(
                    id=f"{sid}:{name}",
                    name=name,
                    vlan=_vid(l3),
                    subnet=str(net.network),
                    gateway=str(net.ip),
                    source="openwrt",
                    source_id=sid,
                )
            )
            break

    out_leases = [
        Lease(mac=mac, ip=str(row["ipaddr"]), hostname=row.get("hostname") or None)
        for row in leases.get("dhcp_leases") or []
        if (mac := norm_mac(row.get("macaddr"))) and row.get("ipaddr")
    ]
    leased = {lease.mac for lease in out_leases}

    def outside(ip: str) -> bool:
        try:
            return any(ipaddress.IPv4Address(ip) in net for net in way_out)
        except ValueError:
            return False

    # Host hints name what the router knows from ARP, NDP and DHCP. A neighbour only on
    # the way out (the provider's router, other machines on the WAN) is no client here;
    # an access point without networks of its own keeps them all.
    clients: dict[str, Client] = {}
    for mac_text, hint in hints.items():
        mac = norm_mac(mac_text)
        if mac is None or mac in macs or not isinstance(hint, dict):
            continue
        ips = [str(ip) for ip in hint.get("ipaddrs") or hint.get("ipv4") or []]
        inside = [ip for ip in ips if not outside(ip)] if networks else ips
        if not inside and mac not in leased:
            continue
        clients[mac] = Client(
            mac=mac, name=hint.get("name") or None, ip=inside[0] if inside else None
        )
    for _ifname, assoc in stations.items():
        for sta in assoc:
            mac = norm_mac(sta.get("mac"))
            if mac is None:
                continue
            c = clients.setdefault(mac, Client(mac=mac))
            c.wired, c.device_mac, c.port = False, own or None, None
            c.signal_dbm = int(sta["signal"]) if isinstance(sta.get("signal"), int) else None
    return SourceSnapshot(
        devices=[device], networks=networks, clients=list(clients.values()), leases=out_leases
    )


class OpenWrt(ReadOnly):
    """An OpenWrt device (see the module docstring for the calls)."""

    type = "openwrt"
    reads = frozenset({Read.DEVICES, Read.PORTS, Read.CLIENTS, Read.NETWORKS, Read.DHCP_LEASES})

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
        self._creds = {"username": username, "password": password}
        self._client = client(url, cert_pem, transport=transport)
        self._session: str | None = None
        self._ids = itertools.count(1)

    async def _rpc(self, session: str, obj: str, method: str, args: dict[str, Any]) -> Any:
        body = {
            "jsonrpc": "2.0",
            "id": next(self._ids),
            "method": "call",
            "params": [session, obj, method, args],
        }
        answer = check(await self._client.post("/ubus", json=body))
        if "error" in answer:
            # -32002: the session is unknown or expired (rpcd "Access denied")
            raise SourceError(Problem.SIGN_IN, f"{obj} {method}: {answer['error'].get('code')}")
        result = answer.get("result") or [None]
        status = result[0]
        if status == PERMISSION_DENIED:
            raise SourceError(Problem.PERMISSION, f"{obj} {method}")
        if status in (NOT_FOUND, NO_DATA):
            return {}  # for example no bridge-vlan section: nothing to report
        if status != 0:
            raise SourceError(Problem.ANSWER, f"{obj} {method}: {status}")
        return result[1] if len(result) > 1 else {}

    async def _login(self) -> str:
        try:
            found = await self._rpc(NO_SESSION, "session", "login", self._creds)
        except SourceError as exc:
            # a wrong password answers with status 6 (permission denied)
            raise SourceError(Problem.SIGN_IN, "session login") from exc
        self._session = str(found["ubus_rpc_session"])
        return self._session

    async def call(self, obj: str, method: str, args: dict[str, Any] | None = None) -> Any:
        session = self._session or await self._login()
        try:
            return await self._rpc(session, obj, method, args or {})
        except SourceError as exc:
            if exc.problem != Problem.SIGN_IN:
                raise
        session = await self._login()
        try:
            return await self._rpc(session, obj, method, args or {})
        except SourceError as exc:
            # A fresh session that is still refused: the ACL does not allow this call
            # (uhttpd answers both with JSON-RPC error -32002, "Access denied").
            if exc.problem == Problem.SIGN_IN:
                raise SourceError(Problem.PERMISSION, f"{obj} {method}") from exc
            raise

    async def _optional(
        self, gaps: list[str], read: Read, obj: str, method: str, args: dict[str, Any] | None = None
    ) -> Any:
        try:
            return await self.call(obj, method, args)
        except SourceError as exc:
            if exc.problem in (Problem.PERMISSION, Problem.ANSWER):
                if read.value not in gaps:
                    gaps.append(read.value)
                return {}
            raise

    async def snapshot(self) -> SourceSnapshot:
        gaps: list[str] = []
        board = await self.call("system", "board")
        devices = await self.call("network.device", "status")
        dump = await self.call("network.interface", "dump")
        vlans = await self._optional(
            gaps, Read.PORTS, "uci", "get", {"config": "network", "type": "bridge-vlan"}
        )
        leases = await self._optional(gaps, Read.DHCP_LEASES, "luci-rpc", "getDHCPLeases")
        hints = await self._optional(gaps, Read.CLIENTS, "luci-rpc", "getHostHints")
        stations: dict[str, list[dict[str, Any]]] = {}
        wifi = await self._optional(gaps, Read.CLIENTS, "iwinfo", "devices")
        for dev in wifi.get("devices") or []:
            assoc = await self._optional(gaps, Read.CLIENTS, "iwinfo", "assoclist", {"device": dev})
            stations[str(dev)] = assoc.get("results") or []
        snap = parse(
            self.id, self.site, board, devices, dump.get("interface") or [], vlans, leases,
            hints, stations,
        )  # fmt: skip
        snap.gaps = gaps
        return snap

    async def close(self) -> None:
        await self._client.aclose()
