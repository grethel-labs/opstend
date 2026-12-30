"""Phase P0 of `docs/design-zorec-agent-tests.md`: long replies, long command results,
the navigation order, and the language of the answer."""

# ruff: noqa: F811 (the fixture `client` is imported)
import asyncio
import json
from pathlib import Path

import httpx
import pytest

from opstend import model_sizing
from opstend.api import zorec_api
from opstend.zorec import agent, answering, assistant
from opstend.zorec.providers import Kind, Ollama, OpenAICompatible, Reply, ToolCall
from opstend.zorec.settings import Capability
from test_zorec_tools import Model, ask, client, config  # noqa: F401


class Plain(Model):
    """A model without tools: every call is `complete`, scripted."""

    chat = None  # type: ignore[assignment]

    def __init__(self, *script):
        super().__init__(*script, cfg=config(context_tokens=8192))

    async def complete(self, system, messages, max_tokens=None):
        self.completions.append({"system": system, "messages": list(messages)})
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    def __getattribute__(self, name):
        if name == "chat":
            raise AttributeError(name)
        return super().__getattribute__(name)


def cut(text, calls=()):
    return Reply(text, "m", cut=True, tool_calls=list(calls))


def test_the_reply_budget_of_an_engine_is_long_enough():  # U-P0-01
    for context in (32_768, 65_536, 262_144):
        assert model_sizing.reply_budget(context) >= 4096


@pytest.mark.parametrize("kind", [Model, Plain])
def test_a_reply_cut_off_is_continued_once_without_repeating(client, kind):  # U-P0-02
    first = "The disk of nuc-a is almost full because the backups"
    model = kind(cut(first), Reply("because the backups are never pruned.", "m"))
    client.use(model)
    answer = ask(client, "Why is the disk of nuc-a full today?")
    assert (
        answer["text"] == "The disk of nuc-a is almost full because the backups are never pruned."
    )
    calls = model.chats if kind is Model else model.completions
    assert len(calls) == 2
    # The unfinished word is not shown to the model: it writes it again.
    shown = first.removesuffix("backups")
    assert calls[1]["messages"][-2] == {"role": "assistant", "content": shown}
    assert calls[1]["messages"][-1]["content"] == answering.GO_ON


@pytest.mark.parametrize("kind", [Model, Plain])
def test_continuing_ends_at_the_limit_and_the_answer_says_so(client, kind):
    model = kind(*[cut(f"Part number {n} of a long list. ") for n in range(4)])
    client.use(model)
    answer = ask(client, "Please list every system of the fleet")
    assert "Part number 3" in answer["text"]
    assert "cut off at the model's length limit" in answer["text"]
    assert not model.script


def test_a_tool_call_cut_off_is_never_run(client, monkeypatch):
    half = ToolCall("c0", "get_system", {"id": "nuc"})
    model = Model(cut("", [half]), Reply("I did not look it up.", "m"))
    client.use(model)
    ran = []
    monkeypatch.setattr(
        "mcp.client.client.Client.call_tool", lambda self, *a, **k: ran.append(a), raising=False
    )
    answer = ask(client, "Tell me about the system nuc-a")
    assert answer["text"] == "I did not look it up." and not ran
    again = model.chats[1]["messages"][-1]
    assert again == {"role": "user", "content": answering.CUT_CALL}
    assert all(m.get("role") != "tool" for m in model.chats[1]["messages"])


@pytest.mark.parametrize("kind", [Model, Plain])
def test_an_answer_that_is_all_length_and_no_word_says_so(client, kind):
    client.use(kind(cut("")))
    answer = ask(client, "Please list every system of the fleet")
    assert "wrote no answer" in answer["text"]
    assert "narrower question" in answer["text"]
    assert "nothing to add" not in answer["text"] and "Ask me to go on" not in answer["text"]


