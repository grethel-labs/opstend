"""An application moved into a virtual machine stays reachable at its host's ports (#921)."""

from __future__ import annotations

import itertools
import json
from types import SimpleNamespace

import pytest

from opstend import agent, agent_rules
from opstend.adapters.runner import Result
from opstend.core.jobs import JobError
from opstend.core.models import Endpoint, Publication
from opstend.core.store import Store
from opstend.deploy.spec import Exposure
from opstend.workloads import backends, guest_forward, guest_reach, removal
from opstend.workloads.move import Side
from opstend.workloads.plan import OPSTEND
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


def moved(runtime="proxmox-vm", update=None, **guest):
    guest = {"server": "node-a", "address": "192.168.1.61", "mac": MAC.upper(), **guest}
    found = {"runtime": runtime, "guest": guest, **(update or {})}
    return workload().model_copy(update=found)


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


def entry_in(runtime):
    w = moved(runtime)
    w.adapter = "caddy"
    port = w.services[0].ports[0]
    w.services[0].ports = [
        port.model_copy(update={"container": n, "exposure": Exposure.PUBLIC}) for n in (80, 443)
    ]
    return w


@pytest.mark.parametrize("runtime", ["proxmox-vm", "libvirt-vm"])
@pytest.mark.parametrize(
    ("server_knows", "machine_knows"),
    [(True, True), (False, True), (True, False)],
    ids=["this version", "an earlier server", "an earlier node in the machine"],
)
async def test_the_way_to_an_entry_says_who_asks_and_its_server_confirms_it(
    monkeypatch, runtime, server_knows, machine_knows
):
    knows = server_knows and machine_knows
    log: list[str] = []
    configs: list[str] = []

    class Told(Server):
        async def run(self, argv, **kw):
            result = await super().run(argv, **kw)
            data = (kw.get("input_data") or b"").decode()
            if "secret" in argv[:2] or argv[1:2] == ["guest-forward"]:
                configs.append(data)
            agent.check(argv)
            if argv[:5] == ["ip", "-j", "-4", "route", "get"]:
                return Result(argv, 0, json.dumps([{"prefsrc": "192.168.1.5"}]), "")
            return result

    rt = server(monkeypatch, Told(log))
    rt.store = Store(":memory:")
    for host, able in (("linux:a", server_knows), ("linux:vm", machine_knows)):
        features = [backends.CALLERS_FEATURE] if able else []
        rt.store.put("node", host, {"id": host, "host_id": host, "features": features})
    w = entry_in(runtime)
    w.guest["host"] = "linux:vm"
    kept = await guest_reach.reach(rt, w)
    assert kept.get("callers") == ("192.168.1.5" if knows else None)
    assert w.guest["forwarded"] == kept
    if runtime == "libvirt-vm":
        opened = [r for r in map(json.loads, configs) if r.get("action") == "open"]
        # An earlier version refuses a word it does not know.
        assert [r.get("callers") for r in opened] == [None, True if knows else None]
        assert all("callers" in r or not knows or r["port"] == 80 for r in opened)
    else:
        sent = [c for c in configs if "backend service" in c]
        assert ["send-proxy-v2" in c for c in sent] == [False, knows]
        # Made again by the server itself: the same way.
        assert [x.callers for x in guest_reach._ways(w, "192.168.1.61")] == [False, knows]


async def test_no_other_application_is_told_who_asks(monkeypatch):
    log: list[str] = []
    w = entry_in("proxmox-vm")
    w.adapter = "web"
    assert "callers" not in await guest_reach.reach(server(monkeypatch, Server(log)), w)


@pytest.mark.parametrize("seen", ["de:ad:be:ef:00:01", ""], ids=["another card", "nobody"])
async def test_an_address_the_host_cannot_confirm_gets_no_port(monkeypatch, seen):
    log: list[str] = []
    w = moved()
    with pytest.raises(JobError, match=r"192\.168\.1\.61"):
        await guest_reach.reach(server(monkeypatch, Server(log, seen)), w)
    assert not [line for line in log if "--publish" in line or "secret create" in line]
    assert "forwarded" not in w.guest
    assert "network rm" in log[-3] and "neigh" in log[-2]
    assert log[-1].endswith(f"{OPSTEND} isolate"), "no rule stays for the network it asked from"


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
        agent.check(argv)  # the whole of what the agent asks of a command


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
    assert "network rm" in log[-2]
    assert log[-1].endswith(f"{OPSTEND} isolate"), "no rule stays for a network that is gone"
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

    async def on_its_server(rt, w, guest):
        log.append("look")

    monkeypatch.setattr(removal, "on_its_server", on_its_server)
    monkeypatch.setattr(guest_reach.guests, "unmake", unmake)
    await guest_reach.guests.action(rt, "unmake", {"workload": w.id, "purge": True})
    assert log.index("look") < position(log, "podman rm -f --time 0 mqtt-in-1883")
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


