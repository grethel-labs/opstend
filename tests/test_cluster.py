import pytest

from opstend import i18n
from opstend.cluster import discovery
from opstend.cluster.enrollment import ClusterCA, EnrollmentError, make_csr, new_key, pairing_code
from opstend.cluster.rollout import (
    Constraints,
    PlanError,
    Rollout,
    RolloutState,
    Runner,
    Target,
    TargetKind,
    plan,
)

# -- enrollment ---------------------------------------------------------------


def test_join_token_enrollment_roundtrip():
    ca = ClusterCA.create("home")
    issued = ca.issue_token()
    key = new_key()
    csr = make_csr(key, "node-2", ["10.0.0.2"])
    fp, secret = ClusterCA.parse_token(issued.token)
    assert ca.fingerprint.startswith(fp)
    cert = ca.enroll_with_token(csr, issued.token, ClusterCA.proof(secret, csr))
    assert ca.verify_node_cert(cert) == "node-2"
    # Tokens work once.
    with pytest.raises(EnrollmentError):
        ca.enroll_with_token(csr, issued.token, ClusterCA.proof(secret, csr))


def test_token_proof_and_cluster_checked():
    ca, other = ClusterCA.create("a"), ClusterCA.create("b")
    issued = ca.issue_token()
    csr = make_csr(new_key(), "n", [])
    with pytest.raises(EnrollmentError):
        ca.enroll_with_token(csr, issued.token, "0" * 64)
    with pytest.raises(EnrollmentError):
        other.enroll_with_token(csr, issued.token, ClusterCA.proof(b"x", csr))
    foreign = other.sign(csr)
    with pytest.raises(EnrollmentError):
        ca.verify_node_cert(foreign)


def test_pairing_code_is_stable_six_digits():
    code = pairing_code("a" * 64, "b" * 64)
    assert len(code) == 6 and code.isdigit()
    assert code == pairing_code("a" * 64, "b" * 64)
    assert code != pairing_code("a" * 64, "c" * 64)


# -- discovery ----------------------------------------------------------------


def test_beacon_parsing_rejects_members_and_garbage():
    payload = discovery.beacon_payload(
        "id1", "pi-4", "a" * 64, "0.2.0", "aarch64", ["10.0.0.9"], None
    )
    cand = discovery.parse_beacon(payload, "10.0.0.9")
    assert cand and cand.kind == "opstend-node" and cand.detail["arch"] == "aarch64"
    member = discovery.beacon_payload("id1", "x", "a" * 64, "0.2.0", "x86_64", [], "cluster")
    assert discovery.parse_beacon(member, "10.0.0.9") is None
    assert discovery.parse_beacon(b"not json", "1.2.3.4") is None
    assert discovery.parse_beacon(b'{"v":1,"kind":"opstend-node","key":"zz"}', "1.2.3.4") is None


def test_scan_targets_only_private():
    assert len(discovery.scan_targets(["192.168.1.0/30"])) == 2
    with pytest.raises(ValueError):
        discovery.scan_targets(["8.8.8.0/24"])
    with pytest.raises(ValueError):
        discovery.scan_targets(["10.0.0.0/8"])


def test_classifiers():
    assert discovery.classify_proxmox((401, {"server": "pve-api-daemon/3.0"}, b""))
    assert not discovery.classify_proxmox((200, {"server": "nginx"}, b""))
    body = b'{"meta":{"rc":"ok","up":true,"server_version":"9.0.114"}}'
    assert discovery.classify_unifi((200, {}, body)) == {"version": "9.0.114"}
    assert discovery.classify_unifi((200, {}, b"<html>")) is None


# -- rollout ------------------------------------------------------------------


