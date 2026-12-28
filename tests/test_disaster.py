"""OpsTend's own state: saved so that only the recovery code opens it, and brought back."""

import asyncio
import base64
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from opstend import webtls
from opstend.api.app import build_app
from opstend.cluster.consensus import Entry, RaftStorage
from opstend.cluster.enrollment import ClusterCA, EnrollmentError
from opstend.cluster.node import Identity
from opstend.config import Config
from opstend.core.store import Store
from opstend.disaster import archive, copies, rebuild
from opstend.runtime import Runtime


class Nobody:
    """The network after a disaster: nothing answers (see test_restore_guard)."""

    def identity_at(self, host, port):
        return None

    def ask(self, url, node_id, of):
        return None


NOBODY = Nobody()


def a_job(job_id, state):
    return {"id": job_id, "state": state, "title": "t", "category": "patch", "target": "host/h"}


def a_payload(ca, voters=("node-a", "node-b", "node-c"), **extra):
    nodes = {
        v: {"id": v, "name": v[5:], "address": f"10.0.0.{i}", "state": "healthy", "labels": {}}
        for i, v in enumerate(voters, 1)
    }
    nodes["node-vps"] = {
        "id": "node-vps",
        "name": "vps",
        "address": "10.213.0.2",
        "state": "healthy",
        "labels": {"external": "yes"},
    }
    dump = {
        "docs": {
            "node": nodes,
            "user": {"anna": {"id": "anna", "role": "admin"}},
            "job": {
                i: a_job(i, state)
                for i, state in (("j1", "running"), ("j2", "succeeded"), ("j3", "scheduled"))
            },
        },
        "meta": {
            "peers": json.dumps({v: f"https://{d['address']}:47471" for v, d in nodes.items()}),
            "site.name": "Workshop",
        },
    }
    return archive.payload(
        dump,
        cluster="home",
        version="1.0.0",
        term=7,
        index=500,
        voters=list(voters),
        ca_certificate=ca.cert_pem,
        ca_key=ca.key_pem(),
        data_key=b"k" * 32,
        **extra,
    )


def test_only_the_recovery_code_opens_a_copy():
    ca = ClusterCA.create("home")
    code, public = archive.new_kit()
    other, _ = archive.new_kit()
    blob = archive.seal(a_payload(ca), public)
    assert (
        b"anna" not in blob
        and b"PRIVATE KEY" not in blob
        and base64.b64encode(b"k" * 32) not in blob
    )
    assert archive.facts(blob)["cluster"] == "home"
    opened = archive.open_copy(blob, code)
    assert opened["state"]["docs"]["user"]["anna"]["role"] == "admin"
    # Typed by hand: lower case, spaces, and letters that look like digits.
    typed = code.lower().replace("-", " ").replace("1", "l").replace("0", "o")
    assert archive.open_copy(blob, typed) == opened
    for wrong, words in (
        (other, "another recovery kit"),
        (code[:-1] + ("0" if code[-1] != "0" else "1"), "wrong"),
        ("short", "not a recovery code"),
    ):
        with pytest.raises(archive.ArchiveError, match=words):
            archive.open_copy(blob, wrong)
    for damaged in (blob[:-1], blob[:-10] + b"0123456789", blob.replace(b'"home"', b'"away"')):
        with pytest.raises(archive.ArchiveError, match="damaged"):
            archive.open_copy(damaged, code)
    with pytest.raises(archive.ArchiveError, match="not a copy"):
        archive.facts(b"hello\nworld")


def test_observations_do_not_make_a_new_copy_necessary():
    dump = a_payload(ClusterCA.create("home"))["state"]
    before = archive.fingerprint(dump)
    dump["docs"]["host"] = {"h": {"usage": 5}}
    dump["docs"]["node"]["node-a"]["last_seen"] = "later"
    dump["meta"]["disaster.latest"] = "{}"
    dump["meta"]["placement"] = "{}"
    assert archive.fingerprint(dump) == before
    dump["docs"]["user"]["bob"] = {"id": "bob"}
    assert archive.fingerprint(dump) != before


