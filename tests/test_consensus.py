import asyncio
import random

import pytest

from opstend.cluster.consensus import (
    NotLeader,
    RaftConfig,
    RaftNode,
    Role,
    VoteRequest,
    VoteResponse,
)
from opstend.core.store import Store


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class Net:
    """In-memory transport with partitions."""

    def __init__(self):
        self.nodes: dict[str, RaftNode] = {}
        self.cut: set[frozenset[str]] = set()
        self.down: set[str] = set()
        self.sender = None

    def ok(self, a, b):
        return a not in self.down and b not in self.down and frozenset((a, b)) not in self.cut

    def for_node(self, me):
        net = self

        class T:
            async def vote(self, peer, req):
                return await net.nodes[peer].handle_vote(req) if net.ok(me, peer) else None

            async def pre_vote(self, peer, req):
                return await net.nodes[peer].handle_pre_vote(req) if net.ok(me, peer) else None

            async def append(self, peer, req):
                return await net.nodes[peer].handle_append(req) if net.ok(me, peer) else None

            async def snapshot(self, peer, req):
                return await net.nodes[peer].handle_snapshot(req) if net.ok(me, peer) else None

        return T()


def cluster(n=3, snapshot_every=1000):
    clock, net = Clock(), Net()
    ids = [f"n{i}" for i in range(n)]
    stores = {}
    for i, node_id in enumerate(ids):
        stores[node_id] = Store()
        net.nodes[node_id] = RaftNode(
            node_id,
            list(ids),
            net.for_node(node_id),
            stores[node_id],
            config=RaftConfig(snapshot_every=snapshot_every),
            clock=clock,
            rng=random.Random(i),
        )
    return clock, net, stores


async def run(clock, net, seconds, step=0.1):
    for _ in range(int(seconds / step)):
        clock.t += step
        for node_id, node in net.nodes.items():
            if node_id not in net.down:
                await node.tick()


def leaders(net):
    return [n for i, n in net.nodes.items() if n.role == Role.LEADER and i not in net.down]


async def test_single_leader_elected_and_commands_replicate():
    clock, net, stores = cluster()
    await run(clock, net, 5)
    assert len(leaders(net)) == 1
    leader = leaders(net)[0]
    await leader.propose({"op": "put", "kind": "host", "id": "pve1", "data": {"name": "pve1"}})
    await run(clock, net, 1)
    for store in stores.values():
        assert store.get("host", "pve1") == {"name": "pve1"}


async def test_failover_when_leader_dies():
    clock, net, stores = cluster()
    await run(clock, net, 5)
    old = leaders(net)[0]
    await old.propose({"op": "put", "kind": "k", "id": "1", "data": {"v": 1}})
    net.down.add(old.id)
    await run(clock, net, 6)
    new = leaders(net)
    assert len(new) == 1 and new[0].id != old.id and new[0].term > old.term
    await new[0].propose({"op": "put", "kind": "k", "id": "2", "data": {"v": 2}})
    # The old leader returns, steps down and catches up.
    net.down.clear()
    await run(clock, net, 3)
    assert old.role == Role.FOLLOWER
    assert stores[old.id].get("k", "2") == {"v": 2}


async def test_minority_partition_cannot_commit():
    clock, net, _ = cluster(5)
    await run(clock, net, 6)
    leader = leaders(net)[0]
    others = [i for i in net.nodes if i != leader.id]
    # Isolate the leader with one follower: a minority of 2 out of 5.
    buddy = others[0]
    for a in (leader.id, buddy):
        for b in others[1:]:
            net.cut.add(frozenset((a, b)))
    with pytest.raises((TimeoutError, NotLeader)):
        await leader.propose({"op": "put", "kind": "k", "id": "x", "data": {}}, timeout=0.05)
    await run(clock, net, 6)
    majority_leaders = [n for n in leaders(net) if n.id in others[1:]]
    assert len(majority_leaders) == 1
    net.cut.clear()
    await run(clock, net, 4)
    assert len(leaders(net)) == 1
    # The uncommitted write from the old minority leader is gone everywhere.
    assert all(n.machine.get("k", "x") is None for n in net.nodes.values())


async def test_lagging_follower_receives_snapshot():
    clock, net, stores = cluster(3, snapshot_every=5)
    await run(clock, net, 5)
    leader = leaders(net)[0]
    lagger = next(i for i in net.nodes if i != leader.id)
    net.down.add(lagger)
    for i in range(12):
        await leader.propose({"op": "put", "kind": "k", "id": str(i), "data": {"i": i}})
    assert leader.snap_index > 0
    net.down.clear()
    await run(clock, net, 2)
    assert stores[lagger].get("k", "11") == {"i": 11}


