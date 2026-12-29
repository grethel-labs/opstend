"""The packages of the other nodes are compared with the release each of them runs: asked
over the cluster port, believed only as far as they can be checked."""

from __future__ import annotations

import asyncio
import gzip
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from opstend.cluster import peers
from opstend.cluster.consensus import Role
from opstend.security import fleet, release
from opstend.updates import selfupdate
from test_release_coverage import NODES, client, getter, release_files
from test_vulnerability_data import FakeAdvisories, connect, rt, service  # noqa: F401  (fixtures)

FILES = {v: release_files(v) for v in ("1.1.0", "1.2.0")}
SAME = {"openssl": "3.0.11-1~deb12u2"}
REAL_SBOMS = release.verified_sboms  # before conftest keeps tests away from releases


@pytest.fixture(autouse=True)
def _signed_releases(no_release_downloads, monkeypatch):
    release._CACHE.clear()
    monkeypatch.setattr(release, "verified_sboms", REAL_SBOMS)
    monkeypatch.setattr(selfupdate, "verify_signature", lambda data, bundle: None)


def check(inventories, nodes=NODES):
    return asyncio.run(
        release.check(nodes, client(FakeAdvisories()), inventories=inventories, get=getter(FILES))
    )


def test_a_differing_package_on_another_node_is_named_with_the_node():
    result = check({"n1": ("1.2.0", SAME), "n3": ("1.2.0", {"openssl": "3.0.99"})})
    row = next(r for r in result.rows if r.version == "1.2.0")
    assert row.evidence == "mismatched" and row.compared == ["alpha", "gamma"]
    assert row.mismatched == ["gamma: openssl 3.0.99 (release: 3.0.11-1~deb12u2)"]
    finding = next(
        f for f in result.findings if f.target == "opstend/1.2.0" and "gamma:" in f.detail
    )
    assert "openssl 3.0.99" in finding.detail and finding.id.startswith("gap-")


def test_a_node_that_did_not_answer_is_not_compared_and_not_accused():
    result = check({"n1": ("1.2.0", SAME)})
    rows = {r.version: r for r in result.rows}
    assert rows["1.2.0"].compared == ["alpha"] and rows["1.2.0"].not_compared == ["gamma"]
    assert rows["1.1.0"].not_compared == ["beta"]
    assert not [f for f in result.findings if f.id.startswith("gap-")]


def test_each_node_is_held_against_the_version_it_reports_and_no_other():
    # Mid-rollout: two versions side by side are normal; an answer of another version
    # than the node's record says is no comparison.
    result = check({"n1": ("1.1.0", {"openssl": "1"}), "n2": ("1.1.0", SAME)})
    rows = {r.version: r for r in result.rows}
    assert rows["1.1.0"].compared == ["beta"] and rows["1.1.0"].mismatched == []
    assert rows["1.2.0"].compared == [] and rows["1.2.0"].not_compared == ["alpha", "gamma"]
    assert not [f for f in result.findings if f.id.startswith("gap-")]


@pytest.mark.parametrize(
    "packages",
    [
        {},
        {"open ssl; rm": "1"},
        {"openssl": "1\n2"},
        {"openssl": 1},
        {"a" * 200: "1"},
        {f"p{i}": "1" for i in range(release.MAX_PACKAGES + 1)},
        ["openssl"],
    ],
)
def test_an_answer_that_does_not_look_like_an_inventory_is_refused(packages):
    assert release.inventory_of({"version": "1.2.0", "packages": packages}) is None


def test_what_a_node_says_about_itself_carries_names_and_versions_only(monkeypatch):
    monkeypatch.setattr(release, "installed", lambda: {"openssl": "3", "bad name": "1", "x": ""})
    said = release.own_inventory()
    assert set(said) == {"version", "packages"} and said["packages"] == {"openssl": "3"}


def fake_cluster(monkeypatch, handler, ids=("n1", "n2", "n3")):
    nodes = [dict(n, features=[release.FEATURE]) for n in NODES if n["id"] in ids]
    urls = {i: f"https://{i}" for i in ids}
    monkeypatch.setattr(
        release, "_client", lambda runtime, node_id: httpx.AsyncClient(
            transport=httpx.MockTransport(handler))
    )  # fmt: skip
    me = SimpleNamespace(
        config=SimpleNamespace(node=SimpleNamespace(id="n1")),
        identity=object(),
        store=SimpleNamespace(meta=lambda key: httpx.Response(200, json=urls).text),
    )
    return me, nodes


def test_a_hanging_node_is_given_up_and_does_not_hold_up_the_others(monkeypatch):
    async def handler(request):
        if request.url.host == "n2":
            await asyncio.sleep(30)
        return httpx.Response(200, json={"version": "1.2.0", "packages": SAME})

    me, nodes = fake_cluster(monkeypatch, handler)
    monkeypatch.setattr(release, "ASK_SECONDS", 0.3)
    started = time.monotonic()
    found = asyncio.run(release.inventories(me, nodes))
    assert set(found) == {"n1", "n3"} and time.monotonic() - started < 5


def test_an_oversized_answer_and_an_older_node_are_left_out(monkeypatch):
    def handler(request):
        return httpx.Response(200, content=b" " * (release.MAX_ANSWER + 1))

    me, nodes = fake_cluster(monkeypatch, handler)
    nodes[2] = dict(nodes[2], features=[])
    assert set(asyncio.run(release.inventories(me, nodes))) == {"n1"}  # itself


def test_a_node_that_only_carries_out_cannot_ask_for_an_inventory():
    assert release.PACKAGES not in peers.RESTRICTED_MAY


def test_a_scan_that_lost_the_lead_is_not_stored_as_finished(rt, service, monkeypatch):  # noqa: F811
    async def scenario():
        await connect(rt)
        real = fleet.collect

        async def deposed(*args, **kwargs):
            done = await real(*args, **kwargs)
            rt.raft.role = Role.FOLLOWER
            return done

        monkeypatch.setattr(fleet, "collect", deposed)
        role = rt.raft.role
        rt.raft.role = Role.LEADER
        try:
            await fleet.run(rt)
        finally:
            rt.raft.role = role

    asyncio.run(scenario())
    assert fleet.state(rt.store)["finished"] is None
    assert not rt.store.list("finding")


def test_every_node_with_a_difference_is_named_at_least_once():
    """One node with many differences must not hide the others (#1140)."""
    lines = [f"alpha: p{i} 1 (release: 2)" for i in range(20)] + ["gamma: openssl 3 (release: 4)"]
    shown = release.shown_differences(lines)
    assert "gamma: openssl 3 (release: 4)" in shown
    assert len(shown) == 5 and shown[0] == lines[0]
    nodes = [f"n{i}: p 1 (release: 2)" for i in range(9)]
    assert release.shown_differences(nodes) == nodes


def test_a_compressed_answer_is_not_unpacked(monkeypatch):
    """A few kilobytes of gzip may unpack into gigabytes (#1140)."""
    asked = []

    def handler(request):
        asked.append(request.headers["accept-encoding"])
        body = gzip.compress(json.dumps({"version": "1.2.0", "packages": SAME}).encode())
        return httpx.Response(200, content=body, headers={"content-encoding": "gzip"})

    me, nodes = fake_cluster(monkeypatch, handler)
    assert set(asyncio.run(release.inventories(me, nodes))) == {"n1"}  # itself
    assert asked and set(asked) == {"identity"}
