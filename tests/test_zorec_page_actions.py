"""Zorec marks and operates the elements of the page: only what the page really holds,
never what is for a person only, and a change only where changes may be prepared."""

from __future__ import annotations

import json

import pytest

import zorec_page
from opstend.zorec.page import Page, Refused
from opstend.zorec.providers import Reply, ToolCall
from zorec_page import Model, ask, entry, page

client = zorec_page.client

RAW = page(
    entry("tab", "tab", "Settings", actions=[{"name": "open", "effect": "look"}]),
    entry(
        "level", "choice", "Log level",
        actions=[{"name": "select", "effect": "draft", "choices": ["info", "debug"]}],
    ),
    entry("restart", "button", "Restart", actions=[{"name": "press", "effect": "change"}]),
    entry(
        "approve", "button", "Approve",
        actions=[{"name": "approve", "effect": "change", "by": "person"}],
    ),
    entry("off", "button", "Test", disabled="Nothing is changed.",
          actions=[{"name": "press", "effect": "look"}]),
    entry("token", "secret", "API key",
          actions=[{"name": "set", "effect": "draft", "by": "person"}]),
    entry("locked", "field", "Address", disabled="It is locked.",
          actions=[{"name": "set", "effect": "draft"}]),
    entry("zorec/input", "field", "Question", actions=[{"name": "set", "effect": "draft"}]),
)  # fmt: skip


def calls(*wanted):
    return Reply("", "m", tool_calls=[ToolCall(f"c{i}", n, a) for i, (n, a) in enumerate(wanted)])


def results(model):
    return [m["content"] for m in model.chats[-1]["messages"] if m["role"] == "tool"]


def test_marks_and_look_and_draft_actions_go_to_the_app(client):
    model = client.use(
        Model(
            calls(
                ("page_mark", {"id": "level", "kind": "important", "why": "Here."}),
                ("page_invoke", {"id": "tab", "action": "open"}),
                ("page_invoke", {"id": "level", "action": "select", "input": "debug"}),
            )
        )
    )
    ui = ask(client, RAW)["ui"]
    assert [(u["kind"], u["target"], u["action"], u["value"], u["label"]) for u in ui] == [
        ("mark", "level", "important", "", "Here."),
        ("invoke", "tab", "open", "", ""),
        ("invoke", "level", "select", '"debug"', ""),
    ]
    assert not any(u["changes"] for u in ui)
    assert all("not saved" in r or "marked" in r or "right after" in r for r in results(model))


def test_a_button_that_was_off_may_be_pressed_after_filling_in(client):
    """Filling in is what switches "Apply" on. Whether it did only the app can see."""
    apply = entry("apply", "button", "Apply", disabled="Nothing is changed.",
                  actions=[{"name": "press", "effect": "change"}])  # fmt: skip
    raw = page(*RAW["index"], apply)
    fill = ("page_invoke", {"id": "level", "action": "select", "input": "debug"})
    press = ("page_invoke", {"id": "apply", "action": "press"})
    client.use(Model(calls(fill, press)))
    assert [(u["target"], u["changes"]) for u in ask(client, raw, mode="edit")["ui"]] == [
        ("level", False),
        ("apply", True),
    ]
    client.use(Model(calls(press, fill)))
    assert [u["target"] for u in ask(client, raw, mode="edit")["ui"]] == ["level"]
    client.use(Model(calls(fill, press)))
    assert [u["target"] for u in ask(client, raw, mode="read")["ui"]] == ["level"]


