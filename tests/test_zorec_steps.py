"""What Zorec says it is doing while a question runs, and stopping it."""

# ruff: noqa: F811 (the fixture `client` is imported)
import asyncio
import json
import logging
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi import HTTPException

from opstend import i18n
from opstend.api import zorec_api
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.zorec import answering, assistant
from opstend.zorec.providers import OpenAICompatible, Reply
from test_zorec_tools import Model, asks, client, config  # noqa: F401

STREAM = {"accept": "application/x-ndjson"}
QUESTION = {"question": "Tell me about my machines, in detail"}


def tr_in(lang, text):
    token = i18n.current.set(lang)
    try:
        return str(i18n.tr(text))
    finally:
        i18n.current.reset(token)


def lines(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert response.headers["x-accel-buffering"] == "no"
    return [json.loads(line) for line in response.text.splitlines()]


def test_the_steps_come_first_and_the_answer_last(client):
    client.use(Model(asks(("list_systems", {"limit": 2})), Reply("Five.", "m")))
    said = lines(client.post("/api/zorec", json=QUESTION, headers=STREAM))
    assert said[-1]["type"] == "answer" and said[-1]["text"] == "Five."
    assert said[-1]["used"] == ["Systems"]
    steps = [(s["n"], s["state"], s["text"]) for s in said[:-1]]
    assert (1, "running", "Asking the model") in steps
    assert (2, "running", "Looking up: Systems") in steps
    assert (2, "done", "Looking up: Systems") in steps
    assert (3, "running", "Asking the model (round 2)") in steps


def test_without_the_header_the_answer_is_as_before(client):
    client.use(Model(Reply("Five.", "m")))
    response = client.post("/api/zorec", json=QUESTION)
    assert response.json()["text"] == "Five."
    assert response.headers["content-type"] == "application/json"


def test_a_line_names_the_object_and_no_text_of_the_model(client):
    secret = "hunter2 password"
    client.use(
        Model(
            asks(("diagnose_object", {"id": "kuma"}), ("list_systems", {"search": secret})),
            Reply("Done.", "m"),
        )
    )
    said = lines(client.post("/api/zorec", json=QUESTION, headers=STREAM))
    texts = [s["text"] for s in said[:-1]]
    assert "Looking up: What is wrong with it (Uptime Kuma)" in texts
    assert not any("hunter2" in text for text in texts)
    assert all(len(text) <= 80 for text in texts)


def test_a_call_that_fails_is_a_line_too(client):
    client.use(Model(asks(("diagnose_object", {"id": "nothing-here"})), Reply("No.", "m")))
    said = lines(client.post("/api/zorec", json=QUESTION, headers=STREAM))
    assert [s["state"] for s in said[:-1] if "wrong" in s["text"]] == ["running", "failed"]


def test_a_long_wait_is_kept_alive(client, monkeypatch):
    monkeypatch.setattr(zorec_api, "KEEPALIVE", 0.05)

    class Slow(Model):
        async def chat(self, system, messages, tools, max_tokens=None):
            await asyncio.sleep(0.3)
            return Reply("Late.", "m")

    client.use(Slow())
    said = lines(client.post("/api/zorec", json=QUESTION, headers=STREAM))
    assert {"type": "keepalive"} in said and said[-1]["text"] == "Late."


def test_a_request_that_will_not_end_is_waited_for_only_so_long(monkeypatch, caplog):
    monkeypatch.setattr(answering, "CANCEL_WAIT", 0.1)

    async def stubborn():
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.sleep(1)

    async def run():
        left = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_later(0.05, left.set_result, {"type": "http.disconnect"})
        began = time.monotonic()
        try:
            await answering.during(answering.Watched(left), stubborn)
        except answering.Left:
            return time.monotonic() - began

    with caplog.at_level(logging.WARNING):
        assert asyncio.run(run()) < 0.8
    assert "did not end" in caplog.text


def test_closing_the_stream_ends_the_model_request_on_a_real_server(monkeypatch):
    assistant._no_tools.clear()
    asked, cancelled = threading.Event(), threading.Event()

    class Endless(Model):
        async def chat(self, system, messages, tools, max_tokens=None):
            asked.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return Reply("too late", "m")

    model = Endless()
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    monkeypatch.setattr(type(rt), "provider", property(lambda _self: model))
    server = uvicorn.Server(uvicorn.Config(build_app(rt), port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(500):
            if server.started:
                break
            time.sleep(0.02)
        port = server.servers[0].sockets[0].getsockname()[1]
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10) as http:
            session = http.get("/api/session").json()
            headers = {**STREAM, "x-csrf-token": session["csrf"]}
            with http.stream("POST", "/api/zorec", json=QUESTION, headers=headers) as response:
                first = json.loads(next(response.iter_lines()))
                assert first["type"] == "step"
                assert asked.wait(5)
        assert cancelled.wait(5), "the model is still being asked"
    finally:
        server.should_exit = True
        thread.join(10)


@pytest.mark.parametrize(
    "body",
    [
        "request (18108 tokens) exceeds the available context size (16384 tokens), try increasing it",
        '{"error": {"code": "context_length_exceeded"}}',
        "This model's maximum context length is 8192 tokens.",
    ],
)
def test_a_question_too_long_for_the_model_is_said_plainly(client, body):
    def answer(request):
        return httpx.Response(400, text=body)

    model = OpenAICompatible(config(), "k", httpx.MockTransport(answer))
    client.use(model)
    got = client.post("/api/zorec", json=QUESTION).json()
    assert "context window" in got["text"] and "400" not in got["text"]
    assert got["state"] == "limit"


def test_steps_and_the_error_line_speak_the_persons_language(client, monkeypatch):
    client.use(Model(asks(("list_systems", {})), Reply("Five.", "m")))
    german = {**STREAM, "accept-language": "de"}
    client.cookies.clear()
    session = client.get("/api/session", headers={"accept-language": "de"}).json()
    client.headers["x-csrf-token"] = session["csrf"]
    # A question whose words tell no language: the person's own holds.
    said = lines(client.post("/api/zorec", json={"question": "kuma ?"}, headers=german))
    assert said[0]["text"] == tr_in("de", "Asking the model")

    async def breaks(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(assistant.Zorec, "ask", breaks)
    said = lines(client.post("/api/zorec", json=QUESTION, headers=german))
    assert said == [{"type": "error", "status": 500, "detail": tr_in("de", "The question failed.")}]


def test_a_refusal_keeps_its_own_words(client, monkeypatch):
    async def refuses(*_args, **_kwargs):
        raise HTTPException(429, "Too many questions, wait a minute.")

    monkeypatch.setattr(assistant.Zorec, "ask", refuses)
    said = lines(client.post("/api/zorec", json=QUESTION, headers=STREAM))
    assert said == [
        {"type": "error", "status": 429, "detail": "Too many questions, wait a minute."}
    ]
