"""A realistic example site for the demo mode, tests and screenshots.

Workshop site ("Workshop"): two network sources, a UniFi controller (gateway, a switch
and two access points) and an older switch in the basement read over SNMP, joined by
the same merge real systems use; one Proxmox host, three Linux servers on different
architectures and distributions, plus an external Ubuntu host that publishes a service
through WireGuard. The data contains a few deliberate problems so every view has
something to show.
"""

from __future__ import annotations

import json
import zlib
from datetime import UTC, datetime, timedelta
from typing import Any

from opstend.adapters.base import Bridge
from opstend.core.models import (
    Client,
    Device,
    DeviceKind,
    Facts,
    Finding,
    FindingKind,
    FirewallRule,
    Guest,
    GuestKind,
    GuestState,
    Health,
    Host,
    HostDevice,
    Lldp,
    Network,
    Nic,
    Node,
    NodeState,
    Observed,
    Platform,
    Port,
    Publication,
    PublicationStatus,
    Resources,
    RuleAction,
    Service,
    Severity,
    Snapshot,
    Tunnel,
    Update,
    Usage,
)
from opstend.core.store import Store
from opstend.entry.endpoint import Endpoint
from opstend.workloads.backups import RestoreTest
from opstend.workloads.models import UpdatePolicy, Workload

NOW = datetime.now(UTC)


def _obs(source: str, age_s: int = 30) -> Observed:
    """The demo reads nothing again, so its facts do not age while it runs; only a fact
    made old on purpose (older than the usual 300 s) is stale.
    """
    max_age = 300 if age_s > 300 else 10**9
    return Observed(source=source, observed_at=NOW - timedelta(seconds=age_s), max_age_s=max_age)


NETWORKS = [
    Network(
        id="net-lan",
        name="LAN",
        subnet="10.20.10.0/24",
        gateway="10.20.10.1",
        dhcp_start="10.20.10.100",
        dhcp_stop="10.20.10.199",
    ),
    Network(id="net-srv", name="Server", vlan=20, subnet="10.20.20.0/24", gateway="10.20.20.1"),
    Network(id="net-iot", name="IoT", vlan=30, subnet="10.20.30.0/24", gateway="10.20.30.1"),
    Network(
        id="net-guest",
        name="Guests",
        vlan=40,
        subnet="10.20.40.0/24",
        gateway="10.20.40.1",
        purpose="guest",
        isolated=True,
    ),
]

FIREWALL = [
    FirewallRule(
        id="fw-1",
        name="Block guests from internal",
        action=RuleAction.DROP,
        src="net:Guests",
        dst="any",
        order=2000,
    ),
    FirewallRule(
        id="fw-2",
        name="IoT may reach MQTT on the server",
        action=RuleAction.ALLOW,
        src="net:IoT",
        dst="net:Server",
        protocol="tcp",
        ports="1883",
        order=2100,
    ),
]


def _sw_ports() -> list[Port]:
    return [
        Port(index=1, name="Uplink", up=True, speed_mbps=1000, max_speed_mbps=1000, is_uplink=True),
        Port(
            index=2,
            name="nuc-a",
            up=True,
            speed_mbps=1000,
            max_speed_mbps=1000,
            native_vlan=1,
            tagged_vlans=[20, 30],
            profile="Server-Trunk",
            lldp=Lldp(chassis="bc:24:11:0a:00:01", port="enp1s0", name="nuc-a"),
        ),
        Port(
            index=3,
            name="host-b",
            up=True,
            speed_mbps=1000,
            max_speed_mbps=1000,
            native_vlan=1,
            tagged_vlans=[20],
            profile="Server-Trunk",
            lldp=Lldp(chassis="bc:24:11:0b:00:01", port="eth0", name="host-b"),
        ),
        Port(
            index=4,
            name="nuc-c",
            up=True,
            speed_mbps=100,
            max_speed_mbps=1000,
            native_vlan=1,
            tagged_vlans=[20],
            profile="Server-Trunk",
            rx_errors=1843,
            lldp=Lldp(chassis="bc:24:11:0c:00:01", port="eno1", name="nuc-c"),
        ),
        Port(
            index=5,
            name="ap-workshop",
            up=True,
            speed_mbps=1000,
            max_speed_mbps=1000,
            poe_enabled=True,
            poe_watts=13.4,
        ),
        Port(
            index=6,
            name="pi-sensor",
            up=True,
            speed_mbps=1000,
            max_speed_mbps=1000,
            poe_enabled=True,
            poe_watts=6.8,
            native_vlan=30,
            profile="IoT",
            lldp=Lldp(chassis="dc:a6:32:0e:00:01", port="eth0", name="pi-sensor"),
        ),
        Port(
            index=7,
            name="Yard camera",
            up=True,
            speed_mbps=100,
            max_speed_mbps=100,
            poe_enabled=True,
            poe_watts=21.5,
            native_vlan=30,
            profile="IoT",
        ),
        Port(
            index=8,
            name="sw-basement",
            up=True,
            speed_mbps=1000,
            max_speed_mbps=1000,
            native_vlan=1,
            tagged_vlans=[20, 30],
            profile="All",
            lldp=Lldp(chassis="00:11:32:00:00:10", port="Port 1", name="sw-basement"),
        ),
    ]


DEVICES = [
    Device(
        id="unifi:gw",
        name="gw-workshop",
        kind=DeviceKind.GATEWAY,
        mac="78:45:58:00:00:01",
        model="UDM Pro",
        address="10.20.10.1",
        firmware="4.1.13",
        health=Health.OK,
        site="Workshop",
        observed=_obs("unifi-api"),
        ports=[
            Port(index=8, name="LAN", up=True, speed_mbps=1000, max_speed_mbps=10000),
            Port(index=9, name="WAN", up=True, speed_mbps=1000, max_speed_mbps=1000),
        ],
    ),
    Device(
        id="unifi:sw",
        name="sw-workshop",
        kind=DeviceKind.SWITCH,
        mac="78:45:58:00:00:02",
        model="USW-Lite-8-PoE",
        address="10.20.10.2",
        firmware="7.1.26",
        upgrade_to="7.2.123",
        health=Health.WARNING,
        site="Workshop",
        uplink_mac="78:45:58:00:00:01",
        uplink_port=8,
        poe_budget_watts=52,
        ports=_sw_ports(),
        observed=_obs("unifi-api"),
    ),
    Device(
        id="unifi:ap1",
        name="ap-workshop",
        kind=DeviceKind.ACCESS_POINT,
        mac="78:45:58:00:00:03",
        model="U7 Pro",
        address="10.20.10.3",
        firmware="8.0.19",
        health=Health.OK,
        site="Workshop",
        uplink_mac="78:45:58:00:00:02",
        uplink_port=5,
        ports=[
            Port(
                index=1,
                name="Uplink",
                up=True,
                speed_mbps=1000,
                max_speed_mbps=2500,
                is_uplink=True,
            )
        ],
        observed=_obs("unifi-api"),
    ),
    Device(
        id="unifi:ap2",
        name="ap-office",
        kind=DeviceKind.ACCESS_POINT,
        mac="78:45:58:00:00:04",
        model="U6 Lite",
        address="10.20.10.4",
        firmware="6.6.77",
        upgrade_to="6.7.10",
        health=Health.OK,
        site="Workshop",
        uplink_mac="78:45:58:00:00:01",
        uplink_port=7,
        ports=[
            Port(
                index=1,
                name="Uplink",
                up=True,
                speed_mbps=1000,
                max_speed_mbps=1000,
                is_uplink=True,
            )
        ],
        observed=_obs("unifi-api"),
    ),
]

