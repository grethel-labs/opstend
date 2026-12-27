"""`POST /api/workloads/preview` is in the group `reads` of web/e2e/changing-calls.json: it
creates no job and no audit entry, changes no setting and nothing on a host. It may refresh
OpsTend's own picture of its hosts, and look up and check a public name. These tests hold
exactly those limits, in the three cases where the preview does more than compute."""

from __future__ import annotations

import dataclasses
import json
import socket
import time
from types import SimpleNamespace
from typing import Any

import pytest

from opstend.adapters.runner import Result
from test_entry_api import client  # noqa: F401

PUBLIC = "93.184.216.34"
ASK = {"adapter": "whoami", "id": "read-only", "name": "Read only", "environment": "production"}


class Host:
    """A host that writes down what it is asked."""

    def __init__(self, answer: str = "") -> None:
        self.answer = answer
        self.asked: list[tuple[list[str], bytes | None]] = []

    async def run(self, argv: list[str], **kw: Any) -> Result:
        self.asked.append((list(argv), kw.get("input_data")))
        return Result(argv, 0, self.answer, "")


@pytest.fixture
def quiet(client):  # noqa: F811
    """The demo without its own background work, which writes to the log whenever it likes: the
    loops stop (the cluster's consensus stays), then the jobs they had started run out."""

    def stop() -> int:
        loops = [t for t in client.rt._tasks if t.get_coro().__qualname__ == "Runtime._loop"]
        for task in loops:
            task.cancel()
        return len(loops)

    # Else a renamed loop would leave this without effect, and the flicker would be back unseen.
    assert client.portal.call(stop) >= 1, "no background loop found to stop"
    deadline = time.monotonic() + 30
    while any(j["state"] in ("running", "verifying") for j in client.get("/api/jobs").json()):
        assert time.monotonic() < deadline, "the demo's jobs do not end"
        time.sleep(0.05)


def stored(rt: Any) -> dict[tuple[str, str], str]:
    rows = rt.store._db.execute("SELECT kind, id, data FROM docs").fetchall()
    return {(kind, doc): data for kind, doc, data in rows}


def preview(c: Any, **more: Any) -> dict[str, Any]:
    """Ask for the preview; no job and no audit entry may come of it."""
    before = c.rt.audit.entries(limit=100_000), c.get("/api/jobs").json()
    answer = c.post("/api/workloads/preview", json={**ASK, **more})
    assert answer.status_code == 200, answer.text
    assert (c.rt.audit.entries(limit=100_000), c.get("/api/jobs").json()) == before
    return dict(answer.json())


@pytest.mark.usefixtures("quiet")
def test_a_preview_changes_nothing_that_is_stored(client):  # noqa: F811
    before = stored(client.rt)
    assert preview(client)["host"]
    assert stored(client.rt) == before


@pytest.mark.usefixtures("quiet")
def test_a_proxmox_host_is_looked_at_again_and_only_that_is_kept(client, monkeypatch):  # noqa: F811
    rt = client.rt
    host = preview(client)["host"]
    doc = rt.store.get("host", host)
    rt.store.put("host", host, {**doc, "facts": {**doc.get("facts", {}), "proxmox": "9.0"}})
    node = Host(json.dumps({"settings": {"storage": "local-lvm"}}))
    monkeypatch.setattr(rt, "machines", {host: SimpleNamespace(runner=node)})
    before = stored(rt)
    preview(client, host=host)
    after = stored(rt)
    changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
    assert changed == {("lxc_host", host)}
    assert [json.loads(data) for _, data in node.asked] == [{"action": "probe"}]


@pytest.mark.usefixtures("quiet")
def test_a_linux_host_is_only_asked_what_listens(client, monkeypatch):  # noqa: F811
    node = Host()
    monkeypatch.setattr(client.rt, "host_runner", lambda _id: node)
    before = stored(client.rt)
    preview(client)
    # What listens, and once more whether a ufw shuts containers in (#944): both only read.
    firewall = [data for argv, data in node.asked if argv[-1] == "guest-forward"]
    assert [json.loads(data or b"{}")["action"] for data in firewall] == ["look"]
    others = [(argv, data) for argv, data in node.asked if argv[-1] != "guest-forward"]
    assert others and {tuple(argv) for argv, _ in others} == {("ss", "-Htulnp")}
    assert all(data is None for _, data in others)
    assert stored(client.rt) == before


