"""What a publication points at: an application, a hypervisor guest, a host or a private
address; how each is turned into an address and port, and how old documents are read.
"""

import pytest
from pydantic import ValidationError

from opstend.core.models import Guest, GuestKind, Nic, Publication
from opstend.core.store import Store
from opstend.entry import service
from opstend.entry.endpoint import Endpoint, Problem, Resolved, SignIn, endpoint_of, resolve
from opstend.entry.hostside import HostRules, Reach
from opstend.vpn import manager
from test_entry_service import CATALOG, EDGE, HOME, World, app, entry, host, routes, with_vpn

OLD = {
    "id": "pub-media-example-org",
    "hostname": "media.example.org",
    "service_id": "wl-media",
    "proxy_host": "linux:edge",
    "target": "192.0.2.21:80",
    "workload_id": "media",
    "service": "web",
    "port": 80,
}


# --- the model ---------------------------------------------------------------------------


def test_an_old_publication_is_read_as_a_workload_endpoint():
    assert endpoint_of(OLD) == Endpoint(kind="workload", workload="media", service="web", port=80)
    pub = Publication.model_validate(OLD)
    assert pub.endpoint == Endpoint(kind="workload", workload="media", service="web", port=80)
    assert pub.protocol == "http" and pub.public_port is None
    assert pub.sign_in == SignIn() and pub.sign_in.mode == "none"
    # Old readers keep finding the application where they look for it.
    again = Publication.model_validate(pub.model_dump(mode="json"))
    assert (again.workload_id, again.service, again.port) == ("media", "web", 80)


def test_a_workload_endpoint_keeps_the_old_fields_filled():
    pub = Publication.model_validate(
        {
            **{k: v for k, v in OLD.items() if k not in ("workload_id", "service", "port")},
            "endpoint": {"kind": "workload", "workload": "media", "service": "web", "port": 8080},
        }
    )
    assert (pub.workload_id, pub.service, pub.port) == ("media", "web", 8080)


def test_other_targets_have_no_application():
    pub = Publication.model_validate(
        {
            **{k: v for k, v in OLD.items() if k not in ("workload_id", "service", "port")},
            "endpoint": {"kind": "guest", "guest": "pve:home:4242", "port": 8080},
        }
    )
    assert pub.workload_id is None and pub.service is None and pub.port is None
    assert endpoint_of(pub.model_dump(mode="json")).guest == "pve:home:4242"


def test_endpoint_requires_the_fields_of_its_kind():
    with pytest.raises(ValidationError):
        Endpoint(kind="guest", port=80)
    with pytest.raises(ValidationError):
        Endpoint(kind="address", port=80)
    with pytest.raises(ValidationError):
        Endpoint(kind="host", port=80)
    with pytest.raises(ValidationError):
        Endpoint(kind="workload", workload="media", port=80)
    with pytest.raises(ValidationError):
        Endpoint(kind="guest", guest="pve:home:1", port=0)
    with pytest.raises(ValidationError):
        Endpoint(kind="address", address="not an address", port=80)
    assert Endpoint(kind="address", address="192.0.2.5", port=22).via is None


def test_sign_in_groups_are_checked():
    with pytest.raises(ValidationError):
        SignIn(mode="required", groups=["Admins!"])
    with pytest.raises(ValidationError):
        SignIn(mode="sometimes")
    assert SignIn(mode="required", groups=["family", "ops.team_1"]).groups == [
        "family",
        "ops.team_1",
    ]


# --- where a target is -------------------------------------------------------------------

HUB = "linux:hub"
PVE = "pve:home:node:pve1"


def guest(ips: list[str], state: str = "running", guest_id: str = "pve:home:4242") -> dict:
    return Guest(
        id=guest_id,
        host_id=PVE,
        kind=GuestKind.VM,
        native_id=guest_id.rpartition(":")[2],
        name="office-pc",
        state=state,
        nics=[Nic(name="net0", ips=ips)],
    ).model_dump(mode="json")


def fleet(*docs: tuple[str, dict]) -> Store:
    store = Store()
    store.put("host", EDGE, host(EDGE, "192.168.1.20"))
    store.put("host", PVE, host(PVE, "192.168.1.30"))
    for kind, doc in docs:
        store.put(kind, doc["id"], doc)
    return store


