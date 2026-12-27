"""Who reaches a Proxmox host today, so that turning its firewall on does not cut them off.

Seen live (2026-12-21): the datacenter firewall came on with management access only from
the network OpsTend's own session came from. The owner works from another VLAN (UniFi
"trusted") and was cut off; so were the lab and guest networks behind the host."""

from __future__ import annotations

import json
import ssl
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx

from opstend import agent_rules
from opstend.adapters.runner import Result
from opstend.proxmox import firewall_reach as reach

NETWORKS = [
    {"name": "trusted [managed]", "subnet": "10.80.255.254/16", "isolated": False},
    {"name": "guest [managed]", "subnet": "10.70.255.254/16", "isolated": True},
    {"name": "management [managed]", "subnet": "10.10.255.254/16", "isolated": False},
]

LINKS = json.dumps(
    [
        {"ifname": "lo", "addr_info": [{"local": "127.0.0.1", "prefixlen": 8}]},
        {"ifname": "vmbr0", "addr_info": [{"local": "10.10.1.3", "prefixlen": 16}]},
        {"ifname": "vmbr9500", "addr_info": [{"local": "10.95.0.1", "prefixlen": 24}]},
        {"ifname": "podman1", "addr_info": [{"local": "10.89.0.1", "prefixlen": 24}]},
        {"ifname": "podman2", "addr_info": [{"local": "10.89.1.1", "prefixlen": 24}]},
        {"ifname": "opstend0", "addr_info": [{"local": "10.213.0.1", "prefixlen": 24}]},
    ]
)
ROUTES = json.dumps(
    [
        {"dst": "default", "gateway": "10.10.255.254", "dev": "vmbr0"},
        {"dst": "10.96.0.10", "gateway": "10.95.0.10", "dev": "vmbr9500"},
        {"dst": "10.95.0.0/24", "dev": "vmbr9500", "prefsrc": "10.95.0.1"},
    ]
)
# `ss -Htn`: State Recv-Q Send-Q Local Peer
CONNECTED = "\n".join(
    [
        "ESTAB 0 0 10.10.1.3:22 10.80.1.1:57253",
        "ESTAB 0 0 10.10.1.3:8006 10.70.4.4:41000",  # a guest network: only the address
        "ESTAB 0 0 10.10.1.3:41994 192.168.1.1:443",  # OpsTend's own call out: not a person
        "ESTAB 0 0 10.10.1.3:9444 10.60.1.9:5000",  # a service port, not management
        "ESTAB 0 0 [::ffff:10.10.1.3]:8006 [::ffff:203.0.113.5]:4242",
    ]
)

# `journalctl -u ssh.service -g '^Accepted ' -o cat`
SIGNED_IN = "\n".join(
    [
        "Accepted publickey for root from 10.80.1.1 port 60037 ssh2: ED25519 SHA256:abc",
        "Accepted password for root from 192.168.2.2 port 5555 ssh2",
        "Accepted publickey for root from 127.0.0.1 port 5556 ssh2: ED25519 SHA256:abc",
        "Failed password for root from 10.60.9.9 port 5557 ssh2",
    ]
)


class Agent:
    async def run(self, argv, check=True, timeout=None, **kw):
        if argv[0] == "ss":
            assert argv == ["ss", "-Htn"]
            return Result(argv, 0, CONNECTED, "")
        if argv[0] == "journalctl":
            agent_rules.check(argv[0], argv[1:])  # the agent lets it through as it is
            return Result(argv, 0, SIGNED_IN, "")
        if argv[:4] == ["ip", "-j", "-4", "addr"]:
            return Result(argv, 0, LINKS, "")
        if argv[:4] == ["ip", "-j", "-4", "route"]:
            return Result(argv, 0, ROUTES, "")
        raise AssertionError(argv)


class Audit:
    def entries(self, limit: int = 200, target: str | None = None, job_id=None):
        return [
            {"action": "session.login", "outcome": "ok", "detail": {"from": "10.80.7.7"}},
            {"action": "session.login", "outcome": "refused", "detail": {"from": "10.60.6.6"}},
            {"action": "session.login", "outcome": "ok", "detail": {}},  # before addresses
            {"action": "job.approve", "outcome": "ok", "detail": {"from": "10.40.0.1"}},
        ]


def runtime(agent: Any = None) -> SimpleNamespace:
    store = SimpleNamespace(list=lambda kind: NETWORKS if kind == "network" else [])
    return SimpleNamespace(store=store, audit=Audit())


def test_an_address_is_widened_to_the_known_network_it_is_in_unless_that_is_isolated():
    nets = reach.known_networks(NETWORKS)
    assert reach.widen("10.80.1.1", nets) == ("10.80.0.0/16", "trusted [managed]")
    assert reach.widen("10.70.4.4", nets) == ("10.70.4.4/32", "")
    assert reach.widen("172.16.0.9", nets) == ("172.16.0.9/32", "")
    assert reach.widen("127.0.0.1", nets) is None


async def reaching(rt: Any, agent: Any) -> list[reach.Reach]:
    signed_in = reach.signed_in_from(rt.audit)
    return await reach.reaching(
        rt, [agent], web_ports={8443}, cluster_port=47471, signed_in=signed_in
    )


def test_the_peers_of_management_ports_are_read_from_the_connections():
    peers = reach.management_peers(CONNECTED, management=reach.ports({8443, 47471}))
    assert peers == ["10.80.1.1", "10.70.4.4", "203.0.113.5"]


