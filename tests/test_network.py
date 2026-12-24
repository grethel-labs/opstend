import re
from pathlib import Path

import pytest

from opstend import i18n
from opstend.adapters.base import Bridge
from opstend.core.models import (
    Client,
    Device,
    DeviceKind,
    FirewallRule,
    Guest,
    GuestKind,
    GuestState,
    Host,
    Lldp,
    Network,
    Nic,
    Platform,
    Port,
    RuleAction,
)
from opstend.network import analysis, graph, plantuml

NETS = [
    Network(id="lan", name="LAN", subnet="10.20.10.0/24"),
    Network(id="srv", name="Server", vlan=20, subnet="10.20.20.0/24"),
    Network(id="iot", name="IoT", vlan=30, subnet="10.20.30.0/24"),
]


def fixture(port_vlans=(20,), rules=None, iot_isolated=False):
    nets = [n.model_copy() for n in NETS]
    nets[2].isolated = iot_isolated
    gw = Device(
        id="unifi:gw",
        name="gw",
        kind=DeviceKind.GATEWAY,
        mac="aa:00",
        ports=[Port(index=4, name="P4", up=True, speed_mbps=1000)],
    )
    sw = Device(
        id="unifi:sw",
        name="sw-workshop",
        kind=DeviceKind.SWITCH,
        mac="aa:01",
        uplink_mac="aa:00",
        uplink_port=4,
        poe_budget_watts=50,
        ports=[
            Port(index=1, name="P1", up=True, speed_mbps=1000, is_uplink=True),
            Port(
                index=2,
                name="P2",
                up=True,
                speed_mbps=100,
                max_speed_mbps=1000,
                native_vlan=1,
                tagged_vlans=list(port_vlans),
                poe_watts=45,
                lldp=Lldp(chassis="bc:00", port="enp1s0", name="nuc-a"),
            ),
            Port(index=3, name="P3", up=True, speed_mbps=1000, rx_errors=500),
        ],
    )
    ap = Device(
        id="unifi:ap",
        name="ap-flur",
        kind=DeviceKind.ACCESS_POINT,
        mac="aa:02",
        uplink_mac="aa:01",
        uplink_port=3,
        ports=[Port(index=1, name="P1", up=True, is_uplink=True, speed_mbps=1000)],
    )
    host = Host(id="pve:node:nuc-a", name="nuc-a", platform=Platform.PROXMOX, address="10.20.10.11")
    guest = Guest(
        id="pve:101",
        host_id=host.id,
        kind=GuestKind.VM,
        native_id="101",
        name="media",
        state=GuestState.RUNNING,
        nics=[Nic(name="net0", mac="bc:24:00:00:00:01", bridge="vmbr0", vlan=30)],
    )
    bridge = Bridge(host_id=host.id, name="vmbr0", vlan_aware=True, mac="bc:00")
    laptop = Client(
        mac="11:22",
        name="laptop",
        ip="10.20.30.50",
        network_id="iot",
        vlan=30,
        device_mac="aa:02",
        wired=False,
        signal_dbm=-80,
    )
    fw = rules or []
    g = graph.build(
        devices=[gw, sw, ap],
        clients=[laptop],
        networks=nets,
        firewall=fw,
        hosts=[host],
        guests=[guest],
        bridges=[bridge],
    )
    return g, [gw, sw, ap]


def test_graph_joins_unifi_and_proxmox():
    g, _ = fixture()
    kinds = {(g.vertices[e.a].kind, g.vertices[e.b].kind) for e in g.edges}
    assert ("switch", "host") in kinds  # via LLDP chassis = bridge MAC
    assert ("gateway", "switch") in kinds and ("switch", "ap") in kinds
    assert ("guest", "bridge") in kinds and ("ap", "client") in kinds


def test_vlan_mismatch_is_found_with_fix():
    g, devices = fixture(port_vlans=(20,))
    found = [i for i in analysis.analyze(g, devices) if i.code == "vlan-not-carried"]
    assert len(found) == 1
    assert "VLAN 30" in found[0].title and found[0].fix["add_vlan"] == 30
    g2, devices2 = fixture(port_vlans=(20, 30))
    assert not [i for i in analysis.analyze(g2, devices2) if i.code == "vlan-not-carried"]


