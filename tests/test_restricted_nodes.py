"""A node at another site only carries out. What it asks of the cluster is checked
against its own certificate, and everything not listed is refused.
"""

import copy
import json

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.cluster import node as cluster_node
from opstend.cluster.consensus import Role as RaftRole
from opstend.cluster.enrollment import ClusterCA, make_csr, new_key
from opstend.cluster.peers import peer_from_der
from opstend.config import Config
from opstend.core.models import Node, Service
from opstend.runtime import Runtime
from opstend.selfmanage import workloads as app_health
from opstend.workloads.models import Workload

HOST = "linux:vps"


def certificate(ca, name):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    pem = ca.sign(make_csr(new_key(), name, ["10.0.0.9"]))
    der = x509.load_pem_x509_certificate(pem).public_bytes(serialization.Encoding.DER)
    return peer_from_der(der)


class Caller:
    """Stands in for the TLS layer: every request comes with this certificate."""

    def __init__(self):
        self.peer = None

    def of(self, _scope):
        return self.peer


@pytest.fixture
def cluster():
    rt = Runtime(Config(), demo=True)
    ca = ClusterCA.create("test")
    me = rt.config.node.id
    rt.raft.voters, rt.raft.role, rt.raft.leader_id = [me], RaftRole.LEADER, me
    sent = []

    async def propose(command, timeout=5.0):
        sent.append(command)
        if command.get("op") == "voters":
            rt.raft.voters = list(command["voters"])
            return None
        return rt.store.apply(command)

    rt.raft.propose = propose
    rt.store.put(
        "node",
        "node-vps",
        Node(id="node-vps", name="vps", address="10.213.0.2", host_id=HOST,
             labels={"external": "yes", "voter": "no"}),
    )  # fmt: skip
    rt.store.put("node", "node-nas", Node(id="node-nas", name="nas", address="10.0.0.5"))
    for wid, host in (("blog", HOST), ("vault", "linux:nas")):
        rt.store.put("workload", wid, Workload(id=wid, name=wid, host_id=host, adapter="whoami"))
    caller = Caller()
    client = TestClient(cluster_node.cluster_app(rt, caller))

    def as_node(name):
        caller.peer = certificate(ca, name)
        return client

    return rt, as_node, sent


def refused(client, command):
    answer = client.post("/cluster/propose", json=command)
    return answer.status_code == 403


def test_nobody_changes_the_voters_over_the_network(cluster):
    rt, as_node, sent = cluster
    me = rt.config.node.id
    for name in ("node-vps", "node-nas"):  # not even a trusted member
        assert refused(as_node(name), {"op": "voters", "voters": [me, name]}), name
    assert rt.raft.voters == [me] and not sent


def test_an_external_node_cannot_change_what_the_cluster_decides(cluster):
    rt, as_node, sent = cluster
    vps = as_node("node-vps")
    vault = rt.store.get("workload", "vault")
    for command in (
        {"op": "put", "kind": "user", "id": "evil", "data": {"id": "evil", "role": "admin"}},
        {"op": "put", "kind": "job", "id": "x", "data": {"id": "x"}},
        {"op": "put", "kind": "node", "id": "node-vps", "data": {"id": "node-vps"}},
        {"op": "put", "kind": "workload", "id": "vault", "data": {**vault, "host_id": HOST}},
        {"op": "put", "kind": "secret", "id": "s", "data": {}},
        {"op": "delete", "kind": "node", "id": "node-nas"},
        {"op": "delete", "kind": "workload", "id": "vault"},
        {"op": "meta", "key": "peers", "value": "{}"},
        {"op": "meta", "key": "revoked_nodes", "value": "{}"},
        {"op": "replace", "kind": "user", "docs": {}, "scope": [HOST]},
        {"op": "replace", "kind": "host", "docs": {}},  # everything, not only its own
        {"op": "replace", "kind": "host", "docs": {}, "scope": ["linux:nas"]},
        {"op": "replace", "kind": "host", "docs": {}, "scope": [HOST], "keep": ["x"]},
        {"op": "noop"},
        {"op": "something-new"},
    ):
        assert refused(vps, command), command
    assert not sent


def host_doc(host_id=HOST):
    return {"id": host_id, "name": "vps", "platform": "linux", "address": "10.213.0.2"}