def test_the_networks_behind_the_host_are_its_bridges_and_what_it_routes_through_them():
    nets = reach.attached(LINKS, ROUTES)
    assert nets == [
        "10.10.0.0/16", "10.89.0.0/23", "10.95.0.0/24", "10.96.0.10/32", "10.213.0.0/24",
    ]  # fmt: skip


async def test_everything_that_reaches_the_host_today_stays_open_and_says_why():
    found = await reaching(runtime(), Agent())
    sources = {r.network: r.why for r in found}
    assert sources["10.80.0.0/16"].startswith("trusted [managed]")  # SSH and a sign-in
    assert "10.70.4.4/32" in sources and "203.0.113.5/32" in sources
    assert "10.60.6.6/32" not in sources  # a refused sign-in is nobody's way in
    assert "10.40.0.1/32" not in sources
    for net in ("10.95.0.0/24", "10.96.0.10/32", "10.89.0.0/23", "10.213.0.0/24"):
        assert net in sources
    assert "192.168.1.1/32" not in sources and "10.60.1.9/32" not in sources


async def test_a_host_that_cannot_be_asked_leaves_what_opstend_knows_itself():
    class Down:
        async def run(self, argv, **kw):
            raise OSError("no route to host")

    found = await reaching(runtime(), Down())
    assert [r.network for r in found] == ["10.80.0.0/16"]


class Quiet(Agent):
    """Nobody is connected at this moment."""

    async def run(self, argv, check=True, timeout=None, **kw):
        if argv[0] == "ss":
            return Result(argv, 0, "", "")
        return await super().run(argv, check=check, timeout=timeout, **kw)


async def test_who_signed_in_over_ssh_lately_counts_when_nobody_is_connected_now():
    """Seen live (2026-12-21): the owner's network was in the preview only while a browser
    of theirs held a connection open; a job prepared a minute earlier left it out."""
    rt = runtime()
    rt.audit = SimpleNamespace(entries=lambda **kw: [])
    found = await reaching(rt, Quiet())
    sources = {r.network: r.why for r in found}
    assert sources["10.80.0.0/16"].startswith("trusted [managed]")
    assert "192.168.2.2/32" in sources
    assert not any(n.startswith(("127.", "10.60.")) for n in sources)


async def test_a_host_without_a_journal_still_tells_the_rest():
    class NoJournal(Agent):
        async def run(self, argv, check=True, timeout=None, **kw):
            if argv[0] == "journalctl":  # nothing matched: journalctl ends with 1
                return Result(argv, 1, "", "")
            return await super().run(argv, check=check, timeout=timeout, **kw)

    found = await reaching(runtime(), NoJournal())
    assert {"10.80.0.0/16", "10.95.0.0/24"} <= {r.network for r in found}


def test_sign_ins_to_opstend_count_for_a_month():
    now = datetime.now(UTC)

    def login(address: str, days: int) -> dict[str, Any]:
        at = (now - timedelta(days=days)).isoformat()
        return {"action": "session.login", "outcome": "ok", "at": at, "detail": {"from": address}}

    audit = SimpleNamespace(entries=lambda **kw: [login("10.80.7.7", 29), login("10.40.1.1", 31)])
    assert list(reach.signed_in_from(audit)) == ["10.80.7.7"]


async def test_every_node_is_asked_who_signed_in_there(monkeypatch):
    """Seen live (2026-12-23): the log of sign-ins is each node's own, so whoever used
    OpsTend only on another node was missing."""
    now = datetime.now(UTC).isoformat()
    mine = {"action": "session.login", "outcome": "ok", "at": now, "detail": {"from": "10.80.7.7"}}
    answers = {
        "https://b:1": httpx.Response(200, json={"addresses": {"172.29.50.5": now}}),
        "https://c:1": httpx.Response(404),  # an earlier version
    }

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.url.path == reach.SIGN_INS
        found = answers.get(str(request.url.copy_with(path="")).rstrip("/"))
        if found is None:
            raise httpx.ConnectError("switched off")
        return found

    plain = httpx.AsyncClient
    monkeypatch.setattr(
        reach.httpx, "AsyncClient",
        lambda **_kw: plain(transport=httpx.MockTransport(answer)),
    )  # fmt: skip
    peers = {name: f"https://{name}:1" for name in "abcd"}
    nodes = [{"id": n, "name": f"node {n}"} for n in "abcde"]  # e has no address
    rt = SimpleNamespace(
        audit=SimpleNamespace(entries=lambda **_kw: [mine]),
        identity=SimpleNamespace(client_context=lambda node: ssl.create_default_context()),
        config=SimpleNamespace(node=SimpleNamespace(id="a")),
        store=SimpleNamespace(meta=lambda _key: json.dumps(peers), list=lambda _kind: nodes),
    )
    found, silent = await reach.sign_ins(rt)
    assert found == {"10.80.7.7": now, "172.29.50.5": now}
    assert silent == ["node c", "node d", "node e"]


def test_only_a_public_address_is_public():
    assert reach.public("8.8.4.4/32") and reach.public("2001:4860::1/128")
    for net in ("10.80.0.0/16", "192.168.2.2/32", "100.64.0.0/10", "fd00::/8", "127.0.0.1/32"):
        assert not reach.public(net)
