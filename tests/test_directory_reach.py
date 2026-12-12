"""Every node reaches the fleet's Directory: through the VPN hub, only on its ports."""

import asyncio
import json

import pytest

from opstend.vpn import manager, system

DIRECTORY = manager.Reach(
    name="directory", target="10.96.0.10", tcp=[53, 88, 389, 443, 464, 636], udp=[53, 88, 464]
)


def vpn(reach=(), passages=()):
    key = system.new_private_key()

    def peer(name, address, node_id):
        return manager.Peer(
            name=name, public_key=system.public_key(system.new_private_key()),
            address=address, direction="hub_dials", node_id=node_id,
        )  # fmt: skip

    return key, manager.Vpn(
        subnet="10.213.0.0/24", hub_node="a", vip="192.168.1.250/24",
        endpoint="192.168.1.250:51820", public_key=system.public_key(key),
        peers=[peer("vps", "10.213.0.2", "node-vps"), peer("nas", "10.213.0.3", None)],
        passages=list(passages), reach=list(reach),
    )  # fmt: skip


def forward(cfg: system.SystemConfig) -> str:
    return system.nft_rules(cfg).split("chain forward")[1]


# --- passages with a protocol -------------------------------------------------------------


def test_udp_passage_rule():
    key, v = vpn()
    cfg = manager.hub_config(v, key)
    cfg.passages = [
        system.Passage(source="10.213.0.2", target="10.96.0.10", port=53, protocol="udp"),
        system.Passage(source="10.213.0.2", target="10.96.0.10", port=53),
    ]
    rules = forward(cfg)
    assert "ct original ip daddr 10.96.0.10 udp dport 53 accept" in rules
    assert "ct original ip daddr 10.96.0.10 tcp dport 53 accept" in rules
    assert system.access_of(cfg)["passages"] == [
        "10.213.0.2>10.96.0.10:53",
        "10.213.0.2>10.96.0.10:53/udp",
    ]


def test_passage_without_protocol_reads_as_tcp():
    p = system.Passage.model_validate({"source": "10.213.0.2", "target": "10.96.0.10", "port": 53})
    assert p.protocol == "tcp"
    with pytest.raises(ValueError):
        system.Passage(source="10.213.0.2", target="10.96.0.10", port=53, protocol="icmp")


def test_a_node_of_an_earlier_version_never_sees_the_protocol_of_a_tcp_passage():
    key, v = vpn(passages=[manager.Passage(peer="10.213.0.2", target="192.168.1.21", port=80)])
    sent = json.loads(manager.dump(manager.hub_config(v, key)))
    assert sent["passages"] == [{"source": "10.213.0.2", "target": "192.168.1.21", "port": 80}]


# --- fleet services every node reaches ----------------------------------------------------


def test_hub_expands_reach_for_node_peers_only():
    key, v = vpn(reach=[DIRECTORY])
    cfg = manager.hub_config(v, key)
    mine = {(p.source, p.port, p.protocol) for p in cfg.passages}
    assert ("10.213.0.2", 53, "udp") in mine
    assert ("10.213.0.2", 636, "tcp") in mine
    assert not any(p.source == "10.213.0.3" for p in cfg.passages)  # not a node
    assert len(mine) == 9


def test_udp_reach_waits_for_every_node():
    key, v = vpn(reach=[DIRECTORY])
    cfg = manager.hub_config(v, key, udp=False)
    assert {p.protocol for p in cfg.passages} == {"tcp"}
    assert "protocol" not in manager.dump(cfg)


def test_reach_stays_beside_the_passages_of_the_public_entry():
    entry = manager.Passage(peer="10.213.0.2", target="192.168.1.21", port=8096)
    key, v = vpn(reach=[DIRECTORY], passages=[entry])
    cfg = manager.hub_config(v, key)
    assert ("10.213.0.2", "192.168.1.21", 8096) in {
        (p.source, p.target, p.port) for p in cfg.passages
    }


def test_node_peer_routes_reach_target():
    _, v = vpn(reach=[DIRECTORY])
    node, other = v.peers
    assert "10.96.0.10/32" in manager.peer_config(v, node).peers[0].allowed_ips
    assert "10.96.0.10/32" not in manager.peer_config(v, other).peers[0].allowed_ips


def test_a_target_inside_the_routed_networks_is_not_routed_twice():
    _, v = vpn(reach=[DIRECTORY])
    v.networks = ["10.96.0.0/24"]
    assert manager.peer_config(v, v.peers[0]).peers[0].allowed_ips == [
        "10.213.0.0/24",
        "10.96.0.0/24",
    ]


def test_reach_is_read_by_a_node_of_an_earlier_version():
    _, v = vpn(reach=[DIRECTORY])
    data = v.model_dump(mode="json")
    data["reach"][0]["future"] = 1  # a later version may add fields
    assert manager.Vpn.model_validate(data).reach[0].target == "10.96.0.10"


