"""The Linux router module: what it reads, the rules it writes, the jobs."""

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from opstend.adapters.runner import Result
from opstend.agent import check
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.models import Device, DeviceKind, Host, Platform
from opstend.core.store import Store
from opstend.network import router
from opstend.network.modules import router_for
from opstend.network.router import Block, LinuxRouter
from opstend.runtime import Runtime
from opstend.state import Fleet
from settings_jobs import settled

LINKS = [
    {"ifname": "lo", "link_type": "loopback", "flags": ["LOOPBACK", "UP"]},
    {"ifname": "eth0", "link_type": "ether", "address": "bc:24:11:00:00:01", "flags": ["UP"]},
    {"ifname": "eth1", "link_type": "ether", "address": "bc:24:11:00:00:02", "flags": ["UP"]},
    {"ifname": "eth1.40", "link_type": "ether", "flags": ["UP"],
     "linkinfo": {"info_kind": "vlan", "info_data": {"protocol": "802.1Q", "id": 40}}},
    {"ifname": "eth1.41", "link_type": "ether", "flags": ["UP"],
     "linkinfo": {"info_kind": "vlan", "info_data": {"protocol": "802.1Q", "id": 41}}},
    {"ifname": "podman0", "link_type": "ether", "flags": ["UP"], "linkinfo": {"info_kind": "bridge"}},
]  # fmt: skip


def addr(name, ip, prefix):
    return {"ifname": name, "addr_info": [{"family": "inet", "local": ip, "prefixlen": prefix}]}


ADDRS = [addr("lo", "127.0.0.1", 8), addr("eth0", "10.94.0.40", 24), addr("eth1.40", "10.40.0.1", 24),
         addr("eth1.41", "10.41.0.1", 24), addr("podman0", "10.88.0.1", 16)]  # fmt: skip
LEASES = (
    "1796200000 aa:bb:cc:00:40:10 10.40.0.10 cam-garden 01:aa:bb\n"
    "1796200000 AA:BB:CC:00:41:10 10.41.0.10 * *\n"
)
TABLE = (
    "table inet opstend_router {\n  chain forward {\n"
    '    iifname "eth1.40" oifname "eth1.41" drop comment "opstend:block:eth1.40:eth1.41"\n  }\n}\n'
)


class Machine:
    def __init__(self, table=""):
        self.table = table
        self.applied = []

    async def run(self, argv, check=True, input_data=None, timeout=None, env=None):
        check_ok(argv)
        if argv[:3] == ["ip", "-j", "-d"]:
            return Result(argv, 0, json.dumps(LINKS), "")
        if argv[:2] == ["ip", "-j"]:
            return Result(argv, 0, json.dumps(ADDRS), "")
        if argv[0] == "cat":
            return Result(argv, 0, LEASES, "")
        if argv[0] == "nft":
            return Result(argv, 0 if self.table else 1, self.table, "")
        if argv[-1] == "router-apply":
            state = router.State.model_validate_json(input_data)
            self.applied.append(state)
            self.table = router.nft_rules(state)
            return Result(argv, 0, "ok", "")
        raise AssertionError(argv)


def check_ok(argv):
    """Everything the module asks of a machine passes the root agent's rules."""
    check(argv)


async def test_it_reads_networks_vlans_clients_and_its_own_rules():
    snap = await LinuxRouter("linux:gw", "gw", "10.94.0.40", Machine(TABLE)).snapshot()
    nets = {n.name: n for n in snap.networks}
    assert set(nets) == {"eth0", "eth1.40", "eth1.41"}  # no loopback, containers, VPN
    assert nets["eth1.40"].vlan == 40 and nets["eth1.40"].subnet == "10.40.0.0/24"
    assert nets["eth1.40"].gateway == "10.40.0.1" and nets["eth1.40"].source == "linux-router"
    (device,) = snap.devices
    assert device.kind == "gateway" and [p.name for p in device.ports] == ["eth0", "eth1"]
    clients = {c.ip: c for c in snap.clients}
    assert clients["10.40.0.10"].name == "cam-garden" and clients["10.40.0.10"].vlan == 40
    assert clients["10.41.0.10"].mac == "aa:bb:cc:00:41:10" and clients["10.41.0.10"].name is None
    (rule,) = snap.firewall
    assert rule.action == "drop" and rule.src.endswith(":eth1.40") and rule.dst.endswith(":eth1.41")


async def test_blocking_and_allowing_again_keep_every_other_rule():
    machine = Machine(TABLE)
    gw = LinuxRouter("linux:gw", "gw", "10.94.0.40", machine)
    before = await gw.block("eth1.41", "eth1.40")
    assert [(b.source, b.target) for b in before] == [("eth1.40", "eth1.41")]
    assert {(b.source, b.target) for b in await gw._blocks()} == {
        ("eth1.40", "eth1.41"), ("eth1.41", "eth1.40")
    }  # fmt: skip
    await gw.unblock("eth1.40", "eth1.41")
    assert [(b.source, b.target) for b in await gw._blocks()] == [("eth1.41", "eth1.40")]


def test_the_rules_replace_the_table_in_one_step_and_only_take_interface_names():
    text = router.nft_rules(router.State(blocks=[Block(source="eth1.40", target="eth1.41")]))
    assert text.splitlines()[:3] == [
        "table inet opstend_router", "delete table inet opstend_router", "table inet opstend_router {"
    ]  # fmt: skip
    assert 'iifname "eth1.40" oifname "eth1.41" drop' in text
    # Answers to connections from the other side pass, before any block.
    assert text.index("ct state established,related accept") < text.index("drop")
    for bad in ('eth0"; flush ruleset; "', "x" * 16, "../eth0", ""):
        with pytest.raises(ValueError):
            Block(source=bad, target="eth0")


