"""Removing machines, refusing their certificates, and keeping certificates valid."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.cluster import certificates, retire
from opstend.cluster.enrollment import ClusterCA, EnrollmentError, make_csr, new_key
from opstend.cluster.peers import REVOKED, is_revoked, peer_from_der, restricted
from opstend.config import Config
from opstend.core.models import Node, NodeState
from opstend.core.policy import Category, Governor, Policy
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.selfmanage.reconciler import Observations, Reconciler


def peer(ca, name="node-c", key=None):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    key = key or new_key()
    cert = ca.sign(make_csr(key, name, ["10.0.0.3"]))
    der = x509.load_pem_x509_certificate(cert).public_bytes(serialization.Encoding.DER)
    return peer_from_der(der), key


def test_certificates_issued_before_a_removal_are_refused_for_good():
    ca = ClusterCA.create("test")
    old, _ = peer(ca)
    store = Store(":memory:")
    assert not is_revoked(store, old)
    store.set_meta(REVOKED, f'{{"node-c": "{(datetime.now(UTC)).isoformat()}"}}')
    assert is_revoked(store, old)
    other, _ = peer(ca, "node-b")
    assert not is_revoked(store, other)
    # Joining again later gives a newer certificate, which is welcome.
    store.set_meta(
        REVOKED, f'{{"node-c": "{(datetime.now(UTC) - timedelta(hours=1)).isoformat()}"}}'
    )
    again, _ = peer(ca)
    assert not is_revoked(store, again)


def test_a_node_at_another_site_without_a_vote_cannot_command_others():
    ca = ClusterCA.create("test")
    asking, _ = peer(ca)
    store = Store(":memory:")
    assert restricted(store, ["node-a"], asking.node_id)  # unknown
    store.put("node", "node-c", Node(id="node-c", name="c", address="x"))
    assert not restricted(store, ["node-a"], asking.node_id)  # in the own network
    store.put(
        "node", "node-c", Node(id="node-c", name="c", address="x", labels={"external": "yes"})
    )
    assert restricted(store, ["node-a"], asking.node_id)
    assert not restricted(store, ["node-a", "node-c"], asking.node_id)


def test_only_ones_own_certificate_can_be_renewed():
    ca = ClusterCA.create("test")
    me, key = peer(ca)
    assert certificates.sign_renewal(ca, make_csr(key, "node-c", []), me)
    for csr in (make_csr(key, "node-a", []), make_csr(new_key(), "node-c", [])):
        with pytest.raises(EnrollmentError, match="its own"):
            certificates.sign_renewal(ca, csr, me)


def test_renewal_starts_early_and_not_all_at_once():
    days = {certificates.window(f"node-{i}") for i in range(40)}
    assert min(days) >= 30 and max(days) < 40 and len(days) > 4
    assert certificates.window("node-a", 90) == 90


def test_a_certificate_near_its_end_asks_for_a_person_in_time():
    reconciler = Reconciler(Governor(Policy()), engine=None)
    now = datetime(2026, 12, 1, tzinfo=UTC)
    fine = Node(id="a", name="a", address="x", cert_expires=now + timedelta(days=20))
    late = Node(id="b", name="b", address="x", cert_expires=now + timedelta(days=10))
    found = reconciler.propose(Observations(nodes=[fine, late]), now)
    mine = [p for p in found if p.key.startswith("certificate:")]
    assert [(p.key, p.steps, p.category) for p in mine] == [("certificate:b", [], Category.UPGRADE)]


def fleet(**state):
    store = Store(":memory:")
    for name in ("a", "b", "c"):
        node = Node(
            id=name,
            name=name,
            address="x",
            host_id=f"linux:{name}",
            state=state.get(name, NodeState.HEALTHY),
        )
        store.put("node", name, node)
        store.put("host", f"linux:{name}", {"id": f"linux:{name}", "name": name})
    store.put("guest", "g", {"id": "g", "host_id": "linux:c"})
    store.put("guest", "keep", {"id": "keep", "host_id": "linux:a"})
    store.put("backup", "k", {"id": "k", "node_id": "c", "workload_id": "w"})
    store.put(
        "workload", "w", {"id": "w", "name": "Wiki", "host_id": "linux:c", "state": "running"}
    )
    store.set_meta("peers", '{"a": "u", "c": "v"}')
    return store


def blockers(store, node="c", voters=("a", "b", "c"), leader="a"):
    return " ".join(retire.plan(store, node, list(voters), leader)["blockers"])


def test_removal_waits_for_what_would_break():
    store = fleet()
    assert "Move or remove them first: Wiki" in blockers(store)
    assert "leads the cluster" in blockers(store, "a")
    assert "too few voting nodes" in blockers(fleet(a=NodeState.DOWN, b=NodeState.DOWN), "b")
    store.put("vpn", "site", {"hub_node": "c", "peers": []})
    assert "VPN" in blockers(store)
    dead = retire.plan(fleet(c=NodeState.DOWN), "c", ["a", "b", "c"], "a")
    assert not dead["blockers"]  # a dead machine cannot move anything first
    text = " ".join(dead["effects"])
    assert (
        "marked as failed: Wiki" in text
        and "1 backup kept on it is lost" in text
        and "stolen" in text
    )


def test_removal_counts_half_votes_and_says_who_decides_afterwards():
    store = fleet()
    for name in ("a", "b", "c"):
        store.put("node", name, {**store.get("node", name), "features": ["half-vote"]})
    store.set_meta("arrivals", '{"b": {"at": "2026-01-01T00:00:00+00:00"}, '
                   '"c": {"at": "2026-02-01T00:00:00+00:00"}}')  # fmt: skip
    found = retire.plan(store, "c", ["a", "b", "c"], "a")
    # Two are left: b joined later and gets half a vote; a decides alone.
    assert found["warnings"] == [
        "After c is removed:",
        "If a fails, the cluster stops until it is back, or until you confirm that b may "
        "continue without it.",
    ]
    # On the way, a and b both vote fully for a moment: b must be healthy too.
    store.put("node", "b", {**store.get("node", "b"), "state": NodeState.DOWN})
    assert "too few voting nodes" in blockers(store)
    # The voter with half a vote leaves at once; the full one first gets a full partner.
    two = fleet(b=NodeState.DOWN)
    assert not retire.plan(two, "b", ["a", "b"], "a", weak="b")["blockers"]
    assert "too few voting nodes" in " ".join(
        retire.plan(fleet(a=NodeState.DOWN), "a", ["a", "b"], "b", weak="b")["blockers"]
    )
    # The leader of two is not taken over by the other: a person confirms that first.
    (blocker,) = retire.plan(fleet(), "a", ["a", "b"], "a", weak="b")["blockers"][:1]
    assert "the others cannot decide without it" in blocker and "on b " in blocker
    # Without half votes (an older version) two voters must both agree, as before.
    assert retire.plan(fleet(), "c", ["a", "b", "c"], "a")["warnings"] == [
        "After c is removed:",
        "If a fails, the cluster stops until it is back, or until you confirm that b may "
        "continue without it.",
        "If b fails, the cluster stops until it is back, or until you confirm that a may "
        "continue without it.",
    ]


async def test_forgetting_a_node_leaves_nothing_of_it_behind():
    store = fleet(c=NodeState.DOWN)

    async def write(command):
        return store.apply(command)

    store.set_meta("followed_addresses", json.dumps({"c": "10.0.0.9"}))
    result = await retire.forget(store, write, "c")
    assert store.meta("followed_addresses") == "{}"
    assert result == {"failed_applications": ["w"], "lost_backups": 1}
    assert store.get("node", "c") is None and store.get("host", "linux:c") is None
    assert [g["id"] for g in store.list("guest")] == ["keep"]
    app = store.get("workload", "w")
    assert app["state"] == "failed" and "was removed" in app["message"]
    assert app["i18n"]["message"]["t"].startswith("Its machine {name}")
    assert '"c"' not in store.meta("peers") and not store.list("backup")


def test_removing_a_node_is_a_job_through_the_api():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        nodes = client.get("/api/cluster").json()["nodes"]
        free = next(
            n
            for n in nodes
            if not client.get(f"/api/cluster/nodes/{n['id']}/removal").json()["blockers"]
        )
        job = client.post(f"/api/cluster/nodes/{free['id']}/remove").json()
        assert "refuse its certificate" in job["title"]
        client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
        for _ in range(100):
            if not any(n["id"] == free["id"] for n in client.get("/api/cluster").json()["nodes"]):
                break
            client.portal.call(asyncio.sleep, 0.05)
        assert free["id"] in rt.store.meta(REVOKED)
        assert client.get("/api/cluster/nodes/nope/removal").status_code == 404
