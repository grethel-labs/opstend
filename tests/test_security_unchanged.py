"""The security page is not sent again while nothing in it changed (RFC 9110, `ETag` and
`If-None-Match`), and the two long answers go out compressed."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from opstend.api import unchanged
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.models import Finding
from opstend.runtime import Runtime


@pytest.fixture
def client(monkeypatch):
    async def still(*_args, **_kwargs):  # the demo must not change anything between two asks
        await asyncio.Event().wait()

    monkeypatch.setattr(Runtime, "_loop", still)
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        c.headers["x-csrf-token"] = c.get("/api/session").json()["csrf"]
        c.headers["accept-language"] = "en"
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def ask(client, tag: str = "", **headers):
    if tag:
        headers["if-none-match"] = tag
    return client.get("/api/security", headers=headers)


def test_unchanged_it_is_not_sent_again(client):
    first = ask(client)
    assert first.status_code == 200
    assert first.headers["cache-control"] == "private, no-cache"
    again = ask(client, first.headers["etag"])
    assert (again.status_code, again.content) == (304, b"")
    assert again.headers["etag"] == first.headers["etag"]
    strong = first.headers["etag"].removeprefix("W/")
    assert ask(client, f'"other", {strong}').status_code == 304  # the weak comparison
    assert ask(client, '"other"').status_code == 200


def a_finding(rt: Runtime) -> None:
    found = Finding(id="new", target="workload/kuma", kind="vulnerability", severity="low",
                    title="t")  # fmt: skip
    rt.store.put("finding", found.id, found)


def a_finding_gone(rt: Runtime) -> None:
    rt.store.delete("finding", rt.store.list("finding")[0]["id"])


def another_name(rt: Runtime) -> None:
    doc = rt.store.get("workload", "kuma")
    assert doc is not None
    rt.store.put("workload", "kuma", {**doc, "name": "Another name"})


def another_scan(rt: Runtime) -> None:
    rt.store.set_meta("security.scan", '{"used": "service", "hosts": 7}')


@pytest.mark.parametrize("change", [a_finding, a_finding_gone, another_name, another_scan])
def test_after_a_change_it_is_sent_again(client, change):
    first = ask(client)
    change(client.rt)
    after = ask(client, first.headers["etag"])
    assert after.status_code == 200
    assert after.headers["etag"] != first.headers["etag"]
    assert after.json() != first.json()


def test_another_language_or_program_is_another_answer(client, monkeypatch):
    tag = ask(client).headers["etag"]
    assert client.put("/api/session/lang", json={"lang": "de"}).status_code == 200
    german = ask(client, tag)
    assert german.status_code == 200
    tag = german.headers["etag"]
    assert ask(client, tag).status_code == 304
    with monkeypatch.context() as newer:
        newer.setattr(unchanged, "__version__", "999.0.0")
        assert ask(client, tag).status_code == 200


def test_without_a_session_a_tag_says_nothing(client, monkeypatch):
    tag = ask(client).headers["etag"]
    client.cookies.clear()
    monkeypatch.setattr(client.rt, "demo", False)
    assert ask(client, tag).status_code == 401


@pytest.mark.parametrize("path", ["/api/security", "/api/jobs"])
def test_the_long_answers_are_compressed_where_the_reader_can_take_it(client, path):
    for i in range(50):
        found = Finding(id=f"f{i}", target="h", kind="vulnerability", severity="low",
                        title="the same words again and again")  # fmt: skip
        client.rt.store.put("finding", found.id, found)
    if path == "/api/jobs":
        client.post(
            "/api/jobs",
            json={
                "title": "x" * 2000,
                "target": "host/edge-01",
                "steps": [{"action": "host.patch", "params": {}}],
            },
        )
    packed = client.get(path, headers={"accept-encoding": "gzip"})
    plain = client.get(path, headers={"accept-encoding": "identity"})
    assert packed.headers["content-encoding"] == "gzip"
    assert "Accept-Encoding" in packed.headers["vary"]
    assert "content-encoding" not in plain.headers
    assert packed.json() == plain.json()


def test_nothing_else_is_compressed(client):
    for path in ("/api/overview", "/api/workloads", "/api/session"):
        answer = client.get(path, headers={"accept-encoding": "gzip"})
        assert "content-encoding" not in answer.headers, path
