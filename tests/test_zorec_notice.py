"""A change that was asked for, or claimed, and from which nothing arose: OpsTend says so in
a line of its own. Decided without the model, from what the answer really holds."""

# ruff: noqa: F811 (the fixture `client` is imported)
import json
from pathlib import Path

import pytest

from opstend.zorec import notice
from opstend.zorec.providers import Reply
from test_zorec_tools import Model, asks, client  # noqa: F401

CASES = json.loads((Path(__file__).parent / "data" / "zorec_notice.json").read_text())
NOTHING = "This answer changed nothing: it made neither a button nor a job."


@pytest.mark.parametrize(("question", "lang"), CASES["asks"])
def test_a_request_to_change_something_is_seen(question, lang):
    assert notice.wants_change(question, lang, [])


@pytest.mark.parametrize(("question", "lang"), CASES["plain"])
def test_a_plain_question_is_not(question, lang):
    assert not notice.wants_change(question, lang, [])


def test_a_short_yes_after_an_answer_asks_for_the_change():
    before = [{"role": "assistant", "content": "Shall I restart it?"}]
    assert notice.wants_change("yes, please", "en", before)
    assert not notice.wants_change("yes but which of them uses the most memory", "en", before)


@pytest.mark.parametrize(("text", "lang"), CASES["claims"])
def test_a_claim_that_it_is_done_is_seen(text, lang):
    assert notice.claims(text, lang)


def ask(client, question, *replies, mode="edit"):
    client.use(Model(*replies))
    r = client.post("/api/zorec", json={"question": question, "mode": mode})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_wish_without_a_verb_that_the_model_calls_done_gets_the_line(client):
    said = ask(
        client,
        "More memory for the photos, please",
        Reply("The memory of the photos is set higher.", "m"),
    )
    assert said["notice"] == NOTHING
    assert NOTHING not in said["text"]  # OpsTend's line, not part of the model's


def test_the_line_comes_in_read_mode_too(client):
    said = ask(client, "Restart advisories", Reply("Sure.", "m"), mode="read")
    assert said["notice"] == NOTHING


def test_a_button_needs_no_line(client):
    call = ("prepare_application_action", {"id": "advisories", "action": "restart"})
    said = ask(client, "Restart advisories", asks(call), Reply("Press it.", "m"))
    assert said["actions"] and said["notice"] == ""


def test_a_refused_change_gets_the_line(client):
    call = ("prepare_application_action", {"id": "advisories", "action": "fly"})
    said = ask(client, "Let advisories fly", asks(call), Reply("It flies.", "m"))
    assert said["actions"] == [] and said["notice"] == NOTHING


def test_a_plain_question_gets_no_line(client):
    assert ask(client, "What runs here?", Reply("Two applications.", "m"))["notice"] == ""


@pytest.mark.parametrize(
    ("reply", "line"),
    [("I restarted it.", NOTHING), ("```sh\nsystemctl restart nginx\n```", "")],
)
async def test_the_console_says_it_too_where_no_command_is_offered(reply, line):
    from opstend.zorec.assistant import console_help
    from test_zorec import Fake, cfg

    class Says(Fake):
        async def complete(self, system, messages, max_tokens=None):
            return Reply(reply, "m")

    a = await console_help(Says(cfg(model="m"), ["m"]), "restart it", "a shell", "", "en")
    assert a.notice == line


def test_no_line_under_the_answer_to_what_commands_printed(client):
    """The person just ran them: "it was restarted" is no claim of something that never was."""
    client.use(Model(Reply("The service was restarted.", "m")))
    r = client.post(
        "/api/zorec",
        json={
            "question": "Results of the commands:",
            "results": ["$ systemctl restart nginx   (web, exit 0)\n"],
            "mode": "edit",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["notice"] == ""
