"""A published application moves into a Proxmox virtual machine only where its ports can
be kept to the public entry on the whole way."""

from types import SimpleNamespace

import pytest

from opstend.core.jobs import JobError
from opstend.core.store import Store
from opstend.entry import service
from opstend.workloads import relocate, relocate_job
from test_relocate_api import _app

ENTRY = "linux:edge"


def rt(patch, *, entry_state="running", boot_rules="", silent=()):
    store = Store(":memory:")
    w = _app(exposure="public")
    store.put("publication", "p", {"id": "p", "workload_id": "mqtt", "state": "live",
                                   "hostname": "mqtt.example.org"})  # fmt: skip
    for host in (w.host_id, ENTRY):
        note = {"boot_rules": boot_rules} if boot_rules and host == w.host_id else {}
        node = {"id": f"node-{host}", "host_id": host, "name": host, "address_note": note}
        store.put("node", node["id"], node)

    def runner(host_id):
        async def run(argv, **kw):
            if host_id in silent:
                raise ConnectionError("no answer")

        return SimpleNamespace(run=run)

    entry = SimpleNamespace(host_id=ENTRY, state=entry_state, name="Public entry")
    found = SimpleNamespace(store=store, entries=[entry], runner=runner, patch=patch)
    return found, w


async def ask(found, w):
    fleet = SimpleNamespace(store=found.store, adapters=dict, host_runner=found.runner)
    found.patch.setattr(service, "entries", lambda store, adapters: found.entries)
    await relocate_job.ports_can_be_kept(fleet, w)


async def test_with_the_entry_running_and_every_host_answering_it_may_move(monkeypatch):
    await ask(*rt(monkeypatch))


@pytest.mark.parametrize(
    ("given", "said"),
    [
        ({"entry_state": "failed"}, "is not running"),
        ({"silent": (ENTRY,)}, "does not answer"),
        ({"boot_rules": "failed"}, "Restart"),
    ],
    ids=["entry down", "a host silent", "rules missing at the last start"],
)
async def test_it_stays_where_a_port_could_not_be_kept(monkeypatch, given, said):
    found, w = rt(monkeypatch, **given)
    with pytest.raises(JobError, match=said):
        await ask(found, w)


async def test_an_application_that_is_not_published_is_not_asked_about(monkeypatch):
    found, w = rt(monkeypatch, entry_state="failed")
    found.store.delete("publication", "p")
    await ask(found, w)


@pytest.mark.parametrize(("reason", "refused"), [("public entry", False), ("lab", True)])
def test_the_entrys_own_way_in_is_no_other_application(reason, refused):
    """A published container is reached by the entry over a way OpsTend made itself and
    remakes after the move (seen live: it refused every published application)."""
    w = _app(exposure="public")
    store = Store(":memory:")
    store.put("publication", "p", {"id": "p", "workload_id": "mqtt"})
    link = {"to_workload": "mqtt", "to_service": "in-1883", "port": 1883, "reason": reason}
    entry = {**_app().model_dump(mode="json"), "id": "entry", "connections": [link]}
    store.put("workload", "entry", entry)
    why = relocate_job.refusal(w, "proxmox-vm", {"proxmox-vm": ""}, None, store)
    assert ("other applications" in why) is refused


def _live(state="live"):
    store = Store(":memory:")
    store.put("publication", "p", {"id": "p", "workload_id": "mqtt", "state": state,
                                   "hostname": "mqtt.example.org"})  # fmt: skip
    return store


async def test_the_way_back_says_too_that_public_access_is_down():
    store = _live()
    w = _app(exposure="public")
    store.put("workload", "mqtt", w.model_dump(mode="json"))
    record = relocate.Relocation(
        workload="mqtt", from_runtime="proxmox-lxc", to_runtime="proxmox-vm",
        from_host="linux:b", to_host="linux:a", state=relocate.State.HELD,
    )  # fmt: skip
    store.put(relocate.KIND, "mqtt", record.model_dump(mode="json"))
    back = relocate_job.Back(SimpleNamespace(store=store))
    text = await back.preview({"workload": "mqtt"}, None)
    assert "Public access (mqtt.example.org) is down while it goes back" in text


@pytest.mark.parametrize(("state", "said"), [("live", True), ("withdrawn", False)])
def test_the_result_does_not_give_its_pause_as_the_visitors(state, said):
    text = relocate_job.moved_text("Moved.", _live(state), _app(exposure="public"))
    assert text.startswith("Moved.")
    assert ("public access was down longer" in text) is said
