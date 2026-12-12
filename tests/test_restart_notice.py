"""Before a self-update restarts the service, the web app hears of it."""

import asyncio
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.updates import selfupdate


def test_an_announced_restart_reaches_the_web_app(tmp_path, monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    root, real = tmp_path, selfupdate.announced
    monkeypatch.setattr(selfupdate, "announced", lambda: real(root))
    with TestClient(build_app(rt)) as client:
        events = rt.subscribe()
        asyncio.run(rt._watch_restart())
        assert client.get("/api/session").json()["restart"] is None

        selfupdate.announce(root, "9.9.9", 10)
        asyncio.run(rt._watch_restart())
        told = client.get("/api/session").json()["restart"]
        assert told["version"] == "9.9.9"
        at = datetime.fromisoformat(told["at"])
        assert timedelta(0) < at - datetime.now(UTC) <= timedelta(seconds=10)
        seen = [events.get_nowait() for _ in range(events.qsize())]
        assert {"type": "restart", **told} in seen
        # Said once, not every round.
        asyncio.run(rt._watch_restart())
        assert events.qsize() == 0

        (root / selfupdate.ANNOUNCED).unlink()
        asyncio.run(rt._watch_restart())
        assert client.get("/api/session").json()["restart"] is None
