"""Two machines are never restored as the same controller (see disaster.guard)."""

import json
import socket
import ssl
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from opstend.cluster.enrollment import ClusterCA, key_pem, make_csr, new_key
from opstend.cluster.node import Identity
from opstend.core.store import Store
from opstend.disaster import guard, rebuild
from test_disaster import a_payload


class Fake:
    """Stands in for the network: who answers where, and what the controllers say."""

    def __init__(self, at=None, says=None):
        self.at, self.says = at or {}, says or {}
        self.probed, self.asked = [], []

    def identity_at(self, host, port):
        self.probed.append((host, port))
        return self.at.get(host)

    def ask(self, url, node_id, of):
        self.asked.append((url, node_id))
        return self.says.get(url)


A, C = "https://10.0.0.1:47471", "https://10.0.0.3:47471"


def heard(seconds, **more):
    return {"known": True, "address": "10.0.0.2", "lost": False, "seen_seconds_ago": seconds,
            "arrival": None, "cluster": None, **more}  # fmt: skip


def restore(tmp_path, network, payload=None, **kwargs):
    ca = kwargs.pop("ca", None) or ClusterCA.create("home")
    tmp_path.mkdir(exist_ok=True)
    return rebuild.restore(
        tmp_path,
        payload or a_payload(ca),
        address="10.0.0.99",
        cluster_port=47471,
        take_over="b",
        network=network,
        **kwargs,
    )


def refused(tmp_path, network, words, payload=None):
    with pytest.raises(rebuild.RebuildError, match=words) as found:
        restore(tmp_path, network, payload)
    assert not Identity(tmp_path).exists and not (tmp_path / "state.db").exists(), (
        "nothing is written"
    )
    return str(found.value)


LEADS = {"leader": "node-a", "leader_name": "a", "healthy": 2, "controllers": 3}


def test_while_the_cluster_works_nothing_is_restored_from_a_copy(tmp_path):
    """A copy would start a new history and undo what the cluster decided since. This
    comes first: also when b still runs, replacing it in the cluster is the way.
    """
    working = heard(3600, cluster=LEADS)
    text = refused(tmp_path, Fake(says={A: working, C: heard(3600)}), "still works")
    assert text == (
        "The cluster still works: a leads it with 2 of 3 controllers. Do not restore from a "
        "copy: it would undo what the cluster decided since the copy was made. To replace b, "
        "open Cluster and roles, choose Remove next to it and approve, then add the new "
        "machine with Connect a node."
    )
    network = Fake(at={"10.0.0.2": "node-b"}, says={C: heard(2, cluster=LEADS)})
    refused(tmp_path, network, "still works")
    # The leader's own count wins over a follower's, which trusts states that may lag.
    follower = heard(3600, cluster={**LEADS, "healthy": 3})
    leader = heard(3600, cluster={**LEADS, "healthy": 2, "heard_by_leader": True})
    text = refused(tmp_path, Fake(says={A: follower, C: leader}), "still works")
    assert "a leads it with 2 of 3 controllers" in text
    # A controller that knows of no leader followed by a majority: the cluster is down.
    down = heard(3600, cluster={**LEADS, "leader": None})
    assert restore(tmp_path, Fake(says={A: down}))["node"] == "b"


def test_a_controller_that_still_answers_is_not_restored_elsewhere(tmp_path):
    network = Fake(at={"10.0.0.2": "node-b"})
    text = refused(tmp_path, network, "still answers")
    assert text == (
        "b still answers at 10.0.0.2 as this controller. Restore it only when that machine "
        "is switched off for good: stop OpsTend there or switch it off, then try again."
    )
    assert ("10.0.0.2", 47471) in network.probed


def test_another_node_or_another_program_at_the_old_address_is_no_obstacle(tmp_path):
    network = Fake(at={"10.0.0.2": "node-a"}, says={A: heard(3600)})
    assert restore(tmp_path / "1", network)["node"] == "b"
    assert restore(tmp_path / "2", Fake(at={"10.0.0.2": ""}))["node"] == "b"


