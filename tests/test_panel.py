"""Panel v1: what an adapter may describe, what is refused when it is loaded, and the
check service builders run in their own CI (`opstend panel check`).
"""

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest
import yaml
from pydantic import ValidationError

from opstend import runtime
from opstend.cli import main
from opstend.core.models import Node
from opstend.workloads import holdback, panel, pending
from opstend.workloads.catalog import Adapter

FIXTURE = Path(__file__).parent / "fixtures" / "panel-adapter.yaml"
SCHEMA = Path(__file__).parents[1] / "docs" / "reference" / "panel.schema.json"


def data() -> dict:
    return yaml.safe_load(FIXTURE.read_text())


def refused(doc: dict) -> str:
    with pytest.raises(ValidationError) as caught:
        Adapter.model_validate(doc)
    return str(caught.value)


def test_a_panel_with_every_section_type_is_valid():
    adapter = Adapter.model_validate(data())
    assert adapter.panel is not None
    kinds = [s.type for s in adapter.panel.pages[0].sections]
    assert kinds == ["facts", "table", "form", "actions", "link"]
    assert panel.validate(adapter) == []
    lock = next(a for a in adapter.actions if a.id == "person-lock")
    assert lock.role == "admin" and lock.preview and not lock.read
    # The published schema accepts it as well.
    schema = json.loads(SCHEMA.read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    assert not list(jsonschema.Draft202012Validator(schema).iter_errors(data()["panel"]))


def test_an_adapter_without_panel_is_stored_as_before():
    """A node of an earlier version reads stored adapters strictly: nothing new is
    written for an adapter that does not use panels."""
    doc = data()
    del doc["panel"]
    for action in doc["actions"]:
        for key in ("read", "input", "role", "preview", "secret"):
            action.pop(key, None)
    dumped = Adapter.model_validate(doc).model_dump(mode="json")
    assert "panel" not in dumped
    assert all(set(a) == {"id", "label", "help", "service", "command"} for a in dumped["actions"])
    full = Adapter.model_validate(data()).model_dump(mode="json")
    assert Adapter.model_validate(full).panel == Adapter.model_validate(data()).panel


def test_unknown_action_and_wrong_source_are_refused():
    doc = data()
    doc["panel"]["pages"][0]["sections"][0]["source"] = "nothing"
    assert "names the unknown action nothing" in refused(doc)
    doc = data()
    doc["panel"]["pages"][0]["sections"][1]["source"] = "person-lock"
    assert "person-lock is not a read action" in refused(doc)
    doc = data()
    doc["panel"]["pages"][0]["sections"][3]["actions"][0]["action"] = "status"
    assert "status only reads" in refused(doc)
    doc = data()
    doc["panel"]["pages"][0]["sections"][4]["port"] = 8080
    assert "web has no port 8080" in refused(doc)
    doc = data()
    doc["panel"]["pages"][0]["sections"][0]["type"] = "html"
    assert refused(doc)
    doc = data()
    doc["panel"]["pages"].append(copy.deepcopy(doc["panel"]["pages"][0]))
    assert "the page id people is used twice" in refused(doc)


def test_row_action_args_must_name_columns():
    doc = data()
    doc["panel"]["pages"][0]["sections"][1]["row_actions"][0]["args"] = {"uid": "mail"}
    assert "takes uid from mail, which is not a column" in refused(doc)
    doc = data()
    doc["panel"]["pages"][0]["sections"][1]["row_actions"][0]["args"] = {"login": "uid"}
    assert "person-lock has no input field login" in refused(doc)


def test_input_must_be_a_json_schema_object():
    doc = data()
    doc["actions"][2]["input"] = {"type": "string"}
    assert "a JSON Schema (2020-12) of an object" in refused(doc)
    doc = data()
    doc["actions"][2]["input"] = {"type": "object", "properties": {"uid": {"type": 7}}}
    assert "a JSON Schema (2020-12) of an object" in refused(doc)
    doc = data()
    del doc["actions"][5]["input"]
    assert "settings-set has no input schema" in refused(doc)
    doc = data()
    doc["actions"][0]["secret"] = ["token"]
    assert "a read action shows nothing once" in refused(doc)
    doc = data()
    doc["actions"][2]["role"] = "viewer"
    assert refused(doc)


def test_texts_fall_back_to_english():
    adapter = Adapter.model_validate(data())
    assert adapter.panel is not None
    german = panel.view(adapter, "de")
    page = german["pages"][0]
    assert page["title"] == "Personen"
    table = page["sections"][1]
    assert table["columns"][0]["label"] == "Benutzername"
    assert table["columns"][1]["label"] == "Locked", "no translation: English"
    assert table["row_actions"][0]["label"] == "Sperren"
    assert german["actions"]["person-lock"]["input"]["properties"]["uid"]["title"] == "Benutzername"
    english = panel.view(adapter, "en")
    assert english["pages"][0]["title"] == "People"
    # A language OpsTend does not have is never used.
    assert panel.view(adapter, "xx")["pages"][0]["title"] == "People"
    # Only what the panel uses is offered, with what the web app needs to know of it.
    assert set(english["actions"]) == {
        "status", "people-list", "person-lock", "settings-get", "settings-set", "person-add",
    }  # fmt: skip
    assert english["actions"]["person-lock"]["role"] == "admin"
    assert "command" not in json.dumps(english), "how it runs is not the browser's business"


def test_panel_check_cli_exit_codes(tmp_path, capsys):
    assert main(["panel", "check", str(FIXTURE)]) == 0
    assert "valid" in capsys.readouterr().out
    doc = data()
    doc["panel"]["pages"][0]["sections"][0]["source"] = "person-lock"
    doc["panel"]["pages"][0]["sections"][1]["row_actions"][0]["args"] = {"uid": "mail"}
    broken = tmp_path / "adapter.yaml"
    broken.write_text(yaml.safe_dump(doc))
    assert main(["panel", "check", str(broken)]) == 1
    out = capsys.readouterr().out
    assert "person-lock is not a read action" in out and "which is not a column" in out
    assert len(out.strip().splitlines()) == 2, "one line per problem"
    doc = data()
    del doc["panel"]
    broken.write_text(yaml.safe_dump(doc))
    assert main(["panel", "check", str(broken)]) == 1
    assert "has no panel" in capsys.readouterr().out
    broken.write_text("services: [")
    assert main(["panel", "check", str(broken)]) == 1
    assert main(["panel", "check", str(tmp_path / "missing.yaml")]) == 1


def test_a_table_key_need_not_be_a_shown_column():
    """A row's identity may be a field the table does not show, and a row action may take
    its input from it (a form prefilled with the row's group, say)."""
    doc = data()
    table = doc["panel"]["pages"][0]["sections"][1]
    table["key"] = "dn"
    table["row_actions"][0]["args"] = {"uid": "dn"}
    assert panel.validate(Adapter.model_validate(doc)) == []


def drawn() -> dict:
    """The fixture with its table drawn as a flow and once more as a timeline (panel 1.1)."""
    doc = data()
    sections = doc["panel"]["pages"][0]["sections"]
    table = sections[1]
    sections[1] = {**table, "id": "way", "draw": "flow", "name": "uid", "by": "locked"}
    sections.append({**table, "draw": "timeline", "name": "uid", "when": "locked"})
    return doc


def test_panel_1_1_draws_from_the_list_it_carries():
    adapter = Adapter.model_validate(drawn())
    assert panel.validate(adapter) == []
    sections = panel.view(adapter, "de")["pages"][0]["sections"]
    flow, timeline = sections[1], sections[-1]
    assert flow["id"] == "way" and "id" not in timeline
    assert flow["type"] == "table" and flow["draw"] == "flow" and flow["name"] == "uid"
    assert flow["columns"][0]["label"] == "Benutzername"
    assert timeline["when"] == "locked"
    schema = json.loads(SCHEMA.read_text())
    assert not list(jsonschema.Draft202012Validator(schema).iter_errors(drawn()["panel"]))


def test_a_1_0_panel_is_stored_as_before():
    """Earlier versions read stored adapters strictly: nothing new is written for a panel
    that uses nothing new."""
    dumped = Adapter.model_validate(data()).model_dump(mode="json")
    new = {"id", "draw", "name", "note", "by", "when"}
    assert not any(new & set(s) for p in dumped["panel"]["pages"] for s in p["sections"])


def test_an_unknown_key_of_a_section_is_refused_strictly_and_skipped_leniently():
    """How an earlier version meets the keys of 1.1: its strict reads refuse the adapter,
    its `extra="ignore"` reads skip them and keep the section. So 1.1 waits until every node
    knows it (`holdback`), and adds fields only, never a new section type."""
    stored = Adapter.model_validate(data()).model_dump(mode="json")
    newer = copy.deepcopy(stored)
    for section in newer["panel"]["pages"][0]["sections"]:
        section["from_the_future"] = "x"
    with pytest.raises(ValidationError):
        Adapter.model_validate(newer)
    read = Adapter.model_validate(newer, extra="ignore").model_dump(mode="json")
    assert read["panel"] == stored["panel"]


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"name": "mail"}, "name is mail, which is not a column"),
        ({"note": "mail"}, "note is mail, which is not a column"),
        ({"name": None}, "draw needs name"),
        ({"when": None}, "needs when"),
        ({"draw": None}, "when needs draw"),
    ],
)
def test_a_drawing_names_columns_of_its_list(change, said):
    doc = drawn()
    doc["panel"]["pages"][0]["sections"][-1].update(change)
    assert said in refused(doc)


