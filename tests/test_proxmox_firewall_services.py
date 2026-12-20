"""What a Proxmox host serves besides OpsTend stays reachable when its firewall comes on:
finding it, proving it, the rules, the person's choices, and asking after the change."""

from __future__ import annotations

import asyncio
import json
import socket

import pytest

from opstend.proxmox import firewall_services as fs
from opstend.proxmox.firewall import Level
from opstend.proxmox.firewall_safe import Needs, blocked_text, management_change, prove
from opstend.proxmox.firewall_write import Change, target_of
from opstend.workloads.ports import Listener, parse_listeners

SOCKETS = """\
tcp LISTEN 0 4096 10.10.1.3:8096 0.0.0.0:* users:(("conmon",pid=1,fd=5))
tcp LISTEN 0 4096 127.0.0.1:85 0.0.0.0:* users:(("pvedaemon",pid=2,fd=5))
tcp LISTEN 0 128 [::1]:25 [::]:*
tcp LISTEN 0 128 *:3128 *:* users:(("spiceproxy",pid=3,fd=5))
udp UNCONN 0 0 10.10.1.3:53 0.0.0.0:* users:(("dnsmasq",pid=4,fd=5))
tcp LISTEN 0 128 10.89.0.1:5353 0.0.0.0:* users:(("aardvark-dns",pid=5,fd=5))
tcp LISTEN 0 128 10.89.1.1:5353 0.0.0.0:* users:(("aardvark-dns",pid=5,fd=6))
udp UNCONN 0 0 0.0.0.0:51820 0.0.0.0:*
udp UNCONN 0 0 [::]:51820 [::]:*
"""
LINKS = json.dumps(
    [
        {"ifname": "lo", "addr_info": [{"local": "127.0.0.1", "prefixlen": 8}]},
        {"ifname": "vmbr0", "addr_info": [{"local": "10.10.1.3", "prefixlen": 16}]},
        {"ifname": "podman1", "addr_info": [{"local": "10.89.0.1", "prefixlen": 24}]},
        {"ifname": "podman2", "addr_info": [{"local": "10.89.1.1", "prefixlen": 24}]},
    ]
)
ROUTE = json.dumps([{"dst": "default", "gateway": "10.10.255.254", "dev": "vmbr0"}])


def served(**more):
    return fs.derive(
        parse_listeners(SOCKETS), fs.parse_interfaces(LINKS), fs.default_device(ROUTE), "10.10.1.3",
        **more,
    )  # fmt: skip


def by(services):
    return {s.key: s for s in services}


def test_the_interfaces_and_the_default_route_are_read():
    links = fs.parse_interfaces(LINKS)
    assert [i.name for i in links] == ["lo", "vmbr0", "podman1", "podman2"]
    assert links[1].networks == ["10.10.0.0/16"] and links[1].addresses == ["10.10.1.3"]
    assert fs.default_device(ROUTE) == "vmbr0"
    assert fs.parse_interfaces("not json") == [] and fs.default_device("") == ""


def test_listeners_on_other_addresses_than_loopback_are_services():
    found = by(served())
    assert "tcp/85" not in found and "tcp/25" not in found  # loopback
    assert found["tcp/8096"].networks == [] and found["tcp/8096"].hosts == ["10.10.1.3"]
    assert found["tcp/8096"].program == "conmon"
    assert found["tcp/3128"].hosts == ["10.10.1.3"]  # on every address: asked at the host's own
    assert found["udp/51820"].program == ""  # unknown program, still listed
    assert found["udp/53"].program == "dnsmasq"


def test_a_listener_on_a_bridges_own_address_is_reached_from_that_bridge_only():
    found = by(served())
    # Two container bridges: their networks are collapsed into one source.
    assert found["tcp/5353"].networks == ["10.89.0.0/23"]
    assert found["tcp/5353"].hosts == []  # OpsTend cannot ask it from outside: no probe


def test_a_port_reached_on_a_lan_address_too_is_open_to_anywhere():
    sockets = SOCKETS + "udp UNCONN 0 0 10.89.0.1:53 0.0.0.0:*\n"
    found = by(
        fs.derive(parse_listeners(sockets), fs.parse_interfaces(LINKS), "vmbr0", "10.10.1.3")
    )
    assert found["udp/53"].networks == []
    assert found["udp/53"].hosts == ["10.10.1.3"]


