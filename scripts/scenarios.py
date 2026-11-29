"""The setups OpsTend has to work in, and what holds in each.

Each scenario is a list of machines. The answers come from the code that decides on a
real cluster (voter planner, trust rules, backup and recovery placement), so the table
in docs/reference/scenarios.md cannot drift from what OpsTend does. The tests in
tests/test_scenarios.py state what must hold.

What this does not cover: real networks, latency, VPN forwarding and hardware. Those
need real machines; docs/reference/scenarios.md says which setups ran on them.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby

from opstend.cluster import placement
from opstend.cluster.peers import restricted
from opstend.core.models import Host, Node, NodeState, Platform, Resources
from opstend.core.store import Store
from opstend.selfmanage import recovery
from opstend.workloads import backup_ops
from opstend.workloads.models import Workload


@dataclass(frozen=True)
class Machine:
    name: str
    site: str  # a physical place or a provider
    external: bool = False  # reaches the others through a VPN or another network
    trust: str = ""  # "" = the default for where it is


@dataclass(frozen=True)
class Scenario:
    key: str
    title_de: str
    title_en: str
    machines: tuple[Machine, ...]
    lab: str = ""  # what ran on real machines


def _m(prefix: str, count: int, site: str, **kw: object) -> tuple[Machine, ...]:
    return tuple(Machine(f"{prefix}{i}", site, **kw) for i in range(1, count + 1))  # type: ignore[arg-type]


VPS = {"external": True}
TRUSTED = {"external": True, "trust": "member"}

SCENARIOS: tuple[Scenario, ...] = (
    Scenario("one-local", "Ein lokaler Rechner als Server", "One local server", _m("home", 1, "home")),
    Scenario("one-vps", "Ein externer vServer", "One rented server", _m("vps", 1, "provider-a")),
    Scenario("two-local", "Zwei lokale Rechner", "Two local machines", _m("home", 2, "home")),
    Scenario(
        "local-cluster", "Lokales Cluster", "Local cluster", _m("home", 3, "home"),
        lab="three virtual machines in one network",
    ),
    Scenario(
        "external-cluster", "Externes Cluster bei einem Anbieter", "Rented cluster at one provider",
        (Machine("vps1", "provider-a"), *_m("vps-b", 2, "provider-a", **TRUSTED)),
    ),
    Scenario(
        "local-plus-external", "Lokales Cluster mit externen Knoten",
        "Local cluster with external nodes", (*_m("home", 3, "home"), *_m("vps", 2, "provider-a", **VPS)),
        lab="three local nodes and one external node behind a simulated router; added once as "
        "fully trusted, it took over a failed controller's vote through the VPN after 40 s",
    ),
    Scenario(
        "multi-provider", "Externes Cluster über mehrere Anbieter", "Rented cluster across providers",
        (
            Machine("a1", "provider-a"),
            Machine("b1", "provider-b", **TRUSTED),
            Machine("c1", "provider-c", **TRUSTED),
        ),
    ),
    Scenario(
        "multi-site", "Cluster über mehrere eigene Standorte", "Cluster across your own sites",
        (
            *_m("home", 2, "home"),
            *_m("office", 2, "office", **TRUSTED),
            Machine("shed1", "shed", **TRUSTED),
        ),
    ),
    Scenario(
        "mixed", "Mehrere Standorte, vertraute und verwaltete Knoten",
        "Several sites, trusted and managed nodes",
        (
            *_m("home", 2, "home"),
            Machine("office1", "office", **TRUSTED),
            Machine("parents1", "parents", **VPS),
            *_m("vps", 2, "provider-a", **VPS),
        ),
    ),
)  # fmt: skip


@dataclass
class Findings:
    voters: list[str]
    managed: list[str]
    lose_any_machine: bool  # the cluster keeps deciding
    lose_any_site: bool | None  # None: there is only one site
    backups_on_another_machine: bool
    backups_elsewhere: bool  # a copy at another site, by OpsTend's own choice
    apps_fail_over: bool  # an application on any trusted machine has somewhere to go


def build(scenario: Scenario) -> tuple[Store, list[Node], list[Host]]:
    store, nodes, hosts = Store(":memory:"), [], []
    for i, m in enumerate(scenario.machines):
        labels = {"external": "yes"} if m.external else {}
        if m.trust:
            labels["trust"] = m.trust
        node = Node(
            id=f"node-{m.name}", name=m.name, address=f"10.0.{i}.1", site=m.site,
            state=NodeState.HEALTHY, labels=labels, host_id=f"linux:{m.name}",
            capacity=Resources(cpu_cores=4, memory_mb=16000, disk_gb=200),
        )  # fmt: skip
        host = Host(
            id=f"linux:{m.name}", name=m.name, platform=Platform.LINUX, address=node.address,
            site=m.site, capacity=node.capacity, tags=["arch=amd64", "podman"],
        )  # fmt: skip
        nodes.append(node)
        hosts.append(host)
        store.put("node", node.id, node)
        store.put("host", host.id, host)
    return store, nodes, hosts


def _survives(voters: list[str], lost: set[str]) -> bool:
    return len([v for v in voters if v not in lost]) > len(voters) // 2


def evaluate(scenario: Scenario) -> Findings:
    store, nodes, hosts = build(scenario)
    voters = sorted(placement.Planner().plan(nodes, {}).assignments.get("controller", []))
    managed = sorted(n.id for n in nodes if restricted(store, voters, n.id))
    by_site = {
        site: {n.id for n in group}
        for site, group in groupby(sorted(nodes, key=lambda n: n.site), key=lambda n: n.site)
    }
    placed, off_site, fail_over = [], [], []
    for node in nodes:
        w = Workload(id="app", name="app", host_id=node.host_id)
        keeper = backup_ops.storage_node(store, w)
        placed.append(keeper is not None and keeper.id != node.id)
        off_site.append(keeper is not None and keeper.site != node.site)
        if node.id not in managed:
            targets = recovery.places(w, hosts, nodes, [w])
            fail_over.append(bool(targets))
    return Findings(
        voters=voters,
        managed=managed,
        lose_any_machine=len(nodes) > 1 and all(_survives(voters, {n.id}) for n in nodes),
        lose_any_site=None if len(by_site) < 2 else all(_survives(voters, s) for s in by_site.values()),
        backups_on_another_machine=all(placed),
        backups_elsewhere=all(off_site),
        # Without a majority nothing is decided, so nothing starts anywhere else either.
        apps_fail_over=bool(fail_over)
        and all(fail_over)
        and all(_survives(voters, {n.id}) for n in nodes),
    )
