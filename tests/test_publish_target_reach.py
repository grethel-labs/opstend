"""Found in the live test of publishing any target: a guest the entry could not reach was
accepted and failed 100 s later with an unrelated probe error; a guest on an internal
bridge of the VPN hub could not be reached at all; the hub's own web interface was
dropped in the hub's input chain; and a publication limited to address ranges counted
as reached because the range check's 403 looked like an answer of the application.
"""

import pytest

from opstend.entry import service
from opstend.entry.endpoint import Endpoint
from opstend.vpn import manager, system
from test_entry_api import GUEST, client, finish, names  # noqa: F401
from test_entry_endpoint import HUB, guest
from test_entry_service import CATALOG, EDGE, HOME, World, app, entry, with_vpn
from test_vpn_psk import an_existing_peer, site

KEY = system.public_key(system.new_private_key())
BRIDGE = "10.99.0.5"  # a container on a bridge the hub is the gateway of
UNREACHABLE = "The entry is at another site, and OpsTend's VPN does not lead to"


def remote_world(access: str = "cluster", hub_routes=None) -> World:
    world = World(
        entry(), app("media", HOME),
        hosts=((EDGE, "203.0.113.7"), (HOME, "192.168.1.21"), (HUB, "192.168.1.11")),
    )  # fmt: skip
    with_vpn(world, access=access)
    if hub_routes is not None:
        vpn = world.store.get("vpn", "site")
        world.store.put("vpn", "site", {**vpn, "hub_routes": hub_routes})
    doc = guest([f"{BRIDGE}/24"])
    doc["host_id"] = HUB
    world.store.put("guest", doc["id"], doc)
    return world


def publish_guest(world: World, port: int = 8080, **kw) -> dict:
    fields = {"access": [], "certificate": "acme", "max_upload_mb": 1024, "user": "anna", **kw}
    doc = service.document(
        world.store,
        Endpoint(kind="guest", guest="pve:home:4242", port=port),
        hostname="office.example.org",
        **fields,
    )
    return {"publication": doc["id"], "document": doc}


# --- 1. the reason is known before anything is done ---------------------------------------


async def test_a_target_the_entry_cannot_reach_is_refused_with_the_reason():
    world = remote_world()
    p = publish_guest(world)
    pub = service.Publication.model_validate(p["document"])
    assert UNREACHABLE in (service.plan_problem(world.store, CATALOG, pub) or "")
    with pytest.raises(service.EntryError, match=UNREACHABLE):
        await service.run(world.ctx, "publication.publish", p)
    assert world.stored(p["publication"]) is None, "nothing was stored"
    assert not world.hosts.did("reload"), "nothing was loaded into the entry"


def remote_demo(c) -> None:
    """The demo's entry is a VPN peer limited to OpsTend; the hub's network is the only
    one of the VPN, so the demo's media VM (10.20.20.21) is beyond it."""
    c.rt.store.put("vpn", "site", {
        "id": "site", "subnet": "10.213.0.0/24", "hub_node": "node-nuc-a",
        "vip": "10.20.10.250/24", "endpoint": "10.20.10.250:51820", "public_key": "k",
        "networks": ["10.20.10.0/24"],
        "peers": [{"name": "edge-01", "public_key": "p", "address": "10.213.0.2",
                   "direction": "hub_dials", "node_id": "node-edge-01", "access": "cluster"}],
    })  # fmt: skip


def test_the_api_refuses_an_unreachable_target_before_a_job_exists(client):  # noqa: F811
    remote_demo(client)
    before = {j["id"] for j in client.get("/api/jobs").json()}
    r = client.post("/api/publications", json=GUEST)
    assert r.status_code == 422 and "does not lead to 10.20.20.21" in r.text, r.text
    # The demo's own jobs move on meanwhile (#528): only one somebody asked for counts.
    made = [j for j in client.get("/api/jobs").json() if j["id"] not in before]
    assert [j for j in made if j["requested_by"] != "system"] == []
    assert "media.workshop.example" not in names(client)


def test_the_preflight_checks_the_target_when_it_is_named(client):  # noqa: F811
    remote_demo(client)
    bare = client.post("/api/publications/preflight", json={"hostname": GUEST["hostname"]})
    assert bare.json()["ok"] and "target" not in {c["id"] for c in bare.json()["checks"]}
    named = client.post("/api/publications/preflight", json=GUEST).json()
    check = next(c for c in named["checks"] if c["id"] == "target")
    assert not named["ok"] and check["blocking"] and "10.20.20.21" in check["text"]
    home = {**GUEST, "kind": "host", "host": "linux:nuc-c", "guest": None, "port": 9090}
    reached = client.post("/api/publications/preflight", json=home).json()
    assert next(c for c in reached["checks"] if c["id"] == "target")["ok"]