def test_restoring_onto_a_new_machine_takes_a_lost_controllers_place(tmp_path):
    ca = ClusterCA.create("home")
    payload = a_payload(ca)
    # It was followed to another address before; that says nothing about this machine.
    followed = {"node-b": "10.0.0.50", "node-c": "10.0.0.60"}
    payload["state"]["meta"]["followed_addresses"] = json.dumps(followed)
    (tmp_path / "written-address").write_text("10.0.0.50", encoding="utf-8")
    done = rebuild.restore(
        tmp_path,
        payload,
        address="10.0.0.99",
        cluster_port=47471,
        take_over="b",
        network=NOBODY,
    )
    assert done["node"] == "b" and done["interrupted_jobs"] == 1
    identity = Identity(tmp_path)
    assert identity.exists and identity.path("ca.key").stat().st_mode & 0o777 == 0o600
    assert identity.path("data.key").read_bytes() == b"k" * 32
    assert identity.membership()["voters"] == ["node-b"]
    assert (
        ClusterCA(ca.cert_pem, ca.key_pem()).verify_node_cert(
            identity.path("node.crt").read_bytes()
        )
        == "node-b"
    ), "the same authority: survivors accept it"
    term, vote, entries, snapshot = RaftStorage(tmp_path / "raft.db").load()
    assert term == 7 + rebuild.TERM_JUMP and vote is None and entries == []
    assert snapshot["voters"] == ["node-b"] and snapshot["index"] == 500 + rebuild.INDEX_JUMP
    store = Store(tmp_path / "state.db")
    mine = store.get("node", "node-b")
    assert mine["address"] == "10.0.0.99" and mine["state"] == "healthy" and not mine["labels"]
    assert json.loads(store.meta("followed_addresses")) == {"node-c": "10.0.0.60"}
    assert not (tmp_path / "written-address").exists()
    assert json.loads(store.meta("peers"))["node-b"] == "https://10.0.0.99:47471"
    for lost in ("node-a", "node-c", "node-vps"):
        assert store.get("node", lost)["labels"][rebuild.LOST] == "yes", lost
        assert not store.get("node", lost)["voter"], lost
    assert store.get("node", "node-vps")["labels"]["external"] == "yes"
    assert (
        store.get("job", "j1")["state"] == "failed"
        and store.get("job", "j2")["state"] == "succeeded"
    )
    assert done["cancelled_jobs"] == 1 and store.get("job", "j3")["state"] == "cancelled", (
        "it may have run since the copy was made"
    )
    assert json.loads((tmp_path / "node.json").read_text())["name"] == "b"
    with pytest.raises(rebuild.RebuildError, match="already in use"):
        rebuild.restore(tmp_path, a_payload(ca), address="x", cluster_port=1, network=NOBODY)
    with pytest.raises(rebuild.RebuildError, match="take the name of one of"):
        rebuild.restore(
            tmp_path / "other",
            a_payload(ca),
            address="x",
            cluster_port=1,
            take_over="zz",
            network=NOBODY,
        )