def fleet():
    return [
        Target(id="gw", name="gateway", kind=TargetKind.NETWORK_GATEWAY, criticality=3),
        Target(
            id="sw",
            name="core-switch",
            kind=TargetKind.NETWORK_SWITCH,
            depends_on=["gw"],
            criticality=2,
        ),
        Target(
            id="ap1", name="ap-living", kind=TargetKind.NETWORK_AP, depends_on=["sw"], criticality=0
        ),
        Target(
            id="ap2", name="ap-office", kind=TargetKind.NETWORK_AP, depends_on=["sw"], criticality=0
        ),
        Target(id="n1", name="pve-a", kind=TargetKind.PROXMOX, voter=True, depends_on=["sw"]),
        Target(id="n2", name="pve-b", kind=TargetKind.PROXMOX, voter=True, depends_on=["sw"]),
        Target(id="n3", name="nuc-c", kind=TargetKind.LINUX, voter=True, depends_on=["sw"]),
    ]


def test_plan_orders_leaves_first_and_keeps_quorum():
    waves = plan(fleet(), Constraints(voters_total=3, max_parallel=3))
    order = [t for w in waves for t in w.targets]
    assert waves[0].reason.startswith("canary")
    assert order.index("sw") > max(order.index(x) for x in ("ap1", "ap2", "n1", "n2", "n3"))
    assert order[-1] == "gw"
    voters = {"n1", "n2", "n3"}
    for w in waves:
        assert len(voters & set(w.targets)) <= 1
        if "sw" in w.targets or "gw" in w.targets:
            assert len(w.targets) == 1


def test_plan_with_a_half_vote_updates_the_newer_freely_and_the_older_alone():
    """Two controllers: the newer one (half a vote) may go while the older decides; the
    older one goes alone, and the cluster waits for it, as with a single controller."""
    old = Target(id="old", name="old", kind=TargetKind.LINUX, voter=True)
    new = Target(id="new", name="new", kind=TargetKind.LINUX, voter=True)
    app = Target(id="app", name="app", kind=TargetKind.APP, reboot=False)
    waves = plan([old, new, app], Constraints(voters_total=2, half={"new"}, canary=False))
    assert [w.targets for w in waves if "old" in w.targets] == [["old"]]
    assert all(len({"old", "new"} & set(w.targets)) <= 1 for w in waves)
    # Without the half vote both must agree: neither machine may go.
    with pytest.raises(PlanError):
        plan([old, new], Constraints(voters_total=2))
    # With five voters (none with half a vote) two may go at once.
    five = [Target(id=f"v{i}", name=f"v{i}", kind=TargetKind.LINUX, voter=True) for i in range(5)]
    waves = plan(five, Constraints(voters_total=5, canary=False, max_parallel=5))
    assert max(len(w.targets) for w in waves) == 2


def test_plan_detects_cycles_and_quorum_loss():
    with pytest.raises(PlanError) as cycle:
        plan(
            [
                Target(id="a", name="a", kind=TargetKind.LINUX, depends_on=["b"]),
                Target(id="b", name="b", kind=TargetKind.LINUX, depends_on=["a"]),
            ],
            Constraints(),
        )
    assert cycle.value.reason in (
        "The dependencies run in a circle through a.",
        "The dependencies run in a circle through b.",
    )
    with pytest.raises(PlanError) as quorum:
        plan(
            [Target(id="a", name="a", kind=TargetKind.LINUX, voter=True)],
            Constraints(voters_total=2),
        )
    assert quorum.value.reason == (
        "The controllers cannot be updated without losing the majority they need."
    )
    same = Target(id="a", name="a", kind=TargetKind.LINUX)
    with pytest.raises(PlanError) as twice:
        plan([same, same], Constraints())
    assert twice.value.reason == "Two update targets have the same id."


def test_a_plan_error_is_told_in_the_readers_language():
    token = i18n.current.set("de")
    try:
        with pytest.raises(PlanError) as found:
            plan(
                [Target(id="a", name="a", kind=TargetKind.LINUX, voter=True)],
                Constraints(voters_total=2),
            )
    finally:
        i18n.current.reset(token)
    said = "The controllers cannot be updated without losing the majority they need."
    assert found.value.reason == i18n.catalog("de")[said]
    assert i18n.localize(found.value.reason, "fr") == i18n.catalog("fr")[said]


