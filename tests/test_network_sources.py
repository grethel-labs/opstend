"""Network sources: the contract, each source against answers written by hand from its
official documentation (tests/data/network, marked as such and corrected where
recordings from real systems differ; the recordings themselves are tested in
test_network_sources_recorded.py), SNMP against a real SNMP agent (snmpsim) answering
from a walk written from the MIBs, the merge of several sources, and the old
configuration key."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from opstend.adapters.unifi import Unifi
from opstend.core.models import Client, Device, Lldp, Network, Port
from opstend.network.router import LinuxRouter
from opstend.network.sources import (
    Action,
    NetworkSource,
    Problem,
    Read,
    SourceError,
    SourceSnapshot,
    Unsupported,
    norm_mac,
    problem_of,
    registry,
)
from opstend.network.sources.merge import Report, merge
from opstend.network.sources.mikrotik import Mikrotik
from opstend.network.sources.openwrt import OpenWrt
from opstend.network.sources.opnsense import Opnsense
from opstend.network.sources.snmp import (
    ROUTE_IF,
    TREES,
    Credentials,
    RecordedWalker,
    SnmpSource,
    read_snmprec,
)

DATA = Path(__file__).parent / "data" / "network"
WALK = Path(__file__).parents[1] / "src" / "opstend" / "demo" / "basement-switch.snmprec"


def fixture(name: str) -> dict[str, Any]:
    found = json.loads((DATA / f"{name}.json").read_text())
    assert found.pop("_note").startswith("WRITTEN BY HAND")
    return found


def answer(value: Any) -> httpx.Response:
    if isinstance(value, str) and value.isdigit():
        return httpx.Response(int(value), json={"error": int(value)})
    return httpx.Response(200, json=value)


# -- the contract ---------------------------------------------------------------


def test_every_kind_keeps_the_contract() -> None:
    kinds = registry.types()
    assert set(kinds) == set(registry.TYPES)
    for kind in kinds.values():
        values = {f.key: f.default if f.default is not None else "x" for f in kind.fields}
        values["url"] = "https://192.0.2.1"
        values["port"] = 161
        secrets = {
            field.key: "secret" for field in kind.fields
            if field.kind == "secret" and (not field.when or values[field.when[0]] == field.when[1])
        }  # fmt: skip
        source = registry.build(kind.type, f"{kind.type}-a", "A", "default", values, secrets)
        assert isinstance(source, NetworkSource)
        assert source.type == kind.type and source.id == f"{kind.type}-a"
        assert source.reads == kind.reads and source.actions <= kind.actions
        assert Read.DEVICES in source.reads
        # A source changes only what it declares; the others say so.
        assert all(isinstance(a, Action) for a in source.actions)
        asyncio.run(source.close())
    assert registry.types()["unifi"].official is False
    assert all(k.official for t, k in kinds.items() if t != "unifi")
    assert registry.types()["snmp"].https is False


async def test_a_read_only_source_refuses_changes() -> None:
    source = SnmpSource("s", "S", "192.0.2.5", Credentials(), walker=RecordedWalker([]))
    with pytest.raises(Unsupported):
        await source.act(Action.DEVICE_RESTART, {"id": "x"}, {})
    assert source.actions == frozenset()


def test_the_linux_router_and_unifi_are_sources_too() -> None:
    assert LinuxRouter.type == "linux-router" and Action.FIREWALL_BLOCK in LinuxRouter.actions
    assert Unifi.type == "unifi"
    assert Unifi.actions == {Action.DEVICE_RESTART, Action.DEVICE_UPGRADE, Action.POE_CYCLE,
                             Action.PORT_PROFILE, Action.CLIENT_BLOCK}  # fmt: skip


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("AA-BB-CC-00-11-22", "aa:bb:cc:00:11:22"),
        ("aabb.cc00.1122", "aa:bb:cc:00:11:22"),
        ("AABBCC001122", "aa:bb:cc:00:11:22"),
        (bytes.fromhex("aabbcc001122"), "aa:bb:cc:00:11:22"),
        ("not a mac", None),
        (None, None),
        ("00:00:00:00:00:00", None),  # loopback and other virtual interfaces
        (bytes(6), None),
        ("FF:FF:FF:FF:FF:FF", None),
    ],
)
def test_mac_addresses_are_written_one_way(value: Any, expected: str | None) -> None:
    assert norm_mac(value) == expected


def test_errors_become_known_problems() -> None:
    assert problem_of(SourceError(Problem.PERMISSION)) == Problem.PERMISSION
    assert problem_of(httpx.ConnectError("refused")) == Problem.UNREACHABLE
    assert problem_of(TimeoutError()) == Problem.UNREACHABLE


# -- SNMP -------------------------------------------------------------------------


async def _read_walk() -> SourceSnapshot:
    rows = read_snmprec(WALK.open())
    source = SnmpSource("snmp-a", "Basement", "192.0.2.5", Credentials(),
                        walker=RecordedWalker(rows), site="home")  # fmt: skip
    return await source.snapshot()


def _basement() -> SourceSnapshot:
    return asyncio.run(_read_walk())


def test_snmp_reads_a_switch_from_the_standard_mibs() -> None:
    snap = _basement()
    (sw,) = snap.devices
    assert (sw.name, sw.mac, sw.model, sw.firmware) == (
        "sw-basement", "00:11:32:00:00:10", "EX-24G", "2.10.4",
    )  # fmt: skip
    assert sw.id == "snmp:00:11:32:00:00:10" and sw.site == "home"
    ports = {p.index: p for p in sw.ports}
    # LLDP-MIB: the neighbour on port 1, a trunk with VLANs 20 and 30 (Q-BRIDGE-MIB).
    assert ports[1].lldp is not None and ports[1].lldp.name == "sw-workshop"
    assert ports[1].tagged_vlans == [20, 30] and ports[1].native_vlan == 1
    assert ports[3].native_vlan == 30 and ports[3].rx_errors == 212
    assert not ports[4].up
    clients = {c.mac: c for c in snap.clients}
    # Learned on edge ports, not behind the neighbour.
    assert clients["00:11:32:aa:bb:01"].port == 2
    assert clients["00:11:32:aa:bb:02"].port == 3
    assert clients["00:11:32:aa:bb:02"].vlan == 30
    assert "78:45:58:00:00:02" not in clients
    assert {n.vlan for n in snap.networks} >= {20, 30}


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def snmp_agent(tmp_path_factory: pytest.TempPathFactory):
    """snmpsim answering from the walk: as an SNMP agent on a device would, v2c and v3."""
    responder = shutil.which("snmpsim-command-responder") or str(
        Path(sys.executable).parent / "snmpsim-command-responder"
    )
    if not Path(responder).exists():
        pytest.skip("snmpsim is not installed")
    root = tmp_path_factory.mktemp("snmp")
    (root / "data").mkdir()
    # The community (v2c) and the context (v3) are the name of the data file.
    shutil.copy(WALK, root / "data" / "public.snmprec")
    port = _free_udp_port()
    proc = subprocess.Popen(
        [responder, f"--data-dir={root / 'data'}", f"--cache-dir={root / 'cache'}",
         f"--agent-udpv4-endpoint=127.0.0.1:{port}", "--v3-user=opstend",
         "--v3-auth-key=authpass123", "--v3-auth-proto=SHA256", "--v3-priv-key=privpass123",
         "--v3-priv-proto=AES"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip

    async def ready() -> None:
        for _ in range(100):
            if proc.poll() is not None:
                return
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(0.2)
                # An SNMPv2c GET of sysName with the community "public".
                s.sendto(bytes.fromhex(
                    "302902010104067075626c6963a01c02040000000102010002010030"
                    "0e300c06082b060102010105000500"), ("127.0.0.1", port))  # fmt: skip
                try:
                    s.recv(2048)
                    return
                except TimeoutError:
                    await asyncio.sleep(0.1)

    try:
        asyncio.run(ready())
        yield port
    finally:
        proc.terminate()
        proc.wait(10)


@pytest.mark.parametrize("version", ["2c", "3"])
async def test_snmp_reads_a_real_agent(snmp_agent: int, version: str) -> None:
    creds = (
        Credentials(version="2c", community="public")
        if version == "2c"
        else Credentials(version="3", user="opstend", auth_protocol="sha256",
                         auth_password="authpass123", priv_protocol="aes128",
                         priv_password="privpass123", context="public")
    )  # fmt: skip
    source = SnmpSource("snmp-a", "Basement", "127.0.0.1", creds, port=snmp_agent, site="home")
    try:
        snap = await source.snapshot()
    finally:
        await source.close()
    assert snap.devices[0].name == "sw-basement"
    recorded = await _read_walk()
    assert [p.model_dump() for p in snap.devices[0].ports] == [
        p.model_dump() for p in recorded.devices[0].ports
    ]
    assert sorted(c.mac for c in snap.clients) == sorted(c.mac for c in recorded.clients)


async def test_snmp_v3_with_a_wrong_key_is_a_sign_in_problem(snmp_agent: int) -> None:
    creds = Credentials(version="3", user="opstend", auth_protocol="sha256",
                        auth_password="wrong-key-1", priv_protocol="aes128",
                        priv_password="privpass123", context="public")  # fmt: skip
    source = SnmpSource("snmp-a", "B", "127.0.0.1", creds, port=snmp_agent)
    try:
        with pytest.raises(Exception) as caught:
            await source.snapshot()
    finally:
        await source.close()
    assert problem_of(caught.value) == Problem.SIGN_IN


def test_the_walk_covers_every_tree_snmp_reads() -> None:
    oids = [oid for oid, _ in read_snmprec(WALK.open())]
    for tree in TREES:
        if tree == ROUTE_IF:
            continue  # routing table: not on a switch
        assert any(o.startswith(tree + ".") or o == tree for o in oids) or tree in (
            "1.3.6.1.2.1.17.4.3.1",  # plain BRIDGE-MIB FDB: the Q-BRIDGE one is used
        ), tree


# -- OPNsense -----------------------------------------------------------------------


def opnsense(fx: dict[str, Any], seen: list[httpx.Request] | None = None) -> Opnsense:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return answer(fx.get(request.url.path, "404"))

    return Opnsense("opnsense-fw", "Firewall", "https://192.0.2.1", "key", "secret",
                    site="home", transport=httpx.MockTransport(handler))  # fmt: skip


async def test_opnsense_reads_through_the_official_api() -> None:
    seen: list[httpx.Request] = []
    snap = await opnsense(fixture("opnsense"), seen).snapshot()
    # HTTP Basic with key and secret, every row of a search in one answer, only reads.
    assert seen[0].headers["authorization"] == "Basic " + base64.b64encode(b"key:secret").decode()
    assert {r.method for r in seen} == {"GET"}
    assert all(r.url.params.get("rowCount") == "-1" for r in seen if "search" in r.url.path)
    (fw,) = snap.devices
    assert (fw.name, fw.mac, fw.firmware) == ("fw", "00:0d:b9:00:00:01", "26.7.10")
    assert [p.name for p in fw.ports] == ["igc0", "igc1", "igc2"]
    assert fw.ports[1].speed_mbps == 2500 and not fw.ports[2].up
    nets = {n.name: n for n in snap.networks}
    assert set(nets) == {"LAN", "IoT", "Guests"}  # the WAN is the way out
    assert nets["IoT"].vlan == 30 and nets["IoT"].subnet == "198.51.100.0/24"
    assert nets["Guests"].vlan == 40 and nets["Guests"].subnet is None
    clients = {c.mac: c for c in snap.clients}
    assert clients["a4:83:e7:10:00:01"].ip == "192.0.2.50"
    assert "00:0d:b9:00:00:02" not in clients  # its own address
    assert [(x.mac, x.hostname) for x in snap.leases] == [("ec:fa:bc:10:00:02", "thermostat")]
    block, allow = snap.firewall
    assert (block.src, block.dst, block.action) == ("net:IoT", "net:LAN", "drop")
    assert (allow.src, allow.dst, allow.ports, allow.protocol) == (
        "net:LAN", "net:IoT", "443", "tcp",
    )  # fmt: skip
    (fwd,) = snap.forwards
    assert (fwd.external_port, fwd.target, fwd.target_port, fwd.enabled) == (
        "8443", "192.0.2.10", "443", True,
    )  # fmt: skip
    # Dnsmasq is not installed (404) while Kea answers: no gap.
    assert snap.gaps == []


async def test_opnsense_reports_what_its_user_may_not_read() -> None:
    fx = fixture("opnsense")
    fx["/api/firewall/filter/search_rule"] = "403"
    fx["/api/kea/leases4/search"] = "403"
    snap = await opnsense(fx).snapshot()
    assert snap.firewall == [] and snap.devices
    assert set(snap.gaps) == {"firewall", "dhcp_leases"}
    fx["/api/diagnostics/system/system_information"] = "401"
    with pytest.raises(SourceError) as caught:
        await opnsense(fx).snapshot()
    assert caught.value.problem == Problem.SIGN_IN


# -- OpenWrt ----------------------------------------------------------------------


class Ubus:
    """rpcd behind uhttpd: sessions, ACL refusals and expired sessions."""

    def __init__(self, fx: dict[str, Any], denied: set[str] = frozenset()) -> None:  # type: ignore[assignment]
        self.fx, self.denied, self.calls = fx, denied, []
        self.valid = {fx["session login"]["ubus_rpc_session"]}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path == "/ubus"
        body = json.loads(request.content)
        session, obj, method, args = body["params"]
        key = f"{obj} {method}"
        self.calls.append((session, key, args))
        reply = {"jsonrpc": "2.0", "id": body["id"]}
        if key == "session login":
            ok = args == {"username": "opstend", "password": "pw"}
            return httpx.Response(200, json=reply | {"result": [0, self.fx[key]] if ok else [6]})
        if session not in self.valid or key in self.denied:
            return httpx.Response(
                200, json=reply | {"error": {"code": -32002, "message": "Access denied"}}
            )
        return httpx.Response(200, json=reply | {"result": [0, self.fx[key]]})


def openwrt(ubus: Ubus) -> OpenWrt:
    return OpenWrt("openwrt-ap", "AP", "https://192.0.2.1", "opstend", "pw",
                   transport=httpx.MockTransport(ubus))  # fmt: skip


async def test_openwrt_reads_through_ubus() -> None:
    ubus = Ubus(fixture("openwrt"))
    snap = await openwrt(ubus).snapshot()
    (ap,) = snap.devices
    assert (ap.name, ap.model, ap.firmware) == ("ap-garden", "Example AX3000",
                                                "24.10.2 r28739-d9340319c6")  # fmt: skip
    assert ap.mac == "94:83:c4:00:00:01"
    ports = {p.name: p for p in ap.ports}
    assert ports["lan1"].tagged_vlans == [1, 30] and ports["lan1"].native_vlan is None
    assert ports["lan2"].native_vlan == 1 and ports["lan2"].speed_mbps == 100
    assert ports["lan2"].rx_errors == 17 and not ports["lan3"].up
    nets = {n.name: n for n in snap.networks}
    assert set(nets) == {"lan", "iot"}  # wan has the default route
    assert nets["iot"].vlan == 30 and nets["lan"].subnet == "192.0.2.0/24"
    clients = {c.mac: c for c in snap.clients}
    phone = clients["a4:83:e7:20:00:02"]
    assert (phone.wired, phone.signal_dbm, phone.name) == (False, -61, "phone")
    # The upstream router (in the wan subnet) and an IPv6-only neighbour are no clients.
    assert not {"00:00:5e:00:53:01", "00:00:5e:00:53:02"} & set(clients)
    assert [(x.mac, x.ip) for x in snap.leases] == [("00:11:32:20:00:01", "192.0.2.60")]
    # One sign-in, then every call in that session.
    assert [c[1] for c in ubus.calls].count("session login") == 1
    assert snap.gaps == []


async def test_openwrt_signs_in_again_and_names_what_the_acl_forbids() -> None:
    ubus = Ubus(fixture("openwrt"), denied={"luci-rpc getDHCPLeases"})
    source = openwrt(ubus)
    await source.snapshot()
    ubus.valid = {"fresh"}  # the session expired
    ubus.fx["session login"] = {**ubus.fx["session login"], "ubus_rpc_session": "fresh"}
    snap = await source.snapshot()
    assert snap.leases == [] and snap.gaps == ["dhcp_leases"] and snap.devices
    bad = OpenWrt("o", "O", "https://192.0.2.1", "opstend", "wrong",
                  transport=httpx.MockTransport(Ubus(fixture("openwrt"))))  # fmt: skip
    with pytest.raises(SourceError) as caught:
        await bad.snapshot()
    assert caught.value.problem == Problem.SIGN_IN


# -- MikroTik ---------------------------------------------------------------------


def mikrotik(fx: dict[str, Any]) -> Mikrotik:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        return answer(fx.get(request.url.path, "400"))

    return Mikrotik("mikrotik-core", "Core", "https://192.0.2.3", "opstend", "pw",
                    transport=httpx.MockTransport(handler))  # fmt: skip


async def test_mikrotik_reads_through_the_rest_api() -> None:
    snap = await mikrotik(fixture("mikrotik")).snapshot()
    (sw,) = snap.devices
    assert (sw.name, sw.model, sw.firmware, sw.mac) == (
        "core-sw", "CRS326-24G-2S+", "7.20.4", "48:a9:8a:00:00:10",
    )  # fmt: skip
    ports = {p.name: p for p in sw.ports}
    assert ports["ether1"].lldp is not None and ports["ether1"].lldp.name == "gw-office"
    assert ports["ether1"].tagged_vlans == [30] and ports["ether2"].native_vlan == 30
    assert ports["ether2"].rx_errors == 5 and not ports["ether3"].up
    nets = {n.name: n for n in snap.networks}
    assert set(nets) == {"bridge", "vlan30"}  # the DHCP-client address is the way out
    assert nets["vlan30"].vlan == 30
    clients = {c.mac: c for c in snap.clients}
    sensor = clients["b8:27:eb:30:00:01"]
    assert (sensor.port, sensor.vlan, sensor.ip) == (2, 30, "198.51.100.40")
    assert "78:45:58:30:00:09" not in clients  # the neighbour behind the uplink
    assert [x.hostname for x in snap.leases] == ["sensor-hall"]  # only bound leases
    (rule,) = snap.firewall  # the forward chain, without the fasttrack rule
    assert (rule.src, rule.dst, rule.action) == ("net:vlan30", "net:bridge", "drop")
    (fwd,) = snap.forwards
    assert (fwd.external_port, fwd.target_port, fwd.enabled) == ("8080", "80", False)
    # No WiFi package: nothing to report, not a gap.
    assert snap.gaps == []


# -- merging several sources ----------------------------------------------------------


def test_sources_that_see_the_same_things_are_joined() -> None:
    snmp = _basement()
    controller = SourceSnapshot(
        devices=[
            Device(id="unifi:sw", name="sw-workshop", kind="switch", mac="78:45:58:00:00:02", model="USW",
                   site="home", address="192.0.2.2",
                   ports=[Port(index=8, name="8", up=True,
                               lldp=Lldp(chassis="00:11:32:00:00:10", port="1"))]),
        ],
        networks=[Network(id="net-lan", name="LAN", subnet="10.20.10.0/24", source="unifi",
                          source_id="unifi-a")],
        clients=[Client(mac="00:11:32:aa:bb:01", name="printer", device_mac="78:45:58:00:00:02",
                        port=8, wired=True)],
    )  # fmt: skip
    router = SourceSnapshot(
        devices=[Device(id="opnsense:00:0d:b9:00:00:01", name="fw", kind="gateway",
                        mac="00:0d:b9:00:00:01",
                        site="home", macs=["00:11:32:00:00:10"])],
        networks=[Network(id="o:lan", name="LAN (fw)", subnet="10.20.10.0/24",
                          source="opnsense", source_id="opnsense-a")],
    )  # fmt: skip
    merged = merge([
        Report("unifi-a", "unifi", "home", controller),
        Report("snmp-a", "snmp", "home", snmp),
    ])  # fmt: skip
    by_id = {d.id: d for d in merged.devices}
    assert set(by_id) == {"unifi:sw", "snmp:00:11:32:00:00:10"}
    assert by_id["snmp:00:11:32:00:00:10"].sources == ["snmp-a"]
    printer = next(c for c in merged.clients if c.mac == "00:11:32:aa:bb:01")
    # The controller sees it behind its port 8; the basement switch knows the real port.
    assert (printer.device_mac, printer.port) == ("00:11:32:00:00:10", 2)
    assert printer.name == "printer" and set(printer.sources) == {"unifi-a", "snmp-a"}
    # The same device seen by two sources (a MAC of one is the other's own) is one.
    both = merge([Report("snmp-a", "snmp", "home", snmp),
                  Report("opnsense-a", "opnsense", "home", router)])  # fmt: skip
    (joined,) = [d for d in both.devices if "snmp-a" in d.sources]
    assert joined.id == "opnsense:00:0d:b9:00:00:01"  # the firewall knows more than SNMP
    assert set(joined.sources) == {"snmp-a", "opnsense-a"}
    # The same subnet from two sources is one network.
    lan = merge([Report("unifi-a", "unifi", "home", controller),
                 Report("opnsense-a", "opnsense", "home", router)])  # fmt: skip
    assert [n.subnet for n in lan.networks].count("10.20.10.0/24") == 1
    # Other sites stay apart.
    apart = merge([Report("unifi-a", "unifi", "home", controller),
                   Report("opnsense-a", "opnsense", "office", router)])  # fmt: skip
    assert [n.subnet for n in apart.networks].count("10.20.10.0/24") == 2


def test_the_demo_shows_two_sources_joined() -> None:
    from opstend.demo import fixtures

    merged, status = fixtures.network()
    assert {s["type"] for s in status.values()} == {"unifi", "snmp", "proxmox-firewall"}
    # The Proxmox firewall protects the guests: its rules never decide between networks.
    pve = [r for r in merged.firewall if r.source == "proxmox-firewall"]
    assert pve and all("any" not in (r.src, r.dst) or r.src != r.dst for r in pve)
    assert all(r.dst.startswith("pve:home") or r.src.startswith("pve:home") for r in pve)
    basement = next(d for d in merged.devices if d.name == "sw-basement")
    assert basement.sources == ["snmp-basement"]
    printer = next(c for c in merged.clients if c.name == "printer-basement")
    assert printer.device_mac == basement.mac and set(printer.sources) == {
        "unifi-workshop", "snmp-basement",
    }  # fmt: skip


# -- the old configuration key ---------------------------------------------------------


def test_the_old_unifi_key_is_read_as_a_network_source(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    from opstend.config import Config
    from opstend.integrations import Integrations

    secret = tmp_path / "pw"
    secret.write_text("pw\n")
    secret.chmod(0o600)
    with caplog.at_level(logging.WARNING):
        config = Config.model_validate({"integrations": {"unifi": [{
            "name": "Home", "url": "https://192.0.2.1", "username": "opstend",
            "password_file": str(secret), "unifi_site": "default",
        }]}})  # fmt: skip
    assert "integrations.unifi is deprecated" in caplog.text
    (entry,) = config.integrations.network
    assert (entry.type, entry.name, entry.url, entry.username) == (
        "unifi", "Home", "https://192.0.2.1", "opstend",
    )  # fmt: skip
    # The old key keeps its value, so a configuration written back stays the same.
    assert config.integrations.unifi[0].name == "Home"
    sources = Integrations.from_config(config).sources()
    assert list(sources) == ["conf-home"] and sources["conf-home"].type == "unifi"
    # Written in both places it is read once.
    both = Config.model_validate({"integrations": {
        "unifi": [{"name": "Home", "url": "https://192.0.2.1", "username": "opstend",
                   "password_file": str(secret)}],
        "network": [{"type": "unifi", "name": "Home", "url": "https://192.0.2.1",
                     "username": "opstend", "password_file": str(secret)}],
    }})  # fmt: skip
    assert len(both.integrations.network) == 1


def test_a_network_source_in_the_configuration_needs_its_fields() -> None:
    from pydantic import ValidationError

    from opstend.config import Config

    with pytest.raises(ValidationError, match="community_file"):
        Config.model_validate(
            {
                "integrations": {
                    "network": [
                        {"type": "snmp", "name": "s", "address": "192.0.2.5", "version": "2c"}
                    ]
                }
            }
        )


def test_the_old_key_stays_in_the_contract() -> None:
    contract = json.loads((Path(__file__).parent / "contract" / "1.json").read_text())
    text = json.dumps(contract)
    assert "integrations.unifi[].url" in text and "integrations.network[].type" in text


def test_the_fix_for_open_networks_uses_what_can_block_them() -> None:
    from opstend.network.analysis import _block_fix

    a = Network(id="router:linux:gw:eth1.40", name="eth1.40", source="linux-router")
    b = Network(id="router:linux:gw:eth1.41", name="eth1.41", source="linux-router")
    fix = _block_fix(a, b)
    assert (fix["action"], fix["host"], fix["source"], fix["target"]) == (
        "router.block", "linux:gw", "eth1.40", "eth1.41",
    )  # fmt: skip
    other = _block_fix(Network(id="n1", name="IoT", source="unifi"), b)
    assert other["action"] == "network.firewall_block" and other["src"] == "n1"