# --- applying it ------------------------------------------------------------------------

from test_vpn_psk import an_existing_peer, site  # noqa: E402


async def test_set_reach_applies_hub_then_node_peers():
    found, _, tunnel = site(features=(manager.PSK_FEATURE, manager.REACH_FEATURE))
    await an_existing_peer(found, None)
    assert await found.set_reach([DIRECTORY]) == []
    order = [node for node, _ in tunnel.applied]
    assert order == ["a", "node-e"]
    hub_cfg, peer_cfg = tunnel.applied[0][1], tunnel.applied[1][1]
    assert {"source": "10.213.0.2", "target": "10.96.0.10", "port": 53, "protocol": "udp"} in (
        hub_cfg["passages"]
    )
    assert "10.96.0.10/32" in peer_cfg["peers"][0]["allowed_ips"]
    assert found.load().reach == [DIRECTORY]
    tunnel.applied.clear()
    assert await found.set_reach([DIRECTORY]) == []  # nothing changed: nothing applied
    assert tunnel.applied == []


async def test_a_node_that_cannot_be_reached_is_named_and_repaired_later():
    found, _, tunnel = site(features=(manager.PSK_FEATURE, manager.REACH_FEATURE))
    await an_existing_peer(found, None)
    tunnel.peer_down = True
    assert await found.set_reach([DIRECTORY]) == ["e"]
    assert found.load().reach == [DIRECTORY]  # the hub has it
    tunnel.peer_down = False
    tunnel.applied.clear()
    assert await found.repair_reach({"node-e": "10.213.0.0/24, 10.0.0.0/24"}) == ["e"]
    assert [node for node, _ in tunnel.applied] == ["node-e"]
    tunnel.applied.clear()
    routes = "10.213.0.0/24, 10.0.0.0/24, 10.96.0.10/32"
    assert await found.repair_reach({"node-e": routes}) == []
    assert tunnel.applied == []


# --- the job ------------------------------------------------------------------------------


async def test_the_job_follows_the_selected_directory(tmp_path, monkeypatch):
    from opstend import directory, directory_reach
    from opstend.adapters.runner import Result
    from opstend.config import Config
    from opstend.core.jobs import JobState
    from opstend.runtime import Runtime

    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    key = system.new_private_key()
    await rt.write({"op": "put", "kind": "secret", "id": manager.KEY_SECRET,
                    "data": rt.vault.inside(manager.KEY_SECRET, key, "", "vpn/hub")})  # fmt: skip
    _, v = vpn()
    v.hub_node = rt.config.node.id
    v.public_key = system.public_key(key)
    await rt.write(
        {"op": "put", "kind": "vpn", "id": manager.DOC, "data": v.model_dump(mode="json")}
    )
    applied = []

    class Agent:
        async def run(self, argv, **kw):
            if argv[-1] == "vpn-apply":
                applied.append(json.loads(kw["input_data"]))
            return Result(argv, 0, json.dumps({"role": "hub", "peers": []}), "")

    monkeypatch.setattr(rt, "runner_for", lambda _node: Agent())
    assert directory_reach.wanted(rt) == []  # no Directory yet
    settings = {"mode": "own", "connection": {"hostname": "ipa01.fleet.test",
                "address": "10.96.0.10", "ca_pem": "", "ca_sha256": "0" * 64}}  # fmt: skip
    await rt.write(
        {"op": "put", "kind": directory.KIND, "id": directory.SETTINGS, "data": settings}
    )
    proposal = directory_reach.wanted(rt)[0]
    assert proposal["ask"] is False and proposal["target"] == directory_reach.TARGET

    async def run(steps):
        from opstend.core.jobs import Job

        job = await rt.engine.preview(
            Job(
                title="t",
                category="system",
                target=directory_reach.TARGET,
                steps=steps,
                requested_by="opstend",
            )
        )
        assert "10.96.0.10" in job.steps[0].effect or not steps[0].params["reach"]
        await rt.engine.approve(job.id, "admin", job.fingerprint)
        await rt.dispatch()
        async with asyncio.timeout(5):
            while rt.engine.get(job.id).state not in (JobState.SUCCEEDED, JobState.FAILED,
                                                       JobState.ROLLED_BACK):  # fmt: skip
                await asyncio.sleep(0.01)
        return rt.engine.get(job.id)

    done = await run(proposal["steps"])
    assert done.state == JobState.SUCCEEDED
    assert [r.target for r in rt.load_vpn().reach] == ["10.96.0.10"]
    assert any(p.get("protocol") == "udp" for p in applied[0]["passages"])  # every node can
    assert directory_reach.wanted(rt) == []
    await directory.select(rt, "disabled")
    removal = directory_reach.wanted(rt)[0]
    assert removal["steps"][0].params == {"reach": []}
    assert (await run(removal["steps"])).state == JobState.SUCCEEDED
    assert rt.load_vpn().reach == []
    await rt.stop()
