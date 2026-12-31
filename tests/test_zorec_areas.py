"""Zorec sees one tool for an area and says with `what` which one of it he wants: fewer
tools for a small window, and not one thing more that he may do."""

# ruff: noqa: F811 (the fixture `client` is imported)
import json

import pytest

from opstend.ai_tools import server
from opstend.ai_tools.catalog import BY_NAME, FOR_ZOREC
from opstend.api.auth import Role, Session
from opstend.zorec import areas
from opstend.zorec.providers import Reply, ToolCall, ToolSpec
from test_zorec_tools import Model, asks, client  # noqa: F401


def specs(*names):
    made = (server.spec(BY_NAME[n]) for n in names)
    return [ToolSpec(t.name, t.description, dict(t.input_schema)) for t in made]


def every():
    return specs(*(t.name for t in FOR_ZOREC))


ALONE = {
    "fleet_overview",
    "list_subscriptions",
    "read_password_manager_now",
    "diagnose_object",
    "search_docs",
    "list_settings",
    "cluster_status",
    "prepare_directory_group",
    "prepare_proxmox_firewall_change",
    "prepare_unifi_firewall_change",
    "prepare_vm_or_container_action",
    "prepare_update_rollout",
    "prepare_network_fix",
    "prepare_host_change",
    "prepare_setting",
    "request_application_operation",
}


def test_every_tool_of_zorec_is_in_one_area_or_stands_alone_on_purpose():
    members = [name for area in areas.AREAS.values() for name in area["what"]]
    assert len(members) == len(set(members))
    assert set(members) | ALONE == {t.name for t in FOR_ZOREC}
    assert not set(members) & ALONE
    for area in areas.AREAS.values():
        # looking and changing never share a tool, and `what` names are distinct
        assert len({BY_NAME[n].changes for n in area["what"]}) == 1
        assert len({what for what, _ in area["what"].values()}) == len(area["what"])
        assert not any("what" in BY_NAME[n].params for n in area["what"])
    assert not set(areas.AREAS) & {t.name for t in FOR_ZOREC}


def test_the_merged_list_is_half_as_long_and_much_smaller():
    merged = areas.merge(every(), lead="")
    assert len(merged) == len(areas.AREAS) + len(ALONE)

    def size(found):
        return sum(len(s.name) + len(s.description) + len(json.dumps(s.schema)) for s in found) // 3

    assert size(merged) < size(every()) * 0.75


def test_an_area_offers_only_what_it_was_given():
    merged = {
        s.name: s
        for s in areas.merge(specs("prepare_subscription_follow", "fleet_overview"), lead="Lead. ")
    }
    assert set(merged) == {"prepare_subscription", "fleet_overview"}
    area = merged["prepare_subscription"]
    assert area.schema["properties"]["what"]["enum"] == ["follow"]
    assert area.schema["required"] == ["what", "id"]
    assert area.description.startswith("Lead. ") and "needs id" in area.description
    assert "disconnect" not in area.description


def test_a_call_of_an_area_is_the_call_of_its_tool():
    offered = {s.name: s for s in every()}
    call = ToolCall("c1", "about_systems", {"what": "storage", "id": "nuc", "search": ""})
    found = areas.resolve(call, offered)
    assert (found.id, found.name, found.arguments) == ("c1", "host_storage", {"id": "nuc"})
    plain = ToolCall("c2", "fleet_overview", {})
    assert areas.resolve(plain, offered) is plain


def test_a_wrong_or_missing_what_says_which_there_are():
    offered = {s.name: s for s in specs("prepare_subscription_follow")}
    for arguments in ({}, {"what": "disconnect_vault"}, {"what": ["follow"]}):
        said = areas.resolve(ToolCall("c", "prepare_subscription", arguments), offered)
        assert isinstance(said, str) and said.endswith("what is one of: follow")


