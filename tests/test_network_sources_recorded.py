"""Network sources against answers recorded from real systems (tests/data/network/recorded):
OpenWrt, OPNsense, RouterOS over REST and SNMP, and Net-SNMP with lldpd on Debian, each
on a virtual machine set up as docs/network-sources.md describes. Addresses, MAC
addresses and names in the recordings are documentation values."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from opstend.network.sources import SourceSnapshot
from opstend.network.sources.merge import Report, merge
from opstend.network.sources.mikrotik import Mikrotik
from opstend.network.sources.openwrt import OpenWrt
from opstend.network.sources.opnsense import Opnsense
from opstend.network.sources.snmp import Credentials, RecordedWalker, SnmpSource, read_snmprec
from test_network_sources import Ubus, answer

DATA = Path(__file__).parent / "data" / "network" / "recorded"
UPLINK = "203.0.113."  # the network in front of each router (its way out)


def recorded(name: str) -> dict[str, Any]:
    found = json.loads((DATA / name).read_text())
    assert found.pop("_note").startswith("RECORDED from")
    return found


def rest(fx: dict[str, Any]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        return answer(fx.get(request.url.path, "404"))

    return httpx.MockTransport(handler)


async def openwrt() -> SourceSnapshot:
    return await OpenWrt("openwrt-gw", "GW", "https://192.0.2.1", "opstend", "pw",
                         transport=httpx.MockTransport(Ubus(recorded("openwrt-25.12.6.json"))),
                         ).snapshot()  # fmt: skip


async def opnsense() -> SourceSnapshot:
    return await Opnsense("opnsense-fw", "FW", "https://192.0.2.254", "key", "secret",
                          transport=rest(recorded("opnsense-26.7.json"))).snapshot()  # fmt: skip


async def routeros() -> SourceSnapshot:
    return await Mikrotik("mikrotik-core", "Core", "https://192.0.2.3", "opstend", "pw",
                          transport=rest(recorded("routeros-7.24.7.json"))).snapshot()  # fmt: skip


async def walk(name: str, source_id: str, address: str) -> SourceSnapshot:
    rows = read_snmprec((DATA / name).open())
    return await SnmpSource(source_id, source_id, address, Credentials(),
                            walker=RecordedWalker(rows)).snapshot()  # fmt: skip


def no_uplink(snap: SourceSnapshot) -> None:
    """The way out is neither a network nor a place where clients are."""
    assert not [n for n in snap.networks if (n.subnet or "").startswith(UPLINK)]
    assert not [c for c in snap.clients if (c.ip or "").startswith(UPLINK)]


async def test_openwrt_25_12() -> None:
    snap = await openwrt()
    (gw,) = snap.devices
    assert (gw.name, gw.firmware) == ("gw-openwrt", "25.12.6 r33311-981c978eff")
    assert gw.mac and gw.mac != "00:00:00:00:00:00"
    ports = {p.name: p for p in gw.ports}
    assert (ports["eth0"].native_vlan, ports["eth0"].tagged_vlans) == (1, [30])
    nets = {n.name: (n.vlan, n.subnet) for n in snap.networks}
    assert nets == {"lan": (1, "192.0.2.0/24"), "iot": (30, "198.51.100.0/24")}
    no_uplink(snap)
    # Only the DHCP client: the upstream router's neighbours and IPv6-only hints are not.
    (laptop,) = snap.clients
    assert (laptop.mac, laptop.ip) == ("00:00:5e:00:53:03", "192.0.2.185")
    assert [x.hostname for x in snap.leases] == ["laptop-1"]
    assert snap.gaps == []


async def test_opnsense_26_7() -> None:
    snap = await opnsense()
    (fw,) = snap.devices
    assert (fw.name, fw.firmware) == ("OPNsense", "26.7")
    # Only the network cards: not lo0, enc0, pflog0 or the VLAN interface.
    assert [p.name for p in fw.ports] == ["vtnet0", "vtnet1"]
    nets = {n.name: (n.vlan, n.subnet) for n in snap.networks}
    assert nets == {"LAN": (None, "192.0.2.0/24"), "IoT": (30, "198.51.100.0/24")}
    no_uplink(snap)
    assert all(c.ip is None or not c.ip.startswith("fe80:") for c in snap.clients)
    assert [(x.mac, x.hostname) for x in snap.leases] == [("00:00:5e:00:53:11", "laptop-2")]
    # The rules someone wrote, not the automatic ones OPNsense generates.
    rules = {r.name: (r.action, r.src, r.dst) for r in snap.firewall}
    assert rules["IoT may not reach LAN"] == ("drop", "net:IoT", "net:LAN")
    assert rules["management from the uplink"][2] == "WAN address"
    assert len(rules) == 5
    # The port forward, not the anti-lockout redirects.
    (fwd,) = snap.forwards
    assert (fwd.interface, fwd.external_port, fwd.target, fwd.target_port) == (
        "wan", "8080", "192.0.2.168", "80",
    )  # fmt: skip
    assert snap.gaps == []


async def test_routeros_7_24_over_rest() -> None:
    snap = await routeros()
    (core,) = snap.devices
    assert (core.name, core.firmware, core.mac) == ("core-chr", "7.24.7", "00:00:5e:00:53:13")
    ports = {p.name: p for p in core.ports}
    assert ports["ether2"].native_vlan == 30 and ports["ether2"].tagged_vlans == []
    assert (ports["ether3"].native_vlan, ports["ether3"].tagged_vlans) == (1, [30])
    # lldpd on a server announces itself as a station: its port still has clients.
    assert ports["ether2"].lldp is not None and ports["ether2"].lldp.name == "srv-1"
    nets = {n.name: (n.vlan, n.subnet) for n in snap.networks}
    assert nets == {"bridge": (None, "192.0.2.0/24"), "vlan30": (30, "198.51.100.0/24")}
    no_uplink(snap)
    clients = {c.mac: (c.port, c.ip) for c in snap.clients}
    assert clients == {
        "00:00:5e:00:53:18": (2, "198.51.100.150"),
        "00:00:5e:00:53:15": (3, "198.51.100.149"),
    }
    (rule,) = snap.firewall
    assert (rule.src, rule.dst, rule.action) == ("net:vlan30", "net:bridge", "drop")
    (fwd,) = snap.forwards
    assert (fwd.external_port, fwd.target, fwd.target_port) == ("8080", "198.51.100.100", "80")
    assert snap.gaps == []


async def test_routeros_7_24_over_snmp() -> None:
    snap = await walk("routeros-7.24.7.snmprec", "snmp-core", "192.0.2.3")
    (core,) = snap.devices
    assert (core.name, core.model) == ("core-chr", "RouterOS 7.24.7 (long-term) on CHR")
    ports = {p.name: p for p in core.ports}
    # RouterOS sends the neighbour's chassis id as text in capitals.
    lldp = ports["ether2"].lldp
    assert lldp is not None and (lldp.chassis, lldp.name) == ("00:00:5e:00:53:0b", "srv-1")
    assert ports["ether2"].native_vlan == 30
    # A router (ipForwarding): its subnets with itself as gateway, without the way out
    # (IP-FORWARD-MIB), and no ARP neighbours from there.
    nets = {n.subnet: n.gateway for n in snap.networks}
    assert nets == {"192.0.2.0/24": "192.0.2.1", "198.51.100.0/24": "198.51.100.1"}
    no_uplink(snap)
    assert {c.ip for c in snap.clients} == {"198.51.100.149", "198.51.100.150"}


async def test_net_snmp_with_lldpd_on_debian_13() -> None:
    snap = await walk("net-snmp-debian-13.snmprec", "snmp-srv", "192.0.2.70")
    (srv,) = snap.devices
    # sysDescr of Net-SNMP is uname's line, not a model.
    assert (srv.name, srv.model) == ("srv-1", "")
    neighbours = {p.name: (p.lldp.port, p.lldp.name) for p in srv.ports if p.lldp}
    assert neighbours == {"ens21": ("ether3", "core-chr"), "ens22": ("ether2", "core-chr")}
    # Two interfaces in one subnet: one network.
    ids = [n.id for n in snap.networks]
    assert len(ids) == len(set(ids))


async def test_the_same_router_over_rest_and_snmp_is_one_device() -> None:
    merged = merge([
        Report("snmp-core", "snmp", "home", await walk("routeros-7.24.7.snmprec", "snmp-core",
                                                       "192.0.2.3")),
        Report("mikrotik-core", "mikrotik", "home", await routeros()),
        Report("snmp-srv", "snmp", "home", await walk("net-snmp-debian-13.snmprec", "snmp-srv",
                                                      "192.0.2.70")),
    ])  # fmt: skip
    core = next(d for d in merged.devices if "mikrotik-core" in d.sources)
    assert core.id == "mikrotik:00:00:5e:00:53:13"  # the REST source knows more than SNMP
    assert core.sources == ["mikrotik-core", "snmp-core"]
    assert len(merged.devices) == 2


async def test_two_routers_with_a_loopback_are_two_devices() -> None:
    # Both report lo / lo0 with the MAC 00:00:00:00:00:00; that is no address of theirs.
    merged = merge([Report("openwrt-gw", "openwrt", "home", await openwrt()),
                    Report("opnsense-fw", "opnsense", "office", await opnsense())])  # fmt: skip
    assert sorted(d.sources for d in merged.devices) == [["openwrt-gw"], ["opnsense-fw"]]