def test_a_guest_resolves_to_its_private_address():
    ips = ["fe80::1/64", "169.254.3.3/16", "2001:db8::5/64", "203.0.113.50/24", "192.168.1.60/24"]
    store = fleet(("guest", guest(ips)))
    found = resolve(store, Endpoint(kind="guest", guest="pve:home:4242", port=8080))
    assert isinstance(found, Resolved)
    assert (found.address, found.port, found.node_host) == ("192.168.1.60", 8080, PVE)
    assert found.name == "office-pc (VM 4242), port 8080"


def test_a_container_bridge_inside_a_guest_is_not_its_address():
    store = fleet(("guest", guest(["172.17.0.1/16", "10.88.0.1/16", "10.20.30.40/24"])))
    found = resolve(store, Endpoint(kind="guest", guest="pve:home:4242", port=80))
    assert isinstance(found, Resolved) and found.address == "10.20.30.40"


def test_a_guest_without_an_address_is_a_problem():
    store = fleet(("guest", guest(["fe80::1/64"])))
    found = resolve(store, Endpoint(kind="guest", guest="pve:home:4242", port=80))
    assert isinstance(found, Problem) and "no address" in found.text
    # Stopped: what it had before may belong to another machine by now.
    store = fleet(("guest", guest(["192.168.1.60/24"], state="stopped")))
    found = resolve(store, Endpoint(kind="guest", guest="pve:home:4242", port=80))
    assert isinstance(found, Problem) and "not running" in found.text
    found = resolve(fleet(), Endpoint(kind="guest", guest="pve:home:4242", port=80))
    assert isinstance(found, Problem) and "gone" in found.text


def test_a_host_resolves_to_its_address():
    found = resolve(fleet(), Endpoint(kind="host", host=PVE, port=8006))
    assert isinstance(found, Resolved)
    assert (found.address, found.port, found.node_host, found.name) == (
        "192.168.1.30",
        8006,
        PVE,
        "home, port 8006",
    )
    assert isinstance(resolve(fleet(), Endpoint(kind="host", host="linux:x", port=1)), Problem)


@pytest.mark.parametrize(
    ("address", "ok"),
    [
        ("8.8.8.8", False),
        ("203.0.113.9", False),
        ("127.0.0.1", False),
        ("169.254.1.1", False),
        ("10.1.2.3", True),
        ("172.16.5.5", True),
        ("192.168.7.7", True),
        ("100.64.1.1", True),
    ],
)
def test_an_address_must_be_private(address, ok):
    found = resolve(fleet(), Endpoint(kind="address", address=address, port=22))
    assert isinstance(found, Resolved) is ok
    if not ok:
        assert isinstance(found, Problem) and address in found.text


def test_an_address_is_reached_by_the_hub_unless_a_node_is_named():
    store = fleet()
    store.put("node", "n-hub", {"id": "n-hub", "host_id": HUB, "address": "192.168.1.11"})
    store.put("node", "n-pve", {"id": "n-pve", "host_id": PVE, "address": "192.168.1.30"})
    store.put("vpn", "site", {"id": "site", "hub_node": "n-hub"})
    found = resolve(store, Endpoint(kind="address", address="10.1.2.3", port=22))
    assert isinstance(found, Resolved) and found.node_host == HUB
    found = resolve(store, Endpoint(kind="address", address="10.1.2.3", port=22, via="n-pve"))
    assert isinstance(found, Resolved) and found.node_host == PVE
    found = resolve(store, Endpoint(kind="address", address="10.1.2.3", port=22, via="n-gone"))
    assert isinstance(found, Problem)


def test_the_entry_hosts_own_address_is_refused():
    world = World(entry(), app("media", HOME))
    with_vpn(world)
    for address in ("192.168.1.20", "10.213.0.2"):  # its address, and its tunnel address
        found = resolve(world.store, Endpoint(kind="address", address=address, port=22))
        assert isinstance(found, Problem) and "entry" in found.text, address


def test_an_application_resolves_to_where_it_publishes_its_port():
    world = World(entry(), app("media", HOME))
    found = resolve(
        world.store, Endpoint(kind="workload", workload="media", service="web", port=80)
    )
    assert isinstance(found, Resolved)
    assert (found.address, found.port, found.node_host) == ("192.168.1.21", 80, HOME)
    gone = Endpoint(kind="workload", workload="media", service="web", port=81)
    assert isinstance(resolve(world.store, gone), Problem)