async def test_follower_rejects_proposals():
    clock, net, _ = cluster()
    await run(clock, net, 5)
    follower = next(n for n in net.nodes.values() if n.role == Role.FOLLOWER)
    with pytest.raises(NotLeader) as err:
        await follower.propose({"op": "noop"})
    assert err.value.leader == leaders(net)[0].id


async def test_voter_change_one_at_a_time():
    clock, net, _ = cluster(3)
    await run(clock, net, 5)
    leader = leaders(net)[0]
    with pytest.raises(ValueError):
        await leader.change_voters(["n0"])
    remaining = [v for v in leader.voters if v != next(p for p in leader.peers)]
    await leader.change_voters(remaining)
    await run(clock, net, 1)
    assert sorted(leader.voters) == sorted(remaining)


async def test_a_single_voter_leads_at_once_and_grown_clusters_keep_normal_timeouts():
    from opstend.cluster.consensus import RaftConfig

    clock, net = Clock(), Net()
    node = RaftNode("a", ["a"], net.for_node("a"), Store(), clock=clock)
    net.nodes["a"] = node
    await node.tick()
    assert node.role == Role.LEADER, "no election timeout for a single voter"
    assert node.config.election_min >= RaftConfig().heartbeat * 3


async def test_a_lost_majority_is_reported_not_hidden():
    clock, net, _ = cluster()
    await run(clock, net, 5)
    assert all(n.has_quorum for n in net.nodes.values())
    leader = leaders(net)[0]
    net.down.add(next(p for p in leader.peers))
    await run(clock, net, 20)
    assert leader.has_quorum, "two of three are enough"
    net.down |= set(leader.peers)
    await run(clock, net, 20)
    assert not leader.has_quorum and not leader.status()["quorum"]
    net.down.clear()
    await run(clock, net, 8)
    assert all(n.has_quorum for n in net.nodes.values())


# --- histories: what keeps a given-up voter from taking the cluster back ------------------


def recovered(net, stores, me="n0"):
    """What `opstend recovery quorum` does to the one voter that carries on."""
    from opstend.disaster import rebuild

    old = net.nodes[me]
    rebuild._new_history(old.storage, stores[me], me, old.term, old.last_index, old.history)
    node = RaftNode(
        me,
        [me],
        net.for_node(me),
        stores[me],
        storage=old.storage,
        clock=old.clock,
        rng=random.Random(9),
        learners=[i for i in net.nodes if i != me],
    )
    net.nodes[me] = node
    return node


async def three_then_two_lost():
    clock, net, stores = cluster()
    await run(clock, net, 5)
    await leaders(net)[0].propose({"op": "put", "kind": "k", "id": "before", "data": {}})
    await run(clock, net, 1)
    net.down |= {"n1", "n2"}
    survivor = recovered(net, stores)
    await run(clock, net, 2)
    await survivor.propose({"op": "put", "kind": "k", "id": "after", "data": {}})
    return clock, net, stores, survivor


async def test_given_up_voters_that_return_follow_the_recovered_cluster():
    clock, net, stores, survivor = await three_then_two_lost()
    net.down.clear()
    # The worst case: a returning node campaigns twice before the survivor says anything.
    # The first try would teach it the survivor's term, the second would then outbid it.
    for _ in range(2):
        clock.t += 5
        await net.nodes["n1"].tick()
        assert net.nodes["n1"].role != Role.LEADER
    assert survivor.role == Role.LEADER, "not even disturbed"
    seen = set()
    for _ in range(100):  # watch every step: never a second leader, not even for a moment
        await run(clock, net, 0.1)
        seen |= {n.id for n in leaders(net)}
    assert seen == {"n0"}
    for node_id in ("n1", "n2"):
        node = net.nodes[node_id]
        assert node.history == survivor.history and not node.outdated, node_id
        assert node.voters == ["n0"], node_id
        assert stores[node_id].get("k", "after") == {}, node_id
    await survivor.propose({"op": "put", "kind": "k", "id": "later", "data": {}})
    await run(clock, net, 1)
    assert stores["n2"].get("k", "later") == {}


async def test_given_up_voters_that_met_alone_lose_what_they_did_on_their_own():
    """If they cannot reach the survivor, the two are a majority of the old cluster and
    nothing can stop them. Once they reach it, the recovered history wins.
    """
    clock, net, stores, _ = await three_then_two_lost()
    net.down.clear()
    for other in ("n1", "n2"):
        net.cut.add(frozenset(("n0", other)))
    await run(clock, net, 8)
    old = next(n for n in leaders(net) if n.id != "n0")
    await old.propose({"op": "put", "kind": "k", "id": "split", "data": {}})
    net.cut.clear()
    await run(clock, net, 8)
    assert [n.id for n in leaders(net)] == ["n0"]
    for node_id in net.nodes:
        assert stores[node_id].get("k", "after") == {}, node_id
        assert stores[node_id].get("k", "split") is None, node_id