def test_link_poe_errors_wifi_findings():
    g, devices = fixture()
    codes = {i.code for i in analysis.analyze(g, devices)}
    assert {"link-downgraded", "poe-budget", "port-errors", "weak-wifi"} <= codes


def test_explain_path_through_firewall():
    rules = [
        FirewallRule(
            id="r",
            name="IoT to Server",
            action=RuleAction.DROP,
            src="net:IoT",
            dst="net:Server",
            order=1,
        )
    ]
    g, _ = fixture(port_vlans=(20, 30), rules=rules)
    # laptop (IoT, VLAN 30) to guest (VLAN 30): same VLAN, switched.
    same = graph.explain(g, "client:11:22", "pve:101")
    assert same.reachable and "same VLAN" in same.steps[0]
    g.vertices["pve:101"]  # guest exists
    # Move the guest to VLAN 20 (Server): the firewall rule blocks.
    for e in g.edges:
        if e.kind == "vnic":
            e.native_vlan, e.vlans = 20, [20]
    blocked = graph.explain(g, "client:11:22", "pve:101")
    assert not blocked.reachable and "IoT to Server" in blocked.steps[1]


def test_segmentation_insight_respects_isolation():
    g, devices = fixture()
    assert any(i.code == "segmentation-open" for i in analysis.analyze(g, devices))
    g2, devices2 = fixture(iot_isolated=True)
    assert not any(i.code == "segmentation-open" for i in analysis.analyze(g2, devices2))


def test_plantuml_has_hooks_and_marks_problems():
    g, devices = fixture()
    insights = analysis.analyze(g, devices)
    src = plantuml.render(g, {"physical", "network"}, insights)
    assert src.startswith("@startuml") and src.endswith("@enduml")
    assert "@hook #unifi_sw alias:unifi_sw" in src
    assert plantuml.FILL["critical"] in src  # flagged switch
    assert f"-[{plantuml.LINE['slow']},dashed]-" in src  # 100 Mbit link
    assert "Allow VLAN 30" in src
    assert plantuml.hook_id("9abc") == "n_9abc"
    assert len(plantuml.hook_id("x" * 200)) <= 64


def linux_fleet(nets=()):
    """Two VMs on one hypervisor bridge and one on another, each also managed as a Linux
    host; plus a Linux server OpsTend knows only by its address. No switch is known."""
    hypervisor = Host(id="pve:n1", name="n1", platform=Platform.PROXMOX, address="192.0.2.1")
    guests, hosts = [], [hypervisor]
    for number, (name, bridge, address) in enumerate(
        (
            ("app-1", "vmbr0", "192.0.2.11"),
            ("app-2", "vmbr0", "192.0.2.12"),
            ("outside-1", "vmbr1", "198.51.100.2"),
        ),
        start=1,
    ):
        guests.append(
            Guest(
                id=f"pve:{100 + number}",
                host_id="pve:n1",
                kind=GuestKind.VM,
                native_id=str(100 + number),
                name=name,
                state=GuestState.RUNNING,
                nics=[Nic(name="net0", mac=f"bc:24:11:00:00:0{number}", bridge=bridge)],
            )
        )
        hosts.append(Host(id=f"linux:{name}", name=name, platform=Platform.LINUX, address=address))
    hosts.append(Host(id="linux:bare", name="bare", platform=Platform.LINUX, address="192.0.2.30"))
    hosts.append(Host(id="linux:far", name="far", platform=Platform.LINUX, address="203.0.113.7"))
    bridges = [Bridge(host_id="pve:n1", name=name, vlan_aware=False) for name in ("vmbr0", "vmbr1")]
    return graph.build(
        devices=[], clients=[], networks=list(nets), firewall=[], hosts=hosts, guests=guests,
        bridges=bridges,
    )  # fmt: skip


def test_a_machine_that_is_host_and_guest_is_one_system():
    """Regression, found in the lab: "Can app-1 reach app-2?" was answered with
    "app-1 does not reach app-1", because the VM and the Linux host of the same name
    counted as two systems, and the host has no links of its own."""
    g = linux_fleet()
    assert g.twins == {
        "linux:app-1": "pve:101",
        "linux:app-2": "pve:102",
        "linux:outside-1": "pve:103",
    }
    assert graph.resolve(g, "app-1") == ["linux:app-1"]
    assert graph.resolve(g, "APP-2") == ["linux:app-2"]
    way = graph.explain(g, "app-1", "app-2")
    assert way.reachable and way.known
    assert way.hops[0] == "linux:app-1" and way.hops[-1] == "linux:app-2"
    assert "pve:n1/vmbr0" in way.hops


