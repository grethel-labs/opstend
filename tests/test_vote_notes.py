"""What people read about votes: the Cluster page, and the previews of joining a second
node and of removing a controller (see cluster.vote_notes)."""

from opstend.cluster import quorum, vote_notes
from opstend.core.models import Node
from opstend.core.store import Store

NAMES = {"a": "cn-a", "b": "cn-b", "c": "cn-c", "x": "cn-x"}


def texts(votes, members=("a", "b")):
    return [o["text"] for o in vote_notes.outcomes(votes, NAMES, list(members))]


def test_two_nodes_say_what_happens_if_each_fails():
    assert texts(quorum.Votes.of("ab", "b")) == [
        "If cn-a fails, the cluster stops until it is back, or until you confirm that cn-b "
        "may continue without it.",
        "If cn-b fails, cn-a keeps working.",
    ]


def test_three_nodes_and_a_node_without_a_vote():
    assert texts(quorum.Votes.of("abc"), "abcx") == [
        "If cn-a fails, cn-b, cn-c keep working.",
        "If cn-b fails, cn-a, cn-c keep working.",
        "If cn-c fails, cn-a, cn-b keep working.",
        "If cn-x fails, the cluster keeps working: it does not vote.",
    ]
    assert texts(quorum.Votes.of("a"), "a") == [
        "If cn-a fails, the cluster stops until it is back."
    ]


def store_with(*nodes):
    store = Store()
    for n in nodes:
        store.put("node", n.id, n.model_dump(mode="json"))
    return store


def test_joining_a_second_node_warns_in_the_preview():
    store = store_with(Node(id="a", name="cn-a", address="x", state="healthy",
                            features=["half-vote"]))  # fmt: skip
    (warning,) = vote_notes.joining(store, ["a"])
    assert "half a vote" in warning and "If cn-a fails, the cluster stops" in warning
    # A third node changes nothing about a tie: no warning.
    store.put("node", "b", Node(id="b", name="cn-b", address="y", state="healthy")
              .model_dump(mode="json"))  # fmt: skip
    assert vote_notes.joining(store, ["a", "b"]) == []


def test_the_cluster_page_says_what_happens_if_each_node_fails():
    from fastapi.testclient import TestClient

    from opstend.api.app import build_app
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.get("/api/session")  # the demo signs in
        data = client.get("/api/cluster").json()
        assert [o["node"] for o in data["if_fails"]] == [n["id"] for n in data["nodes"]]
        assert all(o["text"].startswith("If ") for o in data["if_fails"])
        assert data["raft"]["votes"] == {v: 1.0 for v in data["raft"]["voters"]}