def test_a_controller_another_one_heard_from_just_now_runs_somewhere(tmp_path):
    network = Fake(says={A: heard(3600), C: heard(12.5, address="10.0.9.9")})
    text = refused(tmp_path, network, "heard from")
    assert text.startswith("c heard from b at 10.0.9.9 12 seconds ago: another machine still")
    assert "wait two minutes" in text
    assert {(A, "node-b"), (C, "node-b")} <= set(network.asked), "the copy's other voters"


def test_restored_or_joined_after_the_copy_means_another_machine_is_it(tmp_path):
    later = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    restored = {"how": "restored", "at": later, "address": "10.0.7.7", "machine": "elsewhere"}
    text = refused(tmp_path, Fake(says={A: heard(9999, arrival=restored)}), "already restored")
    assert "b was already restored on another machine (10.0.7.7) on " in text
    assert "after this copy was made; a says so" in text and "newer copy" in text
    joined = {**restored, "how": "joined", "machine": ""}
    refused(tmp_path, Fake(says={A: heard(9999, arrival=joined)}), "joined the cluster again")


def test_what_the_copy_already_knows_or_this_machine_did_is_no_obstacle(tmp_path, monkeypatch):
    before = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    earlier = {"how": "restored", "at": before, "address": "10.0.7.7", "machine": "x"}
    done = restore(tmp_path / "1", Fake(says={A: heard(9999, arrival=earlier)}))
    assert done["checked"] == "Checked with a: no other machine is b."
    # The same machine again, e.g. after its data directory was cleared.
    monkeypatch.setattr(guard, "machine", lambda: "this machine")
    later = {**earlier, "at": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}
    later.update(machine="this machine", address="10.0.0.99")
    assert restore(tmp_path / "2", Fake(says={A: heard(9999, arrival=later)}))["node"] == "b"
    # A clone of the same template shares the machine id, not the address.
    clone = {**later, "address": "10.0.0.98"}
    refused(tmp_path / "4", Fake(says={A: heard(9999, arrival=clone)}), "already restored")
    # Given up by a recovery: counts for nothing, whenever it was last heard of.
    lost = heard(5, lost=True)
    assert restore(tmp_path / "3", Fake(says={A: lost, C: {"known": False}}))["node"] == "b"


def test_when_nothing_can_be_asked_the_restore_goes_on_and_says_so(tmp_path):
    network = Fake()
    done = restore(tmp_path, network)
    assert done["node"] == "b" and Identity(tmp_path).exists
    assert done["checked"].startswith("Could not check whether another machine already is b")
    assert network.probed == [("10.0.0.2", 47471)] and len(network.asked) == 3


def test_a_copy_made_while_the_controller_was_alone_still_asks_the_others(tmp_path):
    """Found in the lab: a copy made right after a restore (or `recovery quorum`) names
    only this controller as a voter. The other nodes it knows came back since and may
    run the cluster again; asking only the copy's voters asked nobody, and the restore
    would have started a new history over a working cluster.
    """
    alone = {**a_payload(ClusterCA.create("home")), "voters": ["node-b"]}
    network = Fake(says={A: heard(3600, cluster=LEADS)})
    refused(tmp_path, network, "still works", alone)
    network = Fake(says={C: heard(5, address="10.0.9.9")})
    refused(tmp_path, network, "heard from b", alone)


def test_the_copys_controllers_are_asked_first_and_a_large_fleet_only_in_part(tmp_path):
    ca = ClusterCA.create("home")
    payload = a_payload(ca)
    nodes, peers = payload["state"]["docs"]["node"], json.loads(payload["state"]["meta"]["peers"])
    for i in range(200):
        nodes[f"node-w{i}"] = {"id": f"node-w{i}", "name": f"w{i}", "address": f"10.1.{i}.1",
                               "state": "healthy", "last_seen": f"2026-12-01T00:{i % 60:02d}:00+00:00"}  # fmt: skip
        peers[f"node-w{i}"] = f"https://10.1.{i}.1:47471"
    payload["state"]["meta"]["peers"] = json.dumps(peers)
    network = Fake()
    restore(tmp_path, network, payload)
    urls = [url for url, _ in network.asked]
    assert {A, C} <= set(urls) and len(urls) == guard.ASK_AT_MOST
    # Of the others, those seen last in the copy are the likeliest to be there still.
    assert "https://10.1.59.1:47471" in urls and "https://10.1.0.1:47471" not in urls


