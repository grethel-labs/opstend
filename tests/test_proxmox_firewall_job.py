"""The job `proxmox.firewall`: the preview, the first enabling with its way back on the
host, what happens when OpsTend loses a machine, and the helper for workloads."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from opstend import agent_rules
from opstend.adapters.runner import Result
from opstend.core.jobs import PERSON, Context, JobError, JobState
from opstend.proxmox import (
    firewall,
    firewall_confirm,
    firewall_guard,
    firewall_job,
    firewall_reach,
)
from opstend.proxmox.firewall import Place
from opstend.proxmox.firewall_write import Change
from opstend.workloads.plan import OPSTEND
from pve_firewall_fake import FakePve

CLUSTER = "home"
GUEST = "pve:home:9740"


class Store:
    def __init__(self, hosts: list[dict[str, Any]]):
        self.hosts = hosts

        self.docs: dict[tuple[str, str], dict[str, Any]] = {}

    def list(self, kind: str) -> list[dict[str, Any]]:
        if kind == "host":
            return self.hosts
        return [doc for (k, _), doc in self.docs.items() if k == kind]

    def where(self, kind: str, field: str, value: str) -> list[dict[str, Any]]:
        return self.where_in(kind, field, [value])

    def where_in(self, kind: str, field: str, values: list[str]) -> list[dict[str, Any]]:
        return [doc for doc in self.list(kind) if (doc.get(field) or "") in values]

    def get(self, kind: str, id_: str) -> dict[str, Any] | None:
        if kind == "host":
            return next((h for h in self.hosts if h["id"] == id_), None)
        return self.docs.get((kind, id_))

    async def write(self, op: dict[str, Any]) -> None:
        key = (op["kind"], op["id"])
        if op["op"] == "delete":
            self.docs.pop(key, None)
        else:  # as replicated: what is stored is not the object that was written
            self.docs[key] = json.loads(json.dumps(op["data"]))


class Agent:
    """The host agent of a Proxmox node: the fixed root command with a real Guard on a fake
    host, and `cat /proc/loadavg` for the check that it still answers."""

    def __init__(self, tmp_path: Path):
        self.calls: list[list[str]] = []
        self.requests: list[dict[str, Any]] = []
        self.down = False
        self.on_arm: list[Any] = []
        self.ahead = 0.0  # how far the host's clock is ahead of OpsTend's, in seconds
        self.sockets = ""  # what `ss -Htulnp` prints
        self.links = "[]"  # `ip -j -4 addr`
        self.route = "[]"  # `ip -j -4 route show default`
        self.guard = firewall_guard.Guard(
            self.host, tmp_path / "guard", lambda: OPSTEND, former=tmp_path / "former"
        )
        self.guard.log = tmp_path / "pve-firewall.log"  # what the firewall dropped

    def host(self, argv: list[str]) -> str:
        self.calls.append(argv)
        return ""

    async def run(self, argv, check=True, input_data=None, timeout=None, **kw):
        if self.down:
            raise OSError("no route to host")
        if argv[0] != OPSTEND:  # what the real agent lets through, and nothing else
            agent_rules.check(argv[0], list(argv[1:]))
        if argv == ["cat", "/proc/loadavg"]:
            return Result(argv, 0, "0.1 0.1 0.1 1/100 1\n", "")
        if argv[0] == "ss":
            return Result(argv, 0, self.sockets, "")
        if argv[:3] == ["ip", "-j", "-4"]:
            return Result(argv, 0, self.route if argv[3] == "route" else self.links, "")
        assert argv == [OPSTEND, "proxmox-firewall"], argv
        body = json.loads(input_data)
        self.requests.append(body)
        if body["op"] == "arm":
            for hook in self.on_arm:
                hook()
        answer = self.guard.handle(firewall_guard.Request.model_validate(body))
        return Result(argv, 0, json.dumps(answer), "")


def world(tmp_path, agent_on_node: bool = True, nodes: tuple[str, ...] = ("cn-1",)):
    fake = FakePve(nodes=nodes, guests={9740: "lxc"})
    agent = Agent(tmp_path)
    agents = {"linux:cn-1": agent}
    for name in nodes[1:]:
        (tmp_path / name).mkdir()
        agents[f"linux:{name}"] = Agent(tmp_path / name)
    hosts = [
        {"id": "pve:home:node:cn-1", "platform": "proxmox", "address": "192.0.2.2"},
        {"id": "linux:cn-1", "platform": "linux", "address": "192.0.2.2"},
    ]
    for number, name in enumerate(nodes[1:], 3):
        hosts.append(
            {"id": f"pve:home:node:{name}", "platform": "proxmox", "address": f"192.0.2.{number}"}
        )
        hosts.append({"id": f"linux:{name}", "platform": "linux", "address": f"192.0.2.{number}"})
    pve = fake.client()
    fake.level("/nodes/cn-1/firewall").options["log_level_in"] = "nolog"
    node = SimpleNamespace(
        name="node-a", address="192.0.2.9", state="healthy", features=[firewall_confirm.FEATURE]
    )
    rt = SimpleNamespace(
        demo=False,
        store=Store(hosts),
        config=SimpleNamespace(
            listen=SimpleNamespace(web="127.0.0.1:8443", cluster="0.0.0.0:47471")
        ),
        machines={"linux:cn-1": object()} if agent_on_node else {},
        proxmox_adapter=lambda c: pve if c == CLUSTER else None,
        host_runner=lambda h: agents.get(h) if agent_on_node else None,
        fleet=lambda: SimpleNamespace(nodes=lambda: [node]),
        load_vpn=lambda: None,
    )
    rt.write = rt.store.write
    action = firewall_job.FirewallWrite(rt)
    action.watch_seconds = action.poll_seconds = 0  # one look at the drops
    return fake, agent, rt, action


def dropped(agent: Agent, src: str, dport: int) -> None:
    """The firewall logs a dropped packet (Proxmox's format), now by the host's clock."""
    from datetime import datetime, timedelta

    now = datetime.now().astimezone() + timedelta(seconds=agent.ahead)
    at = now.strftime("%d/%b/%Y:%H:%M:%S %z")
    with agent.guard.log.open("a") as log:
        log.write(f"0 6 PVEFW-HOST-IN {at} policy DROP: IN=vmbr0 SRC={src} "
                  f"DST=192.0.2.2 LEN=60 PROTO=TCP SPT=40000 DPT={dport} SYN\n")  # fmt: skip


async def propose(rt, action, change: Change, people=("198.51.100.7",)):
    job = firewall_job.build(rt, CLUSTER, change, "alice", list(people))
    ctx = Context(job=job, store=rt.store, log=lambda m: None)
    step = job.steps[0]
    step.effect = await action.preview(step.params, ctx)
    return job, step, ctx


def guest_enable(**more) -> Change:
    return Change(
        scope="guest",
        name=GUEST,
        options={"enable": 1, "policy_in": "DROP", "policy_out": "DROP"},
        rules=[{"type": "out", "action": "ACCEPT", "dest": "10.0.0.5", "comment": "proxy"}],
        **more,
    )


def test_the_job_is_a_person_s_to_approve_and_a_network_change():
    rt = SimpleNamespace(
        store=Store([]),
        config=SimpleNamespace(
            listen=SimpleNamespace(web="127.0.0.1:8443", cluster="0.0.0.0:47471")
        ),
        fleet=lambda: SimpleNamespace(nodes=lambda: []),
        load_vpn=lambda: None,
    )
    job = firewall_job.build(rt, CLUSTER, guest_enable(), "alice", ["198.51.100.7"])
    assert job.category == "network" and job.target == GUEST
    assert job.steps[0].params[PERSON] is True
    assert "needs" not in job.steps[0].params  # a guest's rules cut no management access
    cluster = firewall_job.build(
        rt, CLUSTER, Change(scope="cluster", options={"enable": 1}), "alice", ["198.51.100.7"]
    )
    assert cluster.steps[0].params["needs"]["people"] == ["198.51.100.7/32"]
    assert cluster.target == "pve:home"
    from opstend.actions import ADMIN_ONLY, OWN_ENDPOINT

    assert "proxmox.firewall" in ADMIN_ONLY and "proxmox.firewall" in OWN_ENDPOINT


async def test_the_preview_shows_the_difference_and_the_deadline(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    _job, step, _ = await propose(rt, action, guest_enable())
    assert step.effect.startswith("The firewall of lxc 9740 (cn-1):")
    assert "+ 1: out ACCEPT to 10.0.0.5  # proxy" in step.effect
    assert "enable: off (not set)  =>  on" in step.effect
    assert "timer (seconds: 300)" in step.effect
    assert fake.writes == []  # a preview changes nothing


async def test_a_first_enabling_arms_the_hosts_timer_first_and_confirms_after_the_check(tmp_path):
    fake, agent, rt, action = world(tmp_path)
    _job, step, ctx = await propose(rt, action, guest_enable())
    seen: list[int] = []
    agent.on_arm.append(lambda: seen.append(len(fake.writes)))
    result = await action.run(step.params, ctx)
    ops = [r["op"] for r in agent.requests]
    assert ops == ["arm", "confirm"] and result["guard"] == "confirmed"
    # Armed after the rules were made and before the options (the enabling) were written.
    paths = [p.removeprefix(Place("guest", "cn-1", 9740, "lxc").base) for _, p, _ in fake.writes]
    assert paths == ["/rules", "/options"] and seen == [1]
    arm = agent.requests[0]
    assert arm["seconds"] == 300 and arm["restore"] == {
        "enable": None, "policy_in": None, "policy_out": None,
    }  # fmt: skip
    assert arm["where"] == {"kind": "guest", "node": "cn-1", "vmid": 9740, "guest_type": "lxc"}
    assert agent.guard.status(arm["id"]) == "confirmed"
    assert await action.verify(step.params, ctx, result)
    # The same job again has nothing to do.
    again = await action.run(step.params, ctx)
    assert again == {"skipped": "The firewall holds this already."}


async def test_losing_a_machine_after_the_enabling_takes_the_firewall_back_at_once(tmp_path):
    fake, agent, rt, action = world(tmp_path)
    _job, step, ctx = await propose(rt, action, guest_enable())

    probes = {"n": 0}
    real = agent.run

    async def run(argv, **kw):
        if argv == ["cat", "/proc/loadavg"]:
            probes["n"] += 1
            if probes["n"] > 1:  # the second look, after the change: gone
                return Result(argv, 1, "", "")
        return await real(argv, **kw)

    agent.run = run  # type: ignore[method-assign]
    with pytest.raises(JobError, match="taken back"):
        await action.run(step.params, ctx)
    assert [r["op"] for r in agent.requests] == ["arm", "restore"]
    assert agent.guard.status(agent.requests[0]["id"]) == "restored"
    # The firewall of the guest is as it was.
    level = await firewall.read_level(fake.client(), Place("guest", "cn-1", 9740, "lxc"))
    assert level.options == {} and level.rules == []


async def test_a_failing_call_after_the_rules_were_made_puts_everything_back(tmp_path):
    fake, agent, rt, action = world(tmp_path)
    _job, step, ctx = await propose(rt, action, guest_enable())
    fake.fail_on = "/options"
    with pytest.raises(JobError, match="taken back"):
        await action.run(step.params, ctx)
    fake.fail_on = None
    level = await firewall.read_level(fake.client(), Place("guest", "cn-1", 9740, "lxc"))
    assert level.options == {} and level.rules == []
    # The timer was armed before the enabling: restored, not left to fire later.
    assert [r["op"] for r in agent.requests] == ["arm", "restore"]


async def test_a_datacenter_firewall_is_not_turned_on_without_an_agent_to_take_it_back(tmp_path):
    _fake, _agent, rt, action = world(tmp_path, agent_on_node=False)
    change = Change(scope="cluster", options={"enable": 1})
    job = firewall_job.build(rt, CLUSTER, change, "alice", ["198.51.100.7"])
    ctx = Context(job=job, store=rt.store, log=lambda m: None)
    with pytest.raises(JobError, match="agent"):
        await action.preview(job.steps[0].params, ctx)
    # A guest may do without (nothing there can cut OpsTend off), and the preview says so.
    job, step, _ = await propose(rt, action, guest_enable())
    assert "no OpsTend agent on this host" in step.effect
    result = await action.run(step.params, Context(job=job, store=rt.store, log=lambda m: None))
    assert result["guard"] == "unguarded"


async def test_the_datacenter_preview_adds_the_management_rules_and_the_timer(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    change = Change(scope="cluster", options={"enable": 1})
    _job, step, ctx = await propose(rt, action, change)
    effect = step.effect
    assert "IP sets:" in effect and "+ opstend-management" in effect
    assert (
        "opstend-management: 198.51.100.7\n" in effect
        and "192.0.2.9" in effect
        and "192.0.2.2" in effect
    )
    assert "ACCEPT tcp from +opstend-management port 22,3128,5900:5999,8006,8443,47471" in effect
    assert "keep the web interface (8006), SSH and its own ports open" in effect
    result = await action.run(step.params, ctx)
    level = await firewall.read_level(fake.client(), Place("cluster"))
    assert level.options == {"enable": "1"} and level.rules[0]["source"] == "+opstend-management"
    assert result["guard"] == "confirmed"
    # Armed when only the management rules were in: the enabling is the last write
    # before the node's log is put back as it was after the watch.
    assert [w[1] for w in fake.writes[-2:]] == [
        "/cluster/firewall/options", "/nodes/cn-1/firewall/options"
    ]  # fmt: skip
    assert fake.level("/nodes/cn-1/firewall").options == {"log_level_in": "nolog"}
    # Proxmox reads 198.51.100.7/32 back as 198.51.100.7: still what was asked for.
    assert await action.verify(step.params, ctx, result)


async def test_an_enabling_the_readback_does_not_confirm_is_taken_back_before_confirming(
    tmp_path, monkeypatch
):
    """Seen live: the host's timer was confirmed, then the readback failed and the
    firewall stayed on. Now the readback comes before the confirmation."""
    fake, agent, rt, action = world(tmp_path)
    change = Change(scope="cluster", options={"enable": 1})
    _job, step, ctx = await propose(rt, action, change)
    real = firewall.read_level
    lies = {"n": 0}

    async def lost_a_rule(pve, place):
        level = await real(pve, place)
        if place.kind == "cluster" and level.options.get("enable") == "1" and lies["n"] < 2:
            lies["n"] += 1
            level.rules = level.rules[1:]  # the readbacks right after miss a written rule
        return level

    monkeypatch.setattr(firewall, "read_level", lost_a_rule)
    with pytest.raises(JobError, match="taken back"):
        await action.run(step.params, ctx)
    assert [r["op"] for r in agent.requests] == ["drops", "arm", "restore"]
    monkeypatch.setattr(firewall, "read_level", real)
    level = await firewall.read_level(fake.client(), Place("cluster"))
    assert level.options == {} and level.rules == []


async def test_a_node_rule_that_cuts_management_access_is_refused_in_the_preview(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    fake.level("/cluster/firewall").options["enable"] = "1"
    fake.level("/cluster/firewall").rules.append(
        {"type": "in", "action": "ACCEPT", "proto": "tcp", "dport": "22,8006,3128,5900:5999",
         "source": "198.51.100.0/24"}
    )  # fmt: skip
    change = Change(
        scope="node", name="cn-1", add_rules=[{"type": "in", "action": "DROP", "proto": "tcp"}]
    )
    job = firewall_job.build(rt, CLUSTER, change, "alice", ["198.51.100.7"])
    ctx = Context(job=job, store=rt.store, log=lambda m: None)
    with pytest.raises(JobError, match="cut off"):
        await action.preview(job.steps[0].params, ctx)


async def test_a_change_that_is_not_what_was_previewed_is_not_made(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    _job, step, ctx = await propose(rt, action, guest_enable())
    # Somebody changed the guest's firewall between the preview and the approval.
    fake.level(Place("guest", "cn-1", 9740, "lxc").base).rules.append(
        {"type": "in", "action": "ACCEPT", "dport": "1"}
    )
    with pytest.raises(JobError, match="changed after the preview"):
        await action.run(step.params, ctx)
    assert fake.writes == []


async def test_rolling_back_restores_options_and_rules(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    place = Place("guest", "cn-1", 9740, "lxc")
    fake.level(place.base).rules.append({"type": "in", "action": "ACCEPT", "dport": "1"})
    _job, step, ctx = await propose(rt, action, guest_enable())
    result = await action.run(step.params, ctx)
    await action.rollback(step.params, ctx, result)
    level = await firewall.read_level(fake.client(), place)
    assert level.options == {} and [r["dport"] for r in level.rules] == ["1"]


async def test_a_guest_that_does_not_exist_is_said_so(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    change = Change(scope="guest", name="pve:home:1", options={"enable": 1})
    job = firewall_job.build(rt, CLUSTER, change, "alice", [])
    with pytest.raises(JobError, match="not known"):
        await action.preview(job.steps[0].params, Context(job=job, store=rt.store, log=print))


async def test_the_job_goes_through_the_engine_and_waits_for_a_person(tmp_path):
    from opstend.core.audit import AuditLog
    from opstend.core.jobs import ActionRegistry, Engine

    _fake, _agent, rt, action = world(tmp_path)
    registry = ActionRegistry()
    registry.register(action)
    saved: dict[str, Any] = {}

    class Memory:
        def get(self, kind, id_):
            return saved.get(id_)

        def list(self, kind):
            return list(saved.values())

    engine = Engine(Memory(), AuditLog(tmp_path / "audit.log"), registry,  # type: ignore[arg-type]
                    writer=lambda op: _save(saved, op))  # fmt: skip
    job = firewall_job.build(rt, CLUSTER, guest_enable(), "alice", [])
    job = await engine.preview(job)
    assert job.state == JobState.AWAITING_APPROVAL
    # Not the policy, not an AI: only a person signed in approves.
    with pytest.raises(JobError):
        await engine.approve(job.id, "policy")


async def _save(saved, op):
    if op["op"] == "put":
        saved[op["id"]] = op["data"]


# -- for workloads -------------------------------------------------------------------------


def test_a_workload_that_may_only_reach_the_proxy_and_dns():
    change = firewall_job.egress_only(
        GUEST,
        "10.0.0.5",
        proxy_port=3128,
        dns=["10.0.0.53"],
        inbound=[{"action": "ACCEPT", "source": "10.0.0.1", "proto": "tcp", "dport": "8080"}],
    ).checked()
    assert change.options == {"enable": 1, "policy_in": "DROP", "policy_out": "DROP", "dhcp": 0}
    assert [
        (r["type"], r.get("dest") or r.get("source"), r.get("dport")) for r in change.rules or []
    ] == [
        ("in", "10.0.0.1", "8080"),
        ("out", "10.0.0.5", "3128"),
        ("out", "10.0.0.53", "53"),
        ("out", "10.0.0.53", "53"),
    ]


async def test_apply_now_is_idempotent_and_never_turns_on_a_datacenter_firewall(tmp_path):
    _fake, _agent, rt, _action = world(tmp_path)
    pve = rt.proxmox_adapter(CLUSTER)
    change = firewall_job.egress_only(GUEST, "10.0.0.5", dns=["10.0.0.53"])
    first = await firewall_job.apply_now(pve, change)
    assert not first.empty
    assert (await firewall_job.apply_now(pve, change)).empty
    with pytest.raises(JobError, match="deadline"):
        await firewall_job.apply_now(pve, Change(scope="cluster", options={"enable": 1}))
    step = firewall_job.step_for(CLUSTER, change, person=False)
    assert PERSON not in step.params
    assert PERSON in firewall_job.step_for(CLUSTER, change).params


SOCKETS = (
    'tcp LISTEN 0 4096 192.0.2.2:8096 0.0.0.0:* users:(("conmon",pid=1,fd=5))\n'
    'tcp LISTEN 0 4096 127.0.0.1:85 0.0.0.0:* users:(("pvedaemon",pid=2,fd=5))\n'
    'udp UNCONN 0 0 192.0.2.2:53 0.0.0.0:* users:(("dnsmasq",pid=3,fd=5))\n'
    'udp UNCONN 0 0 10.89.0.1:53 0.0.0.0:* users:(("aardvark-dns",pid=4,fd=5))\n'
    "tcp LISTEN 0 128 0.0.0.0:28472 0.0.0.0:* \n"
    'tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=5,fd=5))\n'
)
LINKS = json.dumps(
    [
        {"ifname": "vmbr0", "addr_info": [{"local": "192.0.2.2", "prefixlen": 24}]},
        {"ifname": "podman1", "addr_info": [{"local": "10.89.0.1", "prefixlen": 24}]},
    ]
)
ROUTE = json.dumps([{"dst": "default", "dev": "vmbr0"}])


async def test_the_datacenter_preview_keeps_what_the_host_serves_open(tmp_path):
    _fake, agent, rt, action = world(tmp_path)
    agent.sockets, agent.links, agent.route = SOCKETS, LINKS, ROUTE
    _job, step, _ctx = await propose(rt, action, Change(scope="cluster", options={"enable": 1}))
    effect = step.effect
    assert "tcp/8096 conmon from anywhere" in effect
    # The bridge's own address is one more place the same port is reached; one rule covers both.
    assert "udp/53 dnsmasq, aardvark-dns from anywhere" in effect
    assert "tcp/28472 from anywhere (unknown, kept open)" in effect
    assert "tcp/85" not in effect and "tcp/22 " not in effect  # loopback; open for management
    assert "ACCEPT tcp port 8096,28472" in effect and "ACCEPT udp port 53" in effect


async def test_a_person_narrows_or_closes_a_service_in_the_preview(tmp_path):
    _fake, agent, rt, action = world(tmp_path)
    agent.sockets, agent.links, agent.route = SOCKETS, LINKS, ROUTE
    change = Change(
        scope="cluster",
        options={"enable": 1},
        services=[
            {"port": 8096, "networks": ["192.0.2.0/24"]},
            {"port": 28472, "close": True},
        ],
    )
    _job, step, _ctx = await propose(rt, action, change)
    assert "tcp/8096 conmon from 192.0.2.0/24" in step.effect
    assert "closed: tcp/28472" in step.effect
    assert "from 192.0.2.0/24 port 8096" in step.effect


async def test_a_service_that_stops_answering_takes_the_enabling_back(tmp_path, monkeypatch):
    fake, agent, rt, action = world(tmp_path)
    agent.sockets, agent.links, agent.route = SOCKETS, LINKS, ROUTE
    _job, step, ctx = await propose(rt, action, Change(scope="cluster", options={"enable": 1}))
    answering = {"tcp 192.0.2.2:8096", "udp 192.0.2.2:53"}

    async def probe(served, timeout):
        return set(answering)

    monkeypatch.setattr(firewall_job.services, "probe", probe)
    original = firewall_job.apply

    async def apply(pve, ops):
        await original(pve, ops)
        if any("options" in str(op) for op in ops):  # the enabling is made: a port goes quiet
            answering.discard("tcp 192.0.2.2:8096")

    monkeypatch.setattr(firewall_job, "apply", apply)
    with pytest.raises(JobError, match=re.escape("tcp 192.0.2.2:8096")):
        await action.run(step.params, ctx)
    level = await firewall.read_level(fake.client(), Place("cluster"))
    assert "enable" not in level.options or level.options["enable"] in ("0", 0)


async def test_the_watch_takes_back_an_enabling_that_drops_somebody_who_must_get_through(
    tmp_path,
):
    fake, agent, rt, action = world(tmp_path)
    _job, step, ctx = await propose(rt, action, Change(scope="cluster", options={"enable": 1}))
    logged: list[str] = []
    real = agent.run

    async def run(argv, **kw):
        if argv == [OPSTEND, "proxmox-firewall"] and json.loads(kw["input_data"])["op"] == "drops":
            logged.append(fake.level("/nodes/cn-1/firewall").options.get("log_level_in", ""))
            dropped(agent, "198.51.100.7", 22)  # the person, on SSH
        return await real(argv, **kw)

    agent.run = run  # type: ignore[method-assign]
    with pytest.raises(JobError, match=r"198\.51\.100\.7 → tcp/22"):
        await action.run(step.params, ctx)
    assert logged == ["info", "info"]  # logged when first read and while watched
    assert [r["op"] for r in agent.requests] == ["drops", "arm", "drops", "restore"]
    level = await firewall.read_level(fake.client(), Place("cluster"))
    assert level.options == {} and level.rules == []
    # The node's log is as it was, although the job failed.
    assert fake.level("/nodes/cn-1/firewall").options == {"log_level_in": "nolog"}


def on_enabling(monkeypatch, then) -> None:
    """Call `then` right after the firewall was turned on, before the watch looks."""
    real = firewall_job.apply

    async def apply(*args, **kwargs):
        await real(*args, **kwargs)
        then()

    monkeypatch.setattr(firewall_job, "apply", apply)


@pytest.mark.parametrize("ahead", [-3600, -2, 0, 3600])
async def test_a_drop_counts_whatever_the_hosts_clock_says(tmp_path, monkeypatch, ahead):
    """The log carries the host's clock; OpsTend's may differ from it."""
    _fake, agent, rt, action = world(tmp_path)
    agent.ahead = ahead
    _job, step, ctx = await propose(rt, action, Change(scope="cluster", options={"enable": 1}))
    action.watch_seconds = 0
    on_enabling(monkeypatch, lambda: dropped(agent, "198.51.100.7", 22))
    with pytest.raises(JobError, match=r"198\.51\.100\.7 → tcp/22"):
        await action.run(step.params, ctx)


async def test_a_clock_set_back_during_the_watch_does_not_blind_it(tmp_path, monkeypatch):
    _fake, agent, rt, action = world(tmp_path)
    _job, step, ctx = await propose(rt, action, Change(scope="cluster", options={"enable": 1}))
    action.watch_seconds = 0

    def set_back_and_drop() -> None:
        agent.ahead = -3600
        dropped(agent, "198.51.100.7", 22)

    on_enabling(monkeypatch, set_back_and_drop)
    with pytest.raises(JobError, match=r"198\.51\.100\.7 → tcp/22"):
        await action.run(step.params, ctx)


async def test_a_drop_on_another_node_of_the_cluster_counts(tmp_path, monkeypatch):
    _fake, _agent, rt, action = world(tmp_path, nodes=("cn-1", "cn-2"))
    other = rt.host_runner("linux:cn-2")
    _job, step, ctx = await propose(rt, action, Change(scope="cluster", options={"enable": 1}))
    on_enabling(monkeypatch, lambda: dropped(other, "198.51.100.7", 22))
    with pytest.raises(JobError, match=r"198\.51\.100\.7 → tcp/22"):
        await action.run(step.params, ctx)


async def test_without_the_log_of_a_node_nothing_is_turned_on(tmp_path):
    fake, agent, rt, action = world(tmp_path, nodes=("cn-1", "cn-2"))
    other = rt.host_runner("linux:cn-2")
    _job, step, ctx = await propose(rt, action, Change(scope="cluster", options={"enable": 1}))

    def no_log() -> list:
        raise PermissionError("pve-firewall.log")

    real = other.run

    async def run(argv, **kw):
        if argv == [OPSTEND, "proxmox-firewall"] and json.loads(kw["input_data"])["op"] == "drops":
            return Result(argv, 1, "", "PermissionError: pve-firewall.log")
        return await real(argv, **kw)

    other.run = run  # type: ignore[method-assign]
    with pytest.raises(JobError, match="firewall log of cn-2 could not be read"):
        await action.run(step.params, ctx)
    assert [r["op"] for r in agent.requests] == ["drops"]  # not even armed
    assert "enable" not in (await firewall.read_level(fake.client(), Place("cluster"))).options


def test_a_rotation_during_the_watch_takes_no_line_away(tmp_path):
    agent = Agent(tmp_path)
    dropped(agent, "203.0.113.1", 1)
    held = agent.guard.drops(0.0)
    dropped(agent, "203.0.113.1", 2)
    agent.guard.log.rename(agent.guard.log.with_name(agent.guard.log.name + ".1"))
    dropped(agent, "203.0.113.1", 3)
    assert [d["dport"] for d in firewall_job._beyond(agent.guard.drops(0.0), held)] == [2, 3]


def test_many_drops_between_two_looks_keep_the_one_that_counts(tmp_path):
    agent = Agent(tmp_path)
    dropped(agent, "198.51.100.7", 22)
    for port in range(2000):
        dropped(agent, "203.0.113.1", port + 1)
    assert any(d["dport"] == 22 and d["src"] == "198.51.100.7" for d in agent.guard.drops(0.0))


async def test_a_drop_the_log_held_before_does_not_count(tmp_path):
    _fake, agent, rt, action = world(tmp_path)
    agent.ahead = 3600  # by the time it would look like a drop made after the enabling
    _job, step, ctx = await propose(rt, action, Change(scope="cluster", options={"enable": 1}))
    action.watch_seconds = 0
    dropped(agent, "198.51.100.7", 22)
    assert (await action.run(step.params, ctx))["watch"]["dropped"] == 0


def test_the_same_drop_twice_is_new_the_second_time():
    drop = {"at": 1.0, "src": "a", "dst": "b", "proto": "tcp", "dport": 22, "iface": "x"}
    assert firewall_job._beyond([drop, drop], [drop]) == [drop]


async def test_a_drop_the_change_wanted_does_not_stop_it_and_the_result_says_what_was_seen(
    tmp_path,
):
    _fake, agent, rt, action = world(tmp_path)
    _job, step, ctx = await propose(rt, action, Change(scope="cluster", options={"enable": 1}))
    real = agent.run

    async def run(argv, **kw):
        if argv == [OPSTEND, "proxmox-firewall"] and json.loads(kw["input_data"])["op"] == "drops":
            # SSH from a network nobody named: blocked on purpose. Dropped while the watch
            # runs, as in operation. Planted before the job, the log's whole-second time
            # could fall before the watch's start on a slow runner (#557).
            dropped(agent, "203.0.113.50", 22)
        return await real(argv, **kw)

    agent.run = run  # type: ignore[method-assign]
    result = await action.run(step.params, ctx)
    assert result["guard"] == "confirmed"
    assert result["watch"]["dropped"] == 1 and result["watch"]["cut_off"] == []
    assert "does not prove" in result["note"]
    assert "1 packet" in result["note"] and "none that must get through" in result["note"]


async def test_the_preview_says_what_the_watch_does_and_what_it_cannot_prove(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    _job, step, _ = await propose(rt, action, Change(scope="cluster", options={"enable": 1}))
    assert "watches for 120 seconds" in step.effect
    assert "does not prove" in step.effect
    assert "Everything else to the hosts is dropped" in step.effect


async def test_a_public_address_gets_management_access_only_when_a_person_names_it(tmp_path):
    """Seen live (2026-12-21): sign-ins through OpsTend's public name put the public
    addresses of a home line and a phone into the hosts' management set."""
    _fake, _agent, rt, action = world(tmp_path)
    enable = Change(scope="cluster", options={"enable": 1})
    reach = {"10.80.0.0/16": "trusted: signed in", "8.8.4.4/32": "signed in to OpsTend"}
    job = firewall_job.build(rt, CLUSTER, enable, "alice", ["9.9.9.9", "198.51.100.7"], reach)
    needs = job.steps[0].params["needs"]
    assert needs["people"] == ["10.80.0.0/16", "198.51.100.7/32"]
    assert needs["left_out"] == ["8.8.4.4/32", "9.9.9.9/32"]
    ctx = Context(job=job, store=rt.store, log=lambda m: None)
    effect = await action.preview(job.steps[0].params, ctx)
    members = [line for line in effect.splitlines() if "opstend-management:" in line]
    assert not any("8.8.4.4" in line or "9.9.9.9" in line for line in members)
    assert "do not get management access by themselves: 8.8.4.4/32, 9.9.9.9/32" in effect

    named = enable.model_copy(update={"management": ["8.8.4.4"]})
    job = firewall_job.build(rt, CLUSTER, named, "alice", ["198.51.100.7"], reach)
    needs = job.steps[0].params["needs"]
    assert "8.8.4.4/32" in needs["people"] and not needs.get("left_out")


async def test_the_preview_says_whose_networks_stay_open_and_how_to_add_one(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    enable = Change(scope="cluster", options={"enable": 1}, management=["10.50.0.0/16"])
    own = firewall_reach.tr("a network of the host")
    reach = {"10.80.0.0/16": "trusted: signed in over SSH", "10.95.0.0/24": own}
    job = firewall_job.build(rt, CLUSTER, enable, "alice", ["127.0.0.1"], reach)
    ctx = Context(job=job, store=rt.store, log=lambda m: None)
    lines = (await action.preview(job.steps[0].params, ctx)).splitlines()
    people = lines.index("People keep management access (SSH, web interface) from:")
    hosts = lines.index("The hosts' own networks keep it as well:")
    assert lines[people + 1 : hosts] == [
        "  10.50.0.0/16: named in this job",
        "  10.80.0.0/16: trusted: signed in over SSH",
        "From any other network, management is closed. To keep one open, add it under Systems → "
        "Proxmox clusters, “Who keeps access”, and create a new preview.",
    ]
    assert lines[hosts + 1] == "  10.95.0.0/24: a network of the host"
    assert not any(line.startswith("  127.") for line in lines)


async def test_the_preview_says_so_when_nobody_s_network_is_known(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    enable = Change(scope="cluster", options={"enable": 1})
    job = firewall_job.build(rt, CLUSTER, enable, "alice", ["127.0.0.1"], {})
    ctx = Context(job=job, store=rt.store, log=lambda m: None)
    effect = await action.preview(job.steps[0].params, ctx)
    assert "OpsTend knows no network that people reach the hosts from." in effect
    assert "add it under Systems → Proxmox clusters, “Who keeps access”" in effect
    assert "`management`" not in effect  # no field of the API: a person reads this


@pytest.mark.parametrize(
    ("peer", "unseen"),
    [("198.51.100.7", []), ("203.0.113.50", ["198.51.100.7/32"])],
)
async def test_the_watch_says_which_of_the_people_s_networks_it_saw_nobody_from(
    tmp_path, peer, unseen
):
    _fake, agent, rt, action = world(tmp_path)
    _job, step, ctx = await propose(rt, action, Change(scope="cluster", options={"enable": 1}))
    real, asked = agent.run, []

    async def run(argv, **kw):
        if argv[:2] == ["ss", "-Htna"]:
            asked.append(argv)
            if len(asked) > 1:  # opened while the firewall was watched
                return Result(argv, 0, f"ESTAB 0 0 192.0.2.2:22 {peer}:5000\n", "")
            return Result(argv, 0, "", "")
        return await real(argv, **kw)

    agent.run = run  # type: ignore[method-assign]
    result = await action.run(step.params, ctx)
    assert result["watch"]["unseen"] == unseen
    title, detail = action.success_notice(step.params, result)
    assert CLUSTER in title
    assert ("198.51.100.7/32" in detail) == bool(unseen)


async def test_a_change_that_turns_nothing_on_has_no_notice(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    _job, step, ctx = await propose(rt, action, guest_enable())
    result = await action.run(step.params, ctx)
    assert action.success_notice(step.params, result) is None