def test_half_a_block_of_commands_is_not_read(client):
    text = 'I will check.\n```run\n[{"target": "nuc-a", "command": "rm -rf /tm'
    client.use(Plain(cut(text), cut(""), cut(""), cut("")))
    answer = ask(client, "Check the temporary files of nuc-a please")
    assert answer["commands"] == [] and "```" not in answer["text"]
    assert "I will check." in answer["text"]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/zorec", {"question": "Please list every system of the fleet"}),
        ("/api/zorec/console", {"question": "what is this", "target": "host:linux:nuc-a"}),
    ],
)
def test_a_person_who_closes_the_connection_is_not_answered_further(client, path, body):
    """Through the whole app, not a stand-in for the question: a middleware in front of it
    hides a closed connection from `Request.is_disconnected`."""

    class Slow(Plain):
        async def complete(self, system, messages, max_tokens=None):
            self.completions.append(messages)
            await asyncio.sleep(0.2)
            return cut("A part of a long list. ")

    model = Slow()
    client.use(model)
    rt = client.rt
    allowed = {**rt.ai.capabilities, Capability.CONSOLE.value: True}
    client.portal.call(rt.save_ai, rt.ai.model_copy(update={"capabilities": allowed}))
    status = []

    async def leave_early():
        sent = [{"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}]

        async def receive():
            if sent:
                return sent.pop()
            await asyncio.sleep(0.05)
            return {"type": "http.disconnect"}

        async def send(message):
            status.append(message.get("status"))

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
        await client.app(scope, receive, send)

    client.portal.call(leave_early)
    assert status[0] == (204 if path == "/api/zorec" else 200)  # nobody reads an answer
    assert len(model.completions) == 1


def test_nothing_is_continued_for_a_person_who_left():
    async def gone():
        return True

    async def send(messages):
        raise AssertionError("asked again")

    reply = asyncio.run(answering.whole(send, [], cut("half"), gone))
    assert reply.text == "half" and reply.cut


@pytest.mark.parametrize(
    ("first", "more", "joined"),
    [
        ("Soll ich d", "ie Logs ansehen?", "Soll ich die Logs ansehen?"),
        ("The backup of the", " database failed.", "The backup of the database failed."),
        ("x" * 50, "x" * 50 + " and then", "x" * 50 + " and then"),
        ("one two three four", "three four five", "one two three four five"),
    ],
)
def test_the_seam_has_no_text_twice(first, more, joined):
    assert answering.join(first, more) == joined


@pytest.mark.parametrize(
    ("cut_off", "more", "whole_text"),
    [
        # Inside a word: the word is written again, never glued to the next one.
        ("Choose a target or", "or a second one.", "Choose a target or a second one."),
        ("The backups cov", "cover all data.", "The backups cover all data."),
        ("It runs. Then it che", "Then it checks.", "It runs. Then it checks."),
        ("Steps:\n- save\n- che", "- check", "Steps:\n- save\n- check"),
        ("```\nif x:\n    ru", "    run()\n```", "```\nif x:\n    run()\n```"),
        ("It is done. Nex", "\n\nNext part.", "It is done.\n\nNext part."),
    ],
)
def test_a_reply_cut_inside_a_word_goes_on_cleanly(cut_off, more, whole_text):
    async def send(messages):
        return Reply(more, "m")

    assert asyncio.run(answering.whole(send, [], cut(cut_off))).text == whole_text


def test_a_paragraph_written_again_is_there_once():
    paragraph = (
        "To begin, choose hardware that is reliable and has enough memory for the work. " * 6
    )
    asked = []

    async def send(messages):
        asked.append(messages)
        return cut(paragraph + "Once you ha")

    got = asyncio.run(answering.whole(send, [], cut("First this. " + paragraph + "Once y")))
    assert got.text == "First this. " + paragraph + "Once you ha" and got.cut
    assert len(asked) == 2  # a second copy of the same ends the asking


def test_a_cut_reply_that_cannot_go_on_is_kept_as_it_is():
    async def send(messages):
        return Reply("", "m")

    assert asyncio.run(answering.whole(send, [], cut("All but the la"))).text == "All but the la"


@pytest.mark.parametrize(("window", "reply"), [(4096, 800), (16_384, 4096), (131_072, 4096)])
def test_results_fit_the_models_window_and_keep_their_headings(client, window, reply):
    heads = [f"$ journalctl -u part-{n}   (nuc-a, exit {n})" for n in range(4)]
    lines = "".join(f"line {n:05}\n" for n in range(2000))
    results = [f"{heads[n]}\n{lines[:2500]}END-{n}" for n in range(3)]
    results += [f"{heads[3]}\n{lines[:20_000]}END-3", "$ true   (nuc-a, exit 0)\nSHORT"]
    # A window too small for tools takes `complete`, with the fleet's data around it.
    model = (Model if window >= agent.TOOLS_FROM_TOKENS else Plain)(Reply("Read.", "m"))
    model.config = config(context_tokens=window, max_reply_tokens=reply)
    client.use(model)
    response = client.post(
        "/api/zorec", json={"question": "Results of the commands:", "results": results}
    )
    assert response.status_code == 200, response.text
    sent = (model.chats or model.completions)[0]["messages"][-1]["content"]
    part = sent[sent.index("Results of the commands:") :]
    assert len(part) <= answering.room(window, reply) + 500
    for n, head in enumerate(heads):
        # The heading, then the end of this command's output and no other's.
        assert f"{head}\n" in sent and f"END-{n}" in sent.split(head)[1].split("$ ")[0]
    assert "(nuc-a, exit 0)\nSHORT" in sent  # a short one stays whole
    whole = [r in sent for r in results[:3]]
    if window > 100_000:
        assert all(whole)  # 2 500 characters each are far from its limits
    elif window < 8000:
        assert not any(whole) and "characters are left out here" in sent


def test_many_results_in_a_small_window_each_keep_their_heading():
    results = [f"$ {'x' * 900} {n}   (nuc-a, exit {n})\n{'y' * 5000}" for n in range(20)]
    text = answering.asked("Results:", results, answering.room(4096, 800))
    assert all(f"{n}   (nuc-a, exit {n})" in text for n in range(20))
    assert len(text) < 2 * answering.room(4096, 800)


def test_the_room_for_fleet_data_counts_the_question_and_its_results():
    provider = Model(cfg=config(context_tokens=8192, max_reply_tokens=800))
    assert assistant.Zorec.budget(provider, "s", []) == 14_745  # 60 % of the window
    assert assistant.Zorec.budget(provider, "s", [], "q" * 9000) == 12_576  # what is left
    assert assistant.Zorec.budget(provider, "s", [], "q" * 30_000) == 600


@pytest.mark.parametrize("result", ["http.disconnect", "http.request", RuntimeError("broken")])
def test_a_connection_that_cannot_be_read_does_not_end_the_answer(result):
    class Asked:
        async def receive(self):
            if isinstance(result, Exception):
                raise result
            return {"type": result}

    async def run():
        async with zorec_api.leaving(Asked()) as gone:
            await asyncio.sleep(0.01)
            return await gone()

    assert asyncio.run(run()) is (result == "http.disconnect")


def test_every_provider_says_when_the_length_limit_ended_a_reply():
    def openai(request):
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "a"}, "finish_reason": "length"}]}
        )

    def ollama(request):
        return httpx.Response(200, json={"message": {"content": "a"}, "done_reason": "length"})

    for provider, handler in ((OpenAICompatible, openai), (Ollama, ollama)):
        kind = Kind.OLLAMA if provider is Ollama else Kind.OPENAI
        one = provider(config(kind=kind), None, httpx.MockTransport(handler))
        assert asyncio.run(one.complete("s", [{"role": "user", "content": "q"}])).cut


