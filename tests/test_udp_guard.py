"""A UDP publication of a port for the public is kept to the entry like a TCP one."""

import json

import pytest

from opstend.adapters.runner import Result
from opstend.entry import forward, hostside, service
from opstend.entry.forward import Forward, Forwards
from opstend.entry.hostside import Guard, HostRules
from opstend.workloads.models import Workload
from test_entry_service import EDGE, HOME, World, app, entry

PORT = 2300


def world(*, knows: bool = True, exposure: str = "public", egress: str = "internet") -> World:
    doc = app("game", HOME, exposure)
    doc["network"] = {**doc["network"], "egress": egress}
    doc["services"][0]["ports"][0]["protocol"] = "udp"
    w = World(entry(), doc)
    w.hosts.run = _forwarding(w.hosts.run)
    w.store.put("node", "n-edge", {"id": "n-edge", "host_id": EDGE, "features": [forward.FEATURE]})
    features = [hostside.UDP_GUARD] if knows else []
    w.store.put("node", "n-home", {"id": "n-home", "host_id": HOME, "features": features})
    return w


def _forwarding(plain):
    async def run(argv, **kw):
        if argv[-1] != "entry-forward-apply":
            return await plain(argv, **kw)
        given = Forwards.model_validate_json(kw["input_data"]).forwards
        table = [f.applied() for f in sorted(given, key=Forward.key)]
        return Result(argv, 0, json.dumps({"forwards": table}), "")

    return run


def publication(w: World) -> service.Publication:
    doc = service.document(
        w.store,
        Workload.model_validate(w.store.get("workload", "game")),
        service="web",
        port=80,
        hostname="game.example.org",
        access=["10.0.0.0/8"],
        certificate="acme",
        max_upload_mb=1,
        user="anna",
        protocol="udp",
        public_port=PORT,
    )
    return service.Publication.model_validate(doc)


def guards(w: World, pub: service.Publication) -> list[Guard]:
    want = service.desired(w.store, w.ctx.adapters(), adding=pub)
    return [g for rules in want.rules.values() for g in rules.guards]


def test_a_port_for_the_public_is_kept_to_the_entry():
    w = world()
    (guard,) = guards(w, publication(w))
    assert (guard.protocol, guard.port, guard.sources) == ("udp", 80, ("192.168.1.20",))


def test_a_port_for_the_local_network_stays_open_there():
    w = world(exposure="lan")
    assert not guards(w, publication(w))


def test_a_server_that_cannot_keep_it_is_updated_first():
    w = world(knows=False)
    pub = publication(w)
    said = service.plan_problem(w.store, w.ctx.adapters(), pub)
    assert said and said.startswith("Update OpsTend on home first")
    assert not guards(w, pub), "and it is never sent a rule it cannot read"


def test_what_is_published_already_stays_in_operation_until_the_update():
    w = world(knows=False)
    pub = publication(w)
    w.store.put("publication", pub.id, {**pub.model_dump(mode="json"), "state": "live"})
    assert not service.plan_problem(w.store, w.ctx.adapters(), pub)
    assert not guards(w, pub)
    node = w.store.get("node", "n-home")
    w.store.put("node", "n-home", {**node, "features": [hostside.UDP_GUARD]})
    assert [g.protocol for g in guards(w, pub)] == ["udp"]


def test_every_udp_packet_toward_the_port_is_looked_at_but_no_answer():
    rules = HostRules(
        guards=[
            Guard(address="192.0.2.1", port=80, sources=("192.0.2.9",), protocol="udp"),
            Guard(address="192.0.2.1", port=80, sources=("192.0.2.9",)),
        ]
    )
    tcp, udp = sorted(hostside.guard_lines(rules), key=lambda line: "udp" in line)
    assert udp == (
        "ct direction original ip daddr 192.0.2.1 udp dport 80 ip saddr != { 192.0.2.9 } drop"
    )
    assert tcp == "ip daddr 192.0.2.1 tcp dport 80 ct state new ip saddr != { 192.0.2.9 } drop"


def test_a_rule_for_tcp_is_written_as_before():
    assert "protocol" not in Guard(address="192.0.2.1", port=80).model_dump()


async def test_the_whole_job_publishes_a_udp_port_of_an_application():
    w = world()
    pub = publication(w)
    assert not service.plan_problem(w.store, w.ctx.adapters(), pub), "the preview"
    params = {"publication": pub.id, "document": pub.model_dump(mode="json")}
    result = await service.run(w.ctx, "publication.publish", params)
    assert await service.verify(w.ctx, "publication.publish", params, result)
    assert w.store.get("publication", pub.id)["target"] == "192.168.1.21:80"
    assert [g.protocol for rules in w.desired().rules.values() for g in rules.guards] == ["udp"]


def test_a_port_that_is_not_open_on_its_server_is_not_published():
    w = world(egress="none")
    said = service.plan_problem(w.store, w.ctx.adapters(), publication(w))
    assert said and "has no internet access" in said


@pytest.mark.parametrize("egress", ["internet", "none"])
@pytest.mark.parametrize(
    "runtime, instead",
    [
        ("proxmox-lxc", "To publish one, move Game to Podman."),
        (
            "libvirt-vm",
            "To publish one, install Game with Podman or in a virtual machine on Proxmox VE.",
        ),
    ],
)
def test_where_a_udp_port_is_not_passed_on_it_says_what_to_do(runtime, instead, egress):
    w = world(egress=egress)
    w.store.put("workload", "game", {**w.store.get("workload", "game"), "runtime": runtime})
    said = service.plan_problem(w.store, w.ctx.adapters(), publication(w))
    assert said and said.startswith("OpsTend cannot pass a UDP port on to ")
    assert said.endswith(instead)