def test_a_second_restore_from_the_same_copy_sees_the_first(tmp_path, monkeypatch):
    """The first restore leaves a mark in the state that returning controllers take over;
    a second machine restored as the same controller from the same copy is refused.
    """
    ca = ClusterCA.create("home")
    payload = a_payload(ca)
    monkeypatch.setattr(guard, "machine", lambda: "first machine")
    restore(tmp_path / "first", Fake(), payload, ca=ca)
    first = rebuild.state_of(tmp_path / "first")[0]
    arrived = json.loads(first.meta(guard.ARRIVALS))["node-b"]
    assert arrived["how"] == "restored" and arrived["address"] == "10.0.0.99"
    # Controller a came back and took over the restored state; its last word of b is old.
    survivor = Store()
    survivor.restore(first.dump())
    node = survivor.get("node", "node-b")
    survivor.put("node", "node-b", {**node, "last_seen": "2026-01-01T00:00:00+00:00"})
    says = guard.report(survivor, "node-b")
    assert says["known"] and says["arrival"] == arrived
    monkeypatch.setattr(guard, "machine", lambda: "second machine")
    (tmp_path / "second").mkdir()
    refused(tmp_path / "second", Fake(says={A: says}), "already restored", payload)


def test_a_returning_leader_does_not_make_an_old_controller_look_present(tmp_path):
    """After an outage a new leader leaves nodes healthy for a while (it judges them only
    on what it could have heard). The guard goes by when the node was last heard of,
    never by that state.
    """
    store = Store()
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    old = (now - timedelta(minutes=10)).isoformat()
    store.put("node", "node-b", {"id": "node-b", "address": "10.0.0.2", "state": "healthy",
                                 "labels": {}, "last_seen": old})  # fmt: skip
    says = guard.report(store, "node-b", now)
    assert says["seen_seconds_ago"] == 600
    assert restore(tmp_path, Fake(says={A: says}))["node"] == "b"


def test_a_controller_reports_what_it_knows_about_another():
    store = Store()
    now = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    store.put("node", "node-b", {"id": "node-b", "address": "10.0.0.2", "labels": {},
                                 "last_seen": (now - timedelta(seconds=40)).isoformat()})  # fmt: skip
    store.set_meta(guard.ARRIVALS, guard.arrival(store, "node-b", "joined", "10.0.0.2", now))
    found = guard.report(store, "node-b", now)
    assert found["seen_seconds_ago"] == 40 and not found["lost"]
    assert found["arrival"]["how"] == "joined" and found["arrival"]["machine"] == ""
    assert guard.report(store, "node-zz") == {"known": False, "arrival": None, "cluster": None}
    store.put("node", "node-a", {"id": "node-a", "name": "a", "state": "healthy"})
    store.put("node", "node-c", {"id": "node-c", "name": "c", "state": "down"})
    voters = ["node-a", "node-b", "node-c"]
    assert guard.leadership(store, voters, "node-a") == {
        "leader": "node-a", "leader_name": "a", "healthy": 1, "controllers": 3,
        "heard_by_leader": False,
    }  # fmt: skip
    # On the leader: the voters its consensus heard lately, not the stored states.
    found = guard.leadership(store, voters, "node-a", ["node-a", "node-c"])
    assert found["healthy"] == 2 and found["heard_by_leader"]
    assert guard.leadership(store, voters, None)["leader"] is None


