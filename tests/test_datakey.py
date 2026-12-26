"""Replacing the data key: nothing may ever become unreadable."""

import json

import pytest

from opstend.cluster import datakey
from opstend.cluster.consensus import Role
from opstend.config import Config
from opstend.core.jobs import Job, Step
from opstend.core.models import Node, NodeState
from opstend.core.store import StaleKey, Store
from opstend.disaster import archive, rebuild
from opstend.runtime import FEATURES, Runtime
from opstend.secrets import WAITING_KINDS, DataKey, MissingKey, Vault


def put(store, vault, secret_id, value):
    doc = vault.seal(secret_id, value, label=secret_id, owner="test")
    store.apply({"op": "put", "kind": "secret", "id": secret_id, "data": doc})


def test_each_secret_names_its_key_and_older_ones_still_open():
    store = Store()
    old, new = DataKey.generate(), DataKey.generate()
    vault = Vault(store, old)
    put(store, vault, "s", "hidden")
    sealed = store.get("secret", "s")["sealed"]
    assert sealed["kid"] == old.id and len(old.id) == 16 and old.id != new.id
    other = Vault(store, new)
    with pytest.raises(MissingKey):
        other.reveal("s")
    other.add(old)
    assert other.reveal("s") == "hidden"
    # From before keys had names: tried with every key.
    doc = store.get("secret", "s")
    del doc["sealed"]["kid"]
    store.put("secret", "s", doc)
    assert other.reveal("s") == "hidden"


def test_the_keys_live_in_files_that_survive_a_restart(tmp_path):
    main = tmp_path / "data.key"
    first, second = DataKey.generate(), DataKey.generate()
    first.save(main)
    vault = Vault(Store(), first, main)
    vault.add(second)
    kept = tmp_path / "keys" / second.id
    assert kept.read_bytes() == second.key and kept.stat().st_mode & 0o777 == 0o600
    vault.use(second.id)
    assert main.read_bytes() == second.key and not kept.exists(), "one file for it"
    assert (tmp_path / "keys" / first.id).read_bytes() == first.key, "still there"
    again = Vault(Store(), DataKey(main.read_bytes()), main)
    assert set(again.ring) == {first.id, second.id}
    again.forget(second.id)
    assert second.id in again.ring, "never the one in data.key"
    again.forget(first.id)
    assert set(again.ring) == {second.id} and not (tmp_path / "keys" / first.id).exists()


def test_after_the_switch_nothing_sealed_with_an_older_key_is_taken():
    store = Store()
    old, new = DataKey.generate(), DataKey.generate()
    early = Vault(store, old)
    put(store, early, "s", "one")
    store.set_meta("datakey", json.dumps({"current": new.id, "next": None}))
    stale = {**store.get("secret", "s"), "id": "t"}
    with pytest.raises(StaleKey):
        store.apply({"op": "put", "kind": "secret", "id": "t", "data": stale})
    assert store.get("secret", "t") is None
    store.apply({"op": "put", "kind": "user", "id": "u", "data": {"id": "u"}})


def test_a_secret_changed_while_all_are_sealed_anew_is_not_overwritten():
    store = Store()
    old, new = DataKey.generate(), DataKey.generate()
    vault = Vault(store, old)
    put(store, vault, "a", "kept")
    put(store, vault, "b", "before")
    put(store, vault, "gone", "x")
    read = {i: store.get("secret", i)["sealed"] for i in ("a", "b", "gone")}
    put(store, vault, "b", "changed meanwhile")
    store.apply({"op": "delete", "kind": "secret", "id": "gone"})
    changes = {
        i: {"from": sealed, "sealed": new.encrypt(vault.open(i, sealed), f"secret:{i}")}
        for i, sealed in read.items()
    }
    meta = json.dumps({"current": new.id, "next": None})
    assert store.apply({"op": "rekey", "secrets": changes, "meta": meta}) == 1
    assert store.get("secret", "gone") is None, "a removed secret stays removed"
    assert store.get("secret", "b")["sealed"]["kid"] == old.id
    both = Vault(store, new)
    both.add(old)
    assert both.reveal("a") == "kept" and both.reveal("b") == "changed meanwhile"


