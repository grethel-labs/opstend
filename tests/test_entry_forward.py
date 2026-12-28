"""Layer 4: TCP and UDP ports the entry's host forwards to a target as they are."""

import json

import pytest
from pydantic import ValidationError

from opstend.entry import forward
from opstend.entry.endpoint import SignIn
from opstend.entry.forward import Forward, Forwards
from test_entry_service import CATALOG

TCP = Forward(protocol="tcp", public_port=25565, target="192.168.1.60", port=25565)
UDP = Forward(
    protocol="udp",
    public_port=34197,
    target="192.168.1.61",
    port=4000,
    sources=("198.51.100.0/24",),
)


def test_the_ruleset_forwards_each_port_to_its_target():
    assert forward.ruleset([UDP, TCP]) == (
        "table inet opstend_entry_l4 {\n"
        "}\n"
        "flush table inet opstend_entry_l4\n"
        "table inet opstend_entry_l4 {\n"
        "  chain prerouting {\n"
        "    type nat hook prerouting priority dstnat; policy accept;\n"
        "    fib daddr type local meta l4proto tcp th dport 25565 "
        'dnat ip to 192.168.1.60:25565 comment "opstend-l4 tcp 25565 192.168.1.60 25565"\n'
        "    fib daddr type local ip saddr { 198.51.100.0/24 } meta l4proto udp th dport 34197 "
        'dnat ip to 192.168.1.61:4000 comment "opstend-l4 udp 34197 192.168.1.61 4000"\n'
        "  }\n"
        "  chain forward {\n"
        "    type filter hook forward priority filter; policy accept;\n"
        "    ct status dnat ip daddr 192.168.1.60 meta l4proto tcp th dport 25565 accept\n"
        "    ct status dnat ip daddr 192.168.1.61 meta l4proto udp th dport 4000 accept\n"
        "  }\n"
        "  chain postrouting {\n"
        "    type nat hook postrouting priority srcnat; policy accept;\n"
        "    ct status dnat ip daddr 192.168.1.60 meta l4proto tcp th dport 25565 masquerade\n"
        "    ct status dnat ip daddr 192.168.1.61 meta l4proto udp th dport 4000 masquerade\n"
        "  }\n"
        "}\n"
    )


def test_no_forwards_remove_the_table():
    assert forward.ruleset([]) == (
        "table inet opstend_entry_l4 {\n}\ndelete table inet opstend_entry_l4\n"
    )


@pytest.mark.parametrize("port", [80, 443, 22, 51820, 8443])
def test_reserved_and_taken_ports_are_refused(port):
    new = Forward(protocol="tcp", public_port=port, target="192.168.1.60", port=port)
    why = forward.problem(new, [], forward.RESERVED)
    assert why is not None and str(port) in why
    taken = forward.problem(TCP, [TCP.model_copy(update={"target": "192.168.1.9"})], set())
    assert taken is not None and "25565" in taken
    # The same number for the other protocol is another port.
    assert forward.problem(TCP.model_copy(update={"protocol": "udp"}), [TCP], set()) is None
    assert forward.problem(TCP, [UDP], forward.RESERVED) is None


def test_root_takes_only_a_schema():
    for wrong in (
        {"forwards": [{**TCP.model_dump(), "target": "127.0.0.1"}]},
        {"forwards": [{**TCP.model_dump(), "target": "192.168.1.60; drop"}]},
        {"forwards": [{**TCP.model_dump(), "protocol": "sctp"}]},
        {"forwards": [{**TCP.model_dump(), "public_port": 0}]},
        {"forwards": [{**TCP.model_dump(), "sources": ["0.0.0.0/0 } accept"]}]},
        {"forwards": [TCP.model_dump(), TCP.model_dump()]},  # one port, two targets
        {"forwards": [], "extra": 1},
    ):
        with pytest.raises(ValidationError):
            Forwards.model_validate_json(json.dumps(wrong))
    assert Forwards.model_validate_json(
        json.dumps({"forwards": [json.loads(UDP.model_dump_json())]})
    )


def test_what_was_applied_is_read_back_from_the_table():
    listed = {
        "nftables": [
            {"metainfo": {"json_schema_version": 1}},
            {"table": {"family": "inet", "name": "opstend_entry_l4"}},
            {"rule": {"chain": "prerouting", "comment": "opstend-l4 tcp 25565 192.168.1.60 25565"}},
            {"rule": {"chain": "prerouting", "comment": "something else"}},
            {"rule": {"chain": "forward"}},
        ]
    }
    assert forward.read_back(json.dumps(listed)) == [
        {"protocol": "tcp", "public_port": 25565, "target": "192.168.1.60", "port": 25565}
    ]
    assert forward.read_back("") == []