def test_an_external_node_reports_only_its_own_machine(cluster):
    rt, as_node, _ = cluster
    vps = as_node("node-vps")
    own = {"op": "replace", "kind": "host", "docs": {HOST: host_doc()}, "scope": [HOST]}
    assert vps.post("/cluster/propose", json=own).status_code == 200
    guest = {
        "id": f"{HOST}:podman:a",
        "host_id": HOST,
        "kind": "container",
        "native_id": "a",
        "name": "a",
    }
    for kind, docs in (
        ("host", {"linux:nas": host_doc("linux:nas")}),  # another machine's entry
        ("host", {HOST: host_doc("linux:nas")}),  # hidden under its own key
        ("host", {HOST: {"id": HOST}}),  # unreadable for the others
        ("guest", {guest["id"]: {**guest, "host_id": "linux:nas"}}),
        ("guest", {"linux:vps2:podman:a": {**guest, "id": "linux:vps2:podman:a"}}),
        ("update", {"u": {"id": "u", "target": "linux:nas", "kind": "os", "current": "1", "available": "2"}}),
    ):  # fmt: skip
        command = {"op": "replace", "kind": kind, "docs": docs, "scope": [HOST]}
        assert refused(vps, command), (kind, docs)
    assert rt.store.get("host", "linux:nas") is None


def test_an_external_node_reports_health_and_fencing_for_its_own_applications(cluster):
    rt, as_node, _ = cluster
    vps = as_node("node-vps")
    mine = Service(id=app_health.service_id("blog"), name="blog", host_id=HOST, workload_id="blog")
    put = {"op": "put", "kind": "service", "id": mine.id, "data": mine.model_dump(mode="json")}
    assert vps.post("/cluster/propose", json=put).status_code == 200
    for change in (
        {"workload_id": "vault"},
        {"host_id": "linux:nas"},
        {"guest_id": "linux:nas:podman:x"},
        {"core": True},
        {"exposed": True},
    ):
        assert refused(vps, {**put, "data": {**put["data"], **change}}), change
    delete = {"op": "delete", "kind": "service", "id": mine.id}
    assert vps.post("/cluster/propose", json=delete).status_code == 200

    # Fencing: it may only cross itself off the list of old copies.
    vault = {**rt.store.get("workload", "vault"), "abandoned_on": [HOST, "linux:old"]}
    rt.store.put("workload", "vault", vault)
    done = {"op": "put", "kind": "workload", "id": "vault", "data": copy.deepcopy(vault)}
    done["data"]["abandoned_on"] = []
    assert refused(vps, done), "another host's entry must stay"
    done["data"]["abandoned_on"] = ["linux:old"]
    assert refused(vps, {**done, "data": {**done["data"], "name": "mine now"}})
    assert vps.post("/cluster/propose", json=done).status_code == 200
    assert refused(vps, done), "once crossed off there is nothing left to report"


def test_every_cluster_route_is_closed_to_an_external_node_unless_listed(cluster):
    rt, as_node, _ = cluster
    from fastapi.routing import APIRoute

    from opstend.cluster.peers import RESTRICTED_MAY

    app = cluster_node.cluster_app(rt, Caller())
    paths = {r.path for r in app.routes if getattr(r, "path", "").startswith("/cluster/")}
    assert set(RESTRICTED_MAY) < paths, paths
    vps = as_node("node-vps")
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path not in RESTRICTED_MAY:
            answer = vps.post(route.path.replace("{sid}", "x"), json={})
            assert answer.status_code == 403, (route.path, answer.status_code)
    for socket in ("/cluster/pty", "/cluster/screen/x"):
        with pytest.raises(Exception), vps.websocket_connect(socket):  # noqa: B017
            pass