def test_an_application_beside_the_entry_resolves_to_the_host_port_it_got():
    world = World(entry(), app("media", HOME))
    doc = world.store.get("workload", "media")
    world.store.put("workload", "media", {**doc, "host_ports": {"80/tcp": 20000}})
    found = resolve(
        world.store, Endpoint(kind="workload", workload="media", service="web", port=80)
    )
    assert isinstance(found, Resolved)
    assert (found.address, found.port) == ("192.168.1.21", 20000)
    assert "port 80" in found.name


# --- what the entry is given for it ------------------------------------------------------


def publish_guest(world: World, port: int = 8080, **kw) -> dict:
    doc = service.document(
        world.store,
        Endpoint(kind="guest", guest="pve:home:4242", port=port),
        hostname="office.example.org",
        access=[],
        certificate="acme",
        max_upload_mb=1024,
        user="anna",
        **kw,
    )
    return {"publication": doc["id"], "document": doc}


async def test_a_guest_port_is_served_by_the_entry():
    world = World(entry(), app("media", HOME))
    world.store.put("host", PVE, host(PVE, "192.168.1.30"))
    world.store.put("guest", "pve:home:4242", guest(["192.168.1.60/24"]))
    p = publish_guest(world)
    assert p["document"]["target"] == "192.168.1.60:8080"
    assert p["document"]["workload_id"] is None
    await service.run(world.ctx, "publication.publish", p)
    want = world.desired()
    assert routes(want.configs["entry"]) == {"office.example.org": "192.168.1.60:8080"}
    # One way out of the entry's network, and nothing guarded at the guest: OpsTend does
    # not manage its firewall.
    assert want.rules == {
        EDGE: HostRules(
            reach=[Reach(network="opstend-wl-entry", address="192.168.1.60", port=8080)]
        )
    }
    assert want.problems == {}


async def test_a_target_that_speaks_https_is_reached_over_https():
    world = World(entry(), app("media", HOME))
    world.store.put("host", PVE, host(PVE, "192.168.1.30"))
    p = service.document(
        world.store,
        Endpoint(kind="host", host=PVE, port=8006),
        hostname="pve.example.org",
        access=["198.51.100.0/24"],
        certificate="acme",
        max_upload_mb=1024,
        user="anna",
        upstream_https=True,
    )
    await service.run(world.ctx, "publication.publish", {"publication": p["id"], "document": p})
    served = world.desired().configs["entry"]["apps"]["http"]["servers"]["entry"]["routes"][0]
    proxy = served["handle"][0]["routes"][-1]["handle"][-1]
    assert proxy["upstreams"] == [{"dial": "192.168.1.30:8006"}]
    assert proxy["transport"]["tls"] == {"insecure_skip_verify": True}
    # Caddy would send the target's address as Host over HTTPS; the target must see the
    # public name, as over plain HTTP (OpsTend builds its sign-in callback from it).
    assert proxy["headers"] == {"request": {"set": {"Host": ["{http.request.host}"]}}}


async def test_a_target_over_plain_http_keeps_caddys_own_host_handling():
    world = World(entry(), app("media", HOME))
    world.store.put("host", PVE, host(PVE, "192.168.1.30"))
    p = service.document(
        world.store,
        Endpoint(kind="host", host=PVE, port=8080),
        hostname="pve.example.org",
        access=["198.51.100.0/24"],
        certificate="acme",
        max_upload_mb=1024,
        user="anna",
    )
    await service.run(world.ctx, "publication.publish", {"publication": p["id"], "document": p})
    served = world.desired().configs["entry"]["apps"]["http"]["servers"]["entry"]["routes"][0]
    proxy = served["handle"][0]["routes"][-1]["handle"][-1]
    assert "tls" not in proxy["transport"]
    assert "headers" not in proxy  # plain HTTP passes the name through by itself


async def test_a_guest_on_the_hub_gets_a_passage_to_its_own_address():
    world = World(
        entry(), app("media", HOME),
        hosts=((EDGE, "203.0.113.7"), (HOME, "192.168.1.21"), (HUB, "192.168.1.11")),
    )  # fmt: skip
    with_vpn(world)
    doc = guest(["192.168.1.60/24"])
    doc["host_id"] = HUB  # the hub is the hypervisor
    world.store.put("guest", doc["id"], doc)
    await service.run(world.ctx, "publication.publish", publish_guest(world))
    want = world.desired()
    assert want.passages == [("10.213.0.2", "192.168.1.60", 8080)]
    assert world.passages == [manager.Passage(peer="10.213.0.2", target="192.168.1.60", port=8080)]