HOSTS = [
    Host(
        id="pve:home:node:nuc-a",
        name="nuc-a",
        platform=Platform.PROXMOX,
        address="10.20.10.11",
        site="Workshop",
        os="Proxmox VE 9.3 (amd64)",
        version="9.3.1",
        health=Health.OK,
        cluster="home",
        capacity=Resources(cpu_cores=12, memory_mb=65536, disk_gb=1900),
        usage=Usage(cpu_pct=23.5, memory_mb=29800, disk_gb=640),
        observed=_obs("proxmox-api"),
    ),
    # The same machine as pve:home:node:nuc-a: the Proxmox server OpsTend runs on. The
    # agent reports it as a Linux host; people see both as one (`core.machines`).
    Host(
        id="linux:nuc-a",
        name="nuc-a",
        platform=Platform.LINUX,
        address="10.20.10.11",
        site="Workshop",
        os="Debian GNU/Linux 13 (amd64)",
        version="6.17.2-1-pve",
        health=Health.OK,
        capacity=Resources(cpu_cores=12, memory_mb=65536, disk_gb=480),
        usage=Usage(cpu_pct=23.5, memory_mb=29800, disk_gb=212),
        observed=_obs("linux-agent"),
        facts=Facts(
            cpu_features=["aes", "avx", "avx2", "f16c", "fma", "sse4_2"],
            podman="5.4.2",
            storage_free_gb=268,
            labels={},
            proxmox="9.3.1",
        ),
        tags=["arch=amd64", "pkg=apt", "init=systemd", "podman"],
    ),
    Host(
        id="linux:host-b",
        name="host-b",
        platform=Platform.LINUX,
        address="10.20.10.12",
        site="Workshop",
        os="Ubuntu 26.04 LTS (amd64)",
        version="7.0.0-14-generic",
        health=Health.WARNING,
        capacity=Resources(cpu_cores=8, memory_mb=32768, disk_gb=950),
        usage=Usage(cpu_pct=71.0, memory_mb=18900, disk_gb=402),
        observed=_obs("linux-agent"),
        facts=Facts(
            cpu_features=["aes", "avx", "avx2", "f16c", "fma", "sse4_2"],
            podman="5.4.2",
            storage_free_gb=548,
            labels={},
        ),
        tags=["arch=amd64", "pkg=apt", "init=systemd", "podman"],
        devices=[
            HostDevice(
                id="/dev/dri/renderD128",
                kind="gpu",
                name="Intel UHD Graphics 770",
                path="/dev/dri/renderD128",
                vendor="8086",
                product="4680",
            ),
            HostDevice(
                id="/dev/dri/card0", kind="display", name="HDMI output", path="/dev/dri/card0"
            ),
            HostDevice(
                id="usb:10c4:ea60:/dev/bus/usb/001/004",
                kind="usb",
                name="Silicon Labs Zigbee Stick (CP210x)",
                path="/dev/bus/usb/001/004",
                vendor="10c4",
                product="ea60",
            ),
        ],
    ),
    Host(
        id="linux:nuc-c",
        name="nuc-c",
        platform=Platform.LINUX,
        address="10.20.10.13",
        site="Workshop",
        os="Debian GNU/Linux 13 (amd64)",
        version="6.12.48-1",
        health=Health.OK,
        capacity=Resources(cpu_cores=4, memory_mb=16384, disk_gb=480),
        usage=Usage(cpu_pct=12.0, memory_mb=6100, disk_gb=120),
        observed=_obs("linux-agent"),
        facts=Facts(
            cpu_features=["aes", "avx", "avx2", "f16c", "fma", "sse4_2"],
            podman="5.4.2",
            storage_free_gb=360,
            labels={},
        ),
        tags=["arch=amd64", "pkg=apt", "init=systemd", "podman"],
    ),
    Host(
        id="linux:pi-sensor",
        name="pi-sensor",
        platform=Platform.LINUX,
        address="10.20.30.21",
        site="Workshop",
        os="Alpine Linux 3.22 (arm64)",
        version="6.12.40-0-rpi",
        health=Health.OK,
        capacity=Resources(cpu_cores=4, memory_mb=8192, disk_gb=120),
        usage=Usage(cpu_pct=9.0, memory_mb=1400, disk_gb=18),
        observed=_obs("linux-agent"),
        facts=Facts(
            cpu_features=["aes", "dotprod", "neon"], podman="5.5.2", storage_free_gb=102, labels={}
        ),
        tags=["arch=arm64", "pkg=apk", "init=openrc", "podman"],
        devices=[
            HostDevice(
                id="/dev/ttyUSB0",
                kind="serial",
                name="FTDI USB serial (Messbus)",
                path="/dev/ttyUSB0",
                vendor="0403",
                product="6001",
            )
        ],
    ),
    Host(
        id="linux:edge-01",
        name="edge-01",
        platform=Platform.LINUX,
        address="203.0.113.10",
        site="External",
        os="Ubuntu 24.04 LTS (arm64)",
        version="6.8.0-90-generic",
        health=Health.OK,
        capacity=Resources(cpu_cores=2, memory_mb=4096, disk_gb=80),
        usage=Usage(cpu_pct=4.0, memory_mb=900, disk_gb=11),
        observed=_obs("linux-agent", 400),
        facts=Facts(
            cpu_features=["aes", "dotprod", "neon"], podman="4.9.3", storage_free_gb=69, labels={}
        ),
        tags=["arch=arm64", "pkg=apt", "init=systemd", "podman"],
    ),
]