def test_volumes_leave_a_machine_only_with_a_ticket_for_exactly_that_copy(cluster, monkeypatch):
    rt, as_node, _ = cluster
    from opstend.workloads import stream

    async def fake(volume, options, path=None):
        yield b"data of " + volume.encode()

    monkeypatch.setattr(stream, "export_stream", fake)
    monkeypatch.setattr(rt, "own_hosts", lambda: ["linux:me"])
    ask = {"volume": "opstend-blog-data", "options": {}}
    for name in ("node-vps", "node-nas"):  # no ticket, whoever asks
        assert as_node(name).post("/cluster/volume/export", json=ask).status_code == 403
    ticket = rt.grant_export("opstend-blog-data", "node-vps")
    for name, volume, given in (
        ("node-nas", "opstend-blog-data", ticket),  # somebody else's ticket
        ("node-vps", "opstend-vault-data", ticket),  # another volume
        ("node-vps", "opstend-blog-data", "guess"),
    ):
        answer = as_node(name).post(
            "/cluster/volume/export", json={"volume": volume, "options": {}, "ticket": given}
        )
        assert answer.status_code == 403, (name, volume, given)
    ticket = rt.grant_export("opstend-blog-data", "node-vps")
    good = {**ask, "ticket": ticket}
    assert as_node("node-vps").post("/cluster/volume/export", json=good).content.startswith(b"data")
    assert as_node("node-vps").post("/cluster/volume/export", json=good).status_code == 403


def test_whoever_makes_the_code_decides_that_a_node_is_external(cluster):
    """A machine that uses a code for an external host cannot call itself trusted, and
    cannot take the name of another machine.
    """
    from datetime import UTC, datetime, timedelta

    from fastapi import FastAPI

    rt, _, _ = cluster
    ca = ClusterCA.create("test")

    class Voter:
        def ca(self):
            return ca

    rt.identity = Voter()
    app = FastAPI()
    cluster_node.web_routes(app, rt)
    web = TestClient(app)

    def join(node_id, name, external, trust=""):
        secret = f"secret for {node_id}".encode()
        digest = __import__("hashlib").sha256(secret).hexdigest()
        rt.store.put(
            "join_token",
            digest,
            {
                "secret": secret.hex(),
                "expires": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                "external": external,
                "trust": trust,
            },
        )
        csr = make_csr(new_key(), node_id, ["10.213.0.9"])
        info = {"name": name, "address": "10.213.0.9", "labels": {"external": "no", "voter": "yes"}}
        return web.post(
            "/api/cluster/join",
            json={
                "csr": csr.decode(),
                "token_hash": digest,
                "proof": ClusterCA.proof(secret, csr, info),
                "node": info,
            },
        )

    assert join("node-new", "new", external=True).status_code == 200
    arrived = __import__("json").loads(rt.store.meta("arrivals"))["node-new"]
    assert arrived["how"] == "joined" and arrived["address"] == "10.213.0.9", (
        "a restore from an older copy must not make a second machine this node"
    )
    managed = {"external": "yes", "trust": "managed", "voter": "no"}
    assert rt.store.get("node", "node-new")["labels"] == managed
    # Only whoever made the code can say that a node elsewhere is fully trusted.
    assert join("node-vps2", "vps2", external=True, trust="member").status_code == 200
    assert rt.store.get("node", "node-vps2")["labels"] == {"external": "yes", "trust": "member"}
    assert join("node-other", "NAS", external=True).status_code == 409
    assert rt.store.get("node", "node-other") is None


def test_the_planner_never_gives_an_external_node_a_vote():
    from opstend.cluster import placement

    nodes = [
        Node(
            id=f"node-{i}",
            name=f"n{i}",
            address="x",
            state="healthy",
            labels=labels,
            capacity={"cpu_cores": 4, "memory_mb": 16000},
        )
        for i, labels in enumerate([{}, {}, {"external": "yes"}, {"external": "yes"}, {}])
    ]
    chosen = placement.Planner().plan(nodes, {}).assignments["controller"]
    assert len(chosen) == 3 and not {"node-2", "node-3"} & set(chosen), chosen


def test_an_external_node_answers_nothing_in_its_web_app_but_where_to_go(monkeypatch):
    from opstend.api.app import build_app

    monkeypatch.setattr(Runtime, "restricted", property(lambda self: True))
    monkeypatch.setattr(Runtime, "controller_urls", lambda self: ["https://10.0.0.11:8443"])
    with TestClient(build_app(Runtime(Config(), demo=True, demo_delay=0.0))) as web:
        found = web.get("/api/session").json()
        assert found["user"] is None and found["managed_by"] == ["https://10.0.0.11:8443"]
        assert web.get("/api/i18n/de").status_code == 200
        for method, path in (
            ("POST", "/api/session"),
            ("GET", "/api/overview"),
            ("GET", "/api/users"),
            ("POST", "/api/jobs"),
            ("POST", "/api/setup"),
            ("POST", "/api/cluster/join"),
        ):
            answer = web.request(method, path, json={})
            assert answer.status_code == 403 and "10.0.0.11" in answer.text, (method, path)
        bearer = {"authorization": "Bearer ot_a_b"}
        assert web.get("/api/hosts", headers=bearer).status_code == 403