async def test_an_old_voter_that_heard_of_the_recovery_stops_the_others():
    clock, net, _, survivor = await three_then_two_lost()
    # Only n1 comes back and hears of the new history, then the survivor is gone.
    net.down = {"n2"}
    net.cut.add(frozenset(("n0", "n1")))
    request = await _vote_from(net, "n1", survivor)
    assert not request.granted and request.history == survivor.history
    assert net.nodes["n1"].outdated
    net.down = {"n0"}
    net.cut.clear()
    await run(clock, net, 10)
    assert leaders(net) == [], "n1 and n2 would be a majority of the old cluster"
    assert net.nodes["n2"].outdated, "n1 passes on what it heard"


async def _vote_from(net, old_id, survivor):
    """The old node asks the survivor for a vote, and takes in the answer."""
    from opstend.cluster.consensus import VoteRequest

    node = net.nodes[old_id]
    answer = await survivor.handle_vote(
        VoteRequest(node.term + 1, old_id, node.last_index, 1, node.history)
    )
    await node._hear_of(answer.history)
    return answer


async def test_a_voter_takes_a_newer_history_only_from_a_voter():
    from opstend.cluster.consensus import AppendRequest

    clock, net, _ = cluster()
    await run(clock, net, 5)
    follower = next(n for n in net.nodes.values() if n.role == Role.FOLLOWER)
    answer = await follower.handle_append(AppendRequest(99, "stranger", 0, 0, [], 0, history=5))
    assert not answer.success and not follower.outdated and follower.term < 99


def test_messages_stay_readable_between_versions():
    from opstend.cluster.consensus import VoteRequest
    from opstend.cluster.transport import decode, encode

    plain = encode(VoteRequest(3, "a", 10, 2))
    assert "history" not in plain, "an older version would not know the field"
    assert encode(VoteRequest(3, "a", 10, 2, history=7))["history"] == 7
    assert decode(VoteRequest, {**plain, "from_the_future": 1}) == VoteRequest(3, "a", 10, 2)


async def test_a_leader_that_gives_up_its_vote_steps_down_and_another_takes_over():
    clock, net, stores = cluster(3)
    await run(clock, net, 5)
    old = leaders(net)[0]
    old.learners = [old.id]
    await old.change_voters([v for v in old.voters if v != old.id])
    for node in net.nodes.values():
        node.learners = [old.id] if node.id != old.id else []
    await run(clock, net, 8)
    new = leaders(net)
    assert (
        len(new) == 1
        and new[0].id != old.id
        and sorted(new[0].voters) == sorted(i for i in net.nodes if i != old.id)
    )
    assert old.role == Role.FOLLOWER and old.id not in old.voters
    await new[0].propose({"op": "put", "kind": "k", "id": "after", "data": {}})
    await run(clock, net, 2)
    assert stores[old.id].get("k", "after") == {}, "it still hears everything"


# -- slow links ------------------------------------------------------------


def slow_link(net, to: str, seconds: float, calls: list[str]):
    """Make large messages to `to` take `seconds` of real time, from every sender."""
    for node_id, node in net.nodes.items():
        quick = node.transport

        class Slow:
            def __init__(self, inner, sender):
                self.inner, self.sender = inner, sender

            async def pre_vote(self, peer, req):
                return await self.inner.pre_vote(peer, req)

            async def vote(self, peer, req):
                return await self.inner.vote(peer, req)

            async def append(self, peer, req):
                return await self.inner.append(peer, req)

            async def snapshot(self, peer, req):
                if peer == to:
                    calls.append(self.sender)
                    await asyncio.sleep(seconds)
                return await self.inner.snapshot(peer, req)

        node.transport = Slow(quick, node_id)


def put(key: str, value: str) -> dict:
    return {"op": "put", "kind": "k", "id": key, "data": {"v": value}}


async def behind(clock, net):
    """One follower misses so much that only the whole state brings it up to date."""
    await run(clock, net, 5)
    leader = leaders(net)[0]
    away = next(i for i in net.nodes if i != leader.id)
    net.down.add(away)
    for n in range(30):
        await leader.propose(put(f"k{n}", "x" * 200))
    assert leader.snap_index > net.nodes[away].last_index
    return leader, away


async def test_a_large_state_arrives_over_a_slow_link_and_nobody_else_waits_for_it():
    clock, net, stores = cluster(snapshot_every=10)
    for node in net.nodes.values():
        node.config.rpc_timeout = 0.05
        node.config.bulk = 500
        node.config.slowest = 20_000  # bytes per second: plenty of time for this state
    leader, away = await behind(clock, net)
    calls: list[str] = []
    slow_link(net, away, 0.3, calls)  # six times the deadline of a small message
    net.down.clear()
    clock.t += 0.5
    await leader.tick()  # sends the state and does not wait for it
    started = asyncio.get_running_loop().time()
    await leader.propose(put("meanwhile", "y"))
    assert asyncio.get_running_loop().time() - started < 0.2
    for _ in range(4):  # further heartbeats do not send it a second time
        clock.t += 0.5
        await leader.tick()
    await asyncio.sleep(0.4)
    assert calls == [leader.id]
    assert net.nodes[away].snap_index > 0
    for _ in range(3):
        clock.t += 0.5
        await leader.tick()
    assert stores[away].get("k", "meanwhile") == {"v": "y"}
    assert stores[away].dump() == stores[leader.id].dump()