# -- libvirt: the machine is behind NAT, the server's own forwarder reaches it (#926) ---


class Libvirt(Server):
    """A libvirt server: what `opstend guest-forward` is asked is written down."""

    def __init__(self, log, mac=MAC, blocked=(), firewall="", unsure=()):
        super().__init__(log, mac)
        self.blocked, self.firewall, self.asked = list(blocked), firewall, []
        self.unsure = list(unsure)

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        if "guest-forward" not in argv:
            return await super().run(argv, check=check, input_data=input_data)
        asked = json.loads(input_data)
        self.asked.append(asked)
        self.log.append(f"forward {asked['action']} {asked.get('listen_port', '')}")
        out = {}
        if asked["action"] == "look":
            out = {"firewall": self.firewall, "blocked": self.blocked, "unsure": self.unsure}
        return Result(argv, 0, json.dumps(out), "")


def opened(host):
    return [a for a in host.asked if a["action"] == "open"]


async def test_a_libvirt_server_listens_itself_on_its_one_address(monkeypatch):
    log: list[str] = []
    host = Libvirt(log)
    w = moved("libvirt-vm")
    kept = await guest_reach.reach(server(monkeypatch, host), w)
    way = {"port": 1883, "listen": "10.0.0.1", "listen_port": 1883,
           "target": "192.168.1.61", "target_port": 1883}  # fmt: skip
    assert kept == {"host": "linux:a", "ports": [1883], "way": "host", "ways": [way]}
    assert kept == w.guest["forwarded"]
    (asked,) = opened(host)
    assert (asked["listen"], asked["listen_port"]) == ("10.0.0.1", 1883)
    assert (asked["target"], asked["target_port"]) == ("192.168.1.61", 1883)
    assert position(log, "forward knock") < position(log, "neigh show")
    assert position(log, "neigh show") < position(log, "forward open")
    assert w.reached_on() == "linux:a"


async def test_an_application_without_the_record_is_reached_at_its_own_host():
    w = moved("libvirt-vm")
    assert w.reached_on() == w.host_id


async def test_a_libvirt_address_nobody_confirms_gets_no_port(monkeypatch):
    log: list[str] = []
    host = Libvirt(log, "de:ad:be:ef:00:01")
    w = moved("libvirt-vm")
    with pytest.raises(JobError, match=r"192\.168\.1\.61"):
        await guest_reach.reach(server(monkeypatch, host), w)
    assert not opened(host)


async def test_internet_access_does_not_cost_a_libvirt_machine_its_port(monkeypatch):
    """The application itself publishes there, so no entry forwarder stands in front."""
    w = moved("libvirt-vm")
    w.network.egress = "internet"
    host = Libvirt([])
    await guest_reach.reach(server(monkeypatch, host), w)
    assert [a["port"] for a in opened(host)] == [1883]


async def test_an_own_address_is_not_taken_over_by_the_server(monkeypatch):
    w = moved("libvirt-vm", {"address": "10.0.0.60/24"})
    host = Libvirt([])
    assert await guest_reach.reach(server(monkeypatch, host), w) == {}
    assert not opened(host)


async def test_a_failure_leaves_no_port_open_and_no_record(monkeypatch):
    log: list[str] = []
    host = Libvirt(log)
    host.fail = "ingress-probe"
    w = moved("libvirt-vm")
    with pytest.raises(Exception):  # noqa: B017 - whatever the probe says
        await guest_reach.reach(server(monkeypatch, host), w)
    assert host.asked[-1]["action"] == "close"
    assert "forwarded" not in w.guest


async def test_closing_reaches_the_ports_even_when_the_record_was_lost(monkeypatch):
    host = Libvirt([])
    await guest_reach.unreach(server(monkeypatch, host), moved("libvirt-vm"))
    assert [(a["action"], a["port"]) for a in host.asked] == [("close", 1883)]


