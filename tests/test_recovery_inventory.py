"""Every slot has a recovery inventory entry, and every application that fills one keeps
its state where a backup finds it (docs/recovery-inventory.md)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.disaster import inventory
from opstend.runtime import Runtime
from opstend.system_services import Provider, Slot
from opstend.workloads.catalog import load_builtin


def test_every_slot_has_an_entry_for_each_provider_it_can_have():
    assert inventory.missing() == []
    for slot in Slot:
        for provider in (Provider.BUILTIN, Provider.MANAGED, Provider.EXTERNAL, Provider.NONE):
            spec = inventory.spec_for(slot, provider.value)
            assert spec is not None, f"{slot} has no inventory entry for {provider}"
            assert spec.owner and spec.restore and spec.destination
            if spec.kind == inventory.STATEFUL:
                assert spec.state and spec.backup, f"{slot}: a stateful provider says what"


def test_an_external_provider_is_shown_as_the_operators():
    for slot in (Slot.SECRETS, Slot.IDENTITY, Slot.DIRECTORY, Slot.REMOTE_ACCESS):
        assert inventory.spec_for(slot, "external").kind == inventory.OPERATOR


def test_each_adapter_that_fills_a_slot_marks_its_state_for_backup():
    """The same inventory is required before a new stateful provider is enabled."""
    for adapter in load_builtin().values():
        for slot in adapter.provides:
            spec = inventory.spec_for(slot, "managed")
            assert spec is not None, f"{adapter.id}: {slot} has no inventory entry"
            if spec.kind != inventory.STATEFUL:
                continue
            kept = [v for s in adapter.services for v in s.volumes if v.backup]
            assert kept or not spec.volumes, f"{adapter.id} keeps state but marks none for backup"


def test_the_inventory_is_served_with_the_state_of_each_step():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        rows = web.get("/api/disaster/inventory").json()
    assert {r["slot"] for r in rows} == {s.value for s in Slot}
    assert all(r["inventory"] for r in rows)
    secrets = next(r for r in rows if r["slot"] == "secrets")
    assert secrets["inventory"]["owner"] and secrets["inventory"]["state"]


def test_copies_in_the_storage_locations_count_for_the_state_and_the_applications():
    import json
    from datetime import UTC, datetime

    from opstend.disaster import copies
    from opstend.workloads import locations
    from opstend.workloads.models import Workload

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    places = [
        locations.Location(id="a1", name="A", kind="sftp", target={"host": "198.51.100.7"}),
        locations.Location(
            id="b2", name="B", kind="webdav", target={"url": "https://dav.example.com"}
        ),
    ]

    now = datetime.now(UTC).isoformat()
    rt.store.set_meta(copies.KIT, json.dumps({"created": now}))
    rt.store.set_meta(copies.LATEST, json.dumps({"name": "s2.opr", "created": now}))
    assert "no storage outside the fleet is set up" in inventory._controller_status(rt, []).problems
    sent = {"state": "copied", "name": "s2.opr", "at": now, "verified": {"at": now}}
    rt.store.set_meta(copies.OUTSIDE, json.dumps({"b2": sent}))
    assert inventory._controller_status(rt, places).problems == []
    rt.store.set_meta(copies.OUTSIDE, json.dumps({"a1": {"state": "failed"}, "b2": sent}))
    assert inventory._controller_status(rt, places).problems == [
        "the newest copy outside the fleet failed"
    ]

    workload = Workload.model_validate(rt.store.list("workload")[0])
    for d in rt.store.list("backup"):
        rt.store.delete("backup", d["id"])
    record = {
        "id": "k1",
        "workload_id": workload.id,
        "name": workload.name,
        "state": "complete",
        "created_at": now,
        "host_id": "linux:a",
        "stored_on": "linux:b",
        "node_id": "b",
        "outside": {"b2": sent},
    }
    rt.store.put("backup", "k1", record)
    found = inventory._workload_status(rt, workload, places)
    assert found.latest_offsite_copy == now and found.latest_offsite_verified == now
    assert not [p for p in found.problems if "outside" in p]
    lost = {**sent, "damage": "affected"}
    rt.store.put("backup", "k1", record | {"outside": {"b2": lost}})
    found = inventory._workload_status(rt, workload, places)
    assert "no complete copy outside the fleet" in found.problems
    rt.store.put("backup", "k1", record | {"outside": {"a1": {"state": "failed"}, "b2": sent}})
    found = inventory._workload_status(rt, workload, places)
    assert "the newest copy outside the fleet failed" in found.problems


def test_not_ready_names_the_applications_without_a_complete_copy_beside_everything_else(
    monkeypatch,
):
    import json
    from datetime import UTC, datetime

    from opstend.disaster import copies
    from opstend.workloads import locations

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    place = locations.Location(id="a1", name="A", kind="sftp", target={"host": "198.51.100.7"})
    rt.store.put(locations.KIND, place.id, place)
    rules = {"backup": {"targets": [{"location": "a1", "keep": {"daily": 3}}]}}
    rt.store.set_meta(locations.RULES, json.dumps(rules))
    now = datetime.now(UTC).isoformat()
    rt.store.set_meta(copies.KIT, json.dumps({"created_at": now}))
    rt.store.set_meta(copies.LATEST, json.dumps({"name": "s2.opr", "created": now, "bytes": 1}))
    node = rt.store.list("node")[0]
    healthy = {"recovery_copy": "s2.opr", "state": "healthy"}
    rt.store.put("node", node["id"], node | healthy)
    monkeypatch.setattr(copies, "local_names", lambda _rt: ["s2.opr"])
    workload = rt.store.list("workload")[0]
    lost = {"state": "copied", "damage": "affected"}
    record = {"id": "k1", "workload_id": workload["id"], "outside": {"a1": lost}}
    rt.store.put("backup", "k1", record)
    failed = {"state": "failed", "error": "refused"}
    rt.store.set_meta(copies.OUTSIDE, json.dumps({"a1": failed}))

    found = copies.overview(rt)

    assert not found["ready"] and not found["checking"]
    assert "did not reach A" in found["missing"]
    assert f"No complete copy outside the fleet of: {workload['name']}." in found["missing"]
