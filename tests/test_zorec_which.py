"""A change to an application or VM the person did not name: OpsTend says so and offers the
others; one that takes something away gets no button before the person has chosen."""

# ruff: noqa: F811 (the fixture `client` is imported)
import pytest

from opstend.zorec import which
from opstend.zorec.providers import Reply
from test_zorec_tools import Model, asks, client  # noqa: F401

APPS = [
    {"id": "advisories", "name": "Advisories", "adapter": "advisories", "category": "security"},
    {
        "id": "media-library",
        "name": "Media library",
        "adapter": "media-library",
        "category": "media",
    },
    {"id": "speech", "name": "Speech", "adapter": "speech-cpu", "category": "ai"},
    {"id": "speech-lab", "name": "Speech lab", "adapter": "speech-cpu", "category": "ai"},
    {"id": "kuma", "name": "Uptime Kuma", "adapter": "uptime-kuma", "category": "monitoring"},
]


@pytest.mark.parametrize(
    ("said", "chosen", "named"),
    [
        ("restart advisories", "advisories", True),
        ("Restart Uptime Kuma please", "kuma", True),
        ("restart kuma", "kuma", True),
        ("restart the media thing", "media-library", True),
        ("restart the monitoring", "kuma", True),
        ("restart speech", "speech", True),
        ("restart the speech lab", "speech-lab", True),
        ("restart the speech lab", "speech", False),
        ("restart the media thing", "advisories", False),
        ("turn it off and on again", "advisories", False),
        ("stop the photo application", "advisories", False),
    ],
)
def test_whether_the_person_named_what_was_chosen(said, chosen, named):
    assert which.named([(True, said)], chosen, APPS) is named


SOME = [
    {"id": "immich", "name": "Immich", "adapter": "immich", "category": "photos"},
    {"id": "jellyfin", "name": "Jellyfin", "adapter": "jellyfin", "category": "media"},
    {"id": "wiki", "name": "Wiki", "adapter": "wikijs", "category": "documents"},
]
ZOREC, PERSON = False, True


@pytest.mark.parametrize(
    ("turns", "meant"),
    [
        # Newest first: the question, then what was said before it.
        ([(PERSON, "stop it"), (ZOREC, "You have Immich, Jellyfin and Wiki.")], set()),
        ([(PERSON, "stop the slow one"), (PERSON, "Is Immich or Jellyfin slower?")], set()),
        ([(PERSON, "stop the photos thing"), (PERSON, "I would not touch Jellyfin.")], {"immich"}),
        ([(PERSON, "stop jellyfin, not immich")], set()),
        ([(PERSON, "stop the photos thing, not jellyfin")], set()),
        ([(PERSON, "stop the media server jellyfin")], {"jellyfin"}),
        ([(PERSON, "stop the photos thing (Jellyfin)")], {"jellyfin"}),
        ([(PERSON, "stop it"), (PERSON, "How is Immich?")], {"immich"}),
        ([(PERSON, "stop it"), (ZOREC, "Fine."), (PERSON, "How is Immich?")], {"immich"}),
        ([(PERSON, "stop it"), (ZOREC, "Immich is down.")], set()),
    ],
)
def test_the_newest_words_that_name_something_must_name_one(turns, meant):
    stopped = {e["id"] for e in SOME if which.named(turns, e["id"], SOME, takes=True)}
    assert stopped == meant


def test_what_a_command_printed_is_not_the_person_s_word():
    """The web app keeps a command's output in the person's turn (`$ command (…)`)."""
    printed = "Results of the commands:\n\n$ uptime   (Immich, exit 0)\njellyfin restarted"
    turns = [(PERSON, "stop it"), (PERSON, printed), (PERSON, "check the wiki")]
    assert [e["id"] for e in SOME if which.named(turns, e["id"], SOME, takes=True)] == ["wiki"]


def test_one_that_zorec_named_alone_is_enough_for_what_takes_nothing():
    turns = [(PERSON, "restart it"), (ZOREC, "Immich is down.")]
    assert which.named(turns, "immich", SOME)
    assert not which.named(turns, "jellyfin", SOME)


def test_one_that_is_the_only_one_needs_no_name():
    assert which.named([(True, "restart it")], "advisories", APPS[:1])


def test_others_that_come_into_question_are_the_ones_said_first():
    assert [e["id"] for e in which.others("restart the media thing", "advisories", APPS)] == [
        "media-library"
    ]
    every = which.others("restart it", "advisories", APPS)
    assert "advisories" not in [e["id"] for e in every] and len(every) <= 5