async def test_a_target_outside_the_networks_of_the_vpn_is_a_problem():
    world = World(
        entry(), app("media", HOME),
        hosts=((EDGE, "203.0.113.7"), (HOME, "192.168.1.21"), (HUB, "192.168.1.11")),
    )  # fmt: skip
    with_vpn(world)
    world.store.put("guest", "pve:home:4242", guest(["10.20.30.40/24"]))
    p = publish_guest(world)
    world.store.put("publication", p["publication"], p["document"])
    want = world.desired()
    assert "10.20.30.40" in want.problems[p["publication"]]
    assert want.passages == []
    assert "office.example.org" not in routes(want.configs["entry"])


async def test_an_old_publication_is_served_and_withdrawn_as_before():
    world = World(entry(), app("media", HOME))
    world.store.put("publication", OLD["id"], {**OLD, "target": "192.168.1.21:80"})
    assert routes(world.desired().configs["entry"]) == {"media.example.org": "192.168.1.21:80"}
    listed = service.shown(world.store, service.publications(world.store)[0], {"media": "Media"})
    assert listed["workload_name"] == "Media" and listed["endpoint"]["kind"] == "workload"
    await service.run(world.ctx, "publication.withdraw", {"publication": OLD["id"]})
    assert routes(world.desired().configs["entry"]) == {}


# --- keeping targets right ---------------------------------------------------------------


async def test_a_guest_with_a_new_address_gets_its_route_moved():
    world = World(
        entry(), app("media", HOME),
        hosts=((EDGE, "203.0.113.7"), (HOME, "192.168.1.21"), (HUB, "192.168.1.11")),
    )  # fmt: skip
    with_vpn(world)
    world.store.put("guest", "pve:home:4242", guest(["192.168.1.60/24"]))
    p = publish_guest(world)
    await service.run(world.ctx, "publication.publish", p)
    assert not service.stale(world.store, CATALOG)
    # The guest got another address (DHCP, a move to another node): the entry is out of
    # date, which is what makes the reconciler propose `entry.apply` (test_entry_api).
    moved = guest(["192.168.1.61/24"])
    world.store.put("guest", moved["id"], moved)
    assert service.due(world.store, CATALOG)
    await service.run(world.ctx, "entry.apply", {})
    want = world.desired()
    assert routes(want.configs["entry"]) == {"office.example.org": "192.168.1.61:8080"}
    assert world.passages == [manager.Passage(peer="10.213.0.2", target="192.168.1.61", port=8080)]
    assert world.stored(p["publication"])["target"] == "192.168.1.61:8080"
    assert not service.stale(world.store, CATALOG)


async def test_a_removed_guest_marks_its_publication_broken():
    world = World(entry(), app("media", HOME))
    world.store.put("guest", "pve:home:4242", guest(["192.168.1.60/24"]))
    p = publish_guest(world)
    await service.run(world.ctx, "publication.publish", p)
    world.store.delete("guest", "pve:home:4242")
    gone = "The target of this publication is gone: pve:home:4242."
    assert world.desired().problems[p["publication"]].startswith(gone)
    assert "office.example.org" not in routes(world.desired().configs["entry"])
    await service.observe(world.ctx, force=True)
    assert world.stored(p["publication"])["status"]["error"].startswith(gone)


@pytest.mark.parametrize("where", [HOME, EDGE])
async def test_an_application_that_speaks_https_is_reached_over_https(where):
    # Such as the AI gateway's port for API keys: TLS of its own, behind the entry.
    world = World(entry(), app("media", where))
    await world.publish(upstream_https=True)
    served = world.desired().configs["entry"]["apps"]["http"]["servers"]["entry"]["routes"][0]
    proxy = served["handle"][0]["routes"][-1]["handle"][-1]
    assert proxy["transport"]["tls"] == {"insecure_skip_verify": True}
    assert proxy["headers"] == {"request": {"set": {"Host": ["{http.request.host}"]}}}


async def test_an_application_over_plain_http_stays_plain():
    world = World(entry(), app("media", HOME))
    await world.publish()
    served = world.desired().configs["entry"]["apps"]["http"]["servers"]["entry"]["routes"][0]
    assert "tls" not in served["handle"][0]["routes"][-1]["handle"][-1]["transport"]