async def test_arriving_data_keeps_a_follower_from_calling_an_election():
    clock, net, _ = cluster()
    await run(clock, net, 5)
    leader = leaders(net)[0]
    follower = next(n for n in net.nodes.values() if n is not leader)
    term = follower.term
    for _ in range(20):  # no heartbeat for ten seconds, but its data keeps coming
        clock.t += 0.5
        follower.receiving(leader.id)
        await follower.tick()
    assert (follower.role, follower.term) == (Role.FOLLOWER, term)
    other = next(n for n in net.nodes.values() if n not in (leader, follower))
    net.down.add(leader.id)
    for _ in range(20):  # data from somebody else does not count
        clock.t += 0.5
        follower.receiving(other.id)
        await follower.tick()
        await other.tick()
    assert follower.term > term


async def test_one_message_carries_a_limited_part_of_the_log():
    clock, net, stores = cluster()
    await run(clock, net, 5)
    leader = leaders(net)[0]
    away = next(i for i, n in net.nodes.items() if n is not leader)
    net.down.add(away)
    for n in range(20):
        await leader.propose(put(f"k{n}", "x" * 1000))
    leader.config.max_batch_bytes = 5000
    entries, size = leader._batch(leader.next_index[away])
    assert 1 <= len(entries) <= 5 and size <= 5000
    leader.config.max_batch_bytes = 10  # one entry always goes, however large
    assert len(leader._batch(leader.next_index[away])[0]) == 1
    leader.config.max_batch_bytes = 5000
    net.down.clear()
    await run(clock, net, 10)
    assert stores[away].dump() == stores[leader.id].dump()


# -- a node that comes back from a copy of its disk (a VM snapshot) -----------------


def copy_of(node: RaftNode, path) -> None:
    """What a snapshot of the node's machine keeps of it: its Raft storage as it is."""
    import sqlite3

    with sqlite3.connect(path) as target:
        node.storage._db.backup(target)


def back_from(net, stores, node_id, path, snapshot_every=1000):
    """The machine went back to the snapshot: the node starts from the copy."""
    from opstend.cluster.consensus import RaftStorage

    old = net.nodes[node_id]
    stores[node_id] = Store()
    net.nodes[node_id] = RaftNode(
        node_id,
        sorted(net.nodes),  # what it started with; its stored log decides
        old.transport,
        stores[node_id],
        storage=RaftStorage(path),
        config=RaftConfig(snapshot_every=snapshot_every),
        clock=old.clock,
        rng=random.Random(99),
        learners=list(old.learners),
    )
    return net.nodes[node_id]


async def lend_vote(clock, net, node_id):
    """Like `cluster.lent_votes`: the node gives up its vote; everyone keeps sending it
    the log."""
    leader = leaders(net)[0]
    await leader.change_voters([v for v in leader.voters if v != node_id])
    for node in net.nodes.values():
        node.learners = [node_id] if node.id != node_id else []
    await run(clock, net, 8)


@pytest.mark.parametrize("snapshot_every", [1000, 5])
async def test_a_controller_that_lent_its_vote_comes_back_from_a_snapshot_and_catches_up(
    tmp_path, snapshot_every
):
    """Taken before the snapshot, the vote cannot be forgotten: the node comes back as
    one without a vote, unsettles nobody and catches up, also from a compacted log."""
    clock, net, stores = cluster(3, snapshot_every=snapshot_every)
    await run(clock, net, 5)
    target = next(i for i in net.nodes if leaders(net)[0].id != i)
    await lend_vote(clock, net, target)
    leader = leaders(net)[0]
    assert target not in leader.voters and target not in net.nodes[target].voters
    await leader.propose(put("job", "running"))
    await run(clock, net, 1)
    copy_of(net.nodes[target], tmp_path / "snapshot.db")
    for n in range(12):  # the update runs; the cluster decides on
        await leader.propose(put(f"after{n}", "x"))
    await leader.propose(put("job", "went back"))
    await run(clock, net, 1)
    term = leader.term
    node = back_from(net, stores, target, tmp_path / "snapshot.db", snapshot_every)
    assert stores[target].get("k", "job") in ({"v": "running"}, None)
    await run(clock, net, 10)
    assert leaders(net) == [leader] and leader.term == term, "it unsettled nobody"
    assert node.role == Role.FOLLOWER and target not in node.voters
    assert stores[target].get("k", "job") == {"v": "went back"}
    assert stores[target].get("k", "after11") == {"v": "x"}
    # It gets its vote back afterwards, like any node.
    await leader.change_voters(sorted([*leader.voters, target]))
    await run(clock, net, 2)
    assert target in node.voters and target in leader.voters


