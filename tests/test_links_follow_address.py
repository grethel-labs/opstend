"""A push message leads to the address its browser subscribed at. Where that is the IP
address of a node, it moves with the node (#1132)."""

import pytest

from opstend import webpush
from opstend.cluster import addresses, follow
from opstend.core.store import Store
from opstend.disaster import rebuild
from test_disaster import NOBODY, ClusterCA, a_payload
from test_follow_address import NEW, OLD
from test_follow_address import fleet as guest_fleet
from test_moved import B2, B, Fleet, _followed

OLD6, NEW6 = "fd00::50", "fd00::60"


def sub(ident: str, origin: str) -> dict:
    return {"id": ident, "endpoint": f"https://push.example.net/{ident}", "p256dh": "k",
            "auth": "a", "user": "anna", "origin": origin}  # fmt: skip


def moved(origin: str, moves: dict[str, str], held: tuple[str, ...] = ()) -> str:
    changed = addresses.repointed([sub("s", origin)], moves, held)
    return changed[0]["origin"] if changed else origin


@pytest.mark.parametrize(
    ("origin", "after"),
    [
        ("https://10.0.0.5", "https://10.0.0.9"),
        ("http://10.0.0.5:8443", "http://10.0.0.9:8443"),
        ("https://opstend.home.example:8443", "https://opstend.home.example:8443"),
        ("https://10.0.0.6:8443", "https://10.0.0.6:8443"),
        ("https://10.0.0.50", "https://10.0.0.50"),
    ],
    ids=["address", "scheme-and-port", "name", "another-address", "a-longer-one"],
)
def test_only_the_moved_address_is_rewritten(origin, after):
    assert moved(origin, {"10.0.0.5": "10.0.0.9"}) == after


@pytest.mark.parametrize(
    ("origin", "after"),
    [
        (f"https://[{OLD6}]:8443", f"https://[{NEW6}]:8443"),
        ("https://[FD00:0:0:0:0:0:0:50]", f"https://[{NEW6}]"),
    ],
)
def test_an_ipv6_address_keeps_its_brackets(origin, after):
    assert moved(origin, {OLD6: NEW6}) == after


def test_an_address_another_node_holds_now_is_left():
    assert moved("https://10.0.0.5", {"10.0.0.5": "10.0.0.9"}, ("10.0.0.5",)) == "https://10.0.0.5"


def test_a_node_known_by_a_name_moves_no_link():
    assert moved("https://a.example", {"a.example": "10.0.0.9"}) == "https://a.example"


async def test_a_reported_move_takes_the_links_along(monkeypatch, tmp_path):
    f = Fleet(monkeypatch, tmp_path)
    f.docs[webpush.KIND] = [sub("s", f"https://{B}:8443"), sub("t", "https://ops.example")]
    await _followed(f, "policy")
    assert [d["origin"] for d in f.docs[webpush.KIND]] == [
        f"https://{B2}:8443",
        "https://ops.example",
    ]


async def test_a_followed_machine_takes_the_links_along(monkeypatch):
    rt, jobs, _ = guest_fleet(monkeypatch)
    kept = rt.store.list
    subs = [sub("s", f"https://{OLD}")]

    def listed(kind):
        return list(subs) if kind == webpush.KIND else kept(kind)

    write = rt.write

    async def written(op):
        if op.get("kind") == webpush.KIND:
            subs[:] = [op["data"]]
        else:
            await write(op)

    rt.store.list, rt.write = listed, written
    await follow.tick(rt)
    await follow.apply(rt, jobs[0][0].steps[0].params, "policy")
    assert subs[0]["origin"] == f"https://{NEW}"


@pytest.mark.parametrize("taken", [False, True])
def test_recovery_under_a_new_address_takes_the_links_along(taken, tmp_path):
    payload = a_payload(ClusterCA.create("home"))  # node-b was at 10.0.0.2
    payload["state"]["docs"][webpush.KIND] = {"s": sub("s", "https://10.0.0.2:8443")}
    if taken:  # another controller was given that address since
        payload["state"]["docs"]["node"]["node-c"]["address"] = "10.0.0.2"
    rebuild.restore(
        tmp_path, payload, address="10.0.0.99", cluster_port=47471, take_over="b", network=NOBODY
    )
    origin = Store(tmp_path / "state.db").get(webpush.KIND, "s")["origin"]
    assert origin == ("https://10.0.0.2:8443" if taken else "https://10.0.0.99:8443")


UNREADABLE = {
    "port": "https://10.0.0.2:notaport",
    "port-out-of-range": "https://10.0.0.2:99999",
    "bracket": "https://[10.0.0.2",
    "missing": None,
    "not-text": 5,
}


def broken() -> dict[str, dict]:
    docs = {name: sub(name, str(origin)) for name, origin in UNREADABLE.items()}
    docs["not-text"]["origin"] = 5
    del docs["missing"]["origin"]
    return docs


def test_a_subscription_that_cannot_be_read_is_passed_over():
    docs = [*broken().values(), sub("good", "https://10.0.0.2")]
    changed = addresses.repointed(docs, {"10.0.0.2": "10.0.0.99"})
    assert [(d["id"], d["origin"]) for d in changed] == [("good", "https://10.0.0.99")]


def test_recovery_is_not_stopped_by_a_subscription_it_cannot_read(tmp_path):
    payload = a_payload(ClusterCA.create("home"))
    payload["state"]["docs"][webpush.KIND] = {**broken(), "good": sub("good", "https://10.0.0.2")}
    rebuild.restore(
        tmp_path, payload, address="10.0.0.99", cluster_port=47471, take_over="b", network=NOBODY
    )
    store = Store(tmp_path / "state.db")
    assert store.get(webpush.KIND, "good")["origin"] == "https://10.0.0.99"
    for name, doc in broken().items():
        assert store.get(webpush.KIND, name) == doc
