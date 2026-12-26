"""The networks a UniFi gateway hands out to people who dial in (#714). The raw entries
follow the shape of the controller's private API; no real console was asked."""

from opstend.adapters.unifi import map_devices, map_networks
from opstend.core.models import REMOTE_ACCESS, FirewallRule, Network, RuleAction
from opstend.network import analysis
from opstend.network.graph import NetworkGraph, Vertex, explain
from opstend.network.sources import SourceSnapshot
from opstend.network.sources.merge import Report, merge
from opstend.proxmox import firewall_reach

RAW = [
    {"_id": "v", "name": "WireGuard Server", "purpose": "remote-user-vpn",
     "vpn_type": "wireguard-server", "ip_subnet": "192.168.9.1/24"},
    {"_id": "l", "name": "Default", "purpose": "corporate", "ip_subnet": "10.0.0.1/24"},
    {"_id": "g", "name": "Guests", "purpose": "guest", "vlan_enabled": True, "vlan": 30,
     "ip_subnet": "10.0.30.1/24"},
    {"_id": "w", "name": "Internet", "purpose": "wan"},
    {"_id": "c", "name": "Provider", "purpose": "vpn-client"},
    {"_id": "s", "name": "Office", "purpose": "site-vpn"},
    {"_id": "o", "name": "Off", "purpose": "remote-user-vpn", "enabled": False,
     "ip_subnet": "192.168.8.1/24"},
]  # fmt: skip


def networks():
    return map_networks(RAW)


def graph(found=None):
    g = NetworkGraph()
    g.networks = found or networks()
    return g


def test_the_network_of_a_vpn_server_is_reported_with_what_it_is():
    by_name = {n.name: n for n in networks()}
    assert list(by_name) == ["WireGuard Server", "Default", "Guests"]
    vpn = by_name["WireGuard Server"]
    assert (vpn.purpose, vpn.subnet, vpn.vlan) == (REMOTE_ACCESS, "192.168.9.1/24", None)


def test_it_is_not_vlan_1():
    g = graph()
    assert g.network_for_vlan(1).name == "Default"
    assert g.network_for_vlan(None).name == "Default"
    assert graph([n for n in networks() if n.id != "l"]).network_for_vlan(1) is None
    assert g.network_for_ip("192.168.9.7").name == "WireGuard Server"


def test_a_port_that_carries_everything_does_not_count_it_as_a_vlan():
    only = [n for n in networks() if n.id != "l"]
    device = {"mac": "aa", "type": "usw", "name": "s", "port_table": [{"port_idx": 1}]}
    (port,) = map_devices([device], only, [])[0].ports
    assert 1 not in port.tagged_vlans


def test_merging_two_reports_keeps_it_apart_from_a_network_without_addresses():
    untagged = Network(id="x", name="LAN of another source")
    reports = [
        Report("a", "unifi", "default", SourceSnapshot(networks=networks())),
        Report("b", "snmp", "default", SourceSnapshot(networks=[untagged])),
    ]
    merged = merge(reports)
    assert {n.name for n in merged.networks} >= {"WireGuard Server", "Default"}
    vpn = [n for n in networks() if n.id == "v"]
    merged = merge([Report("a", "unifi", "default", SourceSnapshot(networks=vpn)), reports[1]])
    assert [n.name for n in merged.networks] == ["WireGuard Server", "LAN of another source"]


def test_somebody_who_dialled_in_is_not_said_to_sit_in_the_wrong_network():
    g = graph()
    g.add(Vertex("phone", "client", "phone", data={"ip": "192.168.9.7", "vlan": None}))
    assert not analysis.wrong_subnet(g)


def test_its_name_does_not_make_it_a_network_of_servers():
    g = graph()
    assert not [i for i in analysis.segmentation(g) if "WireGuard" in i.title]


def test_the_proxmox_firewall_offers_it_by_its_name():
    known = firewall_reach.known_networks([n.model_dump(mode="json") for n in networks()])
    assert firewall_reach.widen("192.168.9.7", known) == ("192.168.9.0/24", "WireGuard Server")


def test_the_path_of_somebody_who_dialled_in_starts_in_that_network():
    g = graph()
    for vid, ip in (("phone", "192.168.9.7"), ("pc", "10.0.30.5")):
        g.add(Vertex(vid, "client", vid, data={"ip": ip, "vlan": None}))
    g.firewall = [
        FirewallRule(
            id="r", name="Keep callers out", order=1, action=RuleAction.DROP,
            src="net:WireGuard Server", dst="any",
        )
    ]  # fmt: skip
    assert "Keep callers out" in str(explain(g, "phone", "pc"))
