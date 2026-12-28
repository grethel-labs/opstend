"""A forwarded port whose way leads back over the bridge it came in by is said to be out
of reach from the local network."""

import json

import pytest

from opstend.adapters.runner import Result
from opstend.entry import forward, hostside, service
from opstend.entry.forward import Forward, Forwards
from opstend.workloads.models import Workload
from test_entry_service import EDGE, HOME, World, app, entry

TCP = Forward(protocol="tcp", public_port=2301, target="192.168.1.60", port=22)
UDP = Forward(protocol="udp", public_port=2300, target="10.20.0.5", port=5000)


def machine(tmp_path, *, filtered="1", ports=("eth0",), physical=("eth0",)):
    net = tmp_path / "net"
    (net / "vmbr1" / "brif").mkdir(parents=True)
    (net / "vmbr1" / "bridge").mkdir()
    (net / "vmbr1" / "bridge" / "nf_call_iptables").write_text("0\n")
    for port in ports:
        (net / "vmbr1" / "brif" / port).mkdir()
        (net / port).mkdir()
        if port in physical:
            (net / port / "device").mkdir()
    switch = tmp_path / "bridge-nf-call-iptables"
    switch.write_text(filtered + "\n")
    # 192.168.1.60 lies behind the bridge, 10.20.0.5 behind a tunnel.
    routes = {"192.168.1.60": "vmbr1", "10.20.0.5": "wg0"}
    return lambda forwards: hostside.bridged(forwards, net, switch, routes.get)


def test_a_target_behind_the_bridge_with_the_network_card_is_named(tmp_path):
    assert machine(tmp_path)([TCP, UDP]) == ["tcp 2301"]


@pytest.mark.parametrize(
    "lie",
    [{"filtered": "0"}, {"ports": ("veth1i0",), "physical": ()}, {"ports": ()}],
    ids=["bridged traffic not filtered", "a bridge for guests only", "an empty bridge"],
)
def test_nothing_is_named_where_the_packet_gets_through(tmp_path, lie):
    assert machine(tmp_path, **lie)([TCP]) == []


def test_looking_is_sent_only_when_asked_for():
    assert "look" not in json.loads(forward.given([TCP]))
    assert Forwards.model_validate_json(forward.given([TCP], look=True)).look


def world(bridged: list[str], *, knows: bool = True) -> World:
    w = World(entry(), app("game", HOME, "public"))
    plain = w.hosts.run

    async def run(argv, **kw):
        if argv[-1] != "entry-forward-apply":
            return await plain(argv, **kw)
        given = Forwards.model_validate_json(kw["input_data"])
        if given.look:
            return Result(argv, 0, json.dumps({"bridged": bridged}), "")
        table = [f.applied() for f in sorted(given.forwards, key=Forward.key)]
        return Result(argv, 0, json.dumps({"forwards": table}), "")

    w.hosts.run = run
    features = [forward.FEATURE, *([forward.LOOK_FEATURE] if knows else [])]
    w.store.put("node", "n-edge", {"id": "n-edge", "host_id": EDGE, "features": features})
    return w


async def publish(w: World) -> dict:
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
        protocol="tcp",
        public_port=2301,
    )
    params = {"publication": doc["id"], "document": doc}
    return await service.run(w.ctx, "publication.publish", params)


async def test_the_job_publishes_and_says_that_the_local_network_cannot_reach_it():
    w = world(["tcp 2301"])
    result = await publish(w)
    assert "From the local network of" in result["note"]
    [pub] = service.publications(w.store)
    assert pub.state == service.PublicationState.LIVE


async def test_the_page_keeps_saying_it():
    w = world(["tcp 2301"])
    await publish(w)
    await service.observe(w.ctx, force=True)
    [pub] = service.publications(w.store)
    assert "From the local network of" in pub.status.note and not pub.status.error


@pytest.mark.parametrize("lost,knows", [([], True), (["tcp 2301"], False)])
async def test_nothing_is_said_where_it_answers_or_the_host_cannot_tell(lost, knows):
    result = await publish(world(lost, knows=knows))
    assert "local network of" not in result.get("note", "")


async def test_a_host_is_asked_once_in_a_round():
    w = world(["tcp 2301"])
    await publish(w)
    asked: dict[str, list[str]] = {}
    [pub] = service.publications(w.store)
    assert await service.out_of_reach(w.ctx, pub, asked)
    w.hosts.run = None  # asking again would fail
    assert await service.out_of_reach(w.ctx, pub, asked)