def test_what_workloads_publish_counts_when_it_does_not_run():
    found = by(served(workloads=[("vault", 8200, "tcp"), ("vault", 8096, "tcp")]))
    assert found["tcp/8200"].known and found["tcp/8200"].program == "vault"
    assert found["tcp/8096"].program == "conmon, vault"


def test_many_bridges_are_widened_to_their_sixteen_never_further():
    nets = [f"10.89.{i * 2}.0/24" for i in range(40)]
    out = fs._collapse(nets)
    assert out == ["10.89.0.0/16"]
    assert fs._collapse(["10.1.0.0/16", "10.2.0.0/16"]) == ["10.1.0.0/16", "10.2.0.0/16"]


def test_a_choice_narrows_or_closes_and_the_rest_stays_open():
    services = served()
    chosen = by(
        fs.choose(
            services,
            [
                fs.ServiceChoice(port=8096, networks=["192.168.0.0/16"]),
                fs.ServiceChoice(proto="udp", port=51820, close=True),
            ],
        )
    )
    assert chosen["tcp/8096"].networks == ["192.168.0.0/16"] and not chosen["tcp/8096"].closed
    assert chosen["udp/51820"].closed
    assert not chosen["udp/53"].closed
    assert [s.key for s in fs.open_ones(list(chosen.values()))].count("udp/51820") == 0
    with pytest.raises(ValueError, match="not an address"):
        fs.ServiceChoice(port=1, networks=["nope"])


def test_the_rules_group_ports_by_protocol_and_source():
    rules = fs.rules_for(served())
    plain = [r for r in rules if "source" not in r]
    assert {(r["proto"], r["dport"]) for r in plain} == {
        ("tcp", "3128,8096"),
        ("udp", "53,51820"),
    }
    narrow = [r for r in rules if "source" in r]
    assert narrow[0]["source"] == "10.89.0.0/23" and narrow[0]["dport"] == "5353"
    assert all(r["first"] and r["action"] == "ACCEPT" and r["type"] == "in" for r in rules)
    many = [fs.Service(proto="tcp", port=p) for p in range(2000, 2025)]
    assert [r["dport"].count(",") + 1 for r in fs.rules_for(many)] == [10, 10, 5]


def test_the_preview_lists_unknown_ports_and_what_was_closed():
    services = fs.choose(served(), [fs.ServiceChoice(port=8096, close=True)])
    text = "\n".join(fs.describe(services))
    assert "udp/51820 from anywhere (unknown, kept open)" in text
    assert "closed: tcp/8096 conmon" in text
    assert "tcp/5353 aardvark-dns from 10.89.0.0/23" in text
    assert fs.describe([]) == []


NEEDS = Needs(
    people=["192.168.1.0/24"], nodes=["10.0.0.5"], members=["10.10.1.3"], web_ports=[8443],
    cluster_port=47471, vpn_port=51820,
)  # fmt: skip


def dc(rules=(), **sets) -> Level:
    return Level({"policy_in": "DROP"}, list(rules), **sets)


def test_the_proof_fails_for_a_service_nothing_accepts_and_the_change_fixes_it():
    needs = NEEDS.model_copy(update={"services": NEEDS.other_services(served())})
    without = prove(NEEDS, {"n1": []}, target_of(dc(), management_change(NEEDS, dc())))
    assert without == []  # OpsTend's own needs are met without the services
    blocked = prove(needs, {"n1": []}, target_of(dc(), management_change(NEEDS, dc())))
    assert {b.ports for b in blocked} >= {"8096", "53", "5353"}
    assert "tcp 8096 on n1" in blocked_text(blocked) or any(b.ports == "8096" for b in blocked)
    change = management_change(needs, dc())
    assert prove(needs, {"n1": []}, target_of(dc(), change)) == []
    # Again on what it made: nothing is added a second time.
    once = target_of(dc(), change)
    again = target_of(once, management_change(needs, once))
    assert len(again.rules) == len(once.rules)