def test_long_command_results_are_cut_and_say_so_instead_of_failing(client):  # U-P0-03
    model = Model(Reply("seen", "m"), Reply("seen", "m"))
    client.use(model)
    body = {"question": "Results of the commands:", "results": ["a" * 2500] * 3}
    assert client.post("/api/zorec", json=body).status_code == 200
    assert model.chats[0]["messages"][-1]["content"].count("a" * 2500) == 3
    body["results"] = ["$ journalctl\n" + "b" * 9000 + "THE END"]
    body["question"] = "c" * 3000
    assert client.post("/api/zorec", json=body).status_code == 200
    seen = model.chats[1]["messages"][-1]["content"]
    assert "This result was cut" in seen and seen.endswith("THE END")
    assert "The question was cut" in seen and len(seen) < 9000


# `SAID` holds what is said in other languages.
SAID = json.loads((Path(__file__).parent / "data/zorec_languages.json").read_text("utf-8"))


@pytest.mark.parametrize("question", SAID["bare"])
def test_a_bare_order_goes_there(question):  # U-P0-05
    assert assistant.nav_target(question) is not None


@pytest.mark.parametrize("question", SAID["more"])
def test_a_sentence_that_says_more_is_answered(client, question):
    assert assistant.nav_target(question) is None
    for kind, cfg in ((Model, config()), (Model, config(context_tokens=8192))):
        model = kind(Reply("an answer", "m"), cfg=cfg)
        client.use(model)
        answer = ask(client, question)
        assert answer["ui"] == [] and answer["source"] == "model", question