async def test_a_copy_older_than_the_loan_never_leads_and_loses_nothing(tmp_path):
    """OpsTend takes the snapshot only once the node's copy of the log says it lent its
    vote (`HostUpdates._ready_for_snapshot`). Even a copy from before that is not
    counted: it may try to stand, but it is asked about first, so it never leads, moves
    no term, and nothing decided is lost."""
    clock, net, stores = cluster(3)
    await run(clock, net, 5)
    target = next(i for i in net.nodes if leaders(net)[0].id != i)
    copy_of(net.nodes[target], tmp_path / "voter.db")  # it still voted in this copy
    await lend_vote(clock, net, target)
    leader = leaders(net)[0]
    term = leader.term
    node = back_from(net, stores, target, tmp_path / "voter.db")
    assert target in node.voters, "its own copy says it votes"
    others = [i for i in net.nodes if i != target]
    for other in others:  # nobody reaches it, so it calls elections
        net.cut.add(frozenset((target, other)))
    await run(clock, net, 10)
    assert node.term == term, "nobody would vote for it, so it does not count up"
    for other in others:
        assert net.nodes[other].term == term, "its elections moved no voter's term"
    await leader.propose(put("decided", "while it was away"))
    net.cut.clear()
    seen = set()
    for _ in range(100):
        await run(clock, net, 0.2)
        seen |= {n.id for n in leaders(net)}
    assert target not in seen
    now = leaders(net)
    assert len(now) == 1 and now[0].id != target
    assert target not in node.voters and node.role == Role.FOLLOWER
    assert stores[target].get("k", "decided") == {"v": "while it was away"}
    # The leader stops. One of two voters is left, which is no majority: nobody leads,
    # and the copy is not made one to fill the gap.
    net.down.add(now[0].id)
    await run(clock, net, 10)
    assert leaders(net) == [] and node.role == Role.FOLLOWER


async def test_a_voter_that_lends_its_vote_learns_it_at_once_and_calls_no_election():
    """Seen in the lab: each loan made the cluster elect several times. The leader
    stopped sending the log to the node the moment it took its vote, until the node
    list named it a learner again; the node never heard that it no longer votes, called
    an election, and its higher term made the leader step down."""
    clock, net, _ = cluster(4)
    await run(clock, net, 5)
    leader = leaders(net)[0]
    term = leader.term
    lender = next(n for n in net.nodes if n != leader.id and n in leader.voters)
    for node in net.nodes.values():
        node.learners = []  # the node list is refreshed only now and then
    await leader.change_voters([v for v in leader.voters if v != lender])
    await run(clock, net, 10)
    for node in net.nodes.values():
        node.learners = [lender] if node.id != lender else []  # the node list caught up
    await run(clock, net, 10)
    assert leaders(net) == [leader] and leader.term == term
    assert lender not in net.nodes[lender].voters, "it heard of it"


async def test_a_slow_member_does_not_delay_the_heartbeats_of_the_others():
    """Seen in the lab: a small machine that answered late held up every round of the
    leader, the voters heard nothing for two seconds and elected another leader."""
    clock, net, _ = cluster(4)
    await run(clock, net, 5)
    leader = leaders(net)[0]
    slow = next(n for n in net.nodes if n != leader.id)
    quick = leader.transport

    class Late:
        async def pre_vote(self, peer, req):
            return await quick.pre_vote(peer, req)

        async def vote(self, peer, req):
            return await quick.vote(peer, req)

        async def snapshot(self, peer, req):
            return await quick.snapshot(peer, req)

        async def append(self, peer, req):
            if peer == slow:
                await asyncio.sleep(0.9)  # within the time a small message may take
            return await quick.append(peer, req)

    leader.transport = Late()
    others = [n for n in net.nodes.values() if n.id not in (leader.id, slow)]
    loop = asyncio.get_running_loop()
    for _ in range(3):
        clock.t += 1.0
        heard = [n._led_at for n in others]
        started = loop.time()
        await leader.tick()
        # A round waits a heartbeat long at most: then the next one is due anyway.
        waited = loop.time() - started
        assert waited < leader.config.heartbeat + 0.1, "the round waited for the slow member"
        assert all(n._led_at > h for n, h in zip(others, heard, strict=True))
    await asyncio.sleep(1.0)
    clock.t += 1.0
    await leader.tick()
    await asyncio.sleep(1.0)
    assert net.nodes[slow].last_index == leader.last_index, "it still gets the log"
    leader.close()


