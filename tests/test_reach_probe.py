"""A move into a virtual machine says which voting nodes would not reach it as leaders."""

from types import SimpleNamespace

from opstend.cluster import reach_probe
from opstend.core.store import Store
from opstend.workloads import relocate_job


def rt(monkeypatch, seen):
    store = Store(":memory:")
    for ident in seen:
        store.put("node", ident, {"id": ident, "name": ident.upper()})

    async def ask(_rt, voter, node_id):
        return seen[voter]

    monkeypatch.setattr(reach_probe, "_ask", ask)
    return SimpleNamespace(
        store=store,
        raft=SimpleNamespace(voters=["me", *seen, "vm"]),
        config=SimpleNamespace(node=SimpleNamespace(id="me")),
    )


async def test_only_those_seen_not_to_get_there_are_named(monkeypatch):
    found = rt(monkeypatch, {"a": True, "b": False, "c": None})
    assert await reach_probe.not_from(found, "vm") == ["B"]


async def test_the_job_says_so_and_still_moves(monkeypatch):
    found = rt(monkeypatch, {"b": False})
    said = await relocate_job.out_of_reach_text(found, "vm", "Web")
    assert "B" in said and "Web" in said
    assert await relocate_job.out_of_reach_text(rt(monkeypatch, {"b": True}), "vm", "Web") == ""
