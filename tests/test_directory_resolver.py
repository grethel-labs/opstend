"""Nodes ask the Directory for the names of its zone, set and taken back as jobs."""

import asyncio
import json

import pytest

from opstend import directory, directory_resolver
from opstend.adapters.runner import Result
from opstend.config import Config
from opstend.core.jobs import Job, JobError, JobState
from opstend.runtime import Runtime
from opstend.vpn import manager

SETTINGS = {"mode": "own", "connection": {"hostname": "ipa01.ipa.home.arpa",
            "address": "10.96.0.10", "ca_pem": "", "ca_sha256": "0" * 64}}  # fmt: skip
ON = {"zone": "ipa.home.arpa", "servers": ["10.96.0.10"], "name": "ipa01.ipa.home.arpa"}


class Agent:
    def __init__(self, resolved=("10.96.0.10",), code=0, probes=None, containers=None,
                 view=None):  # fmt: skip
        self.calls: list[dict] = []
        self.resolved = list(resolved)
        self.code = code
        self.probes = probes
        self.containers = containers  # what a node of this version says; None: older
        self.view = view  # what systemd-resolved says on the node

    async def run(self, argv, **kw):
        assert argv == [directory_resolver.OPSTEND, "resolver-apply"]
        asked = json.loads(kw["input_data"])
        self.calls.append(asked)
        if self.code:
            return Result(argv, self.code, "", "/etc/resolv.conf is managed by another program")
        out = {"backend": "resolv.conf", "zone": asked["zone"],
               "resolved": self.resolved if asked["zone"] else []}  # fmt: skip
        if asked["zone"] and not self.resolved and self.probes is not None:
            out["probes"] = self.probes
        if self.view is not None:
            out["backend"] = "resolved"
            out["resolvectl"] = self.view
        if self.containers is not None:
            out["containers"] = self.containers if asked["zone"] else {"servers": [], "networks": 1}
        return Result(argv, 0, json.dumps(out), "")


@pytest.fixture
async def rt(tmp_path):
    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    yield rt
    await rt.stop()


async def node(rt, node_id, features=(directory_resolver.FEATURE,)):
    await rt.write({"op": "put", "kind": "node", "id": node_id,
                    "data": {"id": node_id, "name": node_id.removeprefix("node-"),
                             "state": "healthy", "address": "10.10.1.9:8443",
                             "host_id": node_id.replace("node-", "host-"),
                             "features": list(features)}})  # fmt: skip


async def run(rt, steps):
    job = await rt.engine.preview(
        Job(
            title="t",
            category="system",
            target=directory_resolver.TARGET,
            steps=steps,
            requested_by="opstend",
        )
    )
    await rt.engine.approve(job.id, "admin", job.fingerprint)
    await rt.dispatch()
    async with asyncio.timeout(5):
        while rt.engine.get(job.id).state not in (JobState.SUCCEEDED, JobState.FAILED,
                                                   JobState.ROLLED_BACK):  # fmt: skip
            await asyncio.sleep(0.01)
    return rt.engine.get(job.id)


async def test_nodes_follow_the_directory(rt, monkeypatch):
    agent = Agent()
    monkeypatch.setattr(rt, "runner_for", lambda _node: agent)
    await node(rt, "node-b")
    await node(rt, "node-old", features=())  # cannot take it: left alone
    assert directory_resolver.wanted(rt) == []  # no Directory: nothing to take away either
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": SETTINGS})  # fmt: skip
    proposal = directory_resolver.wanted(rt)[0]
    assert proposal["ask"] is False
    nodes = [s.params["node"] for s in proposal["steps"]]
    assert "node-b" in nodes and "node-old" not in nodes
    done = await run(rt, proposal["steps"])
    assert done.state == JobState.SUCCEEDED
    assert agent.calls and all(c == ON for c in agent.calls)
    assert directory_resolver.applied(rt)["node-b"] == ON
    assert "ipa.home.arpa" in done.steps[0].effect
    assert directory_resolver.wanted(rt) == []

    await directory.select(rt, "disabled")
    removal = directory_resolver.wanted(rt)[0]
    assert all(s.params["zone"] == "" for s in removal["steps"])
    assert (await run(rt, removal["steps"])).state == JobState.SUCCEEDED
    assert agent.calls[-1] == directory_resolver.OFF
    assert directory_resolver.applied(rt) == {}
    assert directory_resolver.wanted(rt) == []


