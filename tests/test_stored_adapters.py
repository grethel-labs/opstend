"""A node that is behind keeps what it can read of the stored adapters and names the rest
(#1068)."""

from functools import partial

import pytest
import yaml

from opstend import actions
from opstend.config import Config
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, Job, JobState, Step
from opstend.runtime import Runtime
from opstend.workloads import redefine, stored_adapters
from opstend.workloads.backends.podman import PodmanBackend
from opstend.workloads.catalog import CATALOG_DIR, Adapter, load_builtin
from opstend.workloads.models import Workload
from opstend.workloads.stored_adapters import Unreadable, read, stamped
from test_stopped_stays_stopped import Podman, app, backend_with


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


def live(definition):
    """An installed application on the backend of real systems, with fake containers."""
    w = app()
    w.adapter, w.definition = "mine", definition
    podman = Podman(w)
    backend, store = backend_with(w, podman)
    return w, podman, backend, store


async def job(tmp_path, backend, store, step, **params):
    registry = ActionRegistry()
    actions.register(registry, store, backend)
    engine = Engine(store, AuditLog(tmp_path / "audit.log"), registry)
    engine.refuses = partial(stored_adapters.blocked, store)  # as the runtime sets it
    made = Job(title="t", category="power", target="workload/who", requested_by="anna",
               reason="r", steps=[Step(action=step, params={"workload": "who", **params})])  # fmt: skip
    made = await engine.preview(made)
    await engine.approve(made.id, "anna", made.fingerprint, in_person=True)
    return await engine.run(made.id)


@pytest.mark.parametrize(
    ("step", "params"),
    [("workload.power", {"action": "start"}), ("workload.test", {}), ("workload.reopen", {})],
)
async def test_a_real_system_refuses_the_step_before_it_starts(tmp_path, step, params):
    _, podman, backend, store = live(doc(tomorrow="x"))
    done = await job(tmp_path, backend, store, step, **params)
    assert done.state == JobState.FAILED
    assert done.message == "A step failed. Nothing was changed."
    assert "newer version" in done.steps[0].error
    assert podman.calls == []


async def test_a_real_system_still_stops_it(tmp_path):
    _, podman, backend, store = live(doc(tomorrow="x"))
    done = await job(tmp_path, backend, store, "workload.power", action="stop")
    assert done.state == JobState.SUCCEEDED, done.steps[0].error
    assert podman.up() == set()


def test_the_runtime_asks_before_every_step():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    assert rt.engine.refuses.func is stored_adapters.blocked
    assert rt.engine.refuses.args == (rt.store,)


def test_every_step_on_an_application_says_whether_it_runs_it():
    """A new one must be placed: refused where the definition cannot be read, or always
    possible."""
    registered = {
        n for n in Runtime(Config(), demo=True).registry.names() if n.startswith("workload.")
    }
    runs, always, depends = stored_adapters.RUNS, stored_adapters.ALWAYS, stored_adapters.DEPENDS
    assert not runs & always and not (runs | always) & depends
    assert registered - runs - always - depends == set()


def test_an_operation_granted_to_another_app_is_asked_what_it_does():
    store = live(doc(tomorrow="x"))[3]
    for operation, refused in (("start", True), ("configure", True), ("restart", True),
                               ("stop", False), ("backup", False)):  # fmt: skip
        said = stored_adapters.blocked(
            store, "workload.scoped_operation", {"workload": "who", "operation": operation}
        )
        assert bool(said) is refused, operation


async def test_a_restart_by_opstend_itself_makes_nothing_anew(monkeypatch):
    """Self-healing starts the containers that are there; where they are gone, it does not
    make them from a definition it cannot read."""
    _, podman, backend, _ = live(doc(tomorrow="x"))

    async def gone(self, runner, names, network="", *, check=True):
        return type("R", (), {"code": 1})()

    monkeypatch.setattr(PodmanBackend, "restart", gone)
    with pytest.raises(RuntimeError, match="needs a newer version"):
        await backend.repair("who")
    assert not [c for c in podman.calls if c[:2] == ["podman", "create"]]
