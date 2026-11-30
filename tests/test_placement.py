from opstend.cluster.placement import Planner, voter_count
from opstend.core.models import Node, NodeState, Resources


def node(i, site="home", cpu=4, mem=8192, state=NodeState.HEALTHY, **labels):
    return Node(
        id=f"n{i}",
        name=f"n{i}",
        address=f"10.0.0.{i}",
        site=site,
        state=state,
        capacity=Resources(cpu_cores=cpu, memory_mb=mem),
        labels=labels,
    )


def test_voter_counts_are_odd():
    assert [voter_count(n) for n in (1, 2, 3, 4, 5, 9)] == [1, 1, 3, 3, 5, 5]


def test_roles_are_spread_not_everywhere():
    nodes = [node(i) for i in range(5)]
    p = Planner().plan(nodes)
    assert len(p.assignments["controller"]) == 5
    assert len(p.assignments["web"]) == 2
    assert len(set(p.assignments["web"])) == 2
    assert len(p.assignments["scanner"]) == 1
    # Not every node runs every role.
    assert any(len(p.roles_on(n.id)) < len(p.assignments) for n in nodes)


def test_gpu_preference_and_capacity_limits():
    nodes = [node(1), node(2, mem=32768, gpu="yes"), node(3, mem=1024, cpu=1)]
    p = Planner().plan(nodes)
    assert p.assignments["zorec"] == ["n2"]
    assert "n3" not in p.assignments["scanner"]


def test_failed_node_roles_move_and_others_stay():
    nodes = [node(i) for i in range(3)]
    first = Planner().plan(nodes)
    victim = first.assignments["scanner"][0]
    nodes = [n if n.id != victim else node(int(victim[1:]), state=NodeState.DOWN) for n in nodes]
    second = Planner().plan(nodes, first.assignments)
    assert victim not in second.assignments["scanner"]
    assert any(m[0] == "scanner" and m[1] == victim for m in second.moves)
    unchanged = [r for r in ("backup", "zorec") if victim not in first.assignments[r]]
    for role in unchanged:
        assert second.assignments[role] == first.assignments[role]


def test_per_site_roles_and_site_spread():
    nodes = [node(1, site="a"), node(2, site="a"), node(3, site="b")]
    p = Planner().plan(nodes)
    sites = {n.id: n.site for n in nodes}
    assert {sites[i] for i in p.assignments["collector"]} == {"a", "b"}
    assert {sites[i] for i in p.assignments["web"]} == {"a", "b"}


def test_unplaced_role_is_reported():
    p = Planner().plan([node(1, cpu=0.2, mem=200)])
    assert "zorec" in p.unplaced


def test_a_failure_never_shrinks_the_voter_set():
    """Regression (found in the lab): one dead node made 3 voters collapse to 1."""
    from opstend.cluster.placement import Planner
    from opstend.core.models import Node, NodeState, Resources, Usage

    def node(i, state=NodeState.HEALTHY):
        return Node(
            id=i,
            name=i,
            address=i,
            state=state,
            capacity=Resources(cpu_cores=4, memory_mb=8000),
            usage=Usage(),
        )

    current = {"controller": ["a", "b", "c"]}
    plan = Planner().plan([node("a", NodeState.DOWN), node("b"), node("c")], current)
    assert sorted(plan.assignments["controller"]) == ["a", "b", "c"]
    plan = Planner().plan([node("a", NodeState.DOWN), node("b"), node("c"), node("d")], current)
    assert sorted(plan.assignments["controller"]) == ["b", "c", "d"], (
        "a healthy node replaces the dead voter"
    )


def test_vpn_watchdog_resets_only_quiet_peers():
    from opstend.vpn.system import Watchdog

    dog = Watchdog(quiet=45)
    peers = [{"public_key": "a", "received": 10}, {"public_key": "b", "received": 10}]
    assert dog.stale(peers, 0) == []
    assert (
        dog.stale([{"public_key": "a", "received": 99}, {"public_key": "b", "received": 10}], 30)
        == []
    )
    assert dog.stale(
        [{"public_key": "a", "received": 120}, {"public_key": "b", "received": 10}], 50
    ) == ["b"]
    assert (
        dog.stale([{"public_key": "a", "received": 140}, {"public_key": "b", "received": 10}], 60)
        == []
    )


def test_the_leader_keeps_its_vote_unless_it_may_not_have_one():
    """Regression (found by CI): with one voter left to choose, free memory at that moment
    could take the vote from the leading node, which then handed over for no reason.
    """
    from opstend.cluster.placement import Planner
    from opstend.core.models import Node, NodeState, Resources, Usage

    def node(name, used, **labels):
        return Node(
            id=name,
            name=name,
            address="x",
            state=NodeState.HEALTHY,
            labels=labels,
            capacity=Resources(cpu_cores=4, memory_mb=8000),
            usage=Usage(memory_mb=used),
        )

    nodes = [node("a", 6000), node("b", 100)]  # b has far more room
    current = {"controller": ["a", "b"]}
    assert Planner().plan(nodes, current, "a").assignments["controller"] == ["a"]
    assert Planner().plan(nodes, current, "b").assignments["controller"] == ["b"]
    excluded = [node("a", 6000, voter="no"), node("b", 100)]
    assert Planner().plan(excluded, current, "a").assignments["controller"] == ["b"]
