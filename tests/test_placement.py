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


def test_two_nodes_both_vote_when_they_count_half_votes():
    assert [voter_count(n, True) for n in (1, 2, 3, 4, 5)] == [1, 2, 3, 3, 5]
    old, new = node(1), node(2)
    plan = Planner().plan([old, new], {}, "n1")
    assert plan.assignments["controller"] == ["n1"]  # an older version: only one decides
    for n in (old, new):
        n.features = ["half-vote"]
    plan = Planner().plan([old, new], {}, "n1")
    assert sorted(plan.assignments["controller"]) == ["n1", "n2"]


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


# --- a controller lends its vote while its machine is updated (cluster.lent_votes) ---


def test_a_controller_that_lent_its_vote_keeps_its_place_and_another_stands_in():
    nodes = [node(i) for i in range(4)]
    before = Planner().plan(nodes, leader="n0").assignments["controller"]
    spare = next(n.id for n in nodes if n.id not in before)
    other = next(n for n in before if n != "n0")
    # n0 leads and lends its vote; while its machine reboots it is not even healthy.
    nodes[0].state = NodeState.DOWN
    plan = Planner().plan(nodes, {"controller": before}, other, lent={"n0"}, away={"n0"})
    assert sorted(plan.assignments["controller"]) == sorted(before)
    assert plan.stand_ins == [spare]
    # Back and healthy, the loan is over: the same controllers, nobody stands in.
    nodes[0].state = NodeState.HEALTHY
    plan = Planner().plan(nodes, {"controller": before}, other, lent={"n0"}, away=set())
    assert sorted(plan.assignments["controller"]) == sorted(before) and not plan.stand_ins


def test_without_a_node_to_stand_in_the_others_vote_alone():
    nodes = [node(i) for i in range(3)]
    plan = Planner().plan(nodes, leader="n0", lent={"n2"}, away={"n2"})
    assert sorted(plan.assignments["controller"]) == ["n0", "n1", "n2"] and not plan.stand_ins


def test_a_single_controller_hands_its_vote_to_a_stand_in():
    nodes = [node(0), node(1, mem=4096)]
    plan = Planner().plan(nodes, {"controller": ["n0"]}, "n0", lent={"n0"}, away={"n0"})
    assert plan.assignments["controller"] == ["n0"] and plan.stand_ins == ["n1"]
    # The stand-in leads for a while; the place stays with n0 all the same.
    plan = Planner().plan(nodes, {"controller": ["n0"]}, "n1", lent={"n0"}, away={"n0"})
    assert plan.assignments["controller"] == ["n0"]


def test_a_loan_lasts_while_its_job_runs_and_ends_once_the_node_votes_again():
    from opstend.cluster import lent_votes
    from opstend.cluster.placement import Placement
    from opstend.core.store import Store

    store = Store()
    for i in range(4):
        store.put("node", f"n{i}", node(i).model_dump(mode="json"))
    store.put("job", "j1", {"id": "j1", "state": "running"})
    store.put(lent_votes.KIND, "n0", lent_votes.lend("n0", "j1", "linux:a"))
    assert lent_votes.state(store) == ({"n0"}, {"n0"})
    plan = Placement(assignments={"controller": ["n0", "n1", "n2"]}, stand_ins=["n3"])
    assert lent_votes.voters(plan, {"n0"}) == ["n1", "n2", "n3"]
    assert lent_votes.ended(store, ["n1", "n2", "n3"]) == []
    # The job ends however it ended; the node is down after going back: still away.
    store.put("job", "j1", {"id": "j1", "state": "rolled_back"})
    store.put("node", "n0", {**store.get("node", "n0"), "state": "down"})
    assert lent_votes.state(store) == ({"n0"}, {"n0"})
    # Healthy again: it votes, and once it does, the loan is over.
    store.put("node", "n0", {**store.get("node", "n0"), "state": "healthy"})
    assert lent_votes.state(store) == ({"n0"}, set())
    assert lent_votes.voters(plan, set()) == ["n0", "n1", "n2"]
    assert lent_votes.ended(store, ["n1", "n2", "n3"]) == []
    assert lent_votes.ended(store, ["n0", "n1", "n2", "n3"]) == ["n0"]
