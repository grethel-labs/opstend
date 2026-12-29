"""GET /api/hosts/{id}/storage on the demo fleet, and what is said when a host cannot be
asked."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from opstend.actions import LiveBackend
from opstend.agent import check
from opstend.api import host_storage_api
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime


@pytest.fixture
def client():  # type: ignore[no-untyped-def]
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        c.get("/api/session", headers={"accept-language": "en"})
        yield c


def test_the_demo_shows_the_blocks_and_what_is_getting_full(client) -> None:  # type: ignore[no-untyped-def]
    host = next(h for h in client.get("/api/hosts").json() if h["platform"] == "linux")
    found = client.get(f"/api/hosts/{host['id']}/storage").json()
    levels = {n["name"]: n["level"] for n in found["nodes"]}
    assert found["known"] and levels["/"] == "low"
    assert levels["data"] == "ok" and levels["vg0"] is None


def test_an_unknown_host_is_not_found(client) -> None:  # type: ignore[no-untyped-def]
    assert client.get("/api/hosts/nobody/storage").status_code == 404


def test_the_level_follows_the_share_that_is_free() -> None:
    def said(**node):  # type: ignore[no-untyped-def]
        return host_storage_api.level({"kind": "filesystem", "size": 100, "used": 50, **node})

    assert said() == "ok" and said(used=91) == "low"
    assert said(free=9) == "low", "what services may still write counts"
    assert said(kind="pool", metadata_percent=95.0) == "low"
    assert said(used=None) is None and said(size=None) is None and said(kind="group") is None


def test_an_agent_that_refuses_the_command_gives_no_facts() -> None:
    class Old:
        async def run(self, argv: list[str], **_: object) -> None:
            raise PermissionError("opstend is not allowed through the agent")

    backend = LiveBackend.__new__(LiveBackend)
    backend.linux = {"h": SimpleNamespace(runner=Old())}  # type: ignore[dict-item]
    assert asyncio.run(host_storage_api.facts_of(SimpleNamespace(backend=backend), "h")) is None  # type: ignore[arg-type]


def test_the_agent_allows_the_command_without_any_argument() -> None:
    check(["opstend", "storage-facts"])
    with pytest.raises(PermissionError):
        check(["opstend", "storage-facts", "--anything"])
