"""An application moved into a virtual machine stays reachable at its host's ports (#921)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from opstend import agent_rules
from opstend.adapters.runner import Result
from opstend.core.jobs import JobError
from opstend.workloads import guest_forward, guest_reach
from opstend.workloads.move import Side
from test_move import Host, position, workload

MAC = "52:54:00:aa:bb:cc"


class Server(Host):
    """The server host: its neighbour table says which card holds an address."""

    def __init__(self, log, mac=MAC):
        super().__init__(log, "server")
        self.mac = mac

    async def run(self, argv, **kw):
        result = await super().run(argv, **kw)
        if argv[:1] == ["ip"]:
            entry = [{"dst": argv[-1], "lladdr": self.mac}] if self.mac else []
            return Result(argv, 0, json.dumps(entry), "")
        return result


def moved(**guest):
    guest = {"server": "node-a", "address": "192.168.1.61", "mac": MAC.upper(), **guest}
    return workload().model_copy(update={"runtime": "libvirt-vm", "guest": guest})


def server(monkeypatch, host):
    side = Side("linux:a", "node-a", "10.0.0.1", host)
    monkeypatch.setattr(guest_reach, "side_of", lambda rt, host_id: (side, None))
    monkeypatch.setattr(guest_reach.guests, "server_host", lambda rt, guest: "linux:a")
    return SimpleNamespace()


async def test_the_host_passes_the_port_on_to_the_confirmed_address(monkeypatch):
    log: list[str] = []
    w = moved()
    kept = await guest_reach.reach(server(monkeypatch, Server(log)), w)
    assert kept == {"host": "linux:a", "ports": [1883]} == w.guest["forwarded"]
    assert position(log, "ip -4 -j neigh show 192.168.1.61") < position(
        log, "--publish 10.0.0.1:1883"
    )
    assert position(log, "--publish 10.0.0.1:1883") < position(log, "ingress-probe")


@pytest.mark.parametrize("seen", ["de:ad:be:ef:00:01", ""], ids=["another card", "nobody"])
async def test_an_address_the_host_cannot_confirm_gets_no_port(monkeypatch, seen):
    log: list[str] = []
    w = moved()
    with pytest.raises(JobError, match=r"192\.168\.1\.61"):
        await guest_reach.reach(server(monkeypatch, Server(log, seen)), w)
    assert not [line for line in log if "--publish" in line or "secret create" in line]
    assert "forwarded" not in w.guest


async def test_every_command_on_the_host_is_one_its_agent_carries_out(monkeypatch):
    """Seen live: the agent refused the call that makes the host talk to the machine."""
    sent: list[list[str]] = []

    class Agent(Server):
        async def run(self, argv, **kw):
            sent.append(argv)
            return await super().run(argv, **kw)

    log: list[str] = []
    rt = server(monkeypatch, Agent(log))
    w = moved(forwarded={"host": "linux:a", "ports": [1883, 8883]})
    await guest_reach.reach(rt, w)
    await guest_reach.unreach(rt, w)
    for argv in sent:
        if "ingress-probe" not in argv:  # OpsTend's own command
            agent_rules.check(argv[0], argv[1:])


async def test_a_port_the_application_gave_up_is_closed_on_the_host(monkeypatch):
    log: list[str] = []
    w = moved(forwarded={"host": "linux:a", "ports": [1883, 8883]})
    await guest_reach.reach(server(monkeypatch, Server(log)), w)
    assert position(log, "podman rm -f --time 0 mqtt-in-8883") >= 0
    assert w.guest["forwarded"]["ports"] == [1883]


async def test_taking_it_away_closes_what_was_opened_and_only_that(monkeypatch):
    log: list[str] = []
    rt = server(monkeypatch, Server(log))
    await guest_reach.unreach(rt, moved())
    assert log == []  # installed in a machine of its own: the host has no port for it
    w = moved(forwarded={"host": "linux:a", "ports": [1883]})
    await guest_reach.unreach(rt, w)
    assert position(log, "podman rm -f --time 0 mqtt-in-1883") >= 0
    assert "forwarded" not in w.guest


async def test_removing_the_application_closes_the_ports_on_the_host(monkeypatch):
    from opstend.core.store import Store

    log: list[str] = []
    rt = server(monkeypatch, Server(log))
    rt.store = Store(":memory:")
    w = moved(forwarded={"host": "linux:a", "ports": [1883]})
    rt.store.put("workload", w.id, w.model_dump(mode="json"))

    async def unmake(rt, w, guest, *, purge, leaving=False):
        log.append("unmake")
        return []

    monkeypatch.setattr(guest_reach.guests, "unmake", unmake)
    await guest_reach.guests.action(rt, "unmake", {"workload": w.id, "purge": True})
    assert position(log, "podman rm -f --time 0 mqtt-in-1883") < position(log, "unmake")


async def test_a_new_definition_is_passed_on_as_it_is_now(monkeypatch):
    from opstend.core.store import Store

    log: list[str] = []
    rt = server(monkeypatch, Server(log))
    rt.store = Store(":memory:")
    w = moved(forwarded={"host": "linux:a", "ports": [1883]})
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    w.host_ports = {"1883/tcp": 11883}
    done = await guest_reach.guests.action(
        rt, "forward", {"workload": w.id, "definition": w.model_dump(mode="json")}
    )
    assert done["guest"]["forwarded"] == {"host": "linux:a", "ports": [1883]}
    assert position(log, "--publish 10.0.0.1:11883:1883") >= 0


def test_the_network_the_knock_makes_is_marked_as_the_applications():
    """The forwarders' plan finds it there and leaves it: what it lacks now, it keeps."""
    create = guest_forward.knock_plan(moved(), "10.0.0.50", 1883, ("10.0.0.1",))[0]
    assert create[:3] == ["podman", "network", "create"]
    assert "opstend.workload=mqtt" in create and create[create.index("--dns") + 1] == "10.0.0.1"
