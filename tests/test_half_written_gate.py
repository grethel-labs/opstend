"""Nothing starts an application on half written data, whatever way it takes (#1012)."""

import pytest

from opstend.workloads import comeback, stored_adapters
from test_comeback_jobs import half_written
from test_comeback_network import backend_with


@pytest.mark.parametrize(
    "action, params, refused",
    [
        ("workload.power", {"action": "start"}, True),
        ("workload.power", {"action": "restart"}, True),
        ("workload.power", {"action": "stop"}, False),
        ("workload.deploy", {}, True),
        ("workload.configure", {}, True),
        ("workload.update", {}, True),
        ("workload.egress", {}, True),
        ("workload.network", {}, True),
        ("workload.rewire", {}, True),
        ("workload.reopen", {}, True),
        ("workload.run_action", {}, True),
        ("workload.own_data", {}, True),
        ("workload.close", {}, False),
        ("workload.remove", {}, False),
        ("workload.backup", {}, False),
        ("workload.restore", {}, False),
        ("workload.recover", {}, False),
    ],
)
def test_every_way_that_starts_it_is_refused(monkeypatch, action, params, refused):
    _log, store, _backend = backend_with(monkeypatch)
    half_written(store, None, "b1")
    why = stored_adapters.blocked(store, action, {"workload": "notes", **params})
    assert why == (
        "Its data may be half changed, so it is not started. Restore a backup." if refused else ""
    )
    store.put("service", "wl-notes", {"id": "wl-notes", "workload_id": "notes"})
    assert stored_adapters.blocked(store, "service.restart", {"service": "wl-notes"})


async def test_closing_off_takes_access_away_without_starting_and_keeps_the_mark(monkeypatch):
    log, store, backend = backend_with(monkeypatch)
    mark = half_written(store, None, "b1")
    await backend.call("workload.close", {"workload": "notes"})
    assert not [x for x in log if "podman start" in x or "podman run -d" in x], log
    assert [x for x in log if "podman rm" in x] and [x for x in log if "podman create" in x]
    doc = store.get("workload", "notes")
    assert doc["state"] == "failed"
    exposed = {p["exposure"] for s in doc["services"] for p in s["ports"]}
    assert exposed <= {"internal"}
    assert store.get(comeback.KIND, "notes") == mark.model_dump(mode="json")
