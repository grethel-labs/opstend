"""A deleted sealed value leaves the files of the replicated log and the store (#771)."""

import shutil
import sqlite3
from types import SimpleNamespace

from opstend.cluster.consensus import RaftConfig, RaftNode, RaftStorage
from opstend.core import sqlfiles
from opstend.core.store import Store
from test_consensus import cluster, leaders, put, run

SEALED = "sealed-value-that-must-go-7Qz"
DAY = 86400.0


def holds(folder, needle=SEALED):
    """The files under `folder` that still contain `needle`."""
    return sorted(
        p.name for p in folder.rglob("*") if p.is_file() and needle.encode() in p.read_bytes()
    )


def on_disk(net, stores, folder):
    """The nodes of a new cluster keep their log and store in files."""
    for node_id, node in list(net.nodes.items()):
        stores[node_id] = Store(folder / f"{node_id}-state.db")
        net.nodes[node_id] = RaftNode(
            node_id,
            sorted(net.nodes),
            node.transport,
            stores[node_id],
            storage=RaftStorage(folder / f"{node_id}-raft.db"),
            config=RaftConfig(),
            clock=node.clock,
            wall=node.clock,
            rng=node.rng,
        )


async def test_a_deleted_value_is_in_no_file_after_the_daily_compaction(tmp_path):
    clock, net, stores = cluster(3)
    on_disk(net, stores, tmp_path)
    await run(clock, net, 5)
    leader = leaders(net)[0]
    await leader.propose(put("waiting", SEALED))
    await leader.propose({"op": "delete", "kind": "k", "id": "waiting"})
    await run(clock, net, 2)
    assert holds(tmp_path), "the log still carries it"
    absent = next(i for i in net.nodes if i != leader.id)
    net.down.add(absent)
    for _ in range(3):
        clock.t += DAY / 2 + 3600
        await run(clock, net, 5)
    present = [n for n in net.nodes if n != absent]
    for node_id in present:
        assert net.nodes[node_id].snap_index > 0
        assert not [name for name in holds(tmp_path) if name.startswith(node_id)]
    # The node that was away catches up from the snapshot and loses it as well.
    net.down.clear()
    await run(clock, net, 5)
    leader = leaders(net)[0]
    await leader.propose(put("after", "x"))
    await run(clock, net, 5)
    assert stores[absent].get("k", "after") == {"v": "x"}
    clock.t += DAY + 3600
    await run(clock, net, 5)
    assert holds(tmp_path) == []


async def test_a_value_that_went_into_a_snapshot_goes_with_the_next_one(tmp_path):
    clock, net, stores = cluster(1)
    on_disk(net, stores, tmp_path)
    await run(clock, net, 5)
    node = leaders(net)[0]
    await node.propose(put("waiting", SEALED))
    clock.t += DAY + 3600
    await run(clock, net, 120)
    assert node.snap_index >= 2
    await node.propose({"op": "delete", "kind": "k", "id": "waiting"})
    clock.t += DAY + 3600
    await run(clock, net, 120)
    assert holds(tmp_path) == []


def test_the_nodes_do_not_compact_at_the_same_second():
    def after(node_id):
        return RaftNode(node_id, [node_id], SimpleNamespace(), Store()).compact_after

    found = {after(f"n{i}") for i in range(8)}
    assert len(found) == 8 and all(DAY * 0.75 <= s <= DAY for s in found)


def old_file(path):
    """A database written before deleted rows were cleared."""
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("PRAGMA secure_delete=OFF")
    db.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
    for i in range(200):
        db.execute("INSERT INTO kv VALUES(?,?)", (str(i), SEALED * 20))
    db.execute("DELETE FROM kv WHERE k != '0'")
    db.execute("UPDATE kv SET v='x'")
    db.close()


def test_what_was_deleted_before_goes_once_with_room_to_rewrite(tmp_path, monkeypatch):
    path = tmp_path / "raft.db"
    old_file(path)
    storage = RaftStorage(path)
    assert holds(tmp_path)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=10))
    assert not sqlfiles.vacuum_once(storage._db, storage._lock, path)
    assert holds(tmp_path), "no room: left alone, and tried again later"
    monkeypatch.undo()
    assert sqlfiles.vacuum_once(storage._db, storage._lock, path)
    assert holds(tmp_path) == []
    assert not sqlfiles.vacuum_once(storage._db, storage._lock, path), "only once"


def test_a_new_file_needs_no_rewrite(tmp_path):
    store = Store(tmp_path / "state.db")
    assert not sqlfiles.vacuum_once(store._db, store._lock, tmp_path / "state.db")