def test_a_host_does_not_switch_between_its_bridges():
    """Two bridges of one hypervisor are two networks, not one."""
    g = linux_fleet()
    assert graph.l2_path(g, "pve:101", "pve:103", None) is None
    assert graph.l2_path(g, "pve:101", "pve:102", None) is not None


def test_what_opstend_cannot_check_is_not_called_unreachable():
    """Regression: a server known only by its address was "not reachable" from everything.
    Not knowing the switches is not the same as a blocked way."""
    lan = Network(id="lan", name="LAN", subnet="192.0.2.0/24")
    g = linux_fleet(nets=[lan])
    same_network = graph.explain(g, "bare", "app-1")
    assert same_network.reachable and not same_network.known
    assert "LAN" in same_network.steps[0] and len(same_network.steps) == 2
    no_network = graph.explain(g, "bare", "far")
    assert not no_network.known and "far" in no_network.steps[0]
    other_bridge = graph.explain(g, "app-1", "outside-1")
    assert not other_bridge.known and not other_bridge.reachable
    assert "outside-1" in other_bridge.steps[0]
    nothing_known = graph.explain(linux_fleet(), "bare", "app-1")
    assert not nothing_known.known and not nothing_known.reachable
    # What is known stays a plain answer.
    assert graph.explain(g, "app-1", "app-2").known


def test_a_host_with_only_its_own_containers_is_not_wired():
    """Regression, found in the lab: two Linux servers, each with containers of its own,
    "did not reach" each other ("no link carries VLAN 1"), because their containers
    counted as links. Nothing is known about the switches between them."""
    lan = Network(id="lan", name="LAN", subnet="192.0.2.0/24")
    servers = [
        Host(id=f"linux:s{n}", name=f"s{n}", platform=Platform.LINUX, address=f"192.0.2.{n}")
        for n in (1, 2)
    ]
    containers = [
        Guest(
            id=f"linux:s{n}:app",
            host_id=f"linux:s{n}",
            kind=GuestKind.CONTAINER,
            native_id="app",
            name=f"app-{n}",
            state=GuestState.RUNNING,
            nics=[Nic(name="eth0")],
        )
        for n in (1, 2)
    ]
    g = graph.build(
        devices=[], clients=[], networks=[lan], firewall=[], hosts=servers,
        guests=containers, bridges=[],
    )  # fmt: skip
    way = graph.explain(g, "s1", "s2")
    assert way.reachable and not way.known
    assert not graph.reaches_network(g, "linux:s1")
    # With a switch both hang on, the answer is a plain one again.
    g2, _ = fixture()
    assert graph.reaches_network(g2, "pve:node:nuc-a")


def _router_graph(extra_hosts=(), macs=True):
    host = Host(id="linux:edge", name="edge", platform=Platform.LINUX, address="192.0.2.40")
    router = Device(
        id="router:linux:edge",
        name="edge",
        kind=DeviceKind.GATEWAY,
        mac="02:00:00:00:00:40" if macs else "",
        address="192.0.2.40",
    )
    return graph.build(
        devices=[router], clients=[], networks=[], firewall=[], hosts=[host, *extra_hosts],
        guests=[], bridges=[],
        host_macs={"linux:edge": ["02:00:00:00:00:40"]} if macs else None,
    )  # fmt: skip


def test_a_host_and_what_its_own_source_reports_are_one_machine():
    assert analysis.duplicate_ips(_router_graph()) == []
    assert analysis.duplicate_ips(_router_graph(macs=False)) == []


def test_two_machines_with_one_address_are_still_reported():
    other = Host(id="linux:other", name="other", platform=Platform.LINUX, address="192.0.2.40")
    found = analysis.duplicate_ips(_router_graph([other]))
    assert [i.code for i in found] == ["duplicate-ip"]
    assert set(found[0].objects) == {"router:linux:edge", "linux:edge", "linux:other"}


# The map draws with the colours of the look and says in words what is slow.
WEB = Path(__file__).parents[1] / "web" / "src"