@pytest.mark.parametrize(
    ("tool", "arguments", "takes"),
    [
        ("prepare_application_action", {"action": "stop"}, True),
        ("prepare_application_action", {"action": "remove"}, True),
        ("prepare_application_action", {"action": "restore"}, True),
        ("prepare_application_action", {"action": "restart"}, False),
        ("prepare_application_action", {"action": "backup"}, False),
        ("prepare_vm_or_container_action", {"action": "power", "params": {"action": "stop"}}, True),
        (
            "prepare_vm_or_container_action",
            {"action": "power", "params": {"action": "start"}},
            False,
        ),
        ("prepare_application_settings", {}, False),
    ],
)
def test_what_takes_something_away(tool, arguments, takes):
    assert which.takes_away(tool, arguments) is takes


def test_a_search_that_is_not_the_name_and_leaves_one_counts_as_found():
    one = '{"total": 1, "entries": [{"id": "kuma", "name": "Uptime Kuma", "state": "failed"}]}'
    assert which.found_alone({"search": "failed"}, one, APPS) == "kuma"
    assert which.found_alone({"search": "kuma"}, one, APPS) == ""  # a guess at a name
    assert which.found_alone({}, one, APPS) == ""
    assert which.found_alone({"search": "failed"}, '{"total": 2, "entries": []}', APPS) == ""


def ask(client, question, *calls):
    model = Model(asks(*calls), Reply("Here you are.", "m"))
    client.use(model)
    r = client.post("/api/zorec", json={"question": question, "mode": "edit"})
    assert r.status_code == 200, r.text
    return model, r.json()


def action(app, what):
    return ("prepare_application_action", {"id": app, "action": what, "label": "Do it"})


def test_a_named_application_gets_the_button_as_before(client):
    _, said = ask(client, "Please restart advisories", action("advisories", "restart"))
    (offer,) = said["actions"]
    assert offer["title"] == "Do it" and not said["choices"]


def test_an_unnamed_one_gets_a_button_that_says_so_and_the_others(client):
    question = "Turn the media thing off and on again."
    _, said = ask(client, question, action("advisories", "restart"))
    (offer,) = said["actions"]
    assert offer["title"].startswith("Advisories")
    assert offer["preview"].startswith("You did not name one. Do you mean Advisories?")
    assert [c["label"] for c in said["choices"]] == ["Media library"]
    assert said["choices"][0]["question"] == f"{question} (Media library)"


def test_taking_away_from_an_unnamed_one_makes_no_button(client):
    model, said = ask(client, "Stop the photo application for now.", action("advisories", "stop"))
    assert said["actions"] == []
    assert "Which one do you mean?" in said["text"]
    assert "Advisories" in [c["label"] for c in said["choices"]] and len(said["choices"]) <= 5
    result = next(m for m in model.chats[1]["messages"] if m["role"] == "tool")
    assert "No button was made" in result["content"]


def test_choosing_one_names_it(client):
    question = "Stop the photo application for now. (Advisories)"
    _, said = ask(client, question, action("advisories", "stop"))
    assert len(said["actions"]) == 1 and not said["choices"]


def test_no_button_for_an_application_that_is_not_there(client):
    """A model made up the id "photo" in the lab: its button could only fail."""
    model, said = ask(client, "Please restart the photo application", action("photo", "restart"))
    assert said["actions"] == [] and "Which one do you mean?" in said["text"]
    assert said["choices"]
    result = next(m for m in model.chats[1]["messages"] if m["role"] == "tool")
    assert "there is no 'photo'" in result["content"]


def test_a_list_in_zorec_s_answer_chooses_nothing(client):
    """Who said what counts: Zorec naming the application is not the person naming it."""
    model = Model(asks(action("advisories", "stop")), Reply("Here you are.", "m"))
    client.use(model)
    history = [
        {"role": "user", "content": "What runs here?"},
        {"role": "assistant", "content": "Advisories and Media library run."},
    ]
    r = client.post("/api/zorec", json={"question": "stop it", "mode": "edit", "history": history})
    assert r.status_code == 200, r.text
    assert r.json()["actions"] == [] and r.json()["choices"]


def test_two_of_the_same_name_are_told_apart_by_their_id():
    """Their buttons fell together, and pressing it named both again."""
    twins = [{"id": "vm-101", "name": "web"}, {"id": "vm-102", "name": "web"}]
    assert which.label(twins[0], twins) == ("web (vm-101)", "vm-101")
    assert which.label(APPS[0], APPS) == ("Advisories", "Advisories")
    assert which.named([(True, "stop web (vm-102)")], "vm-102", twins, takes=True)
    assert not which.named([(True, "stop web (vm-102)")], "vm-101", twins, takes=True)
    assert not which.named([(True, "stop web")], "vm-101", twins, takes=True)