def test_only_members_of_the_cluster_may_ask(tmp_path):
    from fastapi.testclient import TestClient

    from opstend.cluster import node as cluster_node
    from opstend.config import Config
    from opstend.runtime import Runtime
    from test_restricted_nodes import Caller, certificate

    rt = Runtime(Config(), demo=True)
    rt.store.put("node", "node-b", {"id": "node-b", "name": "b", "address": "10.0.0.2"})
    rt.store.put("node", "node-vps", {"id": "node-vps", "name": "vps", "address": "10.0.0.9",
                                      "labels": {"external": "yes"}})  # fmt: skip
    caller = Caller()
    client = TestClient(cluster_node.cluster_app(rt, caller))
    ca = ClusterCA.create("home")
    caller.peer = certificate(ca, "node-b")
    answer = client.post(guard.PATH, json={"node": "node-b"})
    assert answer.status_code == 200 and answer.json()["address"] == "10.0.0.2"
    # Leading alone, with its quorum: the cluster works. A follower that heard from no
    # leader lately knows of none.
    from opstend.cluster.consensus import Role

    me = rt.config.node.id
    rt.raft.voters, rt.raft.role, rt.raft.leader_id = [me], Role.LEADER, me
    found = client.post(guard.PATH, json={"node": "node-b"}).json()["cluster"]
    assert found["leader"] == me and found["controllers"] == 1
    assert found["healthy"] == 1 and found["heard_by_leader"], "the leader counts itself"
    rt.raft.voters, rt.raft.role, rt.raft.leader_id = [me, "node-b", "node-c"], Role.FOLLOWER, None
    assert client.post(guard.PATH, json={"node": "node-b"}).json()["cluster"]["leader"] is None
    caller.peer = certificate(ca, "node-vps")
    assert client.post(guard.PATH, json={"node": "node-b"}).status_code == 403


# --- the real network, on this machine -------------------------------------------------


def credentials(tmp_path, ca, node_id):
    key = new_key()
    (tmp_path / f"{node_id}.key").write_bytes(key_pem(key))
    (tmp_path / f"{node_id}.crt").write_bytes(ca.sign(make_csr(key, node_id, ["127.0.0.1"])))
    (tmp_path / "ca.crt").write_bytes(ca.cert_pem)
    return str(tmp_path / f"{node_id}.crt"), str(tmp_path / f"{node_id}.key")


def server_context(tmp_path, ca, node_id):
    """Like a node's cluster port: TLS 1.3 and a client certificate of the cluster."""
    chain = credentials(tmp_path, ca, node_id)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=str(tmp_path / "ca.crt"))
    ctx.load_cert_chain(*chain)
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    return ctx


def mine(tmp_path, ca, node_id):
    cert, key = credentials(tmp_path, ca, node_id)
    with open(cert, "rb") as c, open(key, "rb") as k:
        return guard.ClusterNetwork(ca.cert_pem, c.read(), k.read())


def test_the_real_check_knows_a_node_by_its_certificate(tmp_path):
    ca = ClusterCA.create("home")
    listening = socket.create_server(("127.0.0.1", 0))
    port = listening.getsockname()[1]
    ctx = server_context(tmp_path, ca, "node-b")

    def serve():
        for _ in range(2):
            conn, _ = listening.accept()
            try:
                with ctx.wrap_socket(conn, server_side=True) as tls:
                    tls.recv(1)
            except (OSError, ssl.SSLError):
                pass

    threading.Thread(target=serve, daemon=True).start()
    assert mine(tmp_path, ca, "node-b").identity_at("127.0.0.1", port) == "node-b"
    other = ClusterCA.create("other")
    (tmp_path / "x").mkdir()
    # The same name from another authority is another cluster's machine.
    assert mine(tmp_path / "x", other, "node-b").identity_at("127.0.0.1", port) == ""
    listening.close()
    assert mine(tmp_path, ca, "node-b").identity_at("127.0.0.1", port) is None