class FakeUpdater:
    def __init__(self, broken=()):
        self.broken = set(broken)
        self.done, self.rolled = [], []

    async def precheck(self, t):
        pass

    async def drain(self, t):
        pass

    async def apply(self, t):
        self.done.append(t.id)

    async def healthy(self, t):
        return t.id not in self.broken

    async def rollback(self, t):
        self.rolled.append(t.id)

    async def restore(self, t):
        pass


async def test_runner_pauses_and_rolls_back_on_failed_gate():
    targets = {t.id: t for t in fleet()}
    waves = plan(list(targets.values()), Constraints(voters_total=3))
    up = FakeUpdater(broken={"n2"})
    runner = Runner(updaters={k: up for k in TargetKind}, health_retries=2)
    result = await runner.run(Rollout(id="r", title="t", waves=waves), targets)
    assert result.state == RolloutState.PAUSED
    assert up.rolled == ["n2"]
    assert "gw" not in up.done


async def test_runner_completes():
    targets = {t.id: t for t in fleet()}
    up = FakeUpdater()
    runner = Runner(updaters={k: up for k in TargetKind})
    result = await runner.run(
        Rollout(id="r", title="t", waves=plan(list(targets.values()), Constraints(voters_total=3))),
        targets,
    )
    assert result.state == RolloutState.DONE and len(up.done) == 7


def test_inventory_replacement_is_scoped_to_hosts():
    from opstend.core.store import Store

    store = Store()
    for doc_id in ("linux:a", "linux:a:podman:x", "linux:ab", "pve:c:n1", "linux:b"):
        store.put("host", doc_id, {"id": doc_id})
    # A node reports only its own machine: other hosts stay, its stale guest goes.
    store.apply(
        {
            "op": "replace",
            "kind": "host",
            "docs": {"linux:a": {"id": "linux:a"}},
            "scope": ["linux:a"],
        }
    )
    assert {d["id"] for d in store.list("host")} == {"linux:a", "linux:ab", "pve:c:n1", "linux:b"}
    # The leader replaces the rest but keeps machines that nodes report themselves.
    store.apply(
        {
            "op": "replace",
            "kind": "host",
            "docs": {"pve:c:n2": {"id": "pve:c:n2"}},
            "keep": ["linux:a", "linux:b"],
        }
    )
    assert {d["id"] for d in store.list("host")} == {"linux:a", "linux:b", "pve:c:n2"}


async def test_machines_reach_node_hosts_through_the_cluster():
    import ssl

    from opstend.adapters.linux import Linux
    from opstend.cluster.remote import ClusterRunner, Machines

    local = {"linux:me": Linux("linux:me", "10.0.0.1")}
    nodes = [
        {"id": "n1", "host_id": "linux:me", "address": "10.0.0.1"},
        {"id": "n2", "host_id": "linux:other", "address": "10.0.0.2"},
        {"id": "n3", "address": "10.0.0.3"},
    ]
    m = Machines(
        local, lambda: nodes, lambda: {"n2": "https://10.0.0.2:47471"}, ssl.create_default_context
    )
    assert set(m) == {"linux:me", "linux:other"}
    assert m["linux:me"] is local["linux:me"]
    runner = m["linux:other"].runner
    assert isinstance(runner, ClusterRunner) and runner._url() == "https://10.0.0.2:47471"
    assert Machines(local, lambda: nodes, dict, None).keys() == {"linux:me"}