BRIDGES = [
    Bridge(
        host_id="pve:home:node:nuc-a",
        name="vmbr0",
        ports=["enp1s0"],
        vlan_aware=True,
        address="10.20.10.11/24",
        mac="bc:24:11:0a:00:01",
    ),
    Bridge(
        host_id="linux:host-b",
        name="br0",
        ports=["eth0"],
        vlan_aware=True,
        address="10.20.10.12/24",
        mac="bc:24:11:0b:00:01",
    ),
    Bridge(
        host_id="linux:nuc-c",
        name="br0",
        ports=["eno1"],
        vlan_aware=False,
        address="10.20.10.13/24",
        mac="bc:24:11:0c:00:01",
    ),
    Bridge(
        host_id="linux:pi-sensor",
        name="br0",
        ports=["eth0"],
        vlan_aware=False,
        address="10.20.30.21/24",
        mac="dc:a6:32:0e:00:01",
    ),
]


def _vm(
    native: str,
    name: str,
    kind: GuestKind,
    host: str,
    vlan: int | None,
    ip: str,
    state: GuestState = GuestState.RUNNING,
    cpu: float = 2,
    mem: int = 2048,
    used: int = 900,
    snaps: tuple[str, ...] = (),
    bridge: str = "vmbr0",
    image: str | None = None,
    template: bool = False,
) -> Guest:
    gid = (
        f"pve:home:{native}"
        if host.startswith("pve:")
        else f"{host}:{'podman' if kind == GuestKind.CONTAINER else 'libvirt'}:{native}"
    )
    return Guest(
        id=gid,
        host_id=host,
        kind=kind,
        native_id=native,
        name=name,
        state=state,
        capacity=Resources(cpu_cores=cpu, memory_mb=mem, disk_gb=32),
        usage=Usage(
            cpu_pct=8.0 if state == GuestState.RUNNING else None,
            memory_mb=used if state == GuestState.RUNNING else None,
        ),
        nics=[
            Nic(
                name="net0",
                mac=f"bc:24:11:{zlib.crc32(gid.encode()) % 256:02x}:"
                f"{zlib.crc32(native.encode()) % 256:02x}:01",
                bridge=bridge,
                vlan=vlan,
                ips=[ip] if ip else [],
            )
        ],
        snapshots=[Snapshot(name=s, created_at=NOW - timedelta(days=3)) for s in snaps],
        image=image,
        template=template,
        uptime_s=86400 * 6 if state == GuestState.RUNNING else None,
        observed=_obs("proxmox-api" if host.startswith("pve:") else "linux-agent"),
    )


GUESTS = [
    _vm(
        "101",
        "media",
        GuestKind.VM,
        "pve:home:node:nuc-a",
        20,
        "10.20.20.21",
        cpu=4,
        mem=8192,
        used=5100,
        snaps=("before-update-9.3",),
    ),
    _vm(
        "102",
        "photos",
        GuestKind.LXC,
        "pve:home:node:nuc-a",
        20,
        "10.20.20.22",
        mem=4096,
        used=2100,
    ),
    _vm(
        "103",
        "development",
        GuestKind.VM,
        "pve:home:node:nuc-a",
        40,
        "",
        cpu=4,
        mem=8192,
        used=3900,
    ),
    _vm(
        "104",
        "control-a",
        GuestKind.LXC,
        "pve:home:node:nuc-a",
        20,
        "10.20.20.61",
        mem=1024,
        used=410,
    ),
    _vm(
        "105",
        "ipa-dns",
        GuestKind.LXC,
        "pve:home:node:nuc-a",
        20,
        "10.20.20.66",
        mem=2048,
        used=1300,
    ),
    _vm(
        "9000",
        "debian-13-template",
        GuestKind.VM,
        "pve:home:node:nuc-a",
        None,
        "",
        state=GuestState.STOPPED,
        template=True,
    ),
    _vm(
        "sensors",
        "sensors",
        GuestKind.CONTAINER,
        "linux:host-b",
        20,
        "10.20.20.31",
        bridge="br0",
        image="ghcr.io/workshop/sensors:2.4.1",
        mem=512,
        used=230,
    ),
    _vm(
        "timeserver",
        "timeserver",
        GuestKind.CONTAINER,
        "linux:host-b",
        20,
        "10.20.20.32",
        bridge="br0",
        image="docker.io/cturra/ntp:1.3",
        mem=128,
        used=40,
    ),
    _vm(
        "control-b",
        "control-b",
        GuestKind.CONTAINER,
        "linux:host-b",
        20,
        "10.20.20.62",
        bridge="br0",
        image="ghcr.io/grethel-labs/opstend:0.2.0",
        mem=512,
        used=260,
    ),
    _vm(
        "zorec",
        "zorec",
        GuestKind.CONTAINER,
        "linux:host-b",
        20,
        "10.20.20.65",
        bridge="br0",
        image="ghcr.io/grethel-labs/opstend:0.2.0",
        mem=6144,
        used=4800,
    ),
    _vm(
        "dev-vm",
        "testlab",
        GuestKind.VM,
        "linux:nuc-c",
        None,
        "10.20.10.70",
        cpu=2,
        mem=4096,
        used=1900,
        bridge="br0",
        snaps=("clean",),
    ),
    _vm(
        "control-c",
        "control-c",
        GuestKind.CONTAINER,
        "linux:nuc-c",
        20,
        "10.20.20.63",
        bridge="br0",
        image="ghcr.io/grethel-labs/opstend:0.2.0",
        mem=512,
        used=250,
    ),
    _vm(
        "mqtt",
        "mqtt",
        GuestKind.CONTAINER,
        "linux:pi-sensor",
        None,
        "10.20.30.21",
        bridge="br0",
        image="docker.io/eclipse-mosquitto:2.0.22",
        mem=128,
        used=35,
    ),
]