def wired(net):
    """Messages travel as the cluster's transport sends them: encoded, as JSON bytes."""
    import json

    from opstend.cluster import wire
    from opstend.cluster.consensus import AppendResponse, SnapshotRequest, VoteRequest
    from opstend.cluster.transport import decode, decode_append, encode

    def through(obj):
        return json.loads(wire.dumps(encode(obj)))

    for node_id, node in net.nodes.items():

        class Wired:
            def __init__(self, me):
                self.me = me

            async def pre_vote(self, peer, req):
                if not net.ok(self.me, peer):
                    return None
                return await net.nodes[peer].handle_pre_vote(decode(VoteRequest, through(req)))

            async def vote(self, peer, req):
                if not net.ok(self.me, peer):
                    return None
                return await net.nodes[peer].handle_vote(decode(VoteRequest, through(req)))

            async def append(self, peer, req):
                if not net.ok(self.me, peer):
                    return None
                answer = await net.nodes[peer].handle_append(decode_append(through(req)))
                return decode(AppendResponse, through(answer))

            async def snapshot(self, peer, req):
                if not net.ok(self.me, peer):
                    return None
                answer = await net.nodes[peer].handle_snapshot(
                    decode(SnapshotRequest, through(req))
                )
                return decode(AppendResponse, through(answer))

        node.transport = Wired(node_id)


async def test_a_translated_text_reaches_every_follower():
    """Seen in the lab: the leader wrote an application's state with a translated message;
    from then on no message reached any follower, until one of them called an election."""
    from opstend.i18n import tr

    clock, net, stores = cluster(3)
    wired(net)
    await run(clock, net, 5)
    leader = leaders(net)[0]
    term = leader.term
    said = tr("Stopped while its machine is updated; it starts again after the check.")
    await leader.propose({"op": "put", "kind": "k", "id": "app", "data": {"message": said}})
    await leader.propose(put("after", "x"))
    await run(clock, net, 5)
    for store in stores.values():
        assert store.get("k", "app") == {"message": str(said)}
        assert store.get("k", "after") == {"v": "x"}
    assert leaders(net) == [leader] and leader.term == term


async def test_a_command_that_cannot_be_sent_is_refused_and_never_enters_the_log():
    from datetime import UTC, datetime

    from opstend.cluster.wire import Unsendable

    clock, net, stores = cluster(3)
    wired(net)
    await run(clock, net, 5)
    leader = leaders(net)[0]
    term, last = leader.term, leader.last_index
    for bad, where in (
        ({"at": datetime.now(UTC)}, "data.at"),
        ({"n": float("nan")}, "data.n"),
        ({"t": "\udcff"}, "data.t"),
        ({"s": {1, 2}}, "data.s"),
    ):
        with pytest.raises(Unsendable) as refused:
            await leader.propose({"op": "put", "kind": "k", "id": "bad", "data": bad})
        assert refused.value.where == where
    assert leader.last_index == last
    await leader.propose(put("after", "x"))
    await run(clock, net, 5)
    assert all(s.get("k", "after") == {"v": "x"} for s in stores.values())
    assert leaders(net) == [leader] and leader.term == term


async def test_why_a_follower_gets_nothing_is_logged_once_per_cause(caplog):
    clock, net, _ = cluster(3)
    await run(clock, net, 5)
    leader = leaders(net)[0]
    broken = next(n for n in net.nodes if n != leader.id)
    quick = leader.transport
    failing = {"on": True}

    class Broken:
        async def pre_vote(self, peer, req):
            return await quick.pre_vote(peer, req)

        async def vote(self, peer, req):
            return await quick.vote(peer, req)

        async def snapshot(self, peer, req):
            return await quick.snapshot(peer, req)

        async def append(self, peer, req):
            if peer == broken and failing["on"]:
                raise TypeError("cannot send this")
            return await quick.append(peer, req)

    leader.transport = Broken()
    with caplog.at_level("INFO", logger="opstend.cluster.consensus"):
        for _ in range(10):
            clock.t += 0.5
            await leader.tick()
        failing["on"] = False
        for _ in range(3):
            clock.t += 0.5
            await leader.tick()
    said = [r.getMessage() for r in caplog.records]
    assert said.count(f"a message to {broken} did not arrive: TypeError: cannot send this") == 1
    assert said.count(f"{broken} answers again") == 1


# -- half votes (see cluster.quorum) --------------------------------------------------


async def two_with_a_half_vote():
    """Two voters: n0 joined first and has a full vote, n1 joined later and has half."""
    clock, net, stores = cluster(1)
    leader = net.nodes["n0"]
    await run(clock, net, 1)
    stores["n1"] = Store()
    net.nodes["n1"] = RaftNode(
        "n1", ["n0"], net.for_node("n1"), stores["n1"], clock=clock, rng=random.Random(9)
    )
    await leader.change_voters(["n0", "n1"], weak="n1")
    await run(clock, net, 1)
    assert net.nodes["n1"].votes.weak == "n1"
    return clock, net, stores