@pytest.mark.usefixtures("quiet")
def test_for_a_public_name_only_that_name_and_its_address_are_asked(client, monkeypatch):  # noqa: F811
    rt = client.rt
    adapter = rt.adapters()["whoami"].model_dump(mode="json")
    adapter["id"] = "hello"
    adapter["services"][0]["ports"][0].update(exposure="public", hostname="hello.workshop.example")
    rt.store.put("adapter", "hello", adapter)
    looked_up: list[str] = []
    connected: list[tuple[str, int]] = []

    def getaddrinfo(name: str, port: Any, family: int = 0, *a: Any, **kw: Any) -> list[Any]:
        looked_up.append(name)
        return (
            [(family, socket.SOCK_STREAM, 6, "", (PUBLIC, 0))] if family == socket.AF_INET else []
        )

    def connect(_self: Any, address: Any) -> None:
        connected.append(address[:2])
        raise ConnectionRefusedError

    ctx = rt.entry_ctx
    monkeypatch.setattr(rt, "entry_ctx", lambda: dataclasses.replace(ctx(), live=True))
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect)
    before = stored(rt)
    preview(client, adapter="hello", id="hello", name="Hello")
    assert set(looked_up) <= {"hello.workshop.example", PUBLIC}
    assert "hello.workshop.example" in looked_up
    assert connected and {address for address, _ in connected} == {PUBLIC}
    assert stored(rt) == before


@pytest.mark.usefixtures("quiet")
def test_the_check_of_a_name_before_publishing_only_asks(client, monkeypatch):  # noqa: F811
    """`POST /api/publications/preflight` is in `reads` too: it looks up the name, knocks at
    the entry's address and says what it found. No job, no audit entry, nothing stored."""
    rt = client.rt
    looked_up: list[str] = []
    connected: list[str] = []

    def getaddrinfo(name: str, port: Any, family: int = 0, *a: Any, **kw: Any) -> list[Any]:
        looked_up.append(name)
        return (
            [(family, socket.SOCK_STREAM, 6, "", (PUBLIC, 0))] if family == socket.AF_INET else []
        )

    def connect(_self: Any, address: Any) -> None:
        connected.append(address[0])
        raise ConnectionRefusedError

    ctx = rt.entry_ctx
    monkeypatch.setattr(rt, "entry_ctx", lambda: dataclasses.replace(ctx(), live=True))
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect)
    before = stored(rt), rt.audit.entries(limit=100_000), client.get("/api/jobs").json()
    body = {"hostname": "new.workshop.example", "certificate": "acme"}
    target = {**body, "kind": "guest", "guest": "pve:home:101", "port": 8096}
    for asked in (body, target):
        answer = client.post("/api/publications/preflight", json=asked)
        assert answer.status_code == 200, answer.text
    assert "new.workshop.example" in looked_up
    assert set(connected) <= {PUBLIC}
    assert (stored(rt), rt.audit.entries(limit=100_000), client.get("/api/jobs").json()) == before


@pytest.mark.usefixtures("quiet")
def test_the_path_check_of_the_network_only_reads(client):  # noqa: F811
    """`POST /api/network/explain` is in `reads` too: it follows the picture OpsTend has and
    says what it found. No job, no audit entry, nothing stored."""
    rt = client.rt
    before = stored(rt), rt.audit.entries(limit=100_000), client.get("/api/jobs").json()
    answer = client.post(
        "/api/network/explain", json={"src": "pve:home:101", "dst": "pve:home:104", "port": 80}
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["steps"]
    assert (stored(rt), rt.audit.entries(limit=100_000), client.get("/api/jobs").json()) == before
