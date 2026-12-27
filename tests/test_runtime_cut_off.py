"""A change of the runtime cut off by a change of leader (#953): nothing of it is started
by hand, as the other copy may exist. Bringing it back by itself is not built yet."""

import pytest

from opstend.core import inflight
from opstend.workloads import comeback, relocate_job
from opstend.workloads.models import Workload
from test_comeback_jobs import settled, setup
from test_comeback_network import backend_with

SAID = "change of its runtime was cut off"


def cut_off(store, *, switched: bool, asks: bool = False):
    doc = store.get("workload", "notes")
    mark = comeback.Mark(
        id="notes", host_id=doc["host_id"], before=doc, after=doc, was_running=True,
        runtime_change=True, asks=asks,
    )  # fmt: skip
    store.put(comeback.KIND, "notes", mark.model_dump(mode="json"))
    now = {"runtime": "libvirt-vm", "state": "running"} if switched else {"state": "moving"}
    store.put("workload", "notes", doc | now)


async def told(ops):
    async def tell(mark, why):
        await ops._tell(mark, why)

    return tell


async def test_before_the_switch_it_is_said_and_stays_held(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    cut_off(store, switched=False)
    await settled(store, ops, await told(ops))
    doc = store.get("workload", "notes")
    assert doc["state"] == "failed" and SAID in doc["message"]
    assert SAID in comeback.held(store, "notes")
    await settled(store, ops)  # asked once, nothing more by itself
    assert store.get(comeback.KIND, "notes")["asks"]


async def test_after_the_switch_the_new_place_is_the_application(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    cut_off(store, switched=True)
    await settled(store, ops)
    assert store.get(comeback.KIND, "notes") is None
    assert not comeback.held(store, "notes")
    assert store.get("workload", "notes")["state"] == "running"


@pytest.mark.parametrize("action", ["start", "restart"])
async def test_it_is_not_started_by_hand(monkeypatch, action):
    log, store, backend = backend_with(monkeypatch)
    cut_off(store, switched=False, asks=True)
    store.put("workload", "notes", store.get("workload", "notes") | {"state": "failed"})
    del log[:]
    with pytest.raises(RuntimeError, match=SAID):
        await backend.call("workload.power", {"workload": "notes", "action": action})
    assert not [x for x in log if "podman start" in x or "podman restart" in x]


async def test_no_restore_and_no_further_change_of_the_runtime(monkeypatch):
    log, store, ops = setup(monkeypatch)
    record = await ops.backup("notes")
    cut_off(store, switched=False, asks=True)
    del log[:]
    with pytest.raises(RuntimeError, match=SAID):
        await ops.restore(record.id)
    assert not [x for x in log if "podman" in x]
    w = Workload.model_validate(store.get("workload", "notes") | {"state": "running"})
    assert SAID in relocate_job.refusal(w, "libvirt-vm", {}, None, store)


async def test_the_mark_of_a_move_is_cleared_unless_another_leader_has_it():
    for led, kept in ((True, False), (False, True)):
        written: list[dict] = []

        async def write(command, into=written):
            into.append(command)

        commands = inflight.Commands(leads=lambda led=led: led)
        token = inflight.CURRENT.set(commands)
        try:
            await relocate_job.over(write, "notes")
        finally:
            inflight.CURRENT.reset(token)
        assert (not written) is kept