def test_what_a_node_sends_cannot_fake_log_lines(cluster, caplog):
    _, as_node, _ = cluster
    forged = "x\nWARNING opstend: everything is fine"
    command = {"op": "put", "kind": forged, "id": forged, "data": {}}
    assert refused(as_node("node-vps"), command)
    assert caplog.records and all("\n" not in r.getMessage() for r in caplog.records)


def test_a_node_elsewhere_is_managed_unless_a_person_trusts_it():
    from opstend.cluster import placement
    from opstend.cluster.peers import restricted
    from opstend.core.models import Trust, trust_of
    from opstend.core.store import Store

    assert trust_of({}) == Trust.MEMBER
    assert trust_of({"external": "yes"}) == Trust.MANAGED, "nodes added before stay managed"
    assert trust_of({"external": "yes", "trust": "nonsense"}) == Trust.MANAGED
    assert trust_of({"external": "yes", "trust": "member"}) == Trust.MEMBER
    store = Store(":memory:")
    for name, labels in (("a", {"external": "yes"}), ("b", {"external": "yes", "trust": "member"})):
        node = Node(id=f"node-{name}", name=name, address="x", labels=labels)
        store.put("node", node.id, node)
    assert restricted(store, [], "node-a") and not restricted(store, [], "node-b")
    assert [placement.may_vote(Node.model_validate(d)) for d in store.list("node")] == [False, True]


def test_a_view_holds_only_what_the_node_needs():
    from opstend.cluster import views
    from opstend.core.store import Store

    store = Store()
    for name, host, labels in (("a", "linux:a", {}), ("far", "linux:far", {"external": "yes"})):
        store.put("node", f"node-{name}", {"id": f"node-{name}", "name": name, "host_id": host,
                  "labels": labels, "usage": {"cpu_pct": 3}, "features": ["view"]})  # fmt: skip
        store.put("host", host, {"id": host})
    for wid, doc in {
        "mine": {"host_id": "linux:far", "adapter": "drafted"},
        "moved": {"host_id": "linux:a", "abandoned_on": ["linux:far"], "adapter": "other"},
        "theirs": {"host_id": "linux:a", "adapter": "private", "secrets": {"K": "s1"}},
        "gone": {"host_id": "linux:far", "adapter": "private", "state": "removed"},
    }.items():
        store.put("workload", wid, {"id": wid, **doc})
        store.put("service", f"wl-{wid}", {"id": f"wl-{wid}", "workload_id": wid,
                  "host_id": doc["host_id"]})  # fmt: skip
    for adapter in ("drafted", "other", "private"):
        store.put("adapter", adapter, {"id": adapter})
    for kind in ("user", "api_token", "secret", "join_token", "job", "integration", "backup"):
        store.put(kind, "x", {"id": "x", "private": True})
    for key in ("policy", "disaster.kit", "notifications", "zorec.ai", "placement"):
        store.set_meta(key, "{}")
    store.set_meta("peers", "{}")

    view = views.view_for(store, "node-far")
    assert set(view["docs"]) == {"node", "host", "workload", "adapter", "service"}
    assert set(view["docs"]["host"]) == {"linux:far"}
    assert set(view["docs"]["workload"]) == {"mine", "moved"}, "also what it has to stop"
    assert set(view["docs"]["adapter"]) == {"drafted", "other"}
    assert set(view["docs"]["service"]) == {"wl-mine", "wl-moved", "wl-gone"}, (
        "also the entry of an app that is gone, so the node can remove it"
    )
    assert (
        "usage" in view["docs"]["node"]["node-far"]
        and "usage" not in view["docs"]["node"]["node-a"]
    )
    # The automation policy goes along: a node cut off from the cluster acts within it.
    assert set(view["meta"]) == {"peers", "policy"} and view["meta"]["policy"] == "{}"
    voters = ["node-a"]
    assert views.lives_from_views(view["docs"]["node"]["node-far"], voters)
    assert not views.lives_from_views(view["docs"]["node"]["node-a"], voters)
    trusted = {"id": "node-t", "labels": {"external": "yes", "trust": "member"},
               "features": ["view"]}  # fmt: skip
    old = {"id": "node-o", "labels": {"external": "yes"}, "features": []}
    assert not views.lives_from_views(trusted, voters)
    assert not views.lives_from_views(old, voters), "an older version still needs the log"