def test_root_loads_the_table_keeps_it_for_the_boot_and_reads_it_back(tmp_path, monkeypatch):
    from opstend.entry import hostside
    from opstend.vpn import system

    ran: list[tuple[list[str], str | None]] = []
    table = {"text": ""}

    def run(argv, input=None, **_):
        ran.append((list(argv), input))
        if argv[:2] == ["nft", "-f"]:
            table["text"] = input
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        rules = [
            {"rule": {"chain": "prerouting", "comment": line.split('comment "')[1].rstrip('"')}}
            for line in table["text"].splitlines()
            if 'comment "' in line
        ]
        missing = "delete table" in table["text"]
        return type("R", (), {"returncode": 1 if missing else 0,
                              "stdout": json.dumps({"nftables": rules}), "stderr": ""})()  # fmt: skip

    monkeypatch.setattr(hostside.os, "geteuid", lambda: 0)
    monkeypatch.setattr(hostside.shutil, "which", lambda _: "/usr/sbin/nft")
    monkeypatch.setattr(hostside.subprocess, "run", run)
    monkeypatch.setattr(hostside, "IP_FORWARD", tmp_path / "ip_forward")
    monkeypatch.setattr(system, "_service", lambda enable: None)
    state = tmp_path / "entry-l4.json"
    applied = hostside.apply_forwards(Forwards(forwards=[TCP]), state)
    assert applied == [TCP.applied()]
    assert ran[0][0] == ["nft", "-f", "-"] and ran[0][1] == forward.ruleset([TCP])
    assert Forwards.model_validate_json(state.read_text()).forwards == [TCP]
    assert (tmp_path / "ip_forward").read_text() == "1\n"
    # At boot the same table comes back.
    ran.clear()
    assert hostside.restore_forwards(state) == "1 forward(s) for the entry"
    assert ran[0][1] == forward.ruleset([TCP])
    # Nothing left to forward: the table and the file go.
    assert hostside.apply_forwards(Forwards(), state) == []
    assert not state.exists()


# --- publications forwarded by the entry's host ------------------------------------------


def l4_world(features=("entry-l4", "udp-passages"), vpn=False):
    from test_entry_endpoint import HUB, guest
    from test_entry_service import EDGE, HOME, World, app, entry, with_vpn

    world = World(
        entry(), app("media", HOME),
        hosts=((EDGE, "203.0.113.7"), (HOME, "192.168.1.21"), (HUB, "192.168.1.11")),
    )  # fmt: skip
    if vpn:
        with_vpn(world)
    node = world.store.get("node", "n-edge") or {"id": "n-edge", "host_id": EDGE}
    world.store.put("node", "n-edge", {**node, "features": list(features)})
    hub = world.store.get("node", "n-hub")
    if hub:
        world.store.put("node", "n-hub", {**hub, "features": list(features)})
    world.store.put("guest", "pve:home:4242", guest(["192.168.1.60/24"]))
    tables: dict[str, list] = {}
    plain = world.hosts.run

    async def run(argv, input_data=None, check=True, timeout=None, **kw):
        if argv[-1] == "entry-forward-apply":
            from opstend.adapters.runner import Result

            world.hosts.calls.append((world.hosts.host, list(argv), input_data))
            given = Forwards.model_validate_json(input_data).forwards
            tables[world.hosts.host] = [f.applied() for f in sorted(given, key=Forward.key)]
            return Result(list(argv), 0, json.dumps({"forwards": tables[world.hosts.host]}), "")
        return await plain(argv, input_data=input_data, check=check, timeout=timeout, **kw)

    world.hosts.run = run
    world.tables = tables
    return world


def l4(world, protocol="tcp", public_port=25565, port=25565, access=(), **kw):
    from opstend.entry import service
    from opstend.entry.endpoint import Endpoint

    doc = service.document(
        world.store,
        kw.pop("endpoint", None) or Endpoint(kind="guest", guest="pve:home:4242", port=port),
        hostname="game.example.org",
        access=list(access),
        certificate="acme",
        max_upload_mb=1024,
        user="anna",
        protocol=protocol,
        public_port=public_port,
        **kw,
    )
    return {"publication": doc["id"], "document": doc}


async def test_a_tcp_publication_is_forwarded_by_the_entrys_host():
    from opstend.entry import service
    from test_entry_service import EDGE, routes

    world = l4_world()
    p = l4(world, access=["198.51.100.0/24"])
    await service.run(world.ctx, "publication.publish", p)
    assert await service.verify(world.ctx, "publication.publish", p, {})
    want = world.desired()
    assert want.forwards == {
        EDGE: [Forward(protocol="tcp", public_port=25565, target="192.168.1.60", port=25565,
                       sources=("198.51.100.0/24",))]
    }  # fmt: skip
    # No certificate and no route of the reverse proxy: the host forwards it as it is.
    assert routes(want.configs["entry"]) == {}
    assert world.tables[EDGE] == [
        {"protocol": "tcp", "public_port": 25565, "target": "192.168.1.60", "port": 25565}
    ]
    assert not service.stale(world.store, CATALOG)
    stored = world.stored(p["publication"])
    assert stored["protocol"] == "tcp" and stored["status"]["serving"] is True
    # Withdrawn: the host's table goes empty again.
    await service.run(world.ctx, "publication.withdraw", p)
    assert world.tables[EDGE] == []
    assert await service.verify(world.ctx, "publication.withdraw", p, {})


