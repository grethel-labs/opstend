"""A move into a virtual machine says which voting nodes would not reach it as leaders."""

from types import SimpleNamespace

import pytest

from opstend.cluster import reach_probe
from opstend.core.jobs import JobError
from opstend.core.store import Store
from opstend.workloads import guest_door, relocate_job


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


GUEST = {"node": "vm", "server": "host"}


def led_from_elsewhere(monkeypatch, *, direct: bool, server: bool | None):
    found = rt(monkeypatch, {"host": server})
    found.store.put("node", "me", {"id": "me", "name": "LEADER"})
    found.store.set_meta("peers", '{"vm": "https://vm.test:1", "host": "https://host.test:1"}')

    async def through(_rt, node_id, url):
        return direct

    monkeypatch.setattr(guest_door, "_gets_through", through)
    return found


async def test_a_machine_only_its_server_reaches_is_said_with_both_names(monkeypatch):
    found = led_from_elsewhere(monkeypatch, direct=False, server=True)
    said = await relocate_job.not_reached_text(found, GUEST, "Web")
    assert "LEADER" in said and "HOST" in said and "Web" in said


@pytest.mark.parametrize(("direct", "server"), [(True, True), (False, False), (False, None)])
async def test_nothing_is_claimed_that_was_not_seen(monkeypatch, direct, server):
    found = led_from_elsewhere(monkeypatch, direct=direct, server=server)
    assert await relocate_job.not_reached_text(found, GUEST, "Web") == ""


async def test_waiting_for_a_machine_out_of_reach_ends_with_why(monkeypatch):
    found = led_from_elsewhere(monkeypatch, direct=False, server=True)
    monkeypatch.setattr(relocate_job, "BOOT_WAIT_S", 0)

    class Silent:
        async def run(self, argv, **kw):
            raise ConnectionError("All connection attempts failed")

    with pytest.raises(JobError, match="only HOST, the server it runs on"):
        await relocate_job.await_machine(found, GUEST, Silent(), "Web")


@pytest.mark.parametrize("direct", [True, False])
async def test_going_back_says_before_approval_what_is_out_of_reach(monkeypatch, direct):
    found = led_from_elsewhere(monkeypatch, direct=direct, server=True)
    w = SimpleNamespace(id="web", name="Web", guest=GUEST)
    back = relocate_job.Back(found)
    record = SimpleNamespace(from_runtime="podman")
    monkeypatch.setattr(back, "_record", lambda params: record)
    monkeypatch.setattr(relocate_job, "_workload", lambda store, params: w)
    monkeypatch.setattr(relocate_job, "_live_names", lambda store, w: [])
    text = await back.preview({"workload": "web"}, None)
    assert ("only HOST" in text) is not direct