def test_an_argument_of_a_neighbour_is_dropped_only_where_nothing_changes():
    offered = {s.name: s for s in every()}
    looked = areas.resolve(ToolCall("c", "about_systems", {"what": "list", "id": "nuc"}), offered)
    assert (looked.name, looked.arguments) == ("list_systems", {})
    change = {"what": "action", "id": "kuma", "action": "stop", "settings": {"a": 1}}
    said = areas.resolve(ToolCall("c", "prepare_application", change), offered)
    assert isinstance(said, str) and "without settings" in said


def test_the_rules_name_the_tools_as_zorec_sees_them():
    said = areas.renamed("call diagnose_job or diagnose_object first", every())
    assert said == 'call about_jobs (what="why") or diagnose_object first'
    assert areas.renamed("call diagnose_job first", specs("fleet_overview")) == (
        "call diagnose_job first"
    )


def ask(client, *calls):
    model = Model(*calls, Reply("Done.", "m"))
    client.use(model)
    r = client.post("/api/zorec", json={"question": "Look at the systems please", "mode": "edit"})
    assert r.status_code == 200, r.text
    return model, r.json()


def test_zorec_is_told_the_values_and_tries_again(client):
    model, said = ask(
        client,
        asks(("about_systems", {"what": "everything"})),
        asks(("about_systems", {"what": "list"})),
    )
    shown = {s.name for s in model.chats[0]["tools"]}
    assert "about_systems" in shown and "list_systems" not in shown
    first, second = [m for m in model.chats[2]["messages"] if m["role"] == "tool"]
    assert first["is_error"] and "what is one of: list, one, memory, storage" in first["content"]
    assert not second["is_error"] and "nuc" in second["content"]
    # the history stays as the model wrote it; the person reads the usual title
    assert second["call"].name == "about_systems"
    assert said["used"] == ["Systems"]


def test_a_change_through_an_area_is_still_only_a_button(client):
    before = {j["id"] for j in client.get("/api/jobs").json()}
    app = client.get("/api/workloads").json()[0]["id"]
    _, said = ask(
        client, asks(("prepare_application", {"what": "action", "id": app, "action": "restart"}))
    )
    (offer,) = said["actions"]
    assert offer["tool"] == "prepare_application_action"
    assert {j["id"] for j in client.get("/api/jobs").json()} == before


def test_an_area_keeps_to_the_rights_of_the_person(client):
    for role, there in ((Role.OPERATOR, False), (Role.ADMIN, True)):
        person = Session("", "demo", "Demo", role, "", float("inf"), "en")
        offered = server.allowed(person, FOR_ZOREC)
        merged = {s.name: s for s in areas.merge(specs(*(t.name for t in offered)), lead="")}
        values = merged["prepare_subscription"].schema["properties"]["what"]["enum"]
        assert ("disconnect_vault" in values) is there


def test_what_the_server_checks_anyway_is_not_told_the_model_again():
    merged = areas.merge(every(), lead="")
    said = json.dumps([s.schema for s in merged])
    for word in ("minLength", "maxLength", '"additionalProperties": false', "as a list tool"):
        assert word not in said
    # a parameter may be called like a word of the schema
    group = next(s for s in merged if s.name == "prepare_directory_group")
    assert "description" in group.schema["properties"]
    assert every()[0].schema == next(s for s in every()).schema  # the originals stay


def test_every_tool_is_still_reached_as_it_was():
    offered = {s.name: s for s in every()}
    merged = {s.name: s for s in areas.merge(every(), lead="")}
    for name in (t.name for t in FOR_ZOREC):
        area = next((a for a, said in areas.AREAS.items() if name in said["what"]), None)
        if area is None:
            assert name in merged
            continue
        what = areas.AREAS[area]["what"][name][0]
        shown = merged[area].schema["properties"]
        assert what in shown["what"]["enum"]
        # every argument of the tool can still be given, and arrives unchanged
        own = list(offered[name].schema.get("properties") or {})
        assert set(own) <= set(shown)
        arguments = {key: f"v-{key}" for key in own}
        found = areas.resolve(ToolCall("c", area, {"what": what, **arguments}), offered)
        assert (found.name, found.arguments) == (name, arguments)