async def demo_runtime():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)

    async def write(command):
        return rt.store.apply(command)

    rt.write = write
    return rt


async def test_replacing_the_key_keeps_every_secret_readable(monkeypatch):
    rt = await demo_runtime()
    for i in range(3):
        put(rt.store, rt.vault, f"s{i}", f"value {i}")
    before = rt.vault.key
    old_seal = rt.store.get("secret", "s0")["sealed"]
    await datakey.start(rt, "anna")
    assert datakey.overview(rt)["rotating"]
    with pytest.raises(RuntimeError, match="already"):
        await datakey.start(rt, "anna")
    assert rt.vault.key.id == before.id, "nothing is sealed with the new one yet"

    # A secret written between reading and switching: it follows afterwards.
    real = rt.write

    async def racing(command):
        if command["op"] == "rekey" and command.get("meta"):
            put(rt.store, rt.vault, "late", "written during the switch")
        return await real(command)

    rt.write = racing
    await datakey.advance(rt)
    rt.write = real
    after = rt.vault.key
    assert after.id != before.id and not datakey.overview(rt)["rotating"]
    assert rt.store.get("secret", "late")["sealed"]["kid"] == before.id
    datakey.tidy(rt)
    assert before.id in rt.vault.ring, "still needed for the late one"
    await datakey.advance(rt)
    datakey.tidy(rt)
    assert set(rt.vault.ring) == {after.id}, "then it goes"
    assert all(d["sealed"]["kid"] == after.id for d in rt.store.list("secret"))
    assert rt.vault.reveal("late") == "written during the switch"
    assert [rt.vault.reveal(f"s{i}") for i in range(3)] == ["value 0", "value 1", "value 2"]
    # What the old key opens is of no use any more.
    with pytest.raises(Exception, match=""):
        before.decrypt(rt.store.get("secret", "s0")["sealed"], "secret:s0")
    assert before.decrypt(old_seal, "secret:s0") == "value 0", "old copies stay as they were"


async def test_what_a_waiting_job_keeps_is_sealed_anew_too():
    rt = await demo_runtime()
    before = rt.vault.key
    for kind in WAITING_KINDS:
        doc = rt.vault.inside("w", f"typed for {kind}", "waits", kind)
        await rt.write({"op": "put", "kind": kind, "id": "w", "data": doc})
    await datakey.start(rt, "anna")
    await datakey.advance(rt)
    datakey.tidy(rt)
    assert before.id in rt.vault.ring, "still needed for what waits"
    await datakey.advance(rt)
    datakey.tidy(rt)
    assert set(rt.vault.ring) == {rt.vault.key.id} != {before.id}
    for kind in WAITING_KINDS:
        doc = rt.store.get(kind, "w")
        assert rt.vault.open("w", doc["sealed"]) == f"typed for {kind}"
        assert doc["label"] == "waits", "only the seal is new"