async def test_a_publish_step_fails_with_the_planning_problem_not_the_probe():
    world = remote_world(hub_routes=["10.99.0.0/24"])
    p = publish_guest(world)
    await service.run(world.ctx, "publication.publish", p)
    # The hub no longer reaches the bridge once the job checks: what planning knows wins.
    world.store.put("vpn", "site", {**world.store.get("vpn", "site"), "hub_routes": []})
    with pytest.raises(service.EntryError, match=UNREACHABLE):
        await service.verify(world.ctx, "publication.publish", p, {"before": None})


# --- 2. a guest on a bridge of the hub ---------------------------------------------------


async def test_a_guest_on_a_bridge_of_the_hub_is_reached_through_one_passage():
    world = remote_world(hub_routes=["192.168.1.0/24", "10.99.0.0/24"])
    await service.run(world.ctx, "publication.publish", publish_guest(world))
    want = world.desired()
    assert want.problems == {}
    assert want.passages == [("10.213.0.2", BRIDGE, 8080)]
    assert world.passages == [manager.Passage(peer="10.213.0.2", target=BRIDGE, port=8080)]


async def test_a_hub_that_does_not_route_the_address_keeps_the_refusal():
    for hub_routes in (None, ["192.168.1.0/24"]):
        world = remote_world(hub_routes=hub_routes)
        p = publish_guest(world)
        pub = service.Publication.model_validate(p["document"])
        assert UNREACHABLE in (service.plan_problem(world.store, CATALOG, pub) or "")


async def test_a_peer_with_access_to_the_network_is_not_widened():
    world = remote_world(access="network", hub_routes=["10.99.0.0/24"])
    p = publish_guest(world)
    pub = service.Publication.model_validate(p["document"])
    assert UNREACHABLE in (service.plan_problem(world.store, CATALOG, pub) or "")


def vpn_with(passages=(), access="cluster") -> manager.Vpn:
    return manager.Vpn(
        subnet="10.213.0.0/24", hub_node="a", vip="192.168.1.250/24",
        endpoint="192.168.1.250:51820", public_key=KEY, networks=["192.168.1.0/24"],
        peers=[manager.Peer(name="edge", public_key=KEY, address="10.213.0.2",
                            direction="hub_dials", node_id="n-edge", access=access)],
        passages=list(passages),
    )  # fmt: skip


def test_the_restricted_peer_routes_exactly_the_passage_address():
    bridge = manager.Passage(peer="10.213.0.2", target=BRIDGE, port=8080)
    lan = manager.Passage(peer="10.213.0.2", target="192.168.1.60", port=80)
    v = vpn_with([bridge, lan])
    assert manager.routed(v, v.peers[0]) == ["10.213.0.0/24", "192.168.1.0/24", f"{BRIDGE}/32"]
    # A peer with access to the networks gets nothing beyond them.
    full = vpn_with([bridge], access="network")
    assert manager.routed(full, full.peers[0]) == ["10.213.0.0/24", "192.168.1.0/24"]
    # The hub lets the peer through to that port only.
    rules = system.nft_rules(manager.hub_config(v, system.new_private_key()))
    forward = rules.split("chain forward")[1]
    assert f"ip saddr 10.213.0.2 ct original ip daddr {BRIDGE} tcp dport 8080 accept" in forward
    assert forward.index(BRIDGE) < forward.index("ip saddr { 10.213.0.2 } drop")


async def test_set_passages_gives_the_peer_the_route_and_takes_it_back():
    found, _, tunnel = site(features=(manager.PSK_FEATURE, manager.REACH_FEATURE))
    await an_existing_peer(found, None)
    passage = manager.Passage(peer="10.213.0.2", target=BRIDGE, port=8080)
    assert await found.set_passages([passage])
    hub_cfg, peer_cfg = tunnel.applied[0][1], tunnel.applied[1][1]
    assert [n for n, _ in tunnel.applied] == ["a", "node-e"]
    assert {"source": "10.213.0.2", "target": BRIDGE, "port": 8080} in hub_cfg["passages"]
    assert f"{BRIDGE}/32" in peer_cfg["peers"][0]["allowed_ips"]
    tunnel.applied.clear()
    assert await found.set_passages([])
    assert [n for n, _ in tunnel.applied] == ["a", "node-e"]
    assert f"{BRIDGE}/32" not in tunnel.applied[1][1]["peers"][0]["allowed_ips"]
    # A passage inside the VPN's networks changes nothing at the peer.
    tunnel.applied.clear()
    assert await found.set_passages(
        [manager.Passage(peer="10.213.0.2", target="10.0.0.9", port=80)]
    )
    assert [n for n, _ in tunnel.applied] == ["a"]