@pytest.mark.parametrize("role", [Role.VIEWER, Role.OPERATOR, Role.ADMIN])
def test_every_value_of_what_is_a_tool_the_person_may_use(role):
    person = Session("", "demo", "Demo", role, "", float("inf"), "en")
    allowed = {t.name for t in server.allowed(person, FOR_ZOREC)}
    offered = {s.name: s for s in specs(*allowed)}
    merged = {s.name: s for s in areas.merge(list(offered.values()), lead="")}
    for area, said in areas.AREAS.items():
        may = [what for name, (what, _) in said["what"].items() if name in allowed]
        assert (area in merged) == bool(may)
        if may:
            assert sorted(merged[area].schema["properties"]["what"]["enum"]) == sorted(may)
        for name, (what, _) in said["what"].items():
            found = areas.resolve(ToolCall("c", area, {"what": what}), offered)
            assert (getattr(found, "name", None) == name) is (name in allowed)


def test_an_old_name_still_works_and_a_button_carries_it(client):
    """A model may remember a tool's own name, and buttons made before name it too."""
    app = client.get("/api/workloads").json()[0]["id"]
    model, said = ask(
        client,
        asks(("list_systems", {})),
        asks(("prepare_application", {"what": "action", "id": app, "action": "restart"})),
    )
    result = next(m for m in model.chats[1]["messages"] if m["role"] == "tool")
    assert not result["is_error"] and "nuc" in result["content"]
    (offer,) = said["actions"]
    before = {j["id"] for j in client.get("/api/jobs").json()}
    pressed = client.post(
        "/api/zorec/prepare", json={"tool": offer["tool"], "arguments": offer["params"]}
    )
    assert pressed.status_code == 200, pressed.text
    assert len({j["id"] for j in client.get("/api/jobs").json()} - before) == 1


def test_a_name_means_one_kind_of_value_within_an_area():
    """One parameter of an area is shown with the first tool's kind and choices: another
    tool that takes something else under that name would be shown wrongly."""

    def bare(value):
        if not isinstance(value, dict):
            return value
        return {k: bare(v) for k, v in value.items() if k != "description"}

    def kind(schema):
        return bare({k: schema[k] for k in ("type", "enum", "items", "properties") if k in schema})

    offered = {s.name: s for s in every()}
    for area, said in areas.AREAS.items():
        seen = {}
        for name in said["what"]:
            for key, schema in (offered[name].schema.get("properties") or {}).items():
                assert seen.setdefault(key, kind(schema)) == kind(schema), (area, key, name)


def test_an_area_says_whose_id_it_takes():
    merged = {s.name: s for s in areas.merge(every(), lead="")}
    said = merged["prepare_application"].description
    for what in ("install", "assess", "trial"):
        assert "catalog entry" in said.split(f"{what}: ")[1].split(";")[0]
    assert "installed application" in said.split("action: ")[1].split(";")[0]


def test_what_every_tool_of_an_area_needs_the_area_needs():
    """A small model put the application into `hosts`, four times over: the schema has to
    ask for the id, and a refusal has to say what the tool takes."""
    merged = {s.name: s for s in areas.merge(every(), lead="")}
    schema = merged["prepare_application"].schema
    assert schema["required"] == ["what", "id"]
    assert list(schema["properties"])[:2] == ["what", "id"]
    assert merged["about_systems"].schema["required"] == ["what"]
    offered = {s.name: s for s in every()}
    call = ToolCall("c", "prepare_application", {"what": "action", "hosts": ["media"]})
    said = areas.resolve(call, offered)
    assert "without hosts" in said and "needs id, action" in said


def test_the_same_refusal_twice_ends_the_trying_and_says_so(client):
    wrong = ("prepare_application", {"what": "action", "action": "restart", "hosts": ["media"]})
    model = Model(asks(wrong), asks(wrong), Reply("never asked for", "m"))
    client.use(model)
    r = client.post("/api/zorec", json={"question": "Restart the media thing", "mode": "edit"})
    said = r.json()
    assert len(model.chats) == 2 and said["actions"] == []
    assert "refused twice for the same reason" in said["text"]
