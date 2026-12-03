"""Machines of a Proxmox cluster stay known when the leader changes or the cluster does not
answer for a moment.

Found in the lab: after an update the leader was a node whose configuration file did not
hold the hypervisor, and every machine and VM on it disappeared from OpsTend.
"""

import json

import pytest

from opstend.adapters.base import Inventory
from opstend.cluster.consensus import Role
from opstend.config import Config, NodeConfig
from opstend.core.models import Guest, GuestKind, GuestState, Host, Platform
from opstend.integrations import Integrations
from opstend.runtime import Runtime


class FakeProxmox:
    def __init__(self, cluster: str, broken: bool = False):
        self.cluster = cluster
        self.broken = broken
        self.asked = 0

    async def inventory(self) -> Inventory:
        self.asked += 1
        if self.broken:
            raise ConnectionError("no answer")
        node = Host(
            id=f"pve:{self.cluster}:node:hv",
            name="hv",
            platform=Platform.PROXMOX,
            address="192.0.2.1",
        )
        vm = Guest(
            id=f"pve:{self.cluster}:101",
            host_id=node.id,
            kind=GuestKind.VM,
            native_id="101",
            name="vm",
            state=GuestState.RUNNING,
        )
        return Inventory(hosts=[node], guests=[vm])


def runtime(tmp_path, name: str, configured: dict[str, FakeProxmox]) -> Runtime:
    node = NodeConfig(id=f"node-{name}", name=name)
    rt = Runtime(Config(data_dir=str(tmp_path / name), node=node), demo=True)
    integrations = Integrations()
    for cluster, pve in configured.items():
        prefix = f"pve:{cluster}:"
        integrations.proxmox.append(pve)  # type: ignore[arg-type]
        integrations.compute[prefix] = pve  # type: ignore[assignment]
        integrations.configured[prefix] = {
            "name": cluster,
            "cluster": cluster,
            "url": "https://192.0.2.1:8006",
            "site": "default",
        }
    rt.integrations = integrations
    rt.refresh_integrations = lambda: None  # type: ignore[method-assign]

    async def write(command, patience=10.0):
        return rt.store.apply(command)

    rt.write = write  # type: ignore[method-assign]
    return rt


def join(*nodes: Runtime) -> None:
    """Every runtime knows every node as healthy."""
    for rt in nodes:
        for other in nodes:
            n = other.config.node
            rt.store.put(
                "node",
                n.id,
                {"id": n.id, "name": n.name, "address": "192.0.2.9", "state": "healthy"},
            )


def share(source: Runtime, target: Runtime) -> None:
    """Replication in short: the target store sees what the source announced."""
    key = Runtime.CONFIGURED + source.config.node.id
    target.store.set_meta(key, source.store.meta(key) or "{}")


@pytest.fixture(autouse=True)
def quiet_modules(monkeypatch):
    async def nothing(rt, snapshot):
        return None

    monkeypatch.setattr("opstend.runtime.network_modules.collect", nothing)


def lead(rt: Runtime, leader: Runtime) -> None:
    rt.raft.role = Role.LEADER if rt is leader else Role.FOLLOWER
    rt.raft.leader_id = leader.config.node.id


async def test_a_leader_without_the_entry_keeps_the_machines_another_node_reads(tmp_path):
    hv = FakeProxmox("lab")
    with_entry = runtime(tmp_path, "with-entry", {"lab": hv})
    leader = runtime(tmp_path, "leader", {})
    join(with_entry, leader)
    lead(with_entry, leader)
    lead(leader, leader)
    await with_entry._announce_configured()
    share(with_entry, leader)
    # What the node with the entry read before is in the leader's store.
    for kind, docs in (await hv.inventory()).__dict__.items():
        if kind in ("hosts", "guests"):
            for doc in docs:
                leader.store.put(kind[:-1], doc.id, doc.model_dump(mode="json"))
    assert leader.configured_collectors() == {"pve:lab:": with_entry.config.node.id}

    await leader._collect()
    assert leader.store.get("guest", "pve:lab:101") is not None, "the VM disappeared"
    assert leader.store.get("host", "pve:lab:node:hv") is not None

    hv.asked = 0
    await with_entry._collect_own()
    assert hv.asked == 1, "the node with the entry reads it while another node leads"


async def test_a_leader_with_the_entry_reads_it_itself(tmp_path):
    hv = FakeProxmox("lab")
    leader = runtime(tmp_path, "leader", {"lab": hv})
    other_hv = FakeProxmox("lab")
    other = runtime(tmp_path, "other", {"lab": other_hv})
    join(leader, other)
    lead(leader, leader)
    lead(other, leader)
    await leader._announce_configured()
    await other._announce_configured()
    share(leader, other)
    share(other, leader)
    assert leader.configured_collectors() == {"pve:lab:": leader.config.node.id}
    await leader._collect()
    await other._collect_own()
    assert hv.asked == 1 and other_hv.asked == 0, "read once, by the leader"
    assert leader.store.get("guest", "pve:lab:101") is not None


async def test_a_cluster_that_does_not_answer_keeps_its_machines(tmp_path):
    hv = FakeProxmox("lab")
    leader = runtime(tmp_path, "leader", {"lab": hv})
    lead(leader, leader)
    await leader._collect()
    assert leader.store.get("guest", "pve:lab:101") is not None
    hv.broken = True
    await leader._collect()
    assert leader.store.get("guest", "pve:lab:101") is not None, "one missed answer removed it"
    assert leader.integrations.missed == {"pve:lab:"}


async def test_an_entry_no_node_holds_any_more_is_cleaned_up(tmp_path):
    leader = runtime(tmp_path, "leader", {})
    lead(leader, leader)
    leader.store.put("guest", "pve:gone:101", {"id": "pve:gone:101"})
    await leader._collect()
    assert leader.store.get("guest", "pve:gone:101") is None


def test_the_integrations_list_names_entries_of_every_node(tmp_path):
    from fastapi.testclient import TestClient

    from opstend.api.app import build_app

    rt = Runtime(Config(), demo=True)
    rt.store.put("node", "node-b", {"id": "node-b", "name": "b", "address": "192.0.2.9"})
    entry = {"name": "hv", "cluster": "lab", "url": "https://192.0.2.1:8006", "site": "x"}
    rt.store.set_meta(Runtime.CONFIGURED + "node-b", json.dumps({"pve:lab:": entry}))
    with TestClient(build_app(rt)) as client:
        client.get("/api/session")  # the demo signs in by itself
        answer = client.get("/api/integrations")
        assert answer.status_code == 200, answer.text
        found = [i for i in answer.json() if i["source"] == "config"]
    assert any(i["cluster"] == "lab" and i["nodes"] == ["b"] for i in found)