def test_the_language_of_a_question_is_told():  # U-P0-06
    wrong = [
        (lang, q, answering.language(q))
        for lang, questions in SAID["questions"].items()
        for q in questions
        if answering.language(q) != lang
    ]
    assert len(wrong) <= 1, wrong
    assert [answering.language(q) for q in SAID["no_language"]] == [None, None, None]


@pytest.mark.parametrize("kind", [Model, Plain])
def test_the_answer_is_in_the_language_of_the_question(client, kind):  # B-014, U-P0-07
    model = kind(Reply(SAID["yes"], "m"), Reply("Yes.", "m"), Reply(SAID["yes"], "m"))
    client.use(model)

    def system(n):
        return (model.chats if kind is Model else model.completions)[n]["system"]

    ask(client, SAID["room"])  # German, while the app is in English
    assert "Answer in German" in system(0) and '"du"' in system(0)
    ask(client, "Is there enough room left on my hosts for everything?")
    assert "Answer in English" in system(1) and '"du"' not in system(1)
    body = {
        "question": "Results of the commands:",
        "results": ["$ df -h\n10G free"],
        "history": [
            {"role": "user", "content": SAID["free"]},
            {"role": "assistant", "content": SAID["looking"]},
        ],
    }
    assert client.post("/api/zorec", json=body).status_code == 200
    assert "Answer in German" in system(2)


@pytest.mark.parametrize("wrong", ["formal", "mixed"])
def test_an_answer_that_addresses_formally_or_mixes_scripts_is_asked_for_again(client, wrong):
    du = SAID["du"]
    wrong = du[wrong]
    model = Model(Reply(wrong, "m"), Reply(du["good"], "m"))
    client.use(model)
    answer = ask(client, du["asked"])
    assert answer["text"] == du["good"]
    assert len(model.chats) == 2
    model = Model(Reply(wrong, "m"), Reply(wrong, "m"))
    client.use(model)
    assert ask(client, du["asked"])["text"] == wrong


def test_they_at_the_start_of_a_sentence_is_no_formal_address():
    assert answering.amiss(SAID["du"]["they"], "q", "de") == []


def test_an_answer_from_the_rules_is_in_the_language_of_the_question(client):
    client.use(None)
    answer = ask(client, SAID["which_model"])
    assert answer["source"] == "rules" and SAID["rules_word"] in answer["text"], answer["text"]


def test_what_does_not_tell_keeps_the_conversations_language_else_the_apps():
    german, english = SAID["room"], "Is there enough room left on my hosts for everything?"
    for unclear in SAID["unclear"]:
        assert answering.spoken(unclear, [], "fr") == "fr", unclear
        assert answering.spoken(unclear, [english, german], "fr") == "de", unclear


def test_a_language_asked_for_comes_first_and_stays():
    for lang, asks_for in SAID["asks_for"].items():
        assert answering.spoken(asks_for, [SAID["room"]], "en") == lang, asks_for
        assert answering.spoken(SAID["free"], [asks_for], "en") == lang, asks_for
    assert answering.spoken(SAID["free"], ["answer in English"], "de") == "en"
    assert answering.spoken(SAID["not_asking"], [], "de") == "en"