@pytest.mark.parametrize("other", ["way", "1"])
def test_section_ids_are_used_once(tmp_path, capsys, other):
    """Also against the number a section without an id gets from its place."""
    doc = drawn()
    doc["panel"]["pages"][0]["sections"][-1]["id"] = other
    assert f"the section id {other} is used twice" in refused(doc)
    broken = tmp_path / "adapter.yaml"
    broken.write_text(yaml.safe_dump(doc))
    assert main(["panel", "check", str(broken)]) == 1
    assert f"the section id {other} is used twice" in capsys.readouterr().out


def test_panel_check_says_which_version_reads_1_1(tmp_path, capsys):
    assert main(["panel", "check", str(FIXTURE)]) == 0
    assert "1.1" not in capsys.readouterr().out
    file = tmp_path / "adapter.yaml"
    file.write_text(yaml.safe_dump(drawn()))
    assert main(["panel", "check", str(file)]) == 0
    assert f"OpsTend {panel.SINCE_1_1} or newer" in capsys.readouterr().out


def test_the_guide_names_the_same_version_as_panel_check():
    """The version is one constant; releases number themselves, so it is checked by hand
    before the merge. The guide must not drift from it."""
    guide = (SCHEMA.parent / "panels.md").read_text()
    assert f"OpsTend {panel.SINCE_1_1} or newer" in guide


def _fleet_of(*features):
    nodes = [Node(id="b", name="node-b", address="10.0.0.2", features=list(features))]
    return SimpleNamespace(demo=False, fleet=lambda: SimpleNamespace(nodes=lambda: nodes))


@pytest.mark.parametrize("kind", ["adapter", pending.KIND])
def test_a_1_1_panel_waits_until_every_node_knows_it(kind):
    doc = Adapter.model_validate(drawn()).model_dump(mode="json")
    put = {"op": "put", "kind": kind, "id": doc["id"], "data": doc}
    with pytest.raises(holdback.HeldBack, match="node-b"):
        holdback.hold_back(_fleet_of(), put)
    holdback.hold_back(_fleet_of(panel.FEATURE), put)
    plain = Adapter.model_validate(data()).model_dump(mode="json")
    holdback.hold_back(_fleet_of(), {**put, "data": plain})
    assert panel.FEATURE in runtime.FEATURES