def test_one_surviving_voter_carries_on_with_everything_it_had(tmp_path):
    ca = ClusterCA.create("home")
    rebuild.restore(
        tmp_path,
        a_payload(ca),
        address="10.0.0.1",
        cluster_port=47471,
        take_over="a",
        network=NOBODY,
    )
    raft = RaftStorage(tmp_path / "raft.db")
    first = raft.histories()[0]
    assert first > 0
    term, _, _, snapshot = raft.load()
    # As a follower of a three-voter cluster, with entries newer than its snapshot.
    snapshot["voters"] = ["node-a", "node-b", "node-c"]
    raft.compact(snapshot["index"], snapshot)
    start = snapshot["index"] + 1
    raft.append(
        start, [Entry(term, {"op": "put", "kind": "user", "id": "carl", "data": {"id": "carl"}})]
    )
    Identity(tmp_path)._save_membership(["node-a", "node-b", "node-c"], {}, founder=True)
    with pytest.raises(rebuild.RebuildError, match="only a voter"):
        rebuild.recover_quorum(tmp_path, "node-vps")
    done = rebuild.recover_quorum(tmp_path, "node-a")
    assert done["given_up"] == ["node-b", "node-c"] and done["can_add_nodes"]
    kept = RaftStorage(tmp_path / "raft.db").load()[3]["data"]["docs"]["job"]["j3"]
    assert kept["state"] == "cancelled", "cancelled by the restore before, and it stays so"
    history, heard_of = RaftStorage(tmp_path / "raft.db").histories()
    assert history == heard_of > first, "every recovery starts a newer history"
    new_term, _, entries, new = RaftStorage(tmp_path / "raft.db").load()
    assert new_term == term + rebuild.TERM_JUMP and entries == [] and new["voters"] == ["node-a"]
    assert new["index"] == start + rebuild.INDEX_JUMP
    assert "carl" in new["data"]["docs"]["user"], "what this node had heard of stays"
    assert new["data"]["docs"]["node"]["node-c"]["labels"][rebuild.LOST] == "yes"
    assert Identity(tmp_path).membership()["voters"] == ["node-a"]


async def test_a_restored_cluster_starts_leads_and_accepts_changes(tmp_path):
    """The real runtime on the restored directory: it leads at once and writes."""
    ca = ClusterCA.create("home")
    rebuild.restore(
        tmp_path, a_payload(ca), address="127.0.0.1", cluster_port=0, take_over="a", network=NOBODY
    )
    config = Config.model_validate(
        {
            "node": {"id": "node-a", "name": "a", "address": "127.0.0.1"},
            "data_dir": str(tmp_path),
            "listen": {"web": "127.0.0.1:0", "cluster": "127.0.0.1:0"},
        }
    )
    rt = Runtime(config)
    task = asyncio.create_task(rt.raft.run())
    try:
        for _ in range(100):
            if rt.raft.role == "leader":
                break
            await asyncio.sleep(0.05)
        assert rt.raft.role == "leader" and rt.raft.voters == ["node-a"]
        await rt.write({"op": "put", "kind": "user", "id": "dora", "data": {"id": "dora"}})
        assert rt.store.get("user", "dora") and rt.store.get("user", "anna")
        assert rt.store.meta("site.name") == "Workshop"
    finally:
        task.cancel()


def test_the_web_app_creates_a_kit_and_says_where_copies_are():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        before = web.get("/api/disaster").json()
        assert before["kit"] is None and not before["ready"]
        assert web.get("/api/disaster/copy").status_code == 404
        code = web.post("/api/disaster/kit", json={}).json()["code"]
        after = web.get("/api/disaster").json()
        assert after["ready"] and after["places_with_current_copy"] == 2, "also off site"
        assert all(n["current"] for n in after["nodes"] if n["external"])
        blob = web.get("/api/disaster/copy").content
        opened = archive.open_copy(blob, code)
        assert "workload" in opened["state"]["docs"] and opened["data_key"]
        assert code not in json.dumps(rt.store.dump()), "the code is never stored"