async def test_two_voters_the_older_keeps_working_when_the_newer_is_gone():
    clock, net, stores = await two_with_a_half_vote()
    net.down.add("n1")
    await run(clock, net, 15)
    older = net.nodes["n0"]
    assert older.role == Role.LEADER and older.has_quorum
    await older.propose({"op": "put", "kind": "k", "id": "alone", "data": {}})
    net.down.clear()
    await run(clock, net, 6)
    assert stores["n1"].get("k", "alone") == {}
    assert leaders(net) == [older]  # the newer one cannot win: its log is behind


async def test_two_voters_the_newer_never_decides_alone():
    clock, net, _ = await two_with_a_half_vote()
    net.down.add("n0")
    await run(clock, net, 20)
    newer = net.nodes["n1"]
    assert newer.role != Role.LEADER and not newer.has_quorum
    with pytest.raises(NotLeader):
        await newer.propose({"op": "put", "kind": "k", "id": "x", "data": {}})


async def test_a_newer_voter_that_leads_stops_deciding_when_the_older_is_cut_off():
    clock, net, stores = await two_with_a_half_vote()
    older, newer = net.nodes["n0"], net.nodes["n1"]
    # The newer one may lead, with the older one's vote.
    older.role, older.leader_id = Role.FOLLOWER, None
    await newer._elect()
    assert newer.role == Role.LEADER
    net.cut.add(frozenset(("n0", "n1")))
    with pytest.raises((TimeoutError, NotLeader)):
        await newer.propose({"op": "put", "kind": "k", "id": "lost", "data": {}}, timeout=0.05)
    await run(clock, net, 15)
    # The older one decides alone in a later term; the newer one decides nothing alone.
    assert older.role == Role.LEADER and older.term > newer.term
    await older.propose({"op": "put", "kind": "k", "id": "kept", "data": {}})
    net.cut.clear()
    await run(clock, net, 3)
    assert leaders(net) == [older]
    for store in stores.values():
        assert store.get("k", "kept") == {} and store.get("k", "lost") is None


async def test_an_unsafe_change_of_the_half_vote_is_refused():
    _, net, _ = await two_with_a_half_vote()
    leader = net.nodes["n0"]
    with pytest.raises(ValueError, match="two groups"):
        await leader.change_voters(["n1"])  # the full voter would leave a half vote alone
    with pytest.raises(ValueError, match="two groups"):
        await leader.change_voters(["n0", "n1"], weak="n0")  # the half vote moves directly


async def test_a_half_vote_survives_a_restart_and_a_snapshot(tmp_path):
    from opstend.cluster.consensus import RaftStorage

    _, net, _ = await two_with_a_half_vote()
    leader = net.nodes["n0"]
    for i in range(3):
        await leader.propose({"op": "put", "kind": "k", "id": str(i), "data": {}})
    leader._compact()
    again = RaftNode("n0", ["n0"], net.for_node("n0"), Store(), storage=leader.storage)
    assert again.votes == leader.votes
    disk = RaftStorage(tmp_path / "raft.db")
    fresh = RaftNode("n2", [], net.for_node("n2"), Store(), storage=disk)
    from opstend.cluster.consensus import SnapshotRequest

    await fresh.handle_snapshot(
        SnapshotRequest(
            leader.term,
            "n0",
            leader.last_applied,
            leader.term,
            ["n0", "n1"],
            leader.machine.dump(),
            0,
            "n1",
        )
    )
    assert fresh.votes.weak == "n1"
    assert RaftNode("n2", [], net.for_node("n2"), Store(), storage=disk).votes.weak == "n1"