@pytest.mark.parametrize("mode", ["read", "edit"])
@pytest.mark.parametrize(
    ("tool", "args", "reason"),
    [
        ("page_invoke", {"id": "approve", "action": "approve"}, "Only a person"),
        ("page_invoke", {"id": "level", "action": "approve"}, "does not offer"),
        ("page_invoke", {"id": "made-up", "action": "press"}, "no such element"),
        ("page_invoke", {"id": "off", "action": "press"}, "Nothing is changed."),
        ("page_mark", {"id": "made-up", "kind": "important"}, "no such element"),
        ("page_mark", {"id": "level", "kind": "shiny"}, "kind"),
        ("page_describe", {"id": "made-up"}, "no such element"),
        ("page_invoke", {"id": "approve", "action": "approve", "input": "yes"}, "Only a person"),
        ("page_invoke", {"id": "token", "action": "set", "input": "x"}, "Only a person"),
        ("page_invoke", {"id": "locked", "action": "set", "input": "x"}, "It is locked."),
        ("page_invoke", {"id": "zorec/input", "action": "set", "input": "x"}, "no such element"),
    ],
)
def test_what_the_page_does_not_offer_is_refused_and_the_model_hears_why(
    client, mode, tool, args, reason
):
    model = client.use(Model(calls((tool, args))))
    assert ask(client, RAW, mode=mode)["ui"] == []
    assert reason in results(model)[0]


def test_a_change_only_in_change_mode_and_only_up_to_its_preview(client):
    press = ("page_invoke", {"id": "restart", "action": "press"})
    model = client.use(Model(calls(press)))
    assert ask(client, RAW)["ui"] == []
    assert "Read" in results(model)[0]
    model = client.use(Model(calls(press)))
    (done,) = ask(client, RAW, mode="edit")["ui"]
    assert done["kind"] == "invoke" and done["changes"] is True
    assert "preview" in results(model)[0]


@pytest.mark.parametrize(("mode", "may"), [("read", False), ("edit", True)])
def test_after_opening_a_page_the_app_checks_and_knows_whether_changes_are_allowed(
    client, mode, may
):
    client.use(
        Model(
            calls(
                ("open_page", {"route": "#/jobs"}),
                ("page_invoke", {"id": "jobs/new", "action": "press"}),
            )
        )
    )
    _, invoke = ask(client, RAW, mode=mode)["ui"]
    assert invoke["target"] == "jobs/new" and invoke["changes"] is may


def test_a_model_without_tools_goes_through_the_same_checks(client):
    wanted = [
        {"kind": "mark", "target": "level", "action": "missing", "label": "Empty."},
        {"kind": "invoke", "target": "level", "action": "select", "value": "debug"},
        {"kind": "invoke", "target": "approve", "action": "approve"},
        {"kind": "invoke", "target": "restart", "action": "press"},
        {"kind": "mark", "target": "made-up", "action": "important"},
        {"kind": "highlight", "target": "level", "changes": True},
    ]
    client.use(Model(Reply(f"Look.\n```ui\n{json.dumps(wanted)}\n```", "m"), tools=False))
    got = ask(client, RAW)
    assert [(u["kind"], u["target"], u["changes"]) for u in got["ui"]] == [
        ("mark", "level", False),
        ("invoke", "level", False),
        ("highlight", "level", False),
    ]
    assert got["ui"][1]["value"] == '"debug"'
    assert got["text"] == "Look.\n\nOnly you can do this."


def test_the_outline_says_what_can_be_done_and_what_only_a_person_may():
    told = {e["id"]: e for e in json.loads(Page.read(RAW).outline())["elements"]}
    assert told["level"]["can"] == {"select": "draft"}
    assert told["approve"]["can"] == {"approve": "only a person"}
    (level,) = json.loads(Page.read(RAW).describe("level"))["elements"]
    assert level["choices"] == ["info", "debug"]


def test_zorec_cannot_operate_his_own_window():
    raw = page(
        entry("zorec/mode", "choice", "Mode", actions=[{"name": "select", "effect": "look"}])
    )
    seen = Page.read(raw)
    assert "zorec/mode" not in seen.outline()
    with pytest.raises(Refused):
        seen.invoke("zorec/mode", "select", may_change=True, moved=False)
    with pytest.raises(Refused):
        seen.invoke("zorec/mode", "select", may_change=True, moved=True)
