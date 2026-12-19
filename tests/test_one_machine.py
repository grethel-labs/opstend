"""A Proxmox server OpsTend also runs on is ONE machine, though two sources report it:
the agent (a Linux host with Podman containers) and the Proxmox API (a node with VMs and
LXC). People and Zorec see one machine; the Proxmox side rides along; old ids still work."""

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.core import machines
from opstend.core.models import (
    Facts,
    Finding,
    FindingKind,
    Guest,
    GuestKind,
    Health,
    Host,
    Node,
    NodeState,
    Platform,
    Resources,
    Severity,
    Usage,
)
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.state import Fleet

LINUX = "linux:cn-0001"
PVE = "pve:cn-0001:node:cn-0001"


def put(store: Store, kind: str, obj) -> None:
    store.put(kind, obj.id, obj.model_dump(mode="json"))


def seed(store: Store, *, proxmox: bool = True, twin: bool = True) -> None:
    put(
        store,
        "host",
        Host(
            id=LINUX,
            name="cn-0001",
            platform=Platform.LINUX,
            address="10.10.1.3",
            os="Debian GNU/Linux 13",
            health=Health.OK,
            capacity=Resources(cpu_cores=16, memory_mb=65536, disk_gb=100),
            usage=Usage(cpu_pct=5.0),
            facts=Facts(podman="5.4.2", proxmox="9.3.1" if proxmox else ""),
            needs_reboot=True,
        ),
    )
    if twin:
        put(
            store,
            "host",
            Host(
                id=PVE,
                name="cn-0001",
                platform=Platform.PROXMOX,
                address="10.10.1.3",
                version="9.3.1",
                health=Health.WARNING,
                cluster="cn-0001",
                capacity=Resources(cpu_cores=16, memory_mb=65536, disk_gb=3000),
                usage=Usage(disk_gb=900),
            ),
        )
    put(
        store,
        "node",
        Node(
            id="node-cn-0001",
            name="cn-0001",
            address="10.10.1.3",
            state=NodeState.HEALTHY,
            host_id=LINUX,
        ),
    )
    for gid, host, kind in (
        ("linux:cn-0001:podman:web", LINUX, GuestKind.CONTAINER),
        ("pve:cn-0001:9405", PVE, GuestKind.VM),
        ("pve:cn-0001:9450", PVE, GuestKind.LXC),
    ):
        put(
            store,
            "guest",
            Guest(id=gid, host_id=host, kind=kind, native_id=gid.rsplit(":", 1)[1], name=gid[-4:]),
        )
    put(
        store,
        "finding",
        Finding(
            id="f1", target=PVE, kind=FindingKind.CONFIGURATION, severity=Severity.LOW, title="x"
        ),
    )


def test_a_proxmox_node_on_the_same_machine_is_one_host():
    store = Store()
    seed(store)
    f = Fleet(store)
    hosts = f.hosts()
    assert [h.id for h in hosts] == [LINUX]
    h = hosts[0]
    assert h.platform == "linux" and h.aliases == [PVE]
    assert h.proxmox and h.proxmox.cluster == "cn-0001" and h.proxmox.capacity.disk_gb == 3000
    assert h.health == Health.WARNING, "the worse of both"
    assert h.needs_reboot and h.facts and h.facts.podman == "5.4.2", "the agent's facts stay"
    assert h.usage.cpu_pct == 5.0 and h.usage.disk_gb == 900
    assert {g.host_id for g in f.guests()} == {LINUX}
    assert {g.id for g in f.guests() if g.hypervisor == PVE} == {
        "pve:cn-0001:9405",
        "pve:cn-0001:9450",
    }
    assert [x.target for x in f.findings()] == [LINUX]
    assert f.host_id(PVE) == LINUX and f.host_id("linux:other") == "linux:other"
    assert len(store.list("host")) == 2, "both documents stay in the store"


def test_machines_that_are_not_the_same_stay_as_they_are():
    lonely = Store()
    seed(lonely, twin=False)
    assert [h.id for h in Fleet(lonely).hosts()] == [LINUX]
    assert Fleet(lonely).hosts()[0].proxmox is None

    no_pve = Store()
    seed(no_pve, proxmox=False)  # same address, but neither Proxmox facts nor the same name
    host = no_pve.get("host", LINUX)
    host["name"] = "other"
    no_pve.put("host", LINUX, host)
    assert {h.id for h in Fleet(no_pve).hosts()} == {LINUX, PVE}

    same_name = Store()
    seed(same_name, proxmox=False)  # no facts yet, but the same name
    assert [h.id for h in Fleet(same_name).hosts()] == [LINUX]

    elsewhere = Store()
    seed(elsewhere)
    node = elsewhere.get("host", PVE)
    node["address"] = "10.10.1.4"
    elsewhere.put("host", PVE, node)
    assert {h.id for h in Fleet(elsewhere).hosts()} == {LINUX, PVE}, "another address"


def test_pairs_prefers_the_linux_host_that_runs_proxmox():
    a = {"id": "linux:a", "platform": "linux", "address": "1.1.1.1", "name": "x"}
    b = {**a, "id": "linux:b", "facts": {"proxmox": "9.0"}}
    p = {"id": "pve:c:node:x", "platform": "proxmox", "address": "1.1.1.1", "name": "x"}
    assert machines.pairs([a, b, p]) == {"pve:c:node:x": "linux:b"}


def test_the_network_graph_draws_one_machine():
    store = Store()
    seed(store)
    g = Fleet(store).graph
    assert [v.id for v in g.vertices.values() if v.kind == "host"] == [LINUX]
    assert PVE not in g.vertices
    for guest in ("pve:cn-0001:9405", "pve:cn-0001:9450", "linux:cn-0001:podman:web"):
        assert g.vertices[guest].data["host"] == LINUX


@contextmanager
def api() -> Iterator[tuple[TestClient, Runtime]]:
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        c.get("/api/session", headers={"accept-language": "en"})
        for kind in ("host", "guest", "node", "finding"):
            for d in rt.store.list(kind):
                rt.store.delete(kind, d["id"])
        seed(rt.store)
        yield c, rt


def test_the_api_lists_one_machine_and_old_ids_lead_to_it():
    with api() as (c, _):
        listed = c.get("/api/hosts").json()
        assert [h["id"] for h in listed] == [LINUX]
        assert listed[0]["guests"] == 3 and listed[0]["proxmox"]["cluster"] == "cn-0001"
        assert c.get("/api/overview").json()["counts"]["hosts"] == 1
        for wanted in (LINUX, PVE):
            one = c.get(f"/api/hosts/{wanted}").json()
            assert one["host"]["id"] == LINUX
            assert len(one["guests"]) == 3, "containers, the VM and the LXC together"
            assert [x["target"] for x in one["findings"]] == [LINUX]
        guests = {g["id"]: g for g in c.get("/api/guests").json()}
        assert guests["pve:cn-0001:9405"]["platform"] == "proxmox"
        assert "snapshot" in guests["pve:cn-0001:9405"]["capabilities"]
        assert guests["linux:cn-0001:podman:web"]["platform"] == "linux"
        assert c.get("/api/guests/pve:cn-0001:9450").json()["host"]["id"] == LINUX
        assert c.get("/api/proxmox").status_code == 200