def test_a_joined_node_never_restarts_as_its_own_single_voter(tmp_path):
    """Regression: a node crashed right after joining and came back as a one-node cluster."""
    import json as _json

    from opstend.config import Config
    from opstend.runtime import Runtime

    cluster = tmp_path / "cluster"
    cluster.mkdir()
    (cluster / "membership.json").write_text(
        _json.dumps({"voters": ["node-a"], "peers": {"node-a": "https://10.0.0.1:47471"}})
    )
    cfg = Config.model_validate({"data_dir": str(tmp_path), "node": {"id": "node-b", "name": "b"}})
    rt = Runtime(cfg)
    assert rt.raft.voters == ["node-a"]
    assert "node-a" in _json.loads(rt.store.meta("peers"))


async def test_a_node_that_reported_before_the_planner_looked_still_gets_its_roles(monkeypatch):
    """A heartbeat can turn a joining node healthy before the membership round sees it.
    Planning then must still notice the new member.
    """
    from opstend import runtime
    from opstend.config import Config
    from opstend.core.models import Node, NodeState, Resources, Usage
    from opstend.runtime import Runtime

    # The membership round reports this machine; its load must not decide the test.
    free = (Resources(cpu_cores=4, memory_mb=8000), Usage(cpu_pct=5, memory_mb=1000))
    monkeypatch.setattr(runtime, "local_resources", lambda: free)

    rt = Runtime(Config(), demo=True)
    written = []

    async def write(command, patience=10.0):
        written.append(command)
        return rt.store.apply(command)

    rt.write = write
    for node in rt.store.list("node"):
        rt.store.delete("node", node["id"])
    first = Node(id=rt.config.node.id, name="a", address="x", state=NodeState.HEALTHY)
    first.capacity.cpu_cores, first.capacity.memory_mb = 4, 8000
    rt.store.put("node", first.id, first)
    await rt._membership()
    written.clear()
    # Already healthy, as the leader's heartbeat handler leaves a new node.
    for name in ("b", "c"):
        node = Node(id=f"node-{name}", name=name, address="x", state=NodeState.HEALTHY)
        node.capacity.cpu_cores, node.capacity.memory_mb = 4, 8000
        rt.store.put("node", node.id, node)
    await rt._membership()
    plans = [c for c in written if c.get("key") == "placement"]
    assert (
        plans
        and len(__import__("json").loads(plans[-1]["value"])["assignments"]["controller"]) == 3
    )
    written.clear()
    await rt._membership()
    assert not [c for c in written if c.get("key") == "placement"], "nothing changed: no new plan"
    # A change of trust or labels is noticed too.
    changed = rt.store.get("node", "node-c") | {"labels": {"voter": "no"}}
    rt.store.put("node", "node-c", changed)
    await rt._membership()
    assert [c for c in written if c.get("key") == "placement"]


def test_a_busy_machine_still_gets_its_vote():
    """Load changes by the minute and does not cause a new plan: a node that happens to
    be busy when the plan is made must not stay without a vote, or the cluster stays
    without failover.
    """
    from opstend.cluster import placement
    from opstend.core.models import Node, NodeState, Resources, Usage

    nodes = [
        Node(
            id=f"node-{i}",
            name=f"n{i}",
            address="x",
            state=NodeState.HEALTHY,
            capacity=Resources(cpu_cores=4, memory_mb=4000),
            usage=Usage(cpu_pct=100, memory_mb=3900),
        )
        for i in range(3)
    ]
    plan = placement.Planner().plan(nodes, {})
    assert sorted(plan.assignments["controller"]) == ["node-0", "node-1", "node-2"], plan
    # A machine too small for the role at all still does not get it.
    tiny = nodes[2].model_copy(update={"capacity": Resources(cpu_cores=1, memory_mb=128)})
    assert (
        "node-2" not in placement.Planner().plan([*nodes[:2], tiny], {}).assignments["controller"]
    )