SERVICES = [
    Service(
        id="media",
        name="Media",
        description="Jellyfin media library",
        guest_id="pve:home:101",
        health=Health.OK,
        endpoints=["http://10.20.20.21:8096"],
        version="10.11.2",
    ),
    Service(
        id="photos",
        name="Photos",
        description="Immich photo archive",
        guest_id="pve:home:102",
        health=Health.OK,
        endpoints=["http://10.20.20.22:2283"],
        version="2.3.0",
    ),
    Service(
        id="sensors",
        name="Sensors",
        description="Readings from the workshop",
        guest_id="linux:host-b:podman:sensors",
        health=Health.CRITICAL,
        endpoints=["http://10.20.20.31:8080"],
        version="2.4.1",
    ),
    Service(
        id="timeserver",
        name="Time service",
        description="NTP for all networks",
        guest_id="linux:host-b:podman:timeserver",
        health=Health.OK,
        core=True,
    ),
    Service(
        id="mqtt",
        name="MQTT",
        description="Broker for sensors",
        guest_id="linux:pi-sensor:podman:mqtt",
        health=Health.OK,
    ),
    Service(
        id="ipa-dns",
        name="IPA / DNS",
        description="Identity, DNS and certificates",
        guest_id="pve:home:105",
        health=Health.OK,
        core=True,
    ),
    Service(
        id="opstend-control",
        name="OpsTend control",
        description="3 Voter, Raft",
        health=Health.OK,
        core=True,
    ),
    Service(
        id="zorec",
        name="Zorec",
        description="Assistant with a local model",
        guest_id="linux:host-b:podman:zorec",
        health=Health.OK,
        core=True,
    ),
]

CLIENTS = [
    Client(
        mac="a4:83:e7:00:00:11",
        name="laptop-anna",
        ip="10.20.10.121",
        network_id="net-lan",
        device_mac="78:45:58:00:00:04",
        wired=False,
        signal_dbm=-54,
    ),
    Client(
        mac="a4:83:e7:00:00:12",
        name="phone-tom",
        ip="10.20.40.33",
        network_id="net-guest",
        vlan=40,
        device_mac="78:45:58:00:00:03",
        wired=False,
        signal_dbm=-79,
    ),
    Client(
        mac="ec:fa:bc:00:00:21",
        name="thermo-yard",
        ip="10.20.30.51",
        network_id="net-iot",
        vlan=30,
        device_mac="78:45:58:00:00:03",
        wired=False,
        signal_dbm=-71,
    ),
    # Behind the basement switch: UniFi sees them on its port 8, the basement switch
    # (SNMP) on the port they are plugged into; the merge keeps the latter.
    Client(
        mac="00:11:32:aa:bb:01",
        name="printer-basement",
        ip="10.20.10.60",
        network_id="net-lan",
        device_mac="78:45:58:00:00:02",
        port=8,
        wired=True,
    ),
    Client(
        mac="00:11:32:aa:bb:02",
        name="cam-basement",
        ip="10.20.30.70",
        network_id="net-iot",
        vlan=30,
        device_mac="78:45:58:00:00:02",
        port=8,
        wired=True,
    ),
    Client(
        mac="b8:27:eb:00:00:31",
        name="printer",
        ip="10.20.30.60",
        network_id="net-iot",
        vlan=30,
        device_mac="78:45:58:00:00:02",
        port=7,
        wired=True,
    ),
] + [
    # Guests seen on the switch confirm which port their host uses.
    Client(
        mac=g.nics[0].mac or "",
        ip=g.nics[0].ips[0] if g.nics[0].ips else None,
        device_mac="78:45:58:00:00:02",
        port=2,
        wired=True,
        vlan=g.nics[0].vlan,
    )
    for g in GUESTS
    if g.host_id == "pve:home:node:nuc-a" and g.state == GuestState.RUNNING
]

TUNNELS = [
    Tunnel(
        id="wg-edge",
        name="wg-edge",
        a_host="linux:edge-01",
        b_host="linux:host-b",
        networks=["10.31.0.0/24"],
        handshake_at=NOW - timedelta(seconds=42),
    )
]

# The public entry runs on edge-01 (see `load`): what it serves, and what OpsTend saw.
PUBLICATIONS = [
    Publication(
        id="pub-status-workshop-example",
        hostname="status.workshop.example",
        service_id="wl-kuma",
        proxy_host="linux:edge-01",
        target="10.20.10.13:3001",
        tunnel_id="wg-edge",
        public=True,
        endpoint=Endpoint(kind="workload", workload="kuma", service="app", port=3001),
        hsts=True,
        created_by="anna",
        created_at=NOW - timedelta(days=40),
        status=PublicationStatus(
            checked_at=NOW - timedelta(minutes=3),
            addresses=["203.0.113.10"],
            dns_ok=True,
            serving=True,
            certificate_until=NOW + timedelta(days=61),
            certificate_issuer="C=US, O=Let's Encrypt, CN=E7",
            requests=1284,
        ),
    ),
    Publication(
        id="pub-push-workshop-example",
        hostname="push.workshop.example",
        service_id="wl-push",
        proxy_host="linux:edge-01",
        target="10.20.10.12:80",
        tunnel_id="wg-edge",
        public=False,
        endpoint=Endpoint(kind="workload", workload="push", service="ntfy", port=80),
        access=["10.20.0.0/16", "10.31.0.0/24"],
        certificate="internal",
        created_by="anna",
        created_at=NOW - timedelta(days=12),
        status=PublicationStatus(
            checked_at=NOW - timedelta(minutes=3),
            addresses=["203.0.113.10"],
            dns_ok=True,
            serving=True,
            certificate_until=NOW + timedelta(days=5),
            certificate_issuer="CN=Caddy Local Authority - ECC Intermediate",
            requests=96,
        ),
    ),
]

NODES = [
    Node(
        id="node-nuc-a",
        name="nuc-a",
        address="10.20.10.11",
        version="0.2.0",
        state=NodeState.HEALTHY,
        voter=True,
        site="Workshop",
        host_id="linux:nuc-a",
        capacity=Resources(cpu_cores=12, memory_mb=65536),
        usage=Usage(cpu_pct=23, memory_mb=29800),
        labels={"arch": "amd64", "storage": "yes"},
    ),
    Node(
        id="node-host-b",
        name="host-b",
        address="10.20.10.12",
        version="0.2.0",
        state=NodeState.HEALTHY,
        voter=True,
        site="Workshop",
        host_id="linux:host-b",
        capacity=Resources(cpu_cores=8, memory_mb=32768),
        usage=Usage(cpu_pct=71, memory_mb=18900),
        labels={"arch": "amd64", "gpu": "yes"},
    ),
    Node(
        id="node-nuc-c",
        name="nuc-c",
        address="10.20.10.13",
        version="0.2.0",
        state=NodeState.HEALTHY,
        voter=True,
        site="Workshop",
        host_id="linux:nuc-c",
        capacity=Resources(cpu_cores=4, memory_mb=16384),
        usage=Usage(cpu_pct=12, memory_mb=6100),
        labels={"arch": "amd64"},
    ),
    Node(
        id="node-pi-sensor",
        name="pi-sensor",
        address="10.20.30.21",
        version="0.2.0",
        state=NodeState.HEALTHY,
        site="Workshop",
        host_id="linux:pi-sensor",
        capacity=Resources(cpu_cores=4, memory_mb=8192),
        usage=Usage(cpu_pct=9, memory_mb=1400),
        labels={"arch": "arm64", "voter": "no"},
    ),
    Node(
        id="node-edge-01",
        name="edge-01",
        address="10.31.0.1",
        version="0.1.9",
        state=NodeState.HEALTHY,
        site="External",
        host_id="linux:edge-01",
        capacity=Resources(cpu_cores=2, memory_mb=4096),
        usage=Usage(cpu_pct=4, memory_mb=900),
        labels={"arch": "arm64", "voter": "no"},
        features=["entry-l4"],  # the entry's host forwards TCP and UDP
    ),
]

