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