async def test_the_agent_carries_out_every_command_for_libvirt(monkeypatch):
    sent: list[list[str]] = []

    class Agent(Libvirt):
        async def run(self, argv, **kw):
            sent.append(argv)
            return await super().run(argv, **kw)

    rt = server(monkeypatch, Agent([]))
    w = moved("libvirt-vm")
    await guest_reach.reach(rt, w)
    await guest_reach.unreach(rt, w)
    for argv in sent:
        if argv[0] != OPSTEND:  # OpsTend's own commands: the agent knows them by name
            agent_rules.check(argv[0], argv[1:])
    assert {a[1] for a in sent if a[0] == OPSTEND} <= set(agent.OPSTEND_COMMANDS)


@pytest.mark.parametrize(("address", "public"), [("192.168.1.10", False), ("8.8.4.4", True)])
async def test_a_server_with_a_public_address_is_said_to_open_the_port_to_everyone(address, public):
    store = Store(":memory:")
    store.put("host", "linux:a", {"id": "linux:a", "name": "alpha", "address": address})
    w = moved("libvirt-vm")
    said = " ".join(await guest_reach.notes(SimpleNamespace(store=store), w, "linux:a"))
    assert "1883" in said and ("internet" in said) is public


async def test_a_server_of_an_earlier_version_does_not_stop_a_removal_without_ports(monkeypatch):
    host = Libvirt([])
    host.fail = "guest-forward"

    async def refused(argv, **kw):
        raise RuntimeError("refused")

    host.run = refused
    await guest_reach.unreach(server(monkeypatch, host), moved("libvirt-vm"))


def meant_for_the_entry(w):
    ports = [p.model_copy(update={"exposure": Exposure.PUBLIC}) for p in w.services[0].ports]
    return w.model_copy(update={"services": [w.services[0].model_copy(update={"ports": ports})]})


@pytest.mark.parametrize("published", [False, True])
async def test_a_port_meant_for_the_entry_is_not_said_to_be_open_to_all_once_published(published):
    store = Store(":memory:")
    store.put("host", "linux:a", {"id": "linux:a", "name": "alpha", "address": "8.8.4.4"})
    w = meant_for_the_entry(moved("libvirt-vm"))
    if published:
        store.put(
            "publication",
            "pub",
            Publication(
                id="pub",
                hostname="a.example.org",
                service_id="wl-x",
                proxy_host="",
                target="10.0.0.1:1883",
                endpoint=Endpoint(kind="workload", port=1883, workload=w.id, service="broker"),
                workload_id=w.id,
                port=1883,
            ).model_dump(mode="json"),
        )
    said = " ".join(await guest_reach.notes(SimpleNamespace(store=store), w, "linux:a"))
    assert "1883" in said and "public entry" in said and "VPN" in said
    assert ("for everyone who reaches alpha" in said) is not published
    assert ("internet" in said) is not published


async def test_a_change_that_fails_leaves_what_answered_before(monkeypatch):
    host = Libvirt([])
    rt = server(monkeypatch, host)
    w = moved("libvirt-vm")
    before = await guest_reach.reach(rt, w)
    # A new version of the application with a second port, and the probe fails.
    more = w.services[0].ports[0].model_copy(update={"container": 9001})
    w.services[0].ports.append(more)
    host.fail, host.asked = "ingress-probe", []
    with pytest.raises(Exception):  # noqa: B017 - whatever the probe says
        await guest_reach.reach(rt, w)
    assert w.guest["forwarded"] == before
    assert [a["port"] for a in host.asked if a["action"] == "close"] == [9001]
    assert opened(host)[-1]["port"] == 1883


async def test_a_port_that_was_given_up_is_closed_only_once_the_change_holds(monkeypatch):
    host = Libvirt([])
    rt = server(monkeypatch, host)
    w = moved("libvirt-vm")
    await guest_reach.reach(rt, w)
    w.services[0].ports[0] = w.services[0].ports[0].model_copy(update={"container": 9001})
    host.fail, host.asked = "ingress-probe", []
    with pytest.raises(Exception):  # noqa: B017
        await guest_reach.reach(rt, w)
    assert [a["port"] for a in host.asked if a["action"] == "close"] == [9001]