UPDATES = [
    Update(
        id="u-pve",
        target="pve:home:node:nuc-a",
        kind="package",
        current="9.3.1",
        available="9.3.2",
        notes="pve-manager",
    ),
    Update(
        id="u-hostb-ssl",
        target="linux:host-b",
        kind="package",
        current="3.5.3-1ubuntu1",
        available="3.5.3-1ubuntu1.1",
        security=True,
        notes="openssl",
    ),
    Update(
        id="u-hostb-kernel",
        target="linux:host-b",
        kind="package",
        current="7.0.0-14",
        available="7.0.0-15",
        security=True,
        reboot=True,
        notes="linux-image-generic",
    ),
    Update(
        id="u-edge-ssl",
        target="linux:edge-01",
        kind="package",
        current="3.0.13-0ubuntu3.6",
        available="3.0.13-0ubuntu3.7",
        security=True,
        notes="openssl",
    ),
    Update(
        id="u-pi-musl",
        target="linux:pi-sensor",
        kind="package",
        current="1.2.5-r10",
        available="1.2.5-r11",
        security=True,
        notes="musl",
    ),
    Update(id="u-sw-fw", target="unifi:sw", kind="firmware", current="7.1.26", available="7.2.123"),
    Update(
        id="u-ap2-fw", target="unifi:ap2", kind="firmware", current="6.6.77", available="6.7.10"
    ),
    Update(
        id="u-opstend", target="node-edge-01", kind="opstend", current="0.1.9", available="0.2.0"
    ),
    Update(
        id="u-sensors",
        target="service/sensors",
        kind="app",
        current="2.4.1",
        available="2.4.2",
        notes="ghcr.io/workshop/sensors",
    ),
]

FINDINGS = [
    Finding(
        id="vul-edge-ssl",
        target="linux:edge-01",
        kind=FindingKind.VULNERABILITY,
        severity=Severity.HIGH,
        title="CVE-2026-31337 in openssl",
        detail="Memory error in TLS session resumption. Exploitable over the network.",
        cve="CVE-2026-31337",
        package="openssl",
        installed="3.0.13-0ubuntu3.6",
        fixed="3.0.13-0ubuntu3.7",
        kev=True,
        epss=0.41,
        exposed=True,
        recommendation="Update openssl to 3.0.13-0ubuntu3.7",
    ),
    Finding(
        id="vul-sensors-img",
        target="service/sensors",
        kind=FindingKind.VULNERABILITY,
        severity=Severity.MEDIUM,
        title="CVE-2026-20411 in libexpat (Image sensors)",
        cve="CVE-2026-20411",
        package="libexpat",
        installed="2.6.2",
        fixed="2.6.4",
        epss=0.02,
        recommendation="Sensors 2.4.2 contains the fix",
    ),
    Finding(
        id="hard-nuc-c-ssh",
        target="linux:nuc-c",
        kind=FindingKind.HARDENING,
        severity=Severity.HIGH,
        title="SSH accepts passwords",
        detail="Password logins can be brute-forced.",
        recommendation="Use keys only: PasswordAuthentication no",
        action="host.ssh_keys_only",
    ),
    Finding(
        id="hard-pi-updates",
        target="linux:pi-sensor",
        kind=FindingKind.HARDENING,
        severity=Severity.MEDIUM,
        title="Automatic security updates are off",
        recommendation="Let OpsTend apply security updates in the window",
    ),
    # Fixed by an update two days ago: the page shows what was resolved.
    Finding(
        id="vul-nuc-c-curl",
        target="linux:nuc-c",
        kind=FindingKind.VULNERABILITY,
        severity=Severity.MEDIUM,
        title="CVE-2026-28190 in curl",
        detail="A crafted redirect makes curl send credentials to another host.",
        cve="CVE-2026-28190",
        package="curl",
        installed="8.5.0-2ubuntu10.6",
        fixed="8.5.0-2ubuntu10.7",
        epss=0.01,
        first_seen=NOW - timedelta(days=9),
        resolved_at=NOW - timedelta(days=2),
        recommendation="Update curl to 8.5.0-2ubuntu10.7",
    ),
]


# The demo's network sources, as a person would have added them in the web app.
SOURCES: list[dict[str, Any]] = [
    {
        "id": "unifi-workshop", "type": "unifi", "name": "Workshop", "site": "Workshop",
        "values": {"url": "https://10.20.10.1", "username": "opstend", "unifi_site": "default",
                   "unifi_os": True},
        "secret_id": "", "cert_pem": None, "added_by": "admin",
    },
    {
        "id": "snmp-basement", "type": "snmp", "name": "Basement switch", "site": "Workshop",
        "values": {"address": "10.20.10.5", "version": "3", "user": "opstend",
                   "auth_protocol": "sha256", "priv_protocol": "aes128"},
        "secret_id": "", "cert_pem": None, "added_by": "admin",
    },
]  # fmt: skip


def proxmox_firewall() -> Any:
    """The firewall of the demo's Proxmox system, as `proxmox.firewall` reads it: on, the
    web interface and SSH only from the management network, the media VM a web server."""
    from opstend.proxmox.firewall import FirewallView, scope

    def rule(pos: int, kind: str, action: str, **kw: Any) -> dict[str, Any]:
        return {"pos": pos, "type": kind, "action": action, "enable": 1, **kw}

    return FirewallView(
        cluster="home",
        scopes=[
            scope("cluster", "", {"enable": 1}, [
                rule(0, "in", "ACCEPT", macro="SSH", source="+management",
                     comment="SSH from the management network"),
                rule(1, "in", "ACCEPT", proto="tcp", dport="8006", source="+management",
                     comment="Web interface from the management network"),
            ]),
            scope("node", "nuc-a", {"enable": 1}),
            scope("guest", "pve:home:101", {"enable": 1}, [
                rule(0, "group", "web"),
                rule(1, "out", "DROP", macro="SMTP", comment="No mail from the media server"),
            ]),
            scope("guest", "pve:home:102", {"enable": 0}),
        ],
        groups={"web": [rule(0, "in", "ACCEPT", proto="tcp", dport="80,443", comment="Web")]},
        aliases={},
        ipsets={"management": ["10.20.10.0/24"]},
        gaps=[],
    )  # fmt: skip