async def test_no_two_leaders_and_no_lost_decision_while_voters_and_half_votes_change():
    """A random walk of failures, cut links, writes and changes of voters (with half
    votes) never elects two leaders for one term and never changes a decided entry."""
    from opstend.cluster.quorum import Votes, next_step

    for seed in range(6):
        rng = random.Random(seed)
        clock, net, stores = cluster(1)
        await run(clock, net, 1)
        for i in range(1, 5):
            node_id = f"n{i}"
            stores[node_id] = Store()
            net.nodes[node_id] = RaftNode(
                node_id, ["n0"], net.for_node(node_id), stores[node_id], clock=clock,
                rng=random.Random(seed * 10 + i),
            )  # fmt: skip
        ids = sorted(net.nodes)
        led: dict[int, str] = {}
        decided: dict[int, tuple[int, dict]] = {}
        tasks = []
        want = ["n0"]
        for step in range(400):
            roll = rng.random()
            if roll < 0.04:
                net.down = set(rng.sample(ids, rng.randint(0, 2)))
            elif roll < 0.08:
                net.cut = {frozenset(rng.sample(ids, 2)) for _ in range(rng.randint(0, 3))}
            elif roll < 0.10:
                want = sorted(rng.sample(ids, rng.randint(1, 4)))
            for leader in leaders(net):
                if rng.random() < 0.3:
                    command = {"op": "put", "kind": "k", "id": str(step), "data": {}}
                    tasks.append(asyncio.ensure_future(leader.propose(command, timeout=0.2)))
                if leader.may_change_voters:
                    nxt = next_step(leader.votes, want, may_add=ids, keep_last=leader.id,
                                    newest=max, weighted=lambda vs: True)  # fmt: skip
                    if nxt is not None:
                        change = leader.change_voters(list(nxt.voters), nxt.weak)
                        tasks.append(asyncio.ensure_future(change))
            await run(clock, net, 0.2, step=0.1)
            await asyncio.sleep(0)
            for node in net.nodes.values():
                if node.role == Role.LEADER:
                    assert led.setdefault(node.term, node.id) == node.id, (seed, node.term)
                for index in range(node.snap_index + 1, node.commit_index + 1):
                    entry = node.log[index - node.snap_index - 1]
                    seen = (entry.term, entry.command)
                    assert decided.setdefault(index, seen) == seen, (seed, index)
                assert isinstance(node.votes, Votes)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


# -- a node that does not hear the leader leaves it alone -----------------------------


def one_way_deaf(net, node_id: str):
    """Messages to `node_id` are lost, its own arrive (#977: it moved to another address)."""

    for sender, node in net.nodes.items():
        if sender == node_id:
            continue
        inner = node.transport

        class Lost:
            def __init__(self, inner):
                self.inner = inner

            def __getattr__(self, kind):
                async def send(peer, req):
                    if peer == node_id:
                        return None
                    return await getattr(self.inner, kind)(peer, req)

                return send

        node.transport = Lost(inner)


async def test_a_node_that_cannot_be_reached_does_not_disturb_the_leader():
    clock, net, _ = cluster(3)
    await run(clock, net, 5)
    leader = leaders(net)[0]
    term = leader.term
    moved = next(n for n in net.nodes if n != leader.id)
    one_way_deaf(net, moved)
    await run(clock, net, 60)
    assert leaders(net) == [leader] and leader.term == term
    assert net.nodes[moved].term == term, "it does not count its terms up either"


async def test_a_node_back_from_a_split_does_not_cost_an_election():
    clock, net, _ = cluster(3)
    await run(clock, net, 5)
    leader = leaders(net)[0]
    term = leader.term
    away = next(n for n in net.nodes if n != leader.id)
    for other in net.nodes:
        if other != away:
            net.cut.add(frozenset((away, other)))
    await run(clock, net, 30)
    net.cut.clear()
    await run(clock, net, 5)
    assert leaders(net) == [leader] and leader.term == term


async def test_a_candidate_of_an_earlier_version_leaves_a_heard_leader_alone():
    clock, net, _ = cluster(3)
    await run(clock, net, 5)
    leader = leaders(net)[0]
    term = leader.term
    old, other = [n for n in net.nodes.values() if n is not leader]
    request = VoteRequest(term + 5, old.id, leader.last_index, leader.term_at(leader.last_index))
    for voter in (leader, other):
        assert not (await voter.handle_vote(request)).granted
        assert voter.term == term


async def test_a_leader_without_a_majority_does_not_keep_the_others_from_electing():
    """It still reaches one voter, but it cannot decide anything: that one must be free
    to make up a majority elsewhere."""
    clock, net, _ = cluster(5)
    await run(clock, net, 5)
    leader = leaders(net)[0]
    others = [n for n in net.nodes if n != leader.id]
    kept, gone = others[0], others[3]
    net.down.add(gone)
    for other in others[1:3]:
        net.cut.add(frozenset((leader.id, other)))
    await run(clock, net, 30)
    assert [n.id for n in leaders(net) if n.id != leader.id], "the three elect one"
    assert kept in others


async def test_a_voter_that_does_not_know_the_question_is_not_in_the_way():
    """An update in progress: the others are of an earlier version."""
    clock, net, _ = cluster(3)
    await run(clock, net, 5)
    leader = leaders(net)[0]
    new = next(n for n in net.nodes.values() if n is not leader)
    inner = new.transport

    class AsOld:
        def __getattr__(self, kind):
            return getattr(inner, kind)

        async def pre_vote(self, peer, req):
            return VoteResponse(req.term - 1, True, req.history)  # what a 404 counts as

    new.transport = AsOld()
    net.down.add(leader.id)
    other = next(n for n in net.nodes.values() if n not in (leader, new))
    other._deadline = clock.t + 1000  # only the new one stands
    await run(clock, net, 10)
    assert new.role == Role.LEADER
