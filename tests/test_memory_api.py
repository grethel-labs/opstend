"""GET /api/hosts/{id}/memory on the demo fleet, and what is said when a host cannot be asked."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from opstend.actions import LiveBackend
from opstend.api import memory_api
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime


@pytest.fixture
def client():  # type: ignore[no-untyped-def]
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        c.get("/api/session", headers={"accept-language": "en"})
        yield c


def test_the_demo_shows_classes_parts_and_events(client) -> None:  # type: ignore[no-untyped-def]
    host = next(h for h in client.get("/api/hosts").json() if h["platform"] == "linux")
    found = client.get(f"/api/hosts/{host['id']}/memory").json()
    assert found["known"]
    assert {r["name"]: r["class"] for r in found["rows"]}["mail-server"] == "unknown"
    assert sum(p["mb"] for p in found["parts"]) == found["memory"]["total_mb"]
    assert found["events"][0]["name"] == "cc1plus"


def test_an_unknown_host_is_not_found(client) -> None:  # type: ignore[no-untyped-def]
    assert client.get("/api/hosts/nobody/memory").status_code == 404


def test_an_agent_that_refuses_the_command_gives_no_facts() -> None:
    class Old:
        async def run(self, argv: list[str], **_: object) -> None:
            raise PermissionError("opstend is not allowed through the agent")

    backend = LiveBackend.__new__(LiveBackend)
    backend.linux = {"h": SimpleNamespace(runner=Old())}  # type: ignore[dict-item]
    assert asyncio.run(memory_api.facts_of(SimpleNamespace(backend=backend), "h")) is None  # type: ignore[arg-type]


def test_the_demo_shows_the_planned_order_and_what_is_there(client) -> None:  # type: ignore[no-untyped-def]
    host = next(h for h in client.get("/api/hosts").json() if h["platform"] == "linux")
    found = client.get(f"/api/hosts/{host['id']}/memory").json()
    assert found["would"][0]["name"] == "mail-server"
    assert found["found"]["slices"][0]["name"] == "ai.slice"


def test_the_order_is_offered_only_where_nothing_else_sets_one() -> None:
    there = {"systemd": True, "ours": False, "writers": [], "earlyoom": {"settings": None}}
    assert memory_api.switchable(there)["can"]
    assert not memory_api.switchable({**there, "writers": ["/etc/cron.d/x"]})["can"]
    assert not memory_api.switchable({**there, "earlyoom": {"settings": "-m 5"}})["can"]
    assert not memory_api.switchable({**there, "systemd": False})["can"]
    assert memory_api.switchable({**there, "ours": True, "writers": ["x"]})["can"]
    assert memory_api.switchable(None) is None