def test_opstend_updates_one_voter_at_a_time_and_the_leader_last():
    nodes = [
        Target(id=f"node-{n}", name=n, kind=TargetKind.OPSTEND, voter=n != "ext", reboot=False)
        for n in ("a", "b", "c", "ext")
    ]
    waves = plan(nodes, Constraints(voters_total=3, last="node-a"))
    assert waves[0].targets == ["node-ext"], "a node without a vote goes first"
    assert waves[-1].targets == ["node-a"]
    for w in waves:
        assert sum(t != "node-ext" for t in w.targets) <= 1, "never two voters at once"
    assert [w.index for w in waves] == list(range(len(waves)))
    two = plan(nodes[:2], Constraints(voters_total=2, last="node-b"))
    assert [w.targets for w in two] == [["node-a"], ["node-b"]], "brief, one by one"


async def test_a_fresh_node_says_at_once_that_it_can_update_itself(monkeypatch, tmp_path):
    """Its very first record carries its features: an update asked for right after setup
    must not find it "too old to update itself"."""
    from opstend import runtime
    from opstend.config import Config
    from opstend.core.models import Resources, Usage
    from opstend.runtime import FEATURES, Runtime

    free = (Resources(cpu_cores=4, memory_mb=8000), Usage(cpu_pct=5, memory_mb=1000))
    monkeypatch.setattr(runtime, "local_resources", lambda: free)
    rt = Runtime(Config(data_dir=str(tmp_path)), demo=True)
    rt.demo = False  # the first record is written on real machines only
    monkeypatch.setattr(rt, "own_hosts", lambda: {})

    async def write(command, patience=10.0):
        return rt.store.apply(command)

    rt.write = write
    for node in rt.store.list("node"):
        rt.store.delete("node", node["id"])
    await rt._membership()
    me = rt.store.get("node", rt.config.node.id)
    assert me is not None and set(FEATURES) <= set(me["features"])


async def test_a_new_leader_judges_nodes_only_on_what_it_could_hear(monkeypatch):
    """After the controllers were all away, every report is old when one of them leads
    again. The nodes stay as they were until the new leader could have heard from them;
    otherwise the votes would move to whoever happened to report first.
    """
    from datetime import UTC, datetime, timedelta

    from opstend import runtime
    from opstend.config import Config
    from opstend.core.models import Node, NodeState, Resources, Usage
    from opstend.runtime import Runtime

    free = (Resources(cpu_cores=4, memory_mb=8000), Usage(cpu_pct=5, memory_mb=1000))
    monkeypatch.setattr(runtime, "local_resources", lambda: free)
    rt = Runtime(Config(), demo=True)

    async def write(command, patience=10.0):
        return rt.store.apply(command)

    rt.write = write
    for node in rt.store.list("node"):
        rt.store.delete("node", node["id"])
    long_ago = datetime.now(UTC) - timedelta(minutes=10)
    for name, state in (("a", NodeState.HEALTHY), ("b", NodeState.HEALTHY), ("c", NodeState.DOWN)):
        node_id = rt.config.node.id if name == "a" else f"node-{name}"
        node = Node(id=node_id, name=name, address="x", state=state, last_seen=long_ago)
        node.capacity.cpu_cores, node.capacity.memory_mb = 4, 8000
        rt.store.put("node", node.id, node)

    def state(node_id):
        return rt.store.get("node", node_id)["state"]

    await rt._membership()
    assert state("node-b") == NodeState.HEALTHY, "not judged on silence it could not hear"
    assert state("node-c") == NodeState.DOWN, "a node that was down is not made healthy"
    # Leading for longer than 90 s now, and node-b still said nothing.
    term, since = rt._leading
    rt._leading = (term, since - timedelta(seconds=91))
    await rt._membership()
    assert state("node-b") == NodeState.DOWN
    # A new term starts the wait again.
    rt.store.put("node", "node-b", rt.store.get("node", "node-b") | {"state": "healthy"})
    rt.raft.term += 1
    await rt._membership()
    assert state("node-b") == NodeState.HEALTHY