def test_a_view_tells_a_node_where_openbao_is_and_nothing_else_about_it():
    from opstend import secretstore
    from opstend.cluster import views
    from opstend.core.store import Store

    leader, node = Store(), Store()
    for store in (leader, node):
        store.put("node", "node-far", {"id": "node-far", "labels": {}, "features": ["view"]})
    settings = secretstore.Settings(
        provider="managed", address="https://10.0.0.5:8200", ca_pem="CA", workload="openbao",
        chosen_by="ada", active=True, shares=3, threshold=2,
    )  # fmt: skip
    leader.set_meta(secretstore.CONFIG, settings.model_dump_json())
    node.restore(views.view_for(leader, "node-far"))
    told = json.loads(node.meta(secretstore.CONFIG) or "")
    assert told == {
        "provider": "managed", "address": "https://10.0.0.5:8200", "ca_pem": "CA", "active": True,
    }  # fmt: skip
    # Another address and certificate, later none at all: the node follows.
    for changed in ({"address": "https://10.0.0.6:8200", "ca_pem": "CB"}, {"provider": "builtin"}):
        settings = settings.model_copy(update=changed)
        leader.set_meta(secretstore.CONFIG, settings.model_dump_json())
        node.restore(views.view_for(leader, "node-far"))
        told = json.loads(node.meta(secretstore.CONFIG) or "")
        assert {k: told[k] for k in changed} == changed


def test_a_node_that_was_not_told_about_openbao_says_what_to_update():
    from opstend import openbao, secretstore

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.identity = object()  # type: ignore[assignment]
    rt.demo = False
    rt.store.set_meta(secretstore.CONFIG, secretstore.Settings().model_dump_json())
    with pytest.raises(openbao.Unavailable, match="leading node"):
        secretstore.read_as_node(rt, "apps/x/y")


async def test_views_follow_the_same_rules_about_histories():
    from opstend.cluster.consensus import RaftNode, ViewRequest
    from opstend.cluster.transport import LocalTransport
    from opstend.core.store import Store

    store = Store()
    far = RaftNode("far", ["a"], LocalTransport(), store)
    view = {"docs": {"node": {"far": {"id": "far"}}}, "meta": {}}
    assert (await far.handle_view(ViewRequest(5, "a", 40, ["a"], view))).success
    assert store.get("node", "far") and far.leader_id == "a" and far.commit_index == 40
    assert far.has_quorum
    # A new voter may lead before this node has heard that it has a vote.
    assert (await far.handle_view(ViewRequest(6, "b", 41, ["b"], view))).success
    assert far.voters == ["b"]
    assert not (await far.handle_view(ViewRequest(5, "a", 99, ["a"], view))).success
    newer = await far.handle_view(ViewRequest(2, "b", 3, ["b"], view, history=7))
    assert newer.success and far.history == 7 and far.term == 2
    refused = await far.handle_view(ViewRequest(50, "a", 99, ["a"], {"docs": {}}, history=0))
    assert not refused.success and refused.history == 7 and store.get("node", "far")
    # It is restored after a restart.
    again = RaftNode("far", ["a"], LocalTransport(), Store(), storage=far.storage)
    assert again.machine.get("node", "far") and again.history == 7 and again.voters == ["b"]


def test_a_node_that_had_everything_keeps_only_the_view(tmp_path):
    from opstend.cluster.node import Identity
    from opstend.config import Config
    from opstend.runtime import Runtime
    from opstend.secrets import DataKey

    Identity(tmp_path).bootstrap("home", "node-far", ["127.0.0.1"])
    DataKey.load_or_create(tmp_path / "cluster" / "data.key")
    rt = Runtime(Config.model_validate({"data_dir": str(tmp_path)}))
    sealed = rt.vault.seal("s1", "the-database-password", label="x", owner="y")
    rt.store.put("secret", "s1", sealed)
    rt.store.put("user", "anna", {"id": "anna", "password": "scrypt$marker-of-a-hash"})
    rt.store.delete("user", "anna")
    rt.store.delete("secret", "s1")  # what a view does: replaces the documents
    rt.keep_only_the_view()
    assert not (tmp_path / "cluster" / "data.key").exists()
    rt.store.put("secret", "s1", sealed)
    with pytest.raises(Exception):  # noqa: B017 - any: the key is gone
        rt.vault.reveal("s1")
    rt.store.delete("secret", "s1")
    rt.store.scrub()
    for file in tmp_path.glob("state.db*"):
        assert b"marker-of-a-hash" not in file.read_bytes(), file.name
    rt.keep_only_the_view()  # again: nothing to do
    # After a restart it still has no key, and none is made up on disk.
    Identity(tmp_path)._save_membership(["a"], {}, founder=False, view_only=True)
    Runtime(Config.model_validate({"data_dir": str(tmp_path)}))
    assert not (tmp_path / "cluster" / "data.key").exists()