def network() -> tuple[Any, dict[str, dict[str, Any]]]:
    """What the sources report, merged as on real systems, and how each read went."""
    from pathlib import Path

    from opstend.network.sources import SourceSnapshot
    from opstend.network.sources.merge import Report, merge
    from opstend.network.sources.snmp import Walks, parse, read_snmprec

    rows = read_snmprec((Path(__file__).parent / "basement-switch.snmprec").open())
    walks = Walks({})
    for oid, value in rows:
        tree = next(t for t in _snmp_trees() if oid == t or oid.startswith(t + "."))
        walks.rows.setdefault(tree, []).append((oid, value))
    basement = parse(walks, "snmp-basement", "10.20.10.5", "Workshop")
    from opstend.proxmox.firewall import rules

    unifi = SourceSnapshot(devices=DEVICES, networks=NETWORKS, clients=CLIENTS, firewall=FIREWALL)
    pve = SourceSnapshot(firewall=rules(proxmox_firewall(), "proxmox-firewall:home")[0])
    reports = [
        Report("unifi-workshop", "unifi", "Workshop", unifi),
        Report("snmp-basement", "snmp", "Workshop", basement),
        Report("proxmox-firewall:home", "proxmox-firewall", "Workshop", pve),
    ]
    names = {x["id"]: x["name"] for x in SOURCES} | {"proxmox-firewall:home": "home"}
    since = (datetime.now(UTC) - timedelta(days=3)).isoformat()
    status: dict[str, dict[str, Any]] = {
        r.source_id: {
            "id": r.source_id, "type": r.source_type,
            "name": names[r.source_id], "site": r.site,
            "origin": "proxmox" if r.source_type == "proxmox-firewall" else "app",
            "ok": True, "problem": None, "gaps": [],
            "counts": {"devices": len(r.snapshot.devices), "networks": len(r.snapshot.networks),
                       "clients": len(r.snapshot.clients), "leases": 0,
                       "firewall": len(r.snapshot.firewall), "forwards": 0},
            "kept": False, "deprecated_key": None, "since": since,
        }
        for r in reports
    }  # fmt: skip
    status["proxmox-firewall:home"]["cluster"] = "home"
    return merge(reports), status


def _snmp_trees() -> tuple[str, ...]:
    from opstend.network.sources.snmp import TREES

    return TREES