def test_the_real_check_asks_with_a_certificate_of_the_cluster(tmp_path):
    ca = ClusterCA.create("home")
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, self.connection.getpeercert()["subject"]))
            body = json.dumps(heard(4)).encode()
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.socket = server_context(tmp_path, ca, "node-a").wrap_socket(
        server.socket, server_side=True
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"https://127.0.0.1:{server.server_address[1]}"
    try:
        network = mine(tmp_path, ca, "node-b")
        assert network.ask(url, "node-b", "node-a") == heard(4)
        assert network.ask("https://127.0.0.1:1", "node-b", "node-a") is None
        assert network.ask(url, "node-b", "node-c") is None  # somebody else answers there
        assert seen == [(guard.PATH, ((("commonName", "node-b"),),))]
    finally:
        server.shutdown()


def test_the_recovery_command_does_not_print_every_question_it_asks(monkeypatch, caplog):
    """httpx logs each request at INFO, and the command logs at INFO: the person who
    restores read "INFO httpx: HTTP Request: POST …" for every controller asked."""
    import argparse
    import logging

    from opstend.disaster import cli as recovery_cli

    caplog.set_level(logging.INFO)
    monkeypatch.setattr(logging.getLogger("httpx"), "level", logging.NOTSET)

    def asks(args):
        logging.getLogger("httpx").info(
            'HTTP Request: POST https://192.0.2.1:47471/cluster/recovery/controller "200 OK"'
        )
        return 0

    monkeypatch.setattr(recovery_cli, "_run", asks)
    assert recovery_cli.run(argparse.Namespace()) == 0
    assert not [r for r in caplog.records if r.name == "httpx"]


# --- what a restore keeps and what it cannot --------------------------------------------


def _restored_vault(tmp_path, payload):
    """The vault of a machine restored from this copy, as the restarted node builds it."""
    from opstend.secrets import DataKey, Vault

    restore(tmp_path, Fake(), payload)
    main = Identity(tmp_path).path("data.key")
    return Vault(Store(tmp_path / "state.db"), DataKey.load_or_create(main), main)


def _sealed_state(ca, key):
    """A copy whose one stored secret is sealed with `key`."""
    from opstend.secrets import DataKey, Vault

    payload = a_payload(ca)
    doc = Vault(Store(), DataKey(key)).inside("api-key", "correct horse", "lab", "workload/x")
    payload["state"]["docs"]["secret"] = {"api-key": doc}
    payload["data_key"] = __import__("base64").b64encode(key).decode()
    return payload


def test_a_copy_made_after_a_data_key_rotation_opens_what_was_sealed_before_and_after(tmp_path):
    """Replacing the data key reseals every secret; a copy holds the key in use and the
    older ones still in the ring, so a restore reads both."""
    from opstend.secrets import DataKey, Vault

    ca = ClusterCA.create("home")
    old, new = b"o" * 32, b"n" * 32
    payload = _sealed_state(ca, new)
    # One secret still under the old key (a node was away while the key was replaced).
    stale = Vault(Store(), DataKey(old)).inside("late", "from before", "lab", "workload/x")
    payload["state"]["docs"]["secret"]["late"] = stale
    payload["more_keys"] = [__import__("base64").b64encode(old).decode()]
    vault = _restored_vault(tmp_path, payload)
    assert vault.reveal("api-key") == "correct horse"
    assert vault.reveal("late") == "from before"
    assert vault.key.key == new


def test_a_copy_from_before_the_rotation_stays_usable_with_its_own_key(tmp_path):
    ca = ClusterCA.create("home")
    vault = _restored_vault(tmp_path, _sealed_state(ca, b"o" * 32))
    assert vault.reveal("api-key") == "correct horse"
    assert vault.key.key == b"o" * 32, "the key of that time; replace it again if it matters"


def test_a_copy_without_the_key_of_a_secret_says_so_instead_of_guessing(tmp_path):
    from opstend.secrets import DataKey, MissingKey, Vault

    ca = ClusterCA.create("home")
    payload = a_payload(ca)  # its data key is b"k" * 32
    doc = Vault(Store(), DataKey(b"z" * 32)).inside("lost", "x", "lab", "workload/x")
    payload["state"]["docs"]["secret"] = {"lost": doc}
    vault = _restored_vault(tmp_path, payload)
    with pytest.raises(MissingKey):
        vault.reveal("lost")


def test_a_restore_says_what_the_copy_could_not_hold_for_two_weeks(tmp_path):
    from opstend.disaster import copies

    payload = a_payload(ClusterCA.create("home"))
    restore(tmp_path, Fake(), payload)
    store = Store(tmp_path / "state.db")
    now = datetime.now(UTC)
    shown = copies.restored_notice(store, now)
    assert [n["id"] for n in shown] == ["restored-from-copy"]
    assert "revoked" in str(shown[0]["detail"]) and shown[0]["severity"] == "medium"
    assert copies.restored_notice(store, now + timedelta(days=15)) == []
    assert copies.restored_notice(Store(), now) == [], "a fleet never restored says nothing"