async def test_the_switch_waits_for_the_controllers(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.demo = False
    rt.raft.voters = ["node-a", "node-b", "node-c"]
    monkeypatch.setattr(rt.config.node, "id", "node-a")

    def nodes(b_keys=(), c_state=NodeState.HEALTHY, c_keys=(), c_features=("rekey",)):
        for name, keys, state, features in (
            ("a", (), NodeState.HEALTHY, ("rekey",)),
            ("b", b_keys, NodeState.HEALTHY, ("rekey",)),
            ("c", c_keys, c_state, c_features),
        ):
            node = Node(
                id=f"node-{name}",
                name=name,
                address="x",
                state=state,
                data_keys=list(keys),
                features=list(features),
            )
            rt.store.put("node", node.id, node)

    rt.store.replace_kind("node", {})
    nodes()
    assert datakey.waiting_for(rt, "k") == ["b", "c"]
    nodes(b_keys=["k"])
    assert datakey.waiting_for(rt, "k") == ["c"], "a healthy controller is waited for"
    nodes(b_keys=["k"], c_state=NodeState.DOWN)
    assert datakey.waiting_for(rt, "k") == [], "a majority holds it; c fetches it later"
    nodes(c_state=NodeState.DOWN)
    assert datakey.waiting_for(rt, "k") == ["b", "c"], "never without a majority"
    nodes(c_features=())
    assert "c" in datakey.blockers(rt)[0], "an older version would not follow"


def test_copies_and_recovery_carry_every_key_in_use(tmp_path):
    from opstend.cluster.enrollment import ClusterCA

    ca = ClusterCA.create("home")
    old, new = DataKey.generate(), DataKey.generate()
    store = Store()
    vault = Vault(store, old)
    put(store, vault, "s", "needs the older key")
    dump = store.dump()
    dump["docs"]["node"] = {"node-a": {"id": "node-a", "name": "a", "address": "x", "labels": {}}}
    payload = archive.payload(
        dump,
        cluster="home",
        version="1",
        term=1,
        index=1,
        voters=["node-a"],
        ca_certificate=ca.cert_pem,
        ca_key=ca.key_pem(),
        data_key=new.key,
        more_keys=[old.key],
    )
    from test_disaster import NOBODY

    rebuild.restore(
        tmp_path, payload, address="10.0.0.1", cluster_port=1, take_over="a", network=NOBODY
    )
    main = tmp_path / "cluster" / "data.key"
    restored = rebuild.state_of(tmp_path)[0]
    assert Vault(restored, DataKey(main.read_bytes()), main).reveal("s") == "needs the older key"
    (tmp_path / "cluster" / "keys" / old.id).unlink()
    with pytest.raises(rebuild.RebuildError, match="does not hold the key for 1"):
        rebuild.recover_quorum(tmp_path, "node-a")


async def mixed_fleet(features):
    """A leader whose one other node has `features`, and a job that waits for approval."""
    rt = await demo_runtime()
    rt.demo = False
    rt.raft.voters = ["node-a"]
    rt.raft.role = Role.LEADER
    rt.config.node.id = "node-a"
    rt.store.replace_kind("node", {})
    for name, found in (("a", ["rekey", datakey.RESEAL_FEATURE]), ("b", features)):
        node = Node(id=f"node-{name}", name=name, address="x", features=found)
        rt.store.put("node", node.id, node)
    return rt


async def typed_for_a_job(rt, job=True):
    doc = rt.vault.inside("w1", "typed", "waits", WAITING_KINDS[0])
    await rt.write({"op": "put", "kind": WAITING_KINDS[0], "id": "w1", "data": doc})
    if job:
        step = Step(action="settings.change", params={"secrets": {"password": "w1"}})
        waiting = Job(
            title="Change the sign-in", target="settings/x", category="deploy", steps=[step]
        )
        rt.store.put("job", waiting.id, waiting)


async def test_the_key_stays_while_a_job_waits_and_a_node_cannot_seal_it_anew():
    rt = await mixed_fleet(["rekey"])
    assert datakey.blockers(rt) == [], "nothing waits: as before"
    await typed_for_a_job(rt)
    [why] = datakey.blockers(rt)
    assert "b" in why and "Change the sign-in" in why
    with pytest.raises(RuntimeError, match="Change the sign-in"):
        await datakey.start(rt, "anna")
    rt.store.put("node", "node-b", Node(id="node-b", name="b", address="x",
                 features=["rekey", datakey.RESEAL_FEATURE]))  # fmt: skip
    assert datakey.blockers(rt) == []


async def test_a_job_that_appears_after_the_start_holds_the_switch():
    rt = await mixed_fleet(["rekey"])
    before = rt.vault.key.id
    await datakey.start(rt, "anna")
    await typed_for_a_job(rt)
    await datakey.advance(rt)
    assert rt.vault.key.id == before and datakey.overview(rt)["rotating"]
    [why] = datakey.overview(rt)["blockers"]
    assert "Change the sign-in" in why
    rt.store.replace_kind("job", {})
    rt.store.replace_kind(WAITING_KINDS[0], {})
    await datakey.advance(rt)
    assert rt.vault.key.id != before


async def test_what_waits_without_its_job_yet_holds_the_key_too():
    rt = await mixed_fleet(["rekey"])
    await typed_for_a_job(rt, job=False)
    [why] = datakey.blockers(rt)
    assert "b" in why


def test_every_node_of_this_version_can_seal_what_waits():
    assert datakey.RESEAL_FEATURE in FEATURES