async def test_a_node_that_cannot_resolve_the_name_is_put_back(rt, monkeypatch):
    agent = Agent(resolved=())
    monkeypatch.setattr(rt, "runner_for", lambda _node: agent)
    await node(rt, "node-b")
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": SETTINGS})  # fmt: skip
    steps = [s for s in directory_resolver.wanted(rt)[0]["steps"] if s.params["node"] == "node-b"]
    done = await run(rt, steps)
    assert done.state == JobState.FAILED
    assert "put back" in (done.steps[0].error or "")
    assert agent.calls == [ON, directory_resolver.OFF]
    assert "node-b" not in directory_resolver.applied(rt)
    assert directory_resolver.wanted(rt)[0]["ask"] is True  # waits for a person now


@pytest.mark.parametrize(
    ("probes", "reason"),
    [
        ([{"server": "10.96.0.10", "answer": "silent"}], "check the node's route"),
        (
            [{"server": "10.96.0.10", "answer": "unreachable", "error": "Network is unreachable"}],
            "check the node's route",
        ),
        ([{"server": "10.96.0.10", "answer": "refused"}], "among its clients"),
        ([{"server": "10.96.0.10", "answer": "nxdomain"}], "does not know that name"),
        (
            [{"server": "10.96.0.10", "answer": "addresses", "addresses": ["10.96.0.10"]}],
            "own resolver (resolv.conf) did not ask it",
        ),
        ([{"server": "10.96.0.10", "answer": "garbled"}], "no usable answer"),
        ([], None),  # an agent from before the probe
    ],
)
async def test_the_failure_says_why_the_node_found_nothing(rt, monkeypatch, probes, reason):
    monkeypatch.setattr(rt, "runner_for", lambda _node: Agent(resolved=(), probes=probes))
    await node(rt, "node-b")
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": SETTINGS})  # fmt: skip
    steps = [s for s in directory_resolver.wanted(rt)[0]["steps"] if s.params["node"] == "node-b"]
    error = (await run(rt, steps)).steps[0].error or ""
    assert error.startswith("node-b could not resolve ipa01.ipa.home.arpa")
    if reason is None:
        assert error.endswith("as it was.")
    else:
        assert reason in error


async def test_the_failure_quotes_what_systemd_resolved_says(rt, monkeypatch):
    view = {"query": "ipa01.ipa.home.arpa: resolve call failed: All attempts to contact name "
                     "servers or networks failed",
            "status": ["Global: Protocols: -LLMNR -mDNS +DNSOverTLS DNSSEC=no/unsupported",
                       "Global: DNS Servers: 10.96.0.10",
                       "Link 2 (eth0): DNS Domain: ~."]}  # fmt: skip
    probes = [{"server": "10.96.0.10", "answer": "addresses", "addresses": ["10.96.0.10"]}]
    agent = Agent(resolved=(), probes=probes, view=view)
    monkeypatch.setattr(rt, "runner_for", lambda _node: agent)
    await node(rt, "node-b")
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": SETTINGS})  # fmt: skip
    steps = [s for s in directory_resolver.wanted(rt)[0]["steps"] if s.params["node"] == "node-b"]
    error = (await run(rt, steps)).steps[0].error or ""
    assert "own resolver (resolved) did not ask it" in error
    assert "All attempts to contact name servers or networks failed" in error
    assert "+DNSOverTLS" in error
    assert "global servers: 10.96.0.10" in error
    assert "Link 2 (eth0): DNS Domain: ~." not in error  # the whole view stays in the output


async def test_a_refusal_on_the_node_is_shown(rt, monkeypatch):
    monkeypatch.setattr(rt, "runner_for", lambda _node: Agent(code=1))
    await node(rt, "node-b")
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": SETTINGS})  # fmt: skip
    steps = [s for s in directory_resolver.wanted(rt)[0]["steps"] if s.params["node"] == "node-b"]
    done = await run(rt, steps)
    assert done.state in (JobState.FAILED, JobState.ROLLED_BACK)
    assert "managed by another program" in (done.steps[0].error or "")