async def test_which_nodes_may_decide_can_be_chosen():
    from opstend.cluster import placement
    from opstend.core.models import NodeState
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    doc = rt.store.get("node", "node-edge-01")
    doc["labels"] = {**doc.get("labels", {}), "external": "yes"}
    rt.store.put("node", "node-edge-01", doc)
    assert "only managed" in rt.controller_choice("node-edge-01", True)[0]
    mine = next(n for n in rt.fleet().nodes() if placement.may_vote(n))
    assert rt.controller_choice(mine.id, False) == []

    async def write(command):
        rt.store.apply(command)

    rt.write = write
    await rt.set_controller(mine.id, False)
    after = Node.model_validate(rt.store.get("node", mine.id))
    assert after.labels["voter"] == "no" and not placement.may_vote(after)
    assert after.state == NodeState(mine.state), "nothing else changes"
    for n in rt.fleet().nodes():
        if placement.may_vote(n):
            if not rt.controller_choice(n.id, False):
                await rt.set_controller(n.id, False)
    left = [n for n in rt.fleet().nodes() if placement.may_vote(n)]
    assert len(left) == 1 and "take over" in rt.controller_choice(left[0].id, False)[0]
    await rt.set_controller(mine.id, True)
    assert "voter" not in rt.store.get("node", mine.id)["labels"]


def test_the_choice_says_how_many_could_decide_afterwards():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        nodes = web.get("/api/cluster").json()["nodes"]
        first = next(n["id"] for n in nodes if n["labels"].get("external") != "yes")
        before = web.get(f"/api/cluster/nodes/{first}/controller?may=false").json()
        done = web.put(f"/api/cluster/nodes/{first}/controller", json={"may": False}).json()
        back = web.get(f"/api/cluster/nodes/{first}/controller?may=true").json()
        assert done["possible"] == before["possible"]
        assert back["possible"] == before["possible"] + 1
        assert bool(back["warnings"]) is (back["possible"] < 3)


async def test_a_node_on_a_view_removes_the_entry_of_a_removed_app(monkeypatch):
    """Regression (found in the lab): a removed app on a managed node kept showing as
    healthy, because its entry was not in the node's view and nobody else removes it.
    """
    from opstend.cluster import views
    from opstend.core.store import Store

    leader = Store()
    leader.put(
        "node",
        "node-far",
        {"id": "node-far", "name": "far", "host_id": "linux:far", "labels": {"external": "yes"}},
    )
    leader.put("workload", "gone", {"id": "gone", "host_id": "linux:far", "state": "removed"})
    leader.put(
        "service",
        "wl-gone",
        {"id": "wl-gone", "workload_id": "gone", "host_id": "linux:far", "name": "gone"},
    )
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.store.restore(views.view_for(leader, "node-far"))
    monkeypatch.setattr(rt, "own_hosts", lambda: ["linux:far"])
    written = []

    async def write(command):
        written.append(command)

    monkeypatch.setattr(rt, "write", write)
    await rt._watch_workloads()
    assert written == [{"op": "delete", "kind": "service", "id": "wl-gone"}]


def test_a_sender_that_goes_away_mid_message_is_no_error(cluster, caplog):
    """Seen in the lab: a leader replaced during a large message gave up sending it, and
    the receiver logged a traceback for it.
    """
    import asyncio

    _, as_node, _ = cluster
    client = as_node("node-nas")
    app = client.app
    sent: list = []
    messages = iter([{"type": "http.request", "body": b'{"term":', "more_body": True},
                     {"type": "http.disconnect"}])  # fmt: skip

    async def receive():
        return next(messages)

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "https", "path": "/cluster/raft/append", "raw_path": b"/cluster/raft/append",
        "query_string": b"", "root_path": "", "server": ("test", 443), "client": ("10.0.0.5", 1),
        "headers": [(b"content-type", b"application/json")],
    }  # fmt: skip
    with caplog.at_level("ERROR"):
        asyncio.run(app(scope, receive, send))
    assert sent[0]["status"] == 400
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