def block(css: str, selector: str) -> dict[str, str]:
    """The variables of the first rule with exactly this selector."""
    bodies = [part.split("}", 1)[0] for part in css.split(f"\n{selector} {{")[1:]]
    body = "".join(bodies)
    return {
        name: value.upper() for name, value in re.findall(r"(--[\w-]+):\s*(#[0-9a-fA-F]{6})", body)
    }


def tokens(name: str, selector: str) -> dict[str, str]:
    return block("\n" + (WEB / name).read_text(encoding="utf-8"), selector)


# What a node can be, and the token of the look that fills it.
STATES = {
    "ok": "--look-ok-soft",
    "warning": "--look-warn-soft",
    "critical": "--look-bad-soft",
    "maintenance": "--look-info-soft",
    "unknown": "--look-idle-soft",
    "hover": "--look-soft",
}


@pytest.mark.parametrize(
    ("fills", "selector"),
    [(plantuml.FILL, ":root"), (plantuml.FILL_DARK, ':root[data-theme="dark"]')],
)
def test_the_map_is_filled_with_the_tones_of_the_look(fills, selector):
    look = tokens("look/tokens.css", selector)
    roles = tokens("styles.css", selector)
    wanted = {state: look[token] for state, token in STATES.items()}
    wanted |= {"system": roles["--system-soft"], "app": roles["--app-soft"]}
    assert {state: fill.upper() for state, fill in fills.items()} == wanted


@pytest.mark.parametrize("dark", [False, True])
def test_the_map_names_no_colour_of_its_own_for_a_node(dark):
    g, devices = fixture()
    source = plantuml.render(g, {"physical", "network"}, analysis.analyze(g, devices), dark=dark)
    palette = plantuml.FILL_DARK if dark else plantuml.FILL
    for line in source.split("\n"):
        if "BackgroundColor" in line:
            assert line.endswith(palette["hover"]), line
    other = plantuml.FILL if dark else plantuml.FILL_DARK
    assert not any(fill in source for fill in other.values())


@pytest.mark.parametrize(("lang", "word"), [("en", "slow"), ("de", "langsam")])
def test_a_slow_line_says_so_in_words(lang, word):
    g, devices = fixture()
    token = i18n.current.set(lang)
    try:
        source = plantuml.render(g, {"physical"}, analysis.analyze(g, devices))
    finally:
        i18n.current.reset(token)
    slow = [line for line in source.split("\n") if f"-[{plantuml.LINE['slow']},dashed]-" in line]
    assert slow and all(f"100M · {word}" in line for line in slow)
    fast = [line for line in source.split("\n") if " -- " in line]
    assert fast and not any(word in line for line in fast)


# The kinds of line that carry a colour, and the token of the look each one takes.
LINES = {
    "slow": "--look-warn",
    "vpn": "--look-info",
    "published": "--look-accent",
    "vlan": "--look-bad",
}


@pytest.mark.parametrize(
    ("lines", "selector"),
    [(plantuml.LINE, ":root"), (plantuml.LINE_DARK, ':root[data-theme="dark"]')],
)
def test_the_lines_of_the_map_take_the_colours_of_the_look(lines, selector):
    look = tokens("look/tokens.css", selector)
    assert {kind: colour.upper() for kind, colour in lines.items()} == {
        kind: look[token] for kind, token in LINES.items()
    }


@pytest.mark.parametrize("dark", [False, True])
def test_every_coloured_line_is_drawn_in_the_colours_of_the_scheme(dark):
    g, devices = fixture()
    source = plantuml.render(g, {"physical", "network"}, analysis.analyze(g, devices), dark=dark)
    allowed = set((plantuml.LINE_DARK if dark else plantuml.LINE).values())
    used = set(re.findall(r"-\[(#[0-9A-Fa-f]{6})", source))
    assert used and used <= allowed


@pytest.mark.parametrize("dark", [False, True])
def test_the_chosen_node_of_the_map_is_outlined_in_the_colours_of_the_look(dark):
    g, devices = fixture()
    source = plantuml.render(
        g, {"physical"}, analysis.analyze(g, devices), focus=devices[0].id, dark=dark
    )
    ring = re.findall(r"click BorderColor (#[0-9A-Fa-f]{6})", source)
    accent = (plantuml.LINE_DARK if dark else plantuml.LINE)["published"]
    assert ring == [accent]