async def test_rules_that_may_drop_what_arrives_are_a_hint_not_a_refusal():
    store = Store(":memory:")
    store.put("host", "linux:a", {"id": "linux:a", "name": "alpha", "address": "192.168.1.10"})
    host = Libvirt([], firewall="nftables", unsure=[1883])
    with pytest.MonkeyPatch.context() as patch:
        server(patch, host)
        said = await guest_reach.notes(SimpleNamespace(store=store), moved("libvirt-vm"), "linux:a")
    assert any("may drop" in line and "1883" in line for line in said)
    assert not any("does not reach" in line or "do not reach" in line for line in said)


class Forwarding(Server):
    """A server host with forwarders already there: what their network names, and which
    of them run."""

    def __init__(self, log, label="", running=()):
        super().__init__(log)
        self.label, self.running = label, list(running)

    async def run(self, argv, **kw):
        if argv[:3] == ["podman", "network", "inspect"]:
            return Result(argv, 0 if self.label else 125, self.label, "")
        if argv[:2] == ["podman", "inspect"]:
            lines = [f"{n}\ttrue\trunning\t0\t{{}}\t" for n in self.running]
            return Result(argv, 0, "\n".join(lines), "")
        return await super().run(argv, **kw)


NAMED = "192.168.1.61/1883"


@pytest.mark.parametrize(
    "label,running",
    [("", ["mqtt-in-1883"]), (NAMED, [])],
    ids=["made by an earlier release", "one is missing"],
)
async def test_forwarders_are_made_again_by_themselves_and_the_guest_stays(
    monkeypatch, label, running
):
    log: list[str] = []
    w = moved(forwarded={"host": "linux:a", "ports": [1883]})
    rt = server(monkeypatch, Forwarding(log, label, running))
    assert await guest_reach.mend(rt, w, {"linux:a"})
    assert position(log, "--publish 10.0.0.1:1883") >= 0
    assert not any("qm " in x or "guest-vm" in x for x in log)


async def test_forwarders_that_are_as_they_should_be_are_left_alone(monkeypatch):
    log: list[str] = []
    w = moved(forwarded={"host": "linux:a", "ports": [1883]})
    fine = Forwarding(log, NAMED, ["mqtt-in-1883"])
    assert not await guest_reach.mend(server(monkeypatch, fine), w, {"linux:a"})
    assert not any("--publish" in x or "network rm" in x for x in log)
    # Another node's host, a port never passed on and an application without ports: not ours.
    assert not await guest_reach.mend(server(monkeypatch, Forwarding(log)), w, {"linux:b"})
    assert not await guest_reach.mend(server(monkeypatch, Forwarding(log)), moved(), {"linux:a"})
    for service in w.services:
        service.ports.clear()
    assert not await guest_reach.mend(server(monkeypatch, Forwarding(log)), w, {"linux:a"})
    assert not any("--publish" in x for x in log)


async def test_the_server_looks_after_a_virtual_machines_forwarders(monkeypatch, tmp_path):
    """The application's host is the machine itself; the forwarders are on the server,
    which watches none of that machine's applications."""
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.store.replace_kind("workload", {})
    log: list[str] = []
    server(monkeypatch, Forwarding(log))
    w = moved(
        forwarded={"host": "linux:a", "ports": [1883]},
        update={"host_id": "linux:the-machine", "state": "running"},
    )
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    monkeypatch.setattr(rt, "own_hosts", lambda: ["linux:a"])
    monkeypatch.setattr(rt, "write", _nothing)
    await rt._watch_workloads()
    assert position(log, "--publish 10.0.0.1:1883") >= 0


async def _nothing(*_a):
    return None


def test_forwarders_that_do_not_stay_up_are_made_again_ever_more_rarely():
    patience = guest_reach.Patience()
    made, now = [], 0.0
    while now < 8 * 3600:
        if not patience.waits("a", now):
            patience.made("a", now)
            made.append(now)
        now += 30
    gaps = [b - a for a, b in itertools.pairwise(made)]
    assert gaps[:4] == [30, 60, 120, 240] and max(gaps) == 3600
    assert patience.gave_up("a") and not patience.gave_up("b")
    patience.fine("a", made[-1] + 30)
    assert patience.gave_up("a"), "running for a moment is not yet staying up"
    patience.fine("a", made[-1] + 601)
    assert not patience.gave_up("a") and not patience.waits("a", made[-1] + 602)
