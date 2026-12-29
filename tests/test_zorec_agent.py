"""The agent loop for people who leave, and models that write their thinking down."""

# ruff: noqa: F811 (the fixture `client` is imported)
import asyncio
import gc
import json
import time
from pathlib import Path

import pytest
from mcp import types

from opstend.zorec import answering, calls
from opstend.zorec.providers import Reply, without_thoughts
from opstend.zorec.settings import Capability
from test_zorec_p0 import Plain
from test_zorec_tools import Model, ask, asks, client, config  # noqa: F401

FOREIGN = json.loads((Path(__file__).parent / "data" / "zorec_languages.json").read_text())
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
        return types.CallToolResult(content=[types.TextContent(type="text", text="ok")])

    monkeypatch.setattr("mcp.client.client.Client.call_tool", slow_ok)
    model = Model(asks(("open_page", {}), ("fleet_overview", {})), Reply("never read", "m"))
    client.use(model)
    body = {"question": "Tell me about my machines, in detail"}
    assert leave(client, "/api/zorec", body, began) == [204]
    assert done == ["open_page"]  # ran to its end; the second never began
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


def test_a_failed_request_of_a_person_who_left_is_read():
    """Both happen at once: the request fails and the connection closes."""
    lost = []

    async def run():
        asyncio.get_running_loop().set_exception_handler(lambda _loop, c: lost.append(c))
        closed = asyncio.get_running_loop().create_future()

        async def fails():
            closed.set_result({"type": "http.disconnect"})
            raise RuntimeError("the model server broke off")

        with pytest.raises(answering.Left):
            await answering.during(answering.Watched(closed), fails)
        gc.collect()

    asyncio.run(run())
    assert lost == []


def tool(fake, running, order):
    """A stand-in for the MCP client's `call_tool` that notes what runs beside what."""

    async def call(self, name, arguments=None, **more):
        running.add(name)
        order.append((name, sorted(running)))
        await asyncio.sleep(fake)
        running.discard(name)
        return types.CallToolResult(content=[types.TextContent(type="text", text=f"{name} done")])

    return call


def test_reading_calls_run_together_and_the_same_call_once(client, monkeypatch):  # U-P1-02
    order: list = []
    monkeypatch.setattr("mcp.client.client.Client.call_tool", tool(1.0, set(), order))
    wanted = asks(("list_systems", {}), ("fleet_overview", {}), ("list_jobs", {}))
    again = asks(("list_jobs", {}), ("list_jobs", {}))
    model = Model(wanted, again, Reply("Read.", "m"))
    client.use(model)
    began = time.monotonic()
    ask(client, "Tell me about my machines, in detail")
    assert time.monotonic() - began < 2.5  # three seconds one after the other
    assert [name for name, _ in order] == ["list_systems", "fleet_overview", "list_jobs"]
    told = [m["content"] for m in model.chats[2]["messages"] if m["role"] == "tool"]
    assert told[-2:] == [calls.SAME] * 2  # both were already made in the step before


def test_a_changing_call_runs_alone_and_what_was_read_is_read_anew(client, monkeypatch):
    order: list = []
    monkeypatch.setattr("mcp.client.client.Client.call_tool", tool(0.05, set(), order))
    mixed = asks(
        ("list_jobs", {}), ("open_page", {}), ("open_page", {"page": "x"}), ("list_jobs", {})
    )
    client.use(Model(mixed, Reply("Done.", "m")))
    ask(client, "Tell me about my machines, in detail")
    assert [name for name, _ in order] == ["list_jobs", "open_page", "open_page", "list_jobs"]
    assert all(beside == [name] for name, beside in order)


def test_the_loop_stops_at_the_call_limit_and_says_what_is_open(client, monkeypatch):  # U-P1-01
    order: list = []
    monkeypatch.setattr("mcp.client.client.Client.call_tool", tool(0, set(), order))
    steps = [asks(*[("list_jobs", {"limit": n * 10 + i}) for i in range(10)]) for n in range(3)]
    model = Model(*steps, asks(("list_systems", {})), Reply("Twenty-four looked at.", "m"))
    client.use(model)
    got = ask(client, "Tell me about my machines, in detail")
    assert len(order) == calls.CALLS
    assert got["state"] == "limit" and "did not look up: Jobs" in got["text"]
    refused = [m for m in model.chats[3]["messages"] if m["role"] == "tool"][-1]
    assert refused["content"] == calls.NOT_RUN


@pytest.mark.parametrize(
    ("question", "seconds"),
    [("Tell me about my machines", 180), (FOREIGN["thorough"], 600)],
)
def test_the_time_for_a_question(question, seconds):
    assert calls.seconds_for(question) == seconds