async def test_nodes_elsewhere_wait_for_the_vpn(rt, monkeypatch):
    from opstend.vpn import system

    await node(rt, "node-vps")
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": SETTINGS})  # fmt: skip
    key = system.new_private_key()
    v = manager.Vpn(
        subnet="10.213.0.0/24", hub_node=rt.config.node.id, vip="192.168.1.250/24",
        endpoint="192.168.1.250:51820", public_key=system.public_key(key),
        peers=[manager.Peer(name="vps", public_key=system.public_key(system.new_private_key()),
                            address="10.213.0.2", direction="hub_dials", node_id="node-vps")],
    )  # fmt: skip
    await rt.write(
        {"op": "put", "kind": "vpn", "id": manager.DOC, "data": v.model_dump(mode="json")}
    )
    assert directory_resolver.wanted_settings(rt)["node-vps"] == directory_resolver.OFF
    v.reach = [manager.Reach(name="directory", target="10.96.0.10", tcp=[53], udp=[53])]
    await rt.write(
        {"op": "put", "kind": "vpn", "id": manager.DOC, "data": v.model_dump(mode="json")}
    )
    monkeypatch.setattr(type(rt.vpn()), "reach_ready", lambda self: False)
    assert directory_resolver.wanted_settings(rt)["node-vps"] == directory_resolver.OFF
    monkeypatch.setattr(type(rt.vpn()), "reach_ready", lambda self: True)
    assert directory_resolver.wanted_settings(rt)["node-vps"] == ON


async def test_a_public_directory_address_is_not_set(rt):
    await node(rt, "node-b")
    public = {**SETTINGS, "connection": {**SETTINGS["connection"], "address": "203.0.113.5"}}
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": public})  # fmt: skip
    assert directory_resolver.wanted_settings(rt)["node-b"] == directory_resolver.OFF


async def test_an_agent_from_before_the_update_is_tried_once_more_by_itself(rt, monkeypatch):
    from datetime import timedelta

    class OldAgent(Agent):
        async def run(self, argv, **kw):
            self.calls.append(json.loads(kw["input_data"]))
            return Result(argv, 1, "", "opstend is not allowed through the agent")

    old = OldAgent()
    monkeypatch.setattr(rt, "runner_for", lambda _node: old)
    await node(rt, "node-b")
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": SETTINGS})  # fmt: skip
    first = await run(rt, directory_resolver.wanted(rt)[0]["steps"])
    assert first.state == JobState.FAILED
    assert directory_resolver.wanted(rt) == []  # the agent is being restarted: wait a minute
    monkeypatch.setattr(directory_resolver, "RETRY_AFTER", timedelta(0))
    again = directory_resolver.wanted(rt)[0]
    assert again["ask"] is False  # proposed again by itself
    second = await run(rt, again["steps"])
    assert second.state == JobState.FAILED
    assert directory_resolver.wanted(rt)[0]["ask"] is True  # twice: a person looks at it
    monkeypatch.setattr(rt, "runner_for", lambda _node: Agent())
    done = await run(rt, directory_resolver.wanted(rt)[0]["steps"])
    assert done.state == JobState.SUCCEEDED


async def test_other_failures_still_wait_for_a_person(rt, monkeypatch):
    monkeypatch.setattr(rt, "runner_for", lambda _node: Agent(code=1))
    await node(rt, "node-b")
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": SETTINGS})  # fmt: skip
    await run(rt, directory_resolver.wanted(rt)[0]["steps"])
    assert directory_resolver.wanted(rt)[0]["ask"] is True


async def _on(rt, monkeypatch, agent):
    monkeypatch.setattr(rt, "runner_for", lambda _node: agent)
    await node(rt, "node-b")
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": SETTINGS})  # fmt: skip
    return [s for s in directory_resolver.wanted(rt)[0]["steps"] if s.params["node"] == "node-b"]


async def test_the_servers_containers_keep_are_shown_and_kept_for_the_host(rt, monkeypatch):
    kept = {"servers": ["192.0.2.1", "2001:db8::53"], "networks": 3}
    steps = await _on(rt, monkeypatch, Agent(containers=kept))
    done = await run(rt, steps)
    assert done.state == JobState.SUCCEEDED
    assert done.steps[0].output["containers"] == kept
    assert directory_resolver.container_dns(rt.store, "host-b") == ["192.0.2.1", "2001:db8::53"]
    assert directory_resolver.container_dns(rt.store, "host-other") == []
    assert directory_resolver.applied(rt)["node-b"] == ON  # what is compared stays the same
    assert directory_resolver.wanted(rt) == []

    await directory.select(rt, "disabled")
    assert (await run(rt, directory_resolver.wanted(rt)[0]["steps"])).state == JobState.SUCCEEDED
    assert directory_resolver.container_dns(rt.store, "host-b") == []


