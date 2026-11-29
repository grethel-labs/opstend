"""A node at another site only carries out. What it asks of the cluster is checked
against its own certificate, and everything not listed is refused.
"""

import copy

import pytest
from fastapi.testclient import TestClient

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