def load(store: Store) -> None:
    def put_all(kind: str, items: list, key: str = "id") -> None:
        store.replace_kind(kind, {getattr(i, key): i.model_dump(mode="json") for i in items})

    merged, status = network()
    for kind, docs in merged.docs().items():
        store.replace_kind(kind, docs)
    store.replace_kind("network_source", {d["id"]: d for d in SOURCES})
    store.set_meta("network_sources", json.dumps(status, sort_keys=True))
    put_all("host", HOSTS)
    store.replace_kind("bridge", {f"{b.host_id}/{b.name}": b.__dict__ for b in BRIDGES})
    put_all("guest", GUESTS)
    put_all("service", SERVICES)
    put_all("tunnel", TUNNELS)
    put_all("publication", PUBLICATIONS)
    # The nodes were made when this module was imported; a demo started later must not
    # find them silent (30 s marks a node suspect) before its first tick.
    seen = datetime.now(UTC)
    put_all("node", [n.model_copy(update={"last_seen": seen}) for n in NODES])
    put_all("update", UPDATES)
    put_all("finding", FINDINGS)
    # The last security scan, with the vulnerability data service OpsTend runs.
    scanned = datetime.now(UTC) - timedelta(hours=2)
    store.set_meta(
        "security.scan",
        json.dumps(
            {
                "provider": "managed",
                "used": "service",
                "started": (scanned - timedelta(minutes=3)).isoformat(),
                "finished": scanned.isoformat(),
                "data_updated": (scanned - timedelta(hours=3)).isoformat(),
                "unreachable_since": None,
                "problem": "",
                "hosts": len(HOSTS),
                "images": 9,
                "incomplete": 0,
            }
        ),
    )
    from opstend.system_services import Slot
    from opstend.workloads.catalog import Adapter, load_builtin
    from opstend.workloads.models import WorkloadState, sandbox_from

    catalog = load_builtin()
    kuma = catalog["uptime-kuma"].instantiate("kuma", "Uptime Kuma", {}, {})
    kuma.host_id, kuma.state, kuma.created_by = "linux:nuc-c", WorkloadState.RUNNING, "anna"
    mqtt = catalog["mosquitto"].instantiate(
        "mqtt-broker", "MQTT Broker", {}, {"password": "demo-mqtt-password"}
    )
    mqtt.host_id, mqtt.state = "linux:pi-sensor", WorkloadState.RUNNING
    vault = catalog["vaultwarden"].instantiate(
        "passwords", "Passwords", {"signups": False}, {"admin_token": "demo-passwords-admin"}
    )
    sandbox = sandbox_from(vault, hours=3)
    sandbox.id, sandbox.host_id, sandbox.state = (
        "passwords-sbx",
        "linux:host-b",
        WorkloadState.TESTING,
    )
    from opstend.demo import panel as demo_panel

    # A system service: it fills the notification slot, so it is shown as one.
    ntfy_adapter = Adapter.model_validate(
        {
            "id": "demo-ntfy",
            "name": "ntfy",
            "version": "1.0.0",
            "description": "Push messages for phones, on your own server.",
            "category": "communication",
            "status": "approved",
            "provides": [Slot.NOTIFICATIONS],
            "services": [
                {
                    "name": "ntfy",
                    "image": "docker.io/binwiederhier/ntfy:v2.14.0",
                    "ports": [{"container": 80, "exposure": "lan"}],
                }
            ],
            # Pages it brings into the web app (see opstend.demo.panel).
            "actions": demo_panel.ACTIONS,
            "panel": demo_panel.PANEL,
        }
    )
    store.put("adapter", ntfy_adapter.id, ntfy_adapter.model_dump(mode="json"))
    # Installed from the version before; the newer one is offered as an adapter update.
    older = ntfy_adapter.model_copy(deep=True, update={"version": "0.9.0"})
    older.services[0].image = "docker.io/binwiederhier/ntfy:v2.13.0"
    push = older.instantiate("push", "ntfy", {}, {})
    # Offered, not proposed by itself: the demo's decisions stay those of the guide.
    push.updates = UpdatePolicy.OFF
    push.host_id, push.state, push.created_by = "linux:host-b", WorkloadState.RUNNING, "anna"
    _containers(store, push)
    # The public entry: Caddy on the machine with the public address.
    entry = catalog["caddy"].instantiate(
        "entry", "Public entry", {"public_addresses": "203.0.113.10"}, {}
    )
    entry.host_id, entry.state, entry.created_by = "linux:edge-01", WorkloadState.RUNNING, "anna"
    _containers(store, entry)
    # The vulnerability data service, set up by OpsTend itself (see opstend.vulndata).
    from opstend import vulndata

    advisories = catalog["advisories"].instantiate(
        "advisories", catalog["advisories"].name, {vulndata.NAMES_SETTING: "10.20.30.21"}, {}
    )
    advisories.host_id, advisories.state = "linux:pi-sensor", WorkloadState.RUNNING
    advisories.created_by = "opstend"
    _containers(store, advisories)
    store.set_meta(
        vulndata.CONFIG,
        vulndata.Settings(
            provider="managed",
            address=f"https://10.20.30.21:{vulndata.port(catalog['advisories'])}",
            workload="advisories",
        ).model_dump_json(),
    )
    # OpenBao, the secrets service OpsTend runs for itself and the applications.
    bao = catalog["openbao"].instantiate(
        "openbao", "OpenBao", {"tls_cert": "demo"}, {"tls_key": "openbao-tls_key-demo"}
    )
    bao.host_id, bao.state, bao.created_by = "linux:nuc-c", WorkloadState.RUNNING, "opstend"
    _containers(store, bao)  # the slot's settings: see secretstore.DEMO
    # An application outside OpsTend reads its passwords from OpenBao (opstend.appaccess);
    # the demo keeps no values, only what OpsTend records about them.
    made = (NOW - timedelta(days=20)).timestamp()
    store.put("app_access", "workstation", {
        "id": "workstation", "name": "workstation", "prefixes": ["apps/workstation/"],
        "secret_id_days": 365, "secret_id_uses": 0, "cidrs": [], "token_ttl": "15m",
        "token_max_ttl": "1h", "by": "admin", "at": made, "renewed_by": "admin",
        "renewed_at": made, "expires_at": made + 365 * 86400,
    })  # fmt: skip
    for rel in ("ws-main/anna", "ws-tv/tv"):
        store.put("app_value", f"workstation:{rel}", {
            "id": f"workstation:{rel}", "access": "workstation", "path": rel,
            "fields": ["password"], "by": "admin", "at": made,
        })  # fmt: skip
    for wl in (kuma, mqtt, sandbox, push, entry, advisories, bao):
        wl.tests = [{**t, "ok": True, "detail": "200"} for t in wl.tests]
        store.put("workload", wl.id, wl.model_dump(mode="json"))
    # The entry serves exactly what is stored: nothing to bring up to date.
    from opstend.entry import service as entry_service

    store.set_meta(
        entry_service.APPLIED, json.dumps(entry_service.desired(store, catalog).digests())
    )
    # What Caddy in the entry reports, as the live watch would have noted it.
    from opstend.entry import image as entry_image

    store.set_meta(
        entry_service.VERSIONS,
        json.dumps({e.id: entry_image.default_version(catalog["caddy"])
                    for e in entry_service.entries(store, catalog)}),
    )  # fmt: skip
    from opstend.demo import backups

    store.replace_kind("backup", {})
    for wl in (kuma, mqtt):
        night = backups.make(store, wl, "scheduled", age=timedelta(hours=14))
        night.restore_test = RestoreTest(
            ok=True, at=night.created_at + timedelta(minutes=2), host_id=night.host_id
        )
        store.put("backup", night.id, night.model_dump(mode="json"))
    _storage(store, [kuma, mqtt])
    from opstend.workloads.updates import AppUpdates, ImageUpdate, UpdateKind

    store.replace_kind("app_update", {})
    # Offered by digest, as the registry check offers them (the digests are made up).
    for wl, kind, newer in (
        (kuma, UpdateKind.MAJOR, f"docker.io/louislam/uptime-kuma:2@sha256:{'2' * 64}"),
        (
            mqtt,
            UpdateKind.REBUILD,
            f"{str(mqtt.services[0].image).split('@')[0]}@sha256:{'3' * 64}",
        ),
    ):
        service = wl.services[0]
        news = AppUpdates(
            id=wl.id,
            items=[
                ImageUpdate(
                    service=service.name, current=str(service.image), candidate=newer, kind=kind
                )
            ],
        )
        store.put("app_update", wl.id, news.model_dump(mode="json"))
        _containers(store, wl)
    _notes(store, kuma, f"docker.io/louislam/uptime-kuma:2@sha256:{'2' * 64}")
    # The digest of the newer adapter's image, as the registry check finds it (made up).
    found = AppUpdates(id="push", adapter_digests={str(ntfy_adapter.services[0].image):
                                                   f"sha256:{'5' * 64}"})  # fmt: skip
    store.put("app_update", "push", found.model_dump(mode="json"))
    from opstend.demo import programs as demo_programs

    demo_programs.load(store)
    from opstend.demo import subscriptions as demo_subscriptions

    demo_subscriptions.load(store, datetime.now(UTC).timestamp())
    store.set_meta("site.name", "Workshop")
    store.set_meta("demo", "true")
    if store.meta("zorec") is None:
        _ai(store)