def test_a_copy_is_made_when_something_was_decided_and_daily():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    now = datetime.now(UTC)
    assert not copies.due(rt, now), "no kit, no copies"
    _, public = archive.new_kit()
    rt.store.set_meta(copies.KIT, json.dumps({"public": public, "created_at": now.isoformat()}))
    assert copies.due(rt, now)
    record = {
        "name": "opstend-state-20260101T000000Z.opr",
        "created": now.isoformat(),
        "kit": public,
        "key": rt.vault.key.id,
        "fingerprint": archive.fingerprint(rt.store.dump()),
    }
    rt.store.set_meta(copies.LATEST, json.dumps(record))
    assert not copies.due(rt, now + timedelta(hours=1)), "nothing changed"
    rt.store.put("user", "eve", {"id": "eve"})
    assert not copies.due(rt, now + timedelta(minutes=2)), "not every few seconds"
    assert copies.due(rt, now + timedelta(minutes=11))
    rt.store.delete("user", "eve")
    assert copies.due(rt, now + timedelta(hours=25)), "at least once a day"
    rt.raft.history = 1
    assert copies.due(rt, now + timedelta(minutes=1)), "a recovery makes a new copy due"
    names = [f"opstend-state-2026010{i}T000000Z.opr" for i in range(1, 10)]
    for name in names:
        copies.keep(rt, name, b"x")
    assert copies.local_names(rt) == names[-copies.KEEP :]
    with pytest.raises(ValueError):
        copies.keep(rt, "../escape.opr", b"x")


def test_a_surviving_voter_keeps_jobs_that_wait_for_their_time(tmp_path):
    store = Store()
    for job_id, state in (("j1", "running"), ("j3", "scheduled")):
        store.put("job", job_id, a_job(job_id, state))
    assert rebuild._end_jobs(store, from_copy=False) == (1, 0)
    assert store.get("job", "j3")["state"] == "scheduled"
    assert store.get("job", "j1")["message"]


def test_a_fresh_installation_that_nobody_set_up_can_be_restored_onto(tmp_path):
    """Regression (found in the lab): a new installation creates an empty cluster as soon
    as it starts, and restore refused it.
    """
    ca = ClusterCA.create("home")
    Identity(tmp_path).bootstrap("opstend", "node-new", ["10.0.0.50"])
    fresh = Store(tmp_path / "state.db")
    fresh.put("node", "node-new", {"id": "node-new", "name": "new"})
    (tmp_path / "setup-code").write_text("ABCD")
    broken = {**a_payload(ca), "ca_key": ClusterCA.create("other").key_pem().decode()}
    with pytest.raises(EnrollmentError, match="does not belong"):
        rebuild.restore(
            tmp_path, broken, address="10.0.0.50", cluster_port=1, take_over="a", network=NOBODY
        )
    assert (tmp_path / "setup-code").exists(), "a bad copy changes nothing"
    done = rebuild.restore(
        tmp_path,
        a_payload(ca),
        address="10.0.0.50",
        cluster_port=47471,
        take_over="a",
        network=NOBODY,
    )
    assert done["node"] == "a" and not (tmp_path / "setup-code").exists()
    assert Identity(tmp_path).path("ca.crt").read_bytes() == ca.cert_pem
    assert rebuild.state_of(tmp_path)[0].get("node", "node-new") is None


def test_without_a_terminal_restore_asks_for_yes_instead_of_failing(monkeypatch):
    import argparse

    import pytest

    from opstend.disaster import cli

    def no_terminal(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", no_terminal)
    with pytest.raises(SystemExit, match="add --yes"):
        cli._confirm(argparse.Namespace(yes=False), "Restore it?")
    assert cli._confirm(argparse.Namespace(yes=True), "Restore it?")


def test_the_web_authoritys_key_is_in_the_copy_and_comes_back_as_the_clusters_does(tmp_path):
    ca = ClusterCA.create("home")
    assert "web_ca_key" not in a_payload(ca)  # nobody turned it on
    _, key = webtls.authority("home", ["127.0.0.0/8"])
    public = archive.new_kit()[1]
    found = a_payload(ca, web_ca_key=key)
    assert b"PRIVATE KEY" not in archive.seal(found, public)
    rebuild.restore(
        tmp_path, found, address="10.0.0.50", cluster_port=47471, take_over="a", network=NOBODY
    )
    restored = Identity(tmp_path).path("web-ca.key")
    assert restored.read_bytes() == key
    assert restored.stat().st_mode & 0o777 == 0o600
    assert restored.stat().st_mode == Identity(tmp_path).path("ca.key").stat().st_mode