async def test_a_node_with_no_other_server_says_its_containers_lack_public_names(rt, monkeypatch):
    steps = await _on(rt, monkeypatch, Agent(containers={"servers": [], "networks": 0}))
    done = await run(rt, steps)
    assert done.state == JobState.SUCCEEDED
    assert "cannot resolve public names" in done.message
    assert directory_resolver.container_dns(rt.store, "host-b") == []


async def test_networks_that_did_not_take_the_servers_are_named(rt, monkeypatch):
    kept = {"servers": ["192.0.2.1"], "networks": 1, "failed": ["opstend-wl-app"]}
    done = await run(rt, await _on(rt, monkeypatch, Agent(containers=kept)))
    assert done.state == JobState.SUCCEEDED
    assert "opstend-wl-app" in done.message


async def test_only_addresses_are_kept_and_an_older_node_gets_none(rt, monkeypatch):
    odd = {"servers": ["192.0.2.1", "--privileged", "not an address"], "networks": 0}
    await run(rt, await _on(rt, monkeypatch, Agent(containers=odd)))
    assert directory_resolver.container_dns(rt.store, "host-b") == ["192.0.2.1"]
    rt2_agent = Agent()  # a node from before: its output has no `containers`
    monkeypatch.setattr(rt, "runner_for", lambda _node: rt2_agent)
    await directory.select(rt, "disabled")
    await run(rt, directory_resolver.wanted(rt)[0]["steps"])
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": SETTINGS})  # fmt: skip
    done = await run(rt, directory_resolver.wanted(rt)[0]["steps"])
    assert done.state == JobState.SUCCEEDED
    assert "containers" not in done.steps[0].output
    assert directory_resolver.container_dns(rt.store, "host-b") == []


async def test_a_node_set_before_this_version_is_set_once_more_for_its_containers(rt, monkeypatch):
    """A node that resolved the zone before containers kept their servers: once it can
    say which, it is asked once; a node that cannot, or already did, is left alone."""
    agent = Agent(containers={"servers": ["192.0.2.1"], "networks": 2})
    monkeypatch.setattr(rt, "runner_for", lambda _node: agent)
    both = (directory_resolver.FEATURE, directory_resolver.CONTAINERS_FEATURE)
    await node(rt, "node-new", features=both)
    await node(rt, "node-old")
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": SETTINGS})  # fmt: skip
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory_resolver.APPLIED,
                    "data": {"nodes": {"node-new": ON, "node-old": ON}}})  # fmt: skip
    (proposal,) = directory_resolver.wanted(rt)
    assert [s.params for s in proposal["steps"]] == [{"node": "node-new", **ON}]
    assert (await run(rt, proposal["steps"])).state == JobState.SUCCEEDED
    assert directory_resolver.container_dns(rt.store, "host-new") == ["192.0.2.1"]
    assert directory_resolver.wanted(rt) == []
    agent.containers = None  # a node with systemd-resolved says nothing about containers
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory_resolver.APPLIED,
                    "data": {"nodes": {"node-new": ON, "node-old": ON}}})  # fmt: skip
    assert (await run(rt, directory_resolver.wanted(rt)[0]["steps"])).state == JobState.SUCCEEDED
    assert directory_resolver.container_dns(rt.store, "host-new") == []
    assert directory_resolver.wanted(rt) == []  # asked once, not again


async def test_a_stale_preview_after_a_failure_still_waits_for_a_person(rt, monkeypatch):
    monkeypatch.setattr(rt, "runner_for", lambda _node: Agent(resolved=()))
    await node(rt, "node-b")
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": SETTINGS})  # fmt: skip
    steps = [s for s in directory_resolver.wanted(rt)[0]["steps"] if s.params["node"] == "node-b"]
    assert (await run(rt, steps)).state == JobState.FAILED
    proposal = directory_resolver.wanted(rt)[0]
    assert proposal["ask"] is True
    job = await rt.engine.preview(Job(title="t", category="system", target=proposal["target"],
                                      steps=proposal["steps"]))  # fmt: skip
    monkeypatch.setattr(rt.engine, "preview_matches", lambda _job: False)
    with pytest.raises(JobError):
        await rt.engine.approve(job.id, "alice", job.fingerprint)
    assert rt.engine.get(job.id).state == JobState.CANCELLED
    again = directory_resolver.wanted(rt)
    assert again and again[0]["ask"] is True  # proposed again, still for a person
