"""A node that is behind keeps what it can read of the stored adapters and names the rest
(#1068)."""

import pytest
import yaml

from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import redefine, stored_adapters
from opstend.workloads.catalog import CATALOG_DIR, Adapter, load_builtin
from opstend.workloads.models import Workload
from opstend.workloads.stored_adapters import Unreadable, read, stamped


def doc(**changed) -> dict:
    data = load_builtin()["whoami"].model_dump(mode="json")
    data.update(id="mine", name="Mine", status="approved")
    data["settings"] = [{"name": "greeting", "label": "Greeting", "env": "GREETING"}]
    return {**data, **changed}


def test_a_key_that_holds_nothing_is_passed_over():
    assert read(doc(tomorrow=None, later=[], note="")).id == "mine"


@pytest.mark.parametrize("value", [False, 0, "x", ["a"]])
def test_a_key_with_a_value_is_taken_to_matter(value):
    with pytest.raises(Unreadable, match="Mine needs a newer version"):
        read(doc(tomorrow=value))


def test_what_the_writer_marked_as_only_telling_is_passed_over():
    data = doc(tagline="Hello", may_skip=["tagline", "settings.hint"])
    data["settings"][0]["hint"] = "a word"
    assert read(data).settings[0].name == "greeting"


@pytest.mark.parametrize("place", ["services", "network"])
def test_nothing_that_decides_how_it_runs_is_passed_over_even_if_marked(place):
    data = doc(may_skip=[f"{place}.confine", "confine"])
    part = data[place][0] if place == "services" else data[place]
    part["confine"] = True
    with pytest.raises(Unreadable):
        read(data)


def test_a_value_this_version_does_not_know_is_refused_in_words():
    with pytest.raises(Unreadable):
        read(doc(provides=["tomorrow"]))


def test_the_list_is_opstend_s_own_and_never_one_that_came_with_the_adapter():
    assert "may_skip" not in stamped(doc(may_skip=["network"]))
    # A file or a draft cannot bring one: writing stays strict.
    with pytest.raises(ValueError, match="may_skip"):
        Adapter.model_validate(
            {**yaml.safe_load((CATALOG_DIR / "whoami.yaml").read_text()), "may_skip": ["x"]}
        )


def test_only_texts_and_order_may_ever_be_marked():
    """A new field of an adapter or a setting is needed unless it is declared as telling."""
    for place in stored_adapters._marked():
        assert place.rpartition(".")[2] in {
            "tagline", "summary", "hint", "help", "description", "notes", "homepage", "order", "icon"
        }, place  # fmt: skip


def test_one_unreadable_adapter_drops_out_alone_and_is_named():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.store.put("adapter", "mine", doc())
    rt.store.put("adapter", "other", doc(id="other", name="Other", tomorrow="x"))
    # One that replaces a built-in adapter does not leave the built-in one in its place.
    rt.store.put("adapter", "whoami", doc(id="whoami", name="Whoami", provides=["tomorrow"]))
    found = rt.adapters()
    assert "mine" in found and "other" not in found
    assert len(rt.unreadable_adapters()) == 2
    assert any("Other needs a newer version" in t for t in rt.unreadable_adapters())


def test_an_installed_application_can_be_stopped_backed_up_and_removed_but_not_run():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    definition = doc(tomorrow="x")
    w = Workload(id="mine", name="Mine", runtime="podman", adapter="mine", services=[],
                 definition=definition)  # fmt: skip
    rt.store.put("workload", "mine", w.model_dump(mode="json"))
    shown = redefine.declared(w, load_builtin()["whoami"])
    assert shown is not None and shown.id == "mine", "its own, to show and to remove it by"
    unknown = w.model_copy(update={"definition": doc(provides=["tomorrow"])})
    assert redefine.declared(unknown, load_builtin()["whoami"]) is None, "no other adapter instead"
    for action, params in (
        ("workload.deploy", {}),
        ("workload.update", {}),
        ("workload.power", {"action": "start"}),
    ):
        assert "newer version" in stored_adapters.blocked(
            rt.store, action, {"workload": "mine", **params}
        )
    for action, params in (
        ("workload.backup", {}),
        ("workload.remove", {}),
        ("workload.power", {"action": "stop"}),
        ("workload.close", {}),
    ):
        assert stored_adapters.blocked(rt.store, action, {"workload": "mine", **params}) == ""
