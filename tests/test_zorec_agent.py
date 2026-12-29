"""The agent loop for people who leave, and models that write their thinking down."""

# ruff: noqa: F811 (the fixture `client` is imported)
import asyncio
import json

import pytest

from opstend.zorec.providers import Reply, without_thoughts
from opstend.zorec.settings import Capability
from test_zorec_p0 import Plain
from test_zorec_tools import Model, ask, asks, client  # noqa: F401

ROUTES = [
    ("/api/zorec", {"question": "Please list every system of the fleet"}),
    ("/api/zorec/console", {"question": "what is this", "target": "host:linux:nuc-a"}),
]


def leave(client, path, body, when: asyncio.Event) -> list[int]:
    """One request through the whole app whose connection closes once `when` is set.
    Returns the status codes sent."""
    status: list[int] = []

    async def run():
        sent = [{"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}]

        async def receive():
            if sent:
                return sent.pop()
            await when.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                status.append(message["status"])

        headers = {**client.headers, "content-type": "application/json"}
        headers["cookie"] = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
            "state": {},
        }
        async with asyncio.timeout(20):
            await client.app(scope, receive, send)

    client.portal.call(run)
    return status


def console_allowed(client):
    rt = client.rt
    allowed = {**rt.ai.capabilities, Capability.CONSOLE.value: True}
    client.portal.call(rt.save_ai, rt.ai.model_copy(update={"capabilities": allowed}))


@pytest.mark.parametrize("kind", [Model, Plain])
@pytest.mark.parametrize(("path", "body"), ROUTES)
def test_the_running_model_request_is_cancelled(client, path, body, kind):
    asked_, cancelled = asyncio.Event(), []

    class Endless(kind):
        async def chat(self, system, messages, tools, max_tokens=None):
            return await self.complete(system, messages)

        async def complete(self, system, messages, max_tokens=None):
            asked_.set()
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                cancelled.append(True)
                raise
            return Reply("too late", "m")

    if kind is Plain:
        del Endless.chat
    client.use(Endless())
    console_allowed(client)
    assert leave(client, path, body, asked_) == [204 if path == "/api/zorec" else 200]
    assert cancelled == [True]


def test_a_tool_call_that_began_ends_and_no_further_one_begins(client, monkeypatch):
    """A call may prepare a job: it happens whole or not at all."""
    began, done = asyncio.Event(), []

    async def slow_ok(self, name, arguments=None, **more):
        began.set()
        await asyncio.sleep(0.3)
        done.append(name)
        from mcp import types

        return types.CallToolResult(content=[types.TextContent(type="text", text="ok")])

    monkeypatch.setattr("mcp.client.client.Client.call_tool", slow_ok)
    model = Model(asks(("list_systems", {}), ("fleet_overview", {})), Reply("never read", "m"))
    client.use(model)
    body = {"question": "Tell me about my machines, in detail"}
    assert leave(client, "/api/zorec", body, began) == [204]
    assert done == ["list_systems"]  # ran to its end; the second never began
    assert len(model.chats) == 1


@pytest.mark.parametrize(
    ("said", "shown"),
    [
        ("<think></think>\n\nThe disk is full.", "The disk is full."),
        ("<think>\n\n</think>", ""),
        ("<think>I look.\nThen I see.</think>\nThe disk is full.", "The disk is full."),
        ("<Thinking>a</Thinking> <think>b</think> Yes.", "Yes."),
        ("<think>The length limit ends me in the mid", ""),
        ("I was told to look at the disk.\n</think>\n\nThe disk is full.", "The disk is full."),
        ("Reasoning models write `<think>` first.", "Reasoning models write `<think>` first."),
        ("Close it with </think> and go on.", "Close it with </think> and go on."),
        ("Example:\n<think>\nx\n</think>\nDone.", "Example:\n<think>\nx\n</think>\nDone."),
        (" and the rest of a sentence", " and the rest of a sentence"),
    ],
)
def test_thinking_is_not_part_of_the_answer(said, shown):
    assert without_thoughts(said) == shown
    assert Reply(said, "m").text == shown


@pytest.mark.parametrize("kind", [Model, Plain])
def test_an_answer_of_thoughts_alone_is_never_shown(client, kind):
    client.use(kind(Reply("<think>only this</think>", "m")))
    text = ask(client, "Tell me about the system nuc-a please")["text"]
    assert "think" not in text and text