async def test_a_udp_publication_through_the_vpn_gets_a_udp_passage():
    from opstend.entry import service
    from opstend.vpn import manager

    world = l4_world(vpn=True)
    await service.run(world.ctx, "publication.publish", l4(world, "udp", 34197, 34197))
    assert world.desired().udp_passages == [("10.213.0.2", "192.168.1.60", 34197)]
    assert world.passages == [
        manager.Passage(peer="10.213.0.2", target="192.168.1.60", port=34197, protocol="udp")
    ]


async def test_an_entry_node_without_the_feature_does_not_forward():
    from opstend.entry import service

    world = l4_world(features=())
    p = l4(world)
    world.store.put("publication", p["publication"], p["document"])
    want = world.desired()
    assert "cannot forward TCP or UDP yet" in want.problems[p["publication"]]
    assert want.forwards == {}
    with pytest.raises(service.EntryError):
        await service.run(world.ctx, "publication.publish", p)
        await service.verify(world.ctx, "publication.publish", p, {})


async def test_a_public_port_is_forwarded_for_one_publication_only():
    from opstend.entry import service

    world = l4_world()
    await service.run(world.ctx, "publication.publish", l4(world))
    with pytest.raises(ValueError, match="25565"):
        l4(world)
    with pytest.raises(ValueError, match="22"):
        l4(world, public_port=22, port=22)
    # UDP on the same number is another port; a web publication of the same name, too.
    l4(world, "udp")
    with pytest.raises(ValueError, match="sign in"):
        l4(world, public_port=2000, sign_in=SignIn(mode="required"))


async def test_old_applied_state_stays_up_to_date():
    # What the hosts were given before TCP and UDP publications existed still counts.
    from opstend.entry import service

    world = l4_world()
    await service.run(world.ctx, "entry.apply", {})
    before = json.loads(world.store.meta(service.APPLIED))
    assert "forwards" not in before
    assert not service.stale(world.store, CATALOG)


# --- #1025: a forwarded TCP port is not live because the table holds it -------------------


def _answers(world, why):
    """What the entry's host says when it connects to a forwarded target (None: an agent
    that does not know the question)."""
    from opstend.adapters.runner import Result

    plain, asked = world.hosts.run, []

    async def run(argv, input_data=None, check=True, timeout=None, **kw):
        if argv[-1] == "reach-probe":
            targets = json.loads(input_data)["targets"]
            asked.append((world.hosts.host, targets))
            if why is None:
                return Result(list(argv), 2, "", "extra inputs are not permitted")
            said = {f"{t['address']}:{t['port']}": why for t in targets}
            return Result(list(argv), 0, json.dumps(said), "")
        return await plain(argv, input_data=input_data, check=check, timeout=timeout, **kw)

    world.hosts.run = run
    return asked


@pytest.mark.parametrize(
    ("why", "word"), [("refused", "refused"), ("timeout", "timed out"), ("no_route", "no way")]
)
async def test_a_tcp_publication_says_when_its_target_takes_no_connection(why, word):
    from opstend.entry import service
    from test_entry_service import EDGE

    world = l4_world()
    asked = _answers(world, why)
    p = l4(world)
    said = await service.run(world.ctx, "publication.publish", p)
    assert await service.verify(world.ctx, "publication.publish", p, said)
    assert asked[0] == (EDGE, [{"address": "192.168.1.60", "port": 25565}])
    status = world.stored(p["publication"])["status"]
    assert status["target_reached"] is False and status["target_unreached"] == why
    assert word in status["error"] and "192.168.1.60" in said["note"] and word in said["note"]
    # It stays published: the port is forwarded, and the application may only be starting.
    assert world.stored(p["publication"])["state"] == "live" and world.tables[EDGE]


@pytest.mark.parametrize(("why", "reached"), [("", True), (None, None)])
async def test_a_tcp_target_that_answers_or_cannot_be_asked_is_no_complaint(why, reached):
    from opstend.entry import service

    world = l4_world()
    _answers(world, why)
    p = l4(world)
    said = await service.run(world.ctx, "publication.publish", p)
    assert await service.verify(world.ctx, "publication.publish", p, said)
    status = world.stored(p["publication"])["status"]
    assert status["target_reached"] is reached and status["error"] == ""
    assert "note" not in said


async def test_a_udp_target_is_not_asked():
    from opstend.entry import service

    world = l4_world()
    asked = _answers(world, "refused")
    p = l4(world, "udp", 34197, 34197)
    await service.run(world.ctx, "publication.publish", p)
    await service.observe(world.ctx, force=True)
    assert asked == []
    assert world.stored(p["publication"])["status"]["target_reached"] is None
