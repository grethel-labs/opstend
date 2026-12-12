"""The site VPN and the site VPNs of network sources become tunnels: the network overview
lists them and the topology map draws them."""

from opstend.adapters.unifi import map_tunnels
from opstend.core.models import Device, DeviceKind, Node, Tunnel
from opstend.network import graph
from opstend.network.sources import SourceSnapshot
from opstend.network.sources.merge import Report, merge
from opstend.vpn import manager
from opstend.vpn.tunnels import UP_SECONDS, derive

NOW = 1_800_000_000


def vpn(*peers: manager.Peer) -> manager.Vpn:
    return manager.Vpn(
        subnet="10.213.0.0/24",
        hub_node="n-hub",
        vip="10.10.1.250/24",
        endpoint="vpn.example:51820",
        public_key="HUBKEY",
        networks=["10.10.1.0/24"],
        peers=list(peers),
    )


def peer(name: str, address: str, key: str, node_id: str | None = None, access="cluster"):
    return manager.Peer(
        name=name,
        public_key=key,
        address=address,
        direction=manager.Direction.PEER_DIALS,
        node_id=node_id,
        access=access,
    )


NODES = [
    Node(id="n-hub", name="cn-0001", address="10.10.1.3", host_id="linux:cn-0001"),
    Node(id="n-edge", name="grethel-org", address="10.213.0.2", host_id="linux:vmd198113"),
]


def status(*handshakes: tuple[str, int]) -> dict:
    return {
        "peers": [
            {"public_key": key, "endpoint": "203.0.113.7:51820", "latest_handshake": at}
            for key, at in handshakes
        ]
    }


def test_every_peer_of_the_site_vpn_is_a_tunnel_from_the_hub():
    site = vpn(peer("grethel-org", "10.213.0.2", "K1", node_id="n-edge"))
    found = derive(site, status(("K1", NOW - 30)), NODES, NOW)
    assert [t.model_dump(exclude={"handshake_at"}) for t in found] == [
        {
            "id": "vpn:10.213.0.2",
            "name": "grethel-org",
            "kind": "wireguard",
            "a_host": "linux:cn-0001",
            "b_host": "linux:vmd198113",
            "networks": [],
            "up": True,
            "source": "vpn",
            "source_id": "site",
            "remote": "203.0.113.7:51820",
        }
    ]
    assert found[0].handshake_at is not None
    assert int(found[0].handshake_at.timestamp()) == NOW - 30


def test_a_tunnel_without_a_recent_handshake_is_down():
    site = vpn(peer("grethel-org", "10.213.0.2", "K1", node_id="n-edge"))
    stale = derive(site, status(("K1", NOW - UP_SECONDS - 1)), NODES, NOW)
    never = derive(site, status(("K1", 0)), NODES, NOW)
    unknown = derive(site, None, NODES, NOW)  # the hub did not report
    assert [stale[0].up, never[0].up, unknown[0].up] == [False, False, None]
    assert never[0].handshake_at is None


def test_a_peer_without_node_id_is_found_by_its_node_name_or_stays_by_name():
    # A peer can lose its node id (seen live); the tunnel still reaches the right host.
    site = vpn(
        peer("grethel-org", "10.213.0.2", "K1"),
        peer("laptop", "10.213.0.3", "K2", access="network"),
    )
    found = derive(site, status(("K1", NOW), ("K2", NOW)), NODES, NOW)
    assert [(t.b_host, t.networks) for t in found] == [
        ("linux:vmd198113", []),
        ("vpn-peer:laptop", ["10.10.1.0/24"]),
    ]


def test_the_topology_map_draws_the_tunnel_between_the_two_hosts():
    from opstend.core.models import Host, Platform

    hosts = [
        Host(id="linux:cn-0001", name="cn-0001", platform=Platform.LINUX, address="10.10.1.3"),
        Host(id="linux:vmd198113", name="grethel-org", platform=Platform.LINUX, address="x"),
    ]
    site = vpn(peer("grethel-org", "10.213.0.2", "K1", node_id="n-edge"))
    g = graph.build(
        devices=[],
        clients=[],
        networks=[],
        firewall=[],
        hosts=hosts,
        guests=[],
        bridges=[],
        tunnels=derive(site, status(("K1", NOW)), NODES, NOW),
    )
    assert [(e.a, e.b, e.kind) for e in g.edges if e.kind == "vpn"] == [
        ("linux:cn-0001", "linux:vmd198113", "vpn")
    ]