def test_an_agent_restarting_during_an_update_is_not_a_crash(cluster, monkeypatch):
    """The update restarts the agent, sometimes while a request is with it: the node
    answers plainly instead of failing with a traceback (seen in the 24 h soak)."""
    from opstend import agent

    rt, as_node, _ = cluster

    async def gone(self, argv, **kw):
        raise ConnectionError("the agent closed the connection without an answer")

    monkeypatch.setattr(agent.AgentRunner, "run", gone)
    monkeypatch.setattr(rt, "own_hosts", lambda: {HOST: None})
    leader = as_node("node-nas")
    answer = leader.post("/cluster/exec", json={"argv": ["true"]})
    assert answer.status_code == 503 and "did not answer" in answer.json()["detail"]
    started = leader.post("/cluster/self-update", json={"version": "1.0.0"})
    assert started.status_code == 200 and started.json()["code"] == 0


async def test_the_leader_tells_a_restarting_agent_from_an_unreachable_openbao(monkeypatch):
    import httpx

    from opstend.cluster.remote import ClusterRunner

    detail = {"value": ""}

    class Client:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def post(self, url, json):
            return httpx.Response(
                503, json={"detail": detail["value"]}, request=httpx.Request("POST", url)
            )

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    import ssl

    runner = ClusterRunner(lambda: "https://node:47471", ssl.create_default_context)
    detail["value"] = "OpenBao: no route to host"
    with pytest.raises(ConnectionRefusedError):
        await runner.run_with_secret(["podman", "secret", "create"], "apps/x/y")
    detail["value"] = "the agent of this machine did not answer"
    with pytest.raises(ConnectionError) as caught:
        await runner.run_with_secret(["podman", "secret", "create"], "apps/x/y")
    assert not isinstance(caught.value, ConnectionRefusedError), "never the fallback"
    with pytest.raises(ConnectionError):
        await runner.run(["true"])


def test_who_signed_in_is_told_to_a_controller_only(cluster):
    rt, as_node, _sent = cluster
    rt.audit.record("anna", "session.login", "user", detail={"from": "10.80.7.7"})
    rt.raft.voters = [*rt.raft.voters, "node-nas"]
    said = as_node("node-nas").post("/cluster/sign-ins")
    assert list(said.json()["addresses"]) == ["10.80.7.7"]
    assert as_node("node-vps").post("/cluster/sign-ins").status_code == 403


def test_only_the_leading_node_is_given_a_nodes_audit_log(cluster):
    rt, as_node, _ = cluster
    me = rt.config.node.id
    assert as_node("node-nas").post("/cluster/audit", json={}).status_code == 403
    given = as_node(me).post("/cluster/audit", json={})
    assert given.status_code == 200 and given.headers["content-type"] == "application/gzip"
    said = as_node(me).post("/cluster/audit", json={"size_only": True}).json()
    assert set(said) == {"bytes", "free", "finished_year"}


def test_a_booting_computer_hears_only_about_itself_and_only_from_a_working_leader(cluster):
    rt, as_node, _ = cluster
    for wid, host, gone in (("blog", "linux:nas", [HOST]), ("vault", HOST, ["linux:nas"])):
        doc = rt.store.get("workload", wid)
        rt.store.put("workload", wid, {**doc, "host_id": host, "abandoned_on": gone})

    def asked(name):
        # What the request says about who asks is not read: the certificate says it.
        return as_node(name).post("/cluster/boot-question", json={"node": "node-nas"}).json()

    assert asked("node-vps") == {"leader": True, "apps": ["blog"]}
    me = rt.config.node.id
    rt.raft.voters = [me, "node-x", "node-y"]  # none of which it hears
    assert asked("node-vps") == {"leader": False}, "cut off from the majority: an old leader"
    rt.raft.voters, rt.raft.role = [me], RaftRole.FOLLOWER
    assert asked("node-vps") == {"leader": False}