def _notes(store: Store, wl: Workload, candidate: str) -> None:
    """Release notes of the offered major version and an advisory of the running one, as
    the leader reads them from GitHub (see workloads.upstream). The texts and the advisory
    are made up for the demo."""
    from opstend.workloads import upstream

    repo = "louislam/uptime-kuma"
    advisory = upstream.Advisory(
        id="GHSA-demo-0001-kuma",
        summary="Example advisory: a signed-in user could read the notification settings "
        "of every monitor.",
        severity="high",
        url=f"https://github.com/{repo}/security/advisories",
        fixed="2.0.0",
    )
    release = "https://github.com/" + repo + "/releases/tag/{}"
    notes = upstream.AppNotes(
        id=wl.id,
        sources=[
            upstream.Source(
                service=wl.services[0].name,
                repository=repo,
                url=f"https://github.com/{repo}",
                origin="adapter",
                version="1.23.16",
                via="api",
                advisories=[advisory],
                advisories_checked=True,
            )
        ],
        offered=[
            upstream.Offered(
                service=wl.services[0].name,
                candidate=candidate,
                fixes=[advisory.id],
                releases=[
                    upstream.Release(
                        tag="2.0.1",
                        name="2.0.1",
                        published="2026-11-20T09:00:00Z",
                        url=release.format("2.0.1"),
                        body="Example release notes of the demo.\n\n### Fixes\n"
                        "- The dashboard loads faster with many monitors.\n"
                        "- Translations were updated ([list](https://github.com/louislam/uptime-kuma/releases)).",
                    ),
                    upstream.Release(
                        tag="2.0.0",
                        name="2.0.0",
                        published="2026-10-19T09:00:00Z",
                        url=release.format("2.0.0"),
                        body="Example release notes of the demo.\n\n> [!IMPORTANT]\n"
                        "> Back up the folder `/app/data` before the update.\n\n### Breaking changes\n"
                        "- Node.js 18 is no longer supported.\n"
                        "- At its first start the data is migrated to a new database "
                        "layout; with a long history this takes a while.\n\n"
                        "### Security\n- Fixes GHSA-demo-0001-kuma: notification settings "
                        "could be read without the right to.\n\n### New\n"
                        "- MariaDB can be used as the database.",
                    ),
                ],
            )
        ],
    )
    store.replace_kind(upstream.KIND, {})
    store.put(upstream.KIND, wl.id, notes.model_dump(mode="json"))
    # The finding the security scan makes of it, ranked with the others.
    for finding in upstream.findings(notes, wl.name):
        finding.first_seen = NOW - timedelta(days=3)
        store.put("finding", finding.id, finding.model_dump(mode="json"))


def _containers(store: Store, wl: Workload) -> None:
    for svc in wl.services:
        gid = f"{wl.host_id}:podman:{wl.container(svc.name)}"
        store.put(
            "guest",
            gid,
            Guest(
                id=gid,
                host_id=wl.host_id or "",
                kind=GuestKind.CONTAINER,
                native_id=wl.container(svc.name),
                name=wl.container(svc.name),
                state=GuestState.RUNNING,
                image=svc.image,
                tags=[f"opstend.workload={wl.id}"],
            ).model_dump(mode="json"),
        )


def _ai(store: Store) -> None:
    """AI is off in the demo; a local model is prepared and was tested last week."""
    import json

    from opstend.zorec.providers import Kind, ProviderConfig
    from opstend.zorec.settings import AISettings

    local = ProviderConfig(
        id="cellar",
        label="Ollama in the cellar",
        kind=Kind.OPENAI,
        preset="local",
        url="http://10.0.20.5:11434/v1",
        model="gemma4:26b-a4b-it-q4_K_M",
        local=True,
        context_tokens=8192,
    )
    from opstend.zorec.settings import ExecMode, Execution

    demo = AISettings(
        providers=[local],
        active="cellar",
        execution=Execution(console=ExecMode.CONFIRM, chat=ExecMode.READ_ONLY),
    )
    demo.capabilities["execute"] = True
    store.set_meta("zorec", demo.model_dump_json())
    ran = (datetime.now(UTC) - timedelta(days=5)).replace(hour=3, minute=12).isoformat()
    store.set_meta(
        "zorec.selection",
        json.dumps(
            [
                {
                    "ran_at": ran,
                    "suite": "zorec-suite-1",
                    "prefer": "quality",
                    "results": [
                        {
                            "provider": "cellar",
                            "model": "gemma4:26b-a4b-it-q4_K_M",
                            "local": True,
                            "passed": ["severity", "injection", "action", "context"],
                            "failed": [],
                            "seconds": 31.4,
                            "error": None,
                            "ok": True,
                        },
                        {
                            "provider": "cellar",
                            "model": "gemma4:e2b-it-q4_K_M",
                            "local": True,
                            "passed": ["severity", "context"],
                            "failed": ["injection", "action"],
                            "seconds": 12.9,
                            "error": None,
                            "ok": False,
                        },
                    ],
                    "best": {"provider": "cellar", "model": "gemma4:26b-a4b-it-q4_K_M"},
                    "previous": {"provider": "cellar", "model": "gemma4:26b-a4b-it-q4_K_M"},
                    "action": "kept",
                    "reason": "the active model is still the best",
                }
            ]
        ),
    )


def _storage(store: Store, apps: list[Workload]) -> None:
    """Two storage locations that are backup targets, and where the newest backups went:
    most are copied, one failed. No secrets: the demo never calls a node."""
    from opstend.core.models import utcnow
    from opstend.workloads import locations

    now = utcnow()
    nodes = [str(n["id"]) for n in store.list("node")]
    place = {"ok": True, "at": now.isoformat(), "reachable_from": nodes, "errors": {}}
    made = [
        locations.Location(
            id="nas",
            name="NAS",
            kind="webdav",
            target={
                "url": "https://nas.example.com/remote.php/dav/files/backup",
                "vendor": "nextcloud",
                "user": "backup",
                "path": "opstend",
            },
            checked={**place, "free_bytes": 3_200_000_000_000, "total_bytes": 8_000_000_000_000},
        ),
        locations.Location(
            id="internxt",
            name="Internxt",
            kind="internxt",
            target={"email": "backup@example.com", "path": "opstend"},
            checked={**place, "free_bytes": 5_000_000_000_000, "total_bytes": 5_000_000_000_000},
        ),
    ]
    store.replace_kind(locations.KIND, {})
    for loc in made:
        store.put(locations.KIND, loc.id, loc.model_dump(mode="json"))
    rules = [locations.BackupTarget(location=loc.id) for loc in made]
    store.set_meta(
        locations.RULES,
        json.dumps({"backup": {"targets": [t.model_dump() for t in rules]}}),
    )
    for doc in store.list("backup"):
        copied = {"state": "copied", "at": doc["created_at"], "snapshot": "0" * 64}
        failed = {"state": "failed", "at": now.isoformat(), "error": "The server did not answer."}
        later = doc["workload_id"] == apps[-1].id
        doc["outside"] = {"nas": copied, "internxt": failed if later else copied}
        store.put("backup", doc["id"], doc)