UNIFI_NETWORKS = [
    {"_id": "lan", "name": "LAN", "purpose": "corporate", "ip_subnet": "192.168.1.1/24"},
    {
        "_id": "s2s",
        "name": "Office Berlin",
        "purpose": "site-vpn",
        "vpn_type": "ipsec-vpn",
        "enabled": True,
        "ipsec_peer_ip": "198.51.100.4",
        "remote_vpn_subnets": ["192.168.50.0/24"],
    },
    {"_id": "off", "name": "Old", "purpose": "site-vpn", "enabled": False},
    {"_id": "rw", "name": "Road warriors", "purpose": "remote-user-vpn", "enabled": True},
]


def test_unifi_site_vpns_are_tunnels_from_the_gateway():
    gateway = Device(
        id="unifi:aa:bb:cc:00:00:01",
        name="UDM",
        kind=DeviceKind.GATEWAY,
        model="UDM-Pro",
        mac="aa:bb:cc:00:00:01",
    )
    found = map_tunnels(UNIFI_NETWORKS, [gateway])
    assert [t.model_dump() for t in found] == [
        {
            "id": "unifi-vpn:s2s",
            "name": "Office Berlin",
            "kind": "ipsec",
            "a_host": "unifi:aa:bb:cc:00:00:01",
            "b_host": "198.51.100.4",
            "networks": ["192.168.50.0/24"],
            # The private API names no tunnel state: unknown is shown as unknown.
            "up": None,
            "handshake_at": None,
            "source": "unifi",
            "source_id": "",
            "remote": "198.51.100.4",
        }
    ]


def test_network_sources_hand_their_tunnels_to_the_store():
    tunnel = Tunnel(id="unifi-vpn:s2s", name="Office", a_host="unifi:x", b_host="y", up=None)
    merged = merge([Report("unifi-home", "unifi", "Home", SourceSnapshot(tunnels=[tunnel]))])
    docs = merged.docs()["tunnel"]
    assert list(docs) == ["unifi-vpn:s2s"]
    assert docs["unifi-vpn:s2s"]["source_id"] == "unifi-home"


async def test_the_inventory_round_adds_the_site_vpn_to_the_tunnels(monkeypatch):
    import opstend.runtime as runtime_module
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    for n in NODES:
        rt.store.put("node", n.id, n.model_dump(mode="json"))
    site = vpn(peer("grethel-org", "10.213.0.2", "K1", node_id="n-edge"))
    rt.store.put("vpn", manager.DOC, site.model_dump(mode="json"))

    async def hub_status(runner):
        return status(("K1", int(__import__("time").time()) - 5))

    monkeypatch.setattr(runtime_module, "status_on", hub_status)
    monkeypatch.setattr(rt, "runner_for", lambda node_id: None)
    snapshot = {"tunnel": {"unifi-vpn:s2s": {"id": "unifi-vpn:s2s"}}}
    await rt._add_vpn_tunnels(snapshot)
    assert sorted(snapshot["tunnel"]) == ["unifi-vpn:s2s", "vpn:10.213.0.2"]
    assert snapshot["tunnel"]["vpn:10.213.0.2"]["up"] is True

    async def silent(runner):
        raise TimeoutError

    monkeypatch.setattr(runtime_module, "status_on", silent)
    snapshot = {}
    await rt._add_vpn_tunnels(snapshot)
    assert snapshot["tunnel"]["vpn:10.213.0.2"]["up"] is None

    rt.store.delete("vpn", manager.DOC)
    snapshot = {}
    await rt._add_vpn_tunnels(snapshot)
    assert snapshot == {"tunnel": {}}  # no VPN: old tunnels of it go away


def test_the_network_overview_names_both_ends_of_a_tunnel():
    from fastapi.testclient import TestClient

    from opstend.api.app import build_app
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        tunnels = client.get("/api/network").json()["tunnels"]
        hosts = {h["id"]: h["name"] for h in client.get("/api/hosts").json()}
    edge = next(t for t in tunnels if t["id"] == "wg-edge")
    assert (edge["a_name"], edge["b_name"]) == (hosts["linux:edge-01"], hosts["linux:host-b"])
