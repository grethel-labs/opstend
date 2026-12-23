"""What the tests of Zorec and the page share: page data as the app sends it, a scripted
model that keeps what it was sent, and the demo behind the API."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.zorec import assistant
from opstend.zorec.providers import ProviderConfig, Reply

TYPED = "typed-by-a-person-77"  # made up for the test


def entry(id_, kind="fact", name="A name", **more):
    return {"id": id_, "parent": more.pop("parent", "page"), "kind": kind, "name": name, **more}


def page(*index, **more):
    return {"route": "#/apps/media-library", "title": "Media", "index": list(index), **more}


class Model:
    def __init__(self, *script, tools=True):
        self.config = ProviderConfig(
            id="lab", label="Lab", kind="openai", url="http://model/v1", model="m",
            context_tokens=64000 if tools else 8192,
        )  # fmt: skip
        self.script, self.chats = list(script), []

    @property
    def model(self):
        return self.config.model

    async def chat(self, system, messages, tools, max_tokens=None):
        self.chats.append({"system": system, "messages": [dict(m) for m in messages]})
        return self.script.pop(0) if self.script else Reply("fine", "m")

    async def complete(self, system, messages, max_tokens=None):
        return await self.chat(system, messages, [])

    def sent(self) -> str:
        return "\n".join(
            c["system"] + "\n" + "\n".join(str(m["content"]) for m in c["messages"])
            for c in self.chats
        )


@pytest.fixture
def client(monkeypatch):
    assistant._no_tools.clear()
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt

        def use(model):
            monkeypatch.setattr(type(rt), "provider", property(lambda _self: model))
            return model

        c.use = use
        yield c


def ask(client, raw, question="What does this page show me?", mode="read", **more):
    body = {"question": question, "mode": mode, "page": raw, **more}
    r = client.post("/api/zorec", json=body)
    assert r.status_code == 200, r.text
    return r.json()