async def test_a_full_peer_gets_no_route_from_a_passage():
    found, _, tunnel = site(features=(manager.PSK_FEATURE, manager.REACH_FEATURE))
    await an_existing_peer(found, None)
    vpn = found.load()
    vpn.peers[0].access = manager.Access.NETWORK
    await found.save(vpn)
    assert await found.set_passages([manager.Passage(peer="10.213.0.2", target=BRIDGE, port=80)])
    assert [n for n, _ in tunnel.applied] == ["a"]


async def test_the_hub_says_what_it_reaches_and_it_is_kept():
    found, _, _ = site()
    rows = (
        '[{"dst":"default","gateway":"10.0.0.1","dev":"vmbr0"},'
        '{"dst":"10.0.0.0/24","dev":"vmbr0","scope":"link"},'
        '{"dst":"10.99.0.0/24","dev":"vmbr1","scope":"link"},'
        '{"dst":"10.213.0.0/24","dev":"opstend0","scope":"link"},'
        '{"dst":"10.0.0.250","dev":"vmbr0","type":"local"},'
        '{"dst":"172.16.5.0/24","gateway":"10.0.0.7","dev":"vmbr0"}]'
    )
    said = system.routed_here(rows)
    assert said == ["10.0.0.0/24", "10.99.0.0/24", "172.16.5.0/24"]
    await found._note_hub_routes({"role": "hub", "routes": said})
    assert found.load().hub_routes == said
    await found._note_hub_routes({"role": "hub"})  # a hub of an earlier version
    assert found.load().hub_routes == said


def test_a_route_the_tunnel_no_longer_carries_is_removed():
    def peer_cfg(allowed):
        return system.SystemConfig(
            role="peer", address="10.213.0.2/32", private_key=system.new_private_key(),
            peers=[system.WgPeer(public_key=system.public_key(system.new_private_key()),
                                 allowed_ips=allowed, endpoint="vpn.example.org:51820")],
        )  # fmt: skip

    before = peer_cfg(["10.213.0.0/24", "192.168.1.0/24", f"{BRIDGE}/32"])
    after = peer_cfg(["10.213.0.0/24", "192.168.1.0/24"])
    assert system.dropped_routes(before, after) == [f"{BRIDGE}/32"]
    assert system.dropped_routes(after, after) == []


# --- 3. the hub's own address ------------------------------------------------------------


def test_a_passage_to_the_hub_itself_is_let_in_by_the_input_chain():
    v = vpn_with([manager.Passage(peer="10.213.0.2", target="192.168.1.11", port=8006)])
    rules = system.nft_rules(manager.hub_config(v, system.new_private_key()))
    rule = "ip saddr 10.213.0.2 ct original ip daddr 192.168.1.11 tcp dport 8006 accept"
    into_hub = rules.split("chain input")[1].split("chain forward")[0]
    assert rule in into_hub
    assert into_hub.index(rule) < into_hub.index("drop"), "before the peer's drop"
    # Only that port: OpsTend's own ports stay the only others.
    assert sum(line.strip().endswith(" accept") for line in into_hub.splitlines()) == 4


# --- 4. a publication limited to address ranges -------------------------------------------


async def test_a_limited_publication_whose_target_is_not_reached_fails():
    world = World(entry(), app("media", HOME))
    world.store.put("guest", "pve:home:4242", guest(["192.168.1.60/24"]))
    world.hosts.down = {"192.168.1.60:8080"}
    p = publish_guest(world, access=["198.51.100.7/32"])
    await service.run(world.ctx, "publication.publish", p)
    with pytest.raises(service.EntryError, match="does not reach the application"):
        await service.verify(world.ctx, "publication.publish", p, {"before": None})
    assert world.stored(p["publication"]) is None, "taken back"
    asked = world.hosts.did("http://192.168.1.60:8080/")
    assert asked and "opstend-wl-entry" in asked[0], "asked from the entry's own network"


async def test_a_limited_publication_whose_target_answers_is_published():
    world = World(entry(), app("media", HOME))
    world.store.put("guest", "pve:home:4242", guest(["192.168.1.60/24"]))
    p = publish_guest(world, access=["198.51.100.7/32"], upstream_https=True)
    await service.run(world.ctx, "publication.publish", p)
    assert await service.verify(world.ctx, "publication.publish", p, {"before": None})
    assert world.hosts.did("https://192.168.1.60:8080/")
    # The range check stays without any exception.
    served = world.desired().configs["entry"]["apps"]["http"]["servers"]["entry"]["routes"][0]
    assert served["handle"][0]["routes"][0]["handle"][0]["status_code"] == 403
    assert served["handle"][0]["routes"][0]["match"] == [
        {"not": [{"remote_ip": {"ranges": ["198.51.100.7/32"]}}]}
    ]
