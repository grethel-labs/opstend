"""A change of the runtime cut off by a change of leader (#953): nothing of it is started
by hand, as the other copy may exist. Bringing it back by itself is not built yet."""

import pytest

from opstend.adapters.runner import Result
from opstend.core import inflight
from opstend.workloads import comeback, relocate_job
from opstend.workloads.models import Workload
from test_comeback_jobs import NEW, settled, setup
from test_comeback_network import backend_with

SAID = "change of its runtime was cut off"


def cut_off(store, *, switched: bool, asks: bool = False):
    doc = store.get("workload", "notes")
    mark = comeback.Mark(
        id="notes", host_id=doc["host_id"], before=doc, after=doc, was_running=True,
        runtime_change=True, asks=asks,
    )  # fmt: skip
    store.put(comeback.RUNTIME, "notes", mark.model_dump(mode="json"))
    now = {"runtime": "libvirt-vm", "state": "running"} if switched else {"state": "moving"}
    store.put("workload", "notes", doc | now)


async def told(ops):
    async def tell(mark, why):
        await ops._tell(mark, why)

    return tell


def stopped(monkeypatch, ops) -> None:
    """Nothing of the application runs on its host."""
    side, _host = ops.side("linux:a")

    class Gone(type(side.runner)):
        async def run(self, argv, **kw):
            if argv[:2] == ["podman", "inspect"]:
                return Result(argv, 125, "", "no such object")
            return await super().run(argv, **kw)

    object.__setattr__(side, "runner", Gone(side.runner.log, side.runner.name))


async def test_before_the_switch_it_is_said_and_stays_held(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    stopped(monkeypatch, ops)
    cut_off(store, switched=False)
    await settled(store, ops, await told(ops))
    doc = store.get("workload", "notes")
    assert doc["state"] == "failed" and SAID in doc["message"]
    assert SAID in comeback.held(store, "notes")
    await settled(store, ops)  # asked once, nothing more by itself
    assert store.get(comeback.RUNTIME, "notes")["asks"]


async def test_an_application_that_still_runs_is_not_called_failed(monkeypatch):
    """Cut off before anything was stopped: it goes on, only the change is held."""
    log, store, ops = setup(monkeypatch)
    cut_off(store, switched=False)
    del log[:]
    await settled(store, ops, await told(ops))
    doc = store.get("workload", "notes")
    assert doc["state"] == "running"
    assert SAID in doc["message"] and "still runs as before" in doc["message"]
    assert comeback.held(store, "notes")
    assert not [x for x in log if "podman start" in x or "podman stop" in x]


async def test_the_mark_knows_the_new_place_and_the_direction():
    written: list[dict] = []

    class Rt:
        async def write(self, command):
            written.append(command["data"])

    w = Workload.model_validate(
        {"id": "notes", "name": "n", "host_id": "linux:a", "state": "running", "services": []}
    )
    moved = w.model_copy(update={"runtime": "libvirt-vm"})
    await relocate_job._hold(Rt(), "job-1", w, moved.model_dump(mode="json"), back=True)
    mark = comeback.Mark.model_validate(written[-1])
    assert mark.back and mark.after["runtime"] == "libvirt-vm"
    assert not mark.before.get("runtime")
    store = {comeback.RUNTIME: written[-1]}

    class Kept:
        def get(self, kind, _id):
            return store.get(kind)

    made = moved.model_copy(update={"host_id": "linux:vm", "guest": {"vmid": 7}})
    await comeback.made(Rt().write, Kept(), "notes", made.model_dump(mode="json"))
    assert written[-1]["after"]["host_id"] == "linux:vm"
    assert written[-1]["after"]["guest"] == {"vmid": 7}
    assert written[-1]["before"]["host_id"] == "linux:a"


async def test_after_the_switch_the_new_place_is_the_application(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    cut_off(store, switched=True)
    await settled(store, ops)
    assert store.get(comeback.RUNTIME, "notes") is None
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


@pytest.mark.parametrize(
    "action",
    ["workload.update", "workload.configure", "workload.egress", "workload.network",
     "workload.close", "workload.deploy", "workload.rewire"],
)  # fmt: skip
async def test_nothing_that_remakes_it_is_carried_out(monkeypatch, action):
    log, store, backend = backend_with(monkeypatch)
    cut_off(store, switched=False, asks=True)
    store.put("workload", "notes", store.get("workload", "notes") | {"state": "running"})
    del log[:]
    with pytest.raises(RuntimeError, match=SAID):
        await backend.call(action, {"workload": "notes"})
    assert not [x for x in log if "podman" in x]
    assert comeback.held(store, "notes")


async def test_another_job_never_takes_the_mark_away(monkeypatch):
    """The marks of an update or a restore are others: neither writes over this one."""
    _log, store, ops = setup(monkeypatch)
    cut_off(store, switched=False, asks=True)
    store.put("workload", "notes", store.get("workload", "notes") | {"state": "running"})
    await ops.update("notes", {"web": NEW})
    assert store.list(comeback.KIND) == []
    assert comeback.held(store, "notes")


async def test_it_can_be_removed_and_nothing_of_the_mark_stays(monkeypatch):
    _log, store, backend = backend_with(monkeypatch)
    cut_off(store, switched=False, asks=True)
    store.put("workload", "notes", store.get("workload", "notes") | {"state": "failed"})
    await backend.call("workload.remove", {"workload": "notes", "purge": False})
    assert not comeback.held(store, "notes")


def test_what_self_management_leaves_alone_for_it(monkeypatch):
    _log, store, _ops = setup(monkeypatch)
    cut_off(store, switched=False)
    for action in ("workload.update", "workload.relocate_clean", "workload.relocate_back"):
        assert SAID in comeback.refused(store, action, {"workload": "notes"}), action
    for action, params in (
        ("workload.backup", {"workload": "notes"}),
        ("workload.remove", {"workload": "notes"}),
        ("workload.update", {"workload": "other"}),
        ("host.patch", {}),
    ):
        assert not comeback.refused(store, action, params), action


def test_a_restart_by_hand_or_by_itself_is_not_proposed_for_a_failed_one(monkeypatch):
    _log, store, _ops = setup(monkeypatch)
    cut_off(store, switched=False)
    store.put("service", "svc", {"id": "svc", "workload_id": "notes"})
    store.put("workload", "notes", store.get("workload", "notes") | {"state": "failed"})
    for action, params in (
        ("workload.power", {"workload": "notes", "action": "restart"}),
        ("service.restart", {"service": "svc"}),
    ):
        assert SAID in comeback.refused(store, action, params), action
    stop = {"workload": "notes", "action": "stop"}
    assert not comeback.refused(store, "workload.power", stop)
    store.put("workload", "notes", store.get("workload", "notes") | {"state": "running"})
    assert not comeback.refused(store, "service.restart", {"service": "svc"}), "it crashed"


@pytest.mark.parametrize(("state", "started"), [("failed", False), ("running", True)])
async def test_a_repair_starts_only_one_that_should_run(monkeypatch, state, started):
    log, store, backend = backend_with(monkeypatch)
    cut_off(store, switched=False, asks=True)
    store.put("workload", "notes", store.get("workload", "notes") | {"state": state})
    del log[:]
    if started:
        await backend.repair("notes")
    else:
        with pytest.raises(RuntimeError, match=SAID):
            await backend.repair("notes")
    assert bool([x for x in log if "podman restart" in x or "podman start" in x]) is started