def test_a_closed_service_is_not_kept_and_does_not_block_the_proof():
    services = fs.choose(NEEDS.other_services(served()), [fs.ServiceChoice(port=8096, close=True)])
    needs = NEEDS.model_copy(update={"services": services})
    change = management_change(needs, dc())
    assert all("8096" not in str(r.get("dport")) for r in change.add_rules)
    assert all(b.ports != "8096" for b in prove(needs, {"n1": []}, target_of(dc(), change)))


def test_a_service_a_node_rule_drops_is_a_blocked_flow():
    needs = NEEDS.model_copy(update={"services": [fs.Service(proto="tcp", port=9000)]})
    change = management_change(needs, dc())
    level = target_of(dc(), change)
    drop = {"type": "in", "action": "DROP", "enable": 1, "proto": "tcp", "dport": "9000"}
    blocked = prove(needs, {"n1": [drop]}, level)
    assert [b.ports for b in blocked] == ["9000"] and "drops" in blocked[0].reason


def test_what_the_management_rules_open_is_not_listed_again():
    found = fs.derive(
        [Listener("0.0.0.0", 22, "tcp"), Listener("0.0.0.0", 51820, "udp"),
         Listener("0.0.0.0", 47471, "tcp"), Listener("0.0.0.0", 9000, "tcp")],
        [], "", "10.10.1.3",
    )  # fmt: skip
    assert [s.key for s in NEEDS.other_services(found)] == ["tcp/9000"]


def test_a_change_carries_the_choices_validated():
    change = Change(scope="cluster", options={"enable": 1}, services=[{"port": 80, "close": True}])
    assert change.services[0].close
    with pytest.raises(ValueError):
        Change(scope="cluster", services=[{"port": 0}])


def test_the_dns_question_and_answer_match():
    q = fs.dns_query(0x1234)
    assert q[:2] == b"\x12\x34" and q[4:6] == b"\x00\x01"
    reply = b"\x12\x34\x81\x80" + b"\x00" * 8
    assert fs.dns_answer(reply, 0x1234)
    assert (
        not fs.dns_answer(reply, 0x4321)
        and not fs.dns_answer(q, 0x1234)
        and not fs.dns_answer(b"", 1)
    )


async def _dns_server(answer: bool):
    loop = asyncio.get_running_loop()

    class Proto(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.t = transport

        def datagram_received(self, data, addr):
            if answer:
                self.t.sendto(data[:2] + b"\x81\x80" + data[4:], addr)

    transport, _ = await loop.create_datagram_endpoint(Proto, local_addr=("127.0.0.1", 0))
    return transport, transport.get_extra_info("sockname")[1]


async def test_a_real_dns_query_and_a_tcp_connection_are_asked():
    up, port = await _dns_server(True)
    quiet, quiet_port = await _dns_server(False)
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    tcp_port = server.sockets[0].getsockname()[1]
    try:
        assert await fs.ask_dns("127.0.0.1", port, 2)
        with pytest.raises(TimeoutError):
            await fs.ask_dns("127.0.0.1", quiet_port, 0.3)
        assert await fs.ask_tcp("127.0.0.1", tcp_port, 2)
    finally:
        up.close()
        quiet.close()
        server.close()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
    assert not await fs.ask_tcp("127.0.0.1", closed, 1)


async def test_the_probe_names_what_answers_and_skips_what_cannot_be_asked():
    up, dns = await _dns_server(True)
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    tcp = server.sockets[0].getsockname()[1]
    services = [
        fs.Service(proto="tcp", port=tcp, hosts=["127.0.0.1"]),
        fs.Service(proto="udp", port=dns, hosts=["127.0.0.1"]),  # not 53: not asked
        fs.Service(proto="tcp", port=tcp, hosts=["127.0.0.1"], closed=True),
        fs.Service(proto="tcp", port=5353, hosts=["127.0.0.1"], networks=["10.89.0.0/24"]),
    ]
    try:
        assert await fs.probe(services, 2) == {f"tcp 127.0.0.1:{tcp}"}
        assert [p[3] for p in fs.probes_of([fs.Service(proto="udp", port=53, hosts=["h"])])] == [
            "dns"
        ]
    finally:
        up.close()
        server.close()