def test_the_loop_stops_looking_when_the_time_is_up(client, monkeypatch):
    order, now = [], [0.0]
    monkeypatch.setattr(calls, "monotonic", lambda: now[0])

    def late(chat):
        now[0] += 1000  # the model needed this long to ask
        return asks(("list_jobs", {}), ("list_systems", {}))

    monkeypatch.setattr("mcp.client.client.Client.call_tool", tool(0, set(), order))
    client.use(Model(late, late, Reply("never read", "m"), Reply("never read", "m")))
    got = ask(client, "Tell me about my machines, in detail")
    assert len(order) == 2  # it may look once, however slow the model was
    assert got["state"] == "limit"


@pytest.mark.parametrize(
    ("said", "shown"),
    [
        ("The check fails. I am waiting for the output.", "The check fails."),
        (FOREIGN["waiting"], FOREIGN["not_waiting"]),
        ("The job is waiting for approval.", "The job is waiting for approval."),
    ],
)
def test_it_never_says_that_it_is_waiting(client, said, shown):
    client.use(Model(Reply(said, "m"), Reply(said, "m")))
    assert ask(client, "Tell me about the system nuc-a please")["text"] == shown


def giving(size, running=None, broken=()):
    """A stand-in for `call_tool` whose results are `size` characters long."""
    running = [] if running is None else running
    busy = set()

    async def call(self, name, arguments=None, **more):
        n = arguments.get("limit", 0)
        busy.add((name, n))
        running.append(len(busy))
        await asyncio.sleep(0.05)
        busy.discard((name, n))
        if n in broken:
            raise RuntimeError("the tool fell over")
        return types.CallToolResult(content=[types.TextContent(type="text", text="x" * size)])

    return call


def many(count):
    return asks(*[("list_jobs", {"limit": n}) for n in range(1, count + 1)])


def sent(chat):
    """The characters one request puts into the model's window."""
    tools = sum(len(t.description) + len(json.dumps(t.schema)) for t in chat["tools"])
    return len(chat["system"]) + tools + sum(len(str(m["content"])) for m in chat["messages"])


def test_many_large_results_of_one_step_fit_the_window(client, monkeypatch):
    monkeypatch.setattr("mcp.client.client.Client.call_tool", giving(20_000))
    cfg = config(context_tokens=16_384, max_reply_tokens=2048)
    model = Model(many(12), Reply("Read.", "m"), cfg=cfg)
    client.use(model)
    ask(client, "Tell me about my machines, in detail")
    assert sent(model.chats[1]) <= (16_384 - 2048) * 3
    told = [m["content"] for m in model.chats[1]["messages"] if m["role"] == "tool"]
    assert len(told) == 12 and all(text.endswith(calls.CUT) for text in told)
    assert len({len(text) for text in told}) <= 2  # they share alike


def test_at_most_six_calls_run_beside_each_other(client, monkeypatch):
    running: list[int] = []
    monkeypatch.setattr("mcp.client.client.Client.call_tool", giving(10, running))
    client.use(Model(many(20), Reply("Read.", "m")))
    ask(client, "Tell me about my machines, in detail")
    assert len(running) == 20 and max(running) == calls.AT_ONCE


def test_a_call_that_raises_fails_alone(client, monkeypatch):
    running: list[int] = []
    monkeypatch.setattr("mcp.client.client.Client.call_tool", giving(10, running, broken={2}))
    model = Model(many(4), Reply("Read.", "m"))
    client.use(model)
    assert ask(client, "Tell me about my machines, in detail")["text"] == "Read."
    told = [m for m in model.chats[1]["messages"] if m["role"] == "tool"]
    assert [m["is_error"] for m in told] == [False, True, False, False]
    assert told[1]["content"] == calls.FAILED


def test_no_call_waiting_for_its_turn_begins_once_the_person_left(client, monkeypatch):
    began, done = asyncio.Event(), []

    async def slow(self, name, arguments=None, **more):
        began.set()
        await asyncio.sleep(0.3)
        done.append(name)
        return types.CallToolResult(content=[types.TextContent(type="text", text="ok")])

    monkeypatch.setattr("mcp.client.client.Client.call_tool", slow)
    client.use(Model(many(10), Reply("never read", "m")))
    body = {"question": "Tell me about my machines, in detail"}
    assert leave(client, "/api/zorec", body, began) == [204]
    assert len(done) == calls.AT_ONCE


@pytest.mark.parametrize(
    "text",
    [
        'The log says "I am waiting for the lock." and nothing else.',
        "The line was `I will wait 30s` before the crash.",
        "```\nI am waiting for upstream\n```",
        "> I am waiting for the database",
    ],
)
def test_quoted_waiting_stays(text):
    assert answering.without_waiting(text) == text
    assert answering.without_waiting(f"{text}\nI am waiting for it.") == text