def test_a_person_turns_a_router_on_and_blocks_and_allows_through_jobs():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        host = next(h for h in rt.store.list("host") if h["platform"] == "linux")
        rt.machines = {host["id"]: object()}  # managed
        on = client.put("/api/network/modules/router", json={"host_id": host["id"]})
        assert settled(client, on).status_code == 200, on.text
        listed = client.get("/api/network/modules").json()
        assert any(m["kind"] == "linux-router" for m in listed)
        for name, vlan in (("eth1.40", 40), ("eth1.41", 41)):
            nid = f"router:{host['id']}:{name}"
            rt.store.put("network", nid, {"id": nid, "name": name, "vlan": vlan,
                                          "subnet": f"10.{vlan}.0.0/24", "source": "linux-router"})  # fmt: skip
        job = client.post("/api/network/blocks", json={
            "source": f"router:{host['id']}:eth1.40", "target": f"router:{host['id']}:eth1.41"})  # fmt: skip
        assert job.status_code == 200, job.text
        assert job.json()["steps"][0]["action"] == "router.block"
        assert "eth1.40" in job.json()["title"]
        # Networks a router does not report cannot be blocked from here yet.
        unifi = next(n for n in rt.store.list("network") if n.get("source", "unifi") == "unifi")
        bad = client.post(
            "/api/network/blocks", json={"source": unifi["id"], "target": unifi["id"]}
        )
        assert bad.status_code == 422


def test_the_agent_lets_the_router_be_read_and_changed_only_this_way():
    check(["cat", "/var/lib/misc/dnsmasq.leases"])
    check(["nft", "list", "table", "inet", "opstend_router"])
    check(["/opt/opstend/current/bin/opstend", "router-apply"])
    for bad in (["cat", "/var/lib/misc/../../etc/shadow"], ["nft", "-f", "-"],
                ["nft", "flush", "ruleset"]):  # fmt: skip
        with pytest.raises(PermissionError):
            check(bad)


async def test_blocking_still_works_after_an_application_was_built_up_again():
    """Every action that builds an application up again used to set the leader's way to
    its routers to nothing: blocking, allowing again and their readback then failed
    until OpsTend was restarted.
    """
    from opstend.actions import LiveBackend
    from opstend.core.store import Store

    store = Store(":memory:")
    store.put("workload", "notes", {"id": "notes", "name": "Notes", "host_id": "linux:gone",
                                    "services": [{"name": "web", "image": "x/notes:1"}]})  # fmt: skip
    backend = LiveBackend(store, {}, {}, {})

    async def write(command):
        store.apply(command)

    machine = Machine(TABLE)
    backend.write = write
    backend.router = lambda host_id: LinuxRouter(host_id, "gw", "10.94.0.40", machine)
    for action in ("workload.deploy", "workload.move", "workload.update"):
        with pytest.raises((RuntimeError, KeyError)):
            await backend.call(action, {"workload": "notes", "host": "linux:gone"})
    p = {"host": "linux:gw", "source": "eth1.41", "target": "eth1.40"}
    result = await backend.call("router.block", p)
    assert await backend.verify("router.block", p, result)
    assert store.get("firewall", "router:linux:gw:eth1.41:eth1.40")
    await backend.undo("router.block", p, result)
    assert [(b.source, b.target) for b in blocks(machine)] == [("eth1.40", "eth1.41")]
    result = await backend.call("router.unblock", {**p, "source": "eth1.40", "target": "eth1.41"})
    assert not blocks(machine) and not store.list("firewall")


def blocks(machine):
    return router.blocks_in(machine.table)


def test_the_map_names_a_managed_gateway_as_opstend_does():
    # #787: the machine reports another name than the one it was added under.
    store = Store()
    host = Host(id="linux:b", name="vps-4711", platform=Platform.LINUX, address="10.0.0.2")
    store.put("host", host.id, host.model_dump(mode="json"))
    store.put("node", "n-b", {"id": "n-b", "name": "branch office", "host_id": host.id})
    device = Device(id="router:linux:b", name="vps-4711", kind=DeviceKind.GATEWAY, mac="aa:bb")
    store.put("device", device.id, device.model_dump(mode="json"))

    fleet = Fleet(store)
    assert [d.name for d in fleet.devices()] == ["branch office"]
    assert fleet.graph.vertices["router:linux:b"].name == "branch office"

    # A switch of the same name is a machine of its own, not that host.
    store.put("device", "sw", {**device.model_dump(mode="json"), "id": "sw", "kind": "switch"})
    assert {d.id: d.name for d in Fleet(store).devices()}["sw"] == "vps-4711"


def test_the_router_in_the_list_of_network_sources_has_the_opstend_name_too():
    # #787: the source is made with the name; the machine's own name is not the one.
    store = Store()
    host = Host(id="linux:b", name="vps-4711", platform=Platform.LINUX, address="10.0.0.2")
    store.put("host", host.id, host.model_dump(mode="json"))
    store.put("node", "n-b", {"id": "n-b", "name": "branch office", "host_id": host.id})
    rt = SimpleNamespace(store=store, machines={host.id: SimpleNamespace(runner=None)})

    assert router_for(rt, host.id).name == "branch office"
