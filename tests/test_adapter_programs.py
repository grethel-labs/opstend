"""Adapters say which program they are a variant of (docs/design-app-shop.md, adapter key
`program`). Older nodes refuse unknown keys, so the key waits for the node feature, and an
installed application never keeps it in its definition."""

from types import SimpleNamespace

import pytest
import yaml
from pydantic import ValidationError

from opstend import runtime
from opstend.builder import draft
from opstend.core.models import Node
from opstend.workloads import catalog, holdback, pending
from opstend.workloads.catalog import Adapter

BASE = """
id: engine-gpu
name: Engine
version: "1.0.0"
description: Runs local models.
services:
  - name: web
    image: docker.io/traefik/whoami:v1.11
    ports: [{container: 80, exposure: lan}]
network: {egress: none}
tests:
  - {name: Answers, service: web, port: 80}
"""

PROGRAM = {
    "id": "inference",
    "name": "AI gateway",
    "description": "One API for local models, subscriptions and cloud providers.",
    "variant": "GPU (Vulkan)",
    "summary": "Local models run on the graphics card.",
    "order": 10,
    "part": False,
}

# Adapters other projects ship with OpsTend: replaced as a whole, never edited here.
VENDORED = {"advisories", "quality-guard", "repo-guard"}


def adapter(program=None):
    data = yaml.safe_load(BASE)
    if program is not None:
        data["program"] = program
    return Adapter.model_validate(data)


def test_the_program_block_is_read():
    found = adapter(PROGRAM)
    assert found.program is not None
    assert found.program.variant == "GPU (Vulkan)"
    assert found.program.order == 10
    assert found.program_id == "inference"


def test_defaults_of_the_program_block():
    found = adapter({"variant": "Standard"})
    assert found.program_id == "engine-gpu"
    assert found.program.order == 100
    assert found.program.part is False
    assert found.program.summary == ""
    assert adapter().program_id == "engine-gpu"


@pytest.mark.parametrize(
    "program",
    [
        {"id": "inference"},  # variant is required
        {"variant": ""},
        {"variant": "x" * 41},
        {"variant": "x", "id": "Inference"},
        {"variant": "x", "id": "-x"},
        {"variant": "x", "id": "a" * 41},
        {"variant": "x", "id": "a@b"},
        {"variant": "x", "summary": "s" * 161},
        {"variant": "x", "colour": "red"},
    ],
)
def test_a_wrong_program_block_is_refused(program):
    with pytest.raises(ValidationError):
        adapter(program)


def test_an_adapter_without_a_program_is_written_as_before():
    assert "program" not in adapter().model_dump(mode="json")
    assert adapter(PROGRAM).model_dump(mode="json")["program"]["variant"] == "GPU (Vulkan)"


def test_an_application_never_keeps_the_program_in_its_definition():
    # Else every installed application would see an adapter update once its adapter
    # names a program (`pending.passed` compares the definitions).
    old, new = adapter(), adapter(PROGRAM)
    assert "program" not in new.definition()
    assert pending._comparable(old.definition()) == pending._comparable(new.definition())


def rt(*features):
    nodes = [Node(id="b", name="node-b", address="10.0.0.2", features=list(features))]
    return SimpleNamespace(demo=False, fleet=lambda: SimpleNamespace(nodes=lambda: nodes))


@pytest.mark.parametrize("kind", ["adapter", pending.KIND])
def test_an_adapter_with_a_program_waits_until_every_node_knows_it(kind):
    doc = adapter(PROGRAM).model_dump(mode="json")
    put = {"op": "put", "kind": kind, "id": doc["id"], "data": doc}
    with pytest.raises(holdback.HeldBack, match="node-b"):
        holdback.hold_back(rt(), put)
    holdback.hold_back(rt(catalog.PROGRAMS_FEATURE), put)
    plain = adapter().model_dump(mode="json")
    holdback.hold_back(rt(), {**put, "data": plain})


def test_this_version_says_it_knows_programs():
    assert catalog.PROGRAMS_FEATURE == "adapter-programs"
    assert catalog.PROGRAMS_FEATURE in runtime.FEATURES


def checked(program, by_person=True):
    data = yaml.safe_load(BASE)
    data["program"] = program
    text = yaml.safe_dump(data)
    return draft.check(
        text if by_person else f"```yaml\n{text}```",
        "docker.io/traefik/whoami:v1.11",
        {"docker.io/traefik/whoami"},
        "engine-gpu",
        None,
        by_person=by_person,
        published=by_person,
    )


def test_a_models_draft_names_no_program():
    found = checked(PROGRAM, by_person=False)
    assert found.adapter is not None, found.problems
    assert found.adapter.program is None


def test_the_draft_check_keeps_a_sound_program():
    found = checked(PROGRAM)
    assert found.adapter is not None
    assert found.adapter.program.id == "inference"


def test_the_draft_check_refuses_a_wrong_program():
    found = checked({"id": "Bad Id", "variant": "x"})
    assert found.adapter is None
    assert any("program" in p for p in found.problems)


def test_opstends_own_adapters_name_their_variant():
    for found in catalog.load_builtin().values():
        if found.id in VENDORED or found.id.startswith("inference"):
            continue
        assert found.program is not None, found.id
        assert found.program_id == found.id
        assert 1 <= len(found.program.variant) <= 40


def test_inference_is_one_program_in_seven_variants():
    """The vendored inference release names its program: one tile with the gateways
    first and the engines alone as parts."""
    from opstend.workloads import programs

    shipped = catalog.load_builtin()
    (inference,) = [
        g for g in programs.group(shipped.values(), set(shipped)) if g.id == "inference"
    ]
    assert not inference.problems
    assert [(a.id, a.program.order, a.program.part) for a in inference.variants] == [
        ("inference-gateway-vulkan", 10, False),
        ("inference-gateway", 20, False),
        ("inference-gateway-remote", 30, False),
        ("inference-vulkan", 40, False),
        ("inference", 50, False),
        ("inference-engine-vulkan", 60, True),
        ("inference-engine", 70, True),
    ]
    assert {a.version for a in inference.variants} == {"1.11.2"}
    assert programs.program_head(inference)["name"] == "Inference"
