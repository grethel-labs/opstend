"""An update whose download fails, or that is cut off, does not leave the application
down (#953)."""

from __future__ import annotations

import asyncio
import dataclasses

import pytest

from opstend.adapters.runner import Result
from opstend.cluster.consensus import Role
from opstend.config import Config
from opstend.core import inflight
from opstend.core.jobs import FunctionAction, Job, JobState, Step
from opstend.runtime import Runtime
from opstend.workloads import backups, bootgate, comeback
from opstend.workloads.backups import BackupKind
from opstend.workloads.models import Workload
from test_app_updates import NEW, Updating, setup

NAME = "notes-web"


class Registry(Updating):
    """Gives out the new image `times` times, then is away."""

    times = 0

    async def run(self, argv, **kw):
        if argv[:2] == ["podman", "pull"] and argv[-1] == NEW:
            if not self.times:
                self.log.append(f"{self.name}: registry away")
                return Result(argv, 125, "", "no such host")
            self.times -= 1
        return await super().run(argv, **kw)


def ran(log, *words):
    return [x for x in log if x.startswith("a: podman") and all(w in x for w in words)]


def with_runner(monkeypatch, cls, **kw):
    log, store, ops = setup(monkeypatch)
    side, _host = ops.side("linux:a")
    runner = cls(log, "a")
    for name, value in kw.items():
        setattr(runner, name, value)
    object.__setattr__(side, "runner", runner)
    return log, store, ops


async def test_the_new_image_is_there_before_the_application_is_stopped(monkeypatch):
    log, store, ops = setup(monkeypatch)
    await ops.update("notes", {"web": NEW})
    downloads = [i for i, x in enumerate(log) if x.startswith("a: podman pull") and NEW in x]
    stops = [i for i, x in enumerate(log) if x.startswith("a: podman stop") and NAME in x]
    assert downloads[-1] < stops[-1], "there before it is stopped for the switch"
    assert store.list(comeback.KIND) == []


async def test_a_registry_gone_after_the_trial_leaves_the_application_running(monkeypatch):
    log, store, ops = with_runner(monkeypatch, Registry, times=1)  # the trial gets it
    with pytest.raises(RuntimeError, match="no such host"):
        await ops.update("notes", {"web": NEW})
    assert "a: registry away" in log
    assert not [x for x in ran(log, "podman rm") if x.split()[-1] == NAME]
    assert store.get("workload", "notes")["state"] == "running"
    assert store.list(comeback.KIND) == []


class CutOff(Updating):
    """The job's task is cancelled while the new version starts: the service stops."""

    async def commands(self, key, stop=False, seal=False):
        return None  # a machine that cannot seal

    async def run(self, argv, **kw):
        if (
            argv[:2] == ["podman", "create"]
            and NAME in argv
            and argv[-1].startswith(NEW)
            and not argv[argv.index("--network") + 1].startswith(
                ("opstend-wl-vfy-", "opstend-wl-upd-")
            )
        ):
            raise asyncio.CancelledError
        return await super().run(argv, **kw)


async def test_an_update_cut_off_leaves_a_mark_that_brings_the_old_version_back(monkeypatch):
    log, store, ops = with_runner(monkeypatch, CutOff)
    with inflight.tagged("job-key", False), pytest.raises(asyncio.CancelledError):
        await ops.update("notes", {"web": NEW})
    [left] = store.list(comeback.KIND)
    assert (left["key"], left["phase"], left["was_running"]) == ("job-key", "started", True)
    assert left["backup"], "the copy taken before the new version ran"

    async def quiet(mark):
        return True

    async def tell(mark, why):
        raise AssertionError(why)

    del log[:]
    await comeback.settle(store, ops.write, set, set(), quiet, ops.come_back, tell)
    assert store.list(comeback.KIND) == []
    doc = store.get("workload", "notes")
    assert doc["state"] == "running"
    assert all(s["image"] != NEW for s in doc["services"])
    assert "brought back" in doc["message"]
    assert [x for x in log if "copy " in x], "its data is put back from that copy"


async def test_nothing_starts_while_the_host_cannot_show_that_the_job_is_gone(monkeypatch):
    log, store, ops = with_runner(monkeypatch, CutOff)
    with inflight.tagged("job-key", False), pytest.raises(asyncio.CancelledError):
        await ops.update("notes", {"web": NEW})
    del log[:]
    await ops.recover(set())  # this host's runner cannot seal
    assert not [x for x in log if "podman create" in x or "podman start" in x]
    assert store.get("workload", "notes")["state"] == "failed"
    assert "cannot make sure" in store.get("workload", "notes")["message"]


@pytest.mark.parametrize("state", ["updating", "moving", "deploying"])
async def test_a_state_left_by_an_earlier_version_is_said_and_nothing_is_started(
    monkeypatch, state
):
    log, store, ops = setup(monkeypatch)
    store.put("workload", "notes", store.get("workload", "notes") | {"state": state})
    await ops.recover({"workload/notes"})
    assert store.get("workload", "notes")["state"] == state, "a job is at work on it"
    await ops.recover(set())
    assert store.get("workload", "notes")["state"] == "failed"
    assert "cut off" in store.get("workload", "notes")["message"]
    assert not [x for x in log if "podman create" in x or "podman start" in x]


async def test_an_unreachable_host_does_not_stop_the_rest_of_the_tidying_up(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    doc = store.get("workload", "notes")
    store.put("workload", "away", doc | {"id": "away", "state": "backing-up", "host_id": "linux:z"})
    store.put("workload", "notes", doc | {"state": "updating"})
    await ops.recover(set())
    assert store.get("workload", "away")["state"] == "backing-up", "tried again later"
    assert store.get("workload", "notes")["state"] == "failed"


class CutAtStop(Updating):
    """The leader is gone right after the last copy stopped the application."""

    stops = 0

    async def commands(self, key, stop=False, seal=False):
        return []

    async def run(self, argv, **kw):
        result = await super().run(argv, **kw)
        if argv[:2] == ["podman", "stop"] and argv[-1] == NAME:
            self.stops += 1
            if self.stops == 2:  # the copy for the trial stopped it once before
                raise asyncio.CancelledError
        return result


async def quiet(mark):
    return True


async def silent(mark, why):
    raise AssertionError(why)


async def test_a_job_gone_during_the_last_copy_is_brought_back(monkeypatch):
    _log, store, ops = with_runner(monkeypatch, CutAtStop)
    with inflight.tagged("job-key", False), pytest.raises(asyncio.CancelledError):
        await ops.update("notes", {"web": NEW})
    [left] = store.list(comeback.KIND)
    assert (left["phase"], left["backup"]) == ("down", None)
    await comeback.settle(store, ops.write, set, set(), quiet, ops.come_back, silent)
    assert store.get("workload", "notes")["state"] == "running"
    assert store.list(comeback.KIND) == []


async def test_the_old_state_coming_back_counts_as_nothing_new(monkeypatch):
    """A second change of leader must not put a copy back over what was written since."""
    _log, store, ops = with_runner(monkeypatch, CutAtStop)
    with inflight.tagged("job-key", False), pytest.raises(asyncio.CancelledError):
        await ops.update("notes", {"web": NEW})
    mark = comeback.Mark.model_validate(store.list(comeback.KIND)[0])
    await ops.come_back(comeback.Action.START_OLD, mark)
    assert store.get(comeback.KIND, "notes")["phase"] == "down"


async def test_an_application_that_had_failed_stays_marked_failed(monkeypatch):
    _log, store, ops = with_runner(monkeypatch, CutAtStop)
    doc = store.get("workload", "notes")
    mark = comeback.Mark(
        id="notes", host_id=doc["host_id"], before=doc | {"state": "failed"}, after=doc,
        was_running=True,
    )  # fmt: skip
    await ops.come_back(comeback.Action.START_OLD, mark)
    assert store.get("workload", "notes")["state"] == "failed"


def half_written(store, ops, record):
    """As a restore that was cut off while it wrote leaves it (#953)."""
    doc = store.get("workload", "notes")
    mark = comeback.Mark(
        id="notes", host_id=doc["host_id"], before=doc, after=doc, was_running=True,
        phase=comeback.Phase.WRITING, backup=record, asks=True,
    )  # fmt: skip
    store.put(comeback.KIND, "notes", mark.model_dump(mode="json"))
    store.put("workload", "notes", doc | {"state": "failed"})
    return mark


async def test_what_to_restore_is_said_with_its_date(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    good = (await ops.backup("notes")).id
    mark = half_written(store, ops, good)
    await ops._tell(mark, "ask")
    made = ops.record(good)
    said = store.get("workload", "notes")["message"]
    assert f"{made.created_at:%Y-%m-%d %H:%M}" in said and "before the job" in said


async def test_a_copy_taken_of_half_written_data_is_marked_as_such(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    good = (await ops.backup("notes")).id
    half_written(store, ops, good)
    assert (await ops.backup("notes")).partial
    assert not ops.record(good).partial


async def test_the_restore_it_asks_for_clears_the_mark(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    good = (await ops.backup("notes")).id
    half_written(store, ops, good)
    done = await ops.restore(good)
    assert ops.record(done["safety_backup"]).partial
    assert store.list(comeback.KIND) == []
    assert store.get("workload", "notes")["state"] == "running"


async def test_a_restore_that_fails_never_goes_back_to_half_written_data(monkeypatch):
    log, store, ops = setup(monkeypatch)
    good = (await ops.backup("notes")).id
    half_written(store, ops, good)
    pull = ops.pull

    async def broken(target, volume, source, export_options, import_options):
        if import_options["into"].startswith("opstend-notes-"):
            log.append(f"restore into {import_options['into']}")
            raise RuntimeError("disk gone")
        return await pull(target, volume, source, export_options, import_options)

    ops.pull = broken
    del log[:]
    with inflight.tagged("second-key", False), pytest.raises(RuntimeError, match="disk gone"):
        await ops.restore(good)
    assert len([x for x in log if x.startswith("restore into")]) == 1, "nothing was put back"
    assert not [x for x in log if "podman start" in x and x.endswith(NAME)][1:]
    assert store.get("workload", "notes")["state"] == "failed"
    [left] = store.list(comeback.KIND)
    assert (left["asks"], left["backup"], left["phase"]) == (True, good, "writing")


async def test_a_second_cut_off_restore_still_leaves_the_good_copy(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    good = (await ops.backup("notes", BackupKind.BEFORE_RESTORE)).id
    half_written(store, ops, good)
    pull = ops.pull

    async def gone(target, volume, source, export_options, import_options):
        if import_options["into"].startswith("opstend-notes-"):
            raise asyncio.CancelledError  # the service stops while it writes
        return await pull(target, volume, source, export_options, import_options)

    ops.pull = gone
    with inflight.tagged("second-key", False), pytest.raises(asyncio.CancelledError):
        await ops.restore(good)

    async def quiet(mark):
        return True

    await comeback.settle(store, ops.write, set, set(), quiet, ops.come_back, ops._tell)
    [left] = store.list(comeback.KIND)
    assert (left["asks"], left["backup"]) == (True, good)
    assert ops.record(good).state == "complete" and not ops.record(good).partial
    [half] = [b for b in ops.records("notes") if b.id != good]
    assert half.partial
    gone_ids = {b.id for b in backups.expired(ops.records("notes"), keep_scheduled=1)}
    assert good not in gone_ids


async def test_no_job_starts_on_an_application_that_is_being_brought_back(tmp_path, monkeypatch):
    rt = Runtime(Config(data_dir=str(tmp_path)), demo=True, demo_delay=0.0)
    rt.raft.role = Role.LEADER

    async def put(command):
        rt.store.apply(command)

    rt.engine._writer = put
    monkeypatch.setattr(rt, "write", put)

    async def done(params, ctx):
        return {}

    rt.registry.register(
        FunctionAction("test.touch", "deploy", describe=lambda p: "x", execute=done)
    )
    made = await rt.engine.preview(
        Job(title="x", category="deploy", target="workload/a", steps=[Step(action="test.touch")])
    )
    job = await rt.engine.approve(made.id, "admin")
    rt._reviving.add("workload/a")
    await rt.dispatch()
    await asyncio.sleep(0.05)
    assert rt.engine.get(job.id).state == JobState.SCHEDULED

    rt._reviving.clear()
    await rt.dispatch()
    await asyncio.sleep(0.05)
    assert rt.engine.get(job.id).state == JobState.SUCCEEDED


class StartCut(Updating):
    """The service stops during the last copy, and starting again does not finish."""

    stops = 0

    async def run(self, argv, **kw):
        if self.stops == 2 and argv[:2] == ["podman", "start"] and argv[-1] == NAME:
            raise asyncio.CancelledError
        result = await super().run(argv, **kw)
        if argv[:2] == ["podman", "stop"] and argv[-1] == NAME:
            self.stops += 1
            if self.stops == 2:
                raise asyncio.CancelledError
        return result


async def test_a_service_stop_that_leaves_it_down_keeps_it_to_be_brought_back(monkeypatch):
    _log, store, ops = with_runner(monkeypatch, StartCut)
    with inflight.tagged("job-key", False), pytest.raises(asyncio.CancelledError):
        await ops.update("notes", {"web": NEW})
    doc = store.get("workload", "notes")
    mark = comeback.Mark.model_validate(store.list(comeback.KIND)[0])
    assert doc["state"] == "backing-up"
    assert comeback.decide(mark, doc) == comeback.Action.START_OLD


@pytest.mark.parametrize("why", ["failed", "unproven"])
async def test_half_written_data_is_never_said_to_be_deployed_again(monkeypatch, why):
    _log, store, ops = setup(monkeypatch)
    good = (await ops.backup("notes")).id
    mark = half_written(store, ops, good)
    await ops._tell(mark, why)
    said = store.get("workload", "notes")["message"]
    assert f"{ops.record(good).created_at:%Y-%m-%d %H:%M}" in said
    assert "eploy" not in said
    assert ("on its computer" in said) == (why == "unproven")


async def test_what_may_be_half_written_is_taken_down_so_no_reboot_starts_it(monkeypatch):
    log, store, ops = setup(monkeypatch)
    good = (await ops.backup("notes")).id
    mark = half_written(store, ops, good)
    store.put(comeback.KIND, "notes", mark.model_dump(mode="json") | {"asks": False})

    async def quiet(mark):
        return True

    del log[:]
    await comeback.settle(store, ops.write, set, set(), quiet, ops.come_back, ops._tell)
    removed = [x for x in log if "podman rm" in x and x.split()[-1] == NAME]
    assert removed and not [x for x in log if "volume rm" in x]


async def test_containers_the_cut_off_job_added_are_taken_down_as_well(monkeypatch):
    log, store, ops = setup(monkeypatch)
    good = (await ops.backup("notes")).id
    mark = half_written(store, ops, good)
    more = mark.after["services"][-1] | {"name": "extra", "ports": []}
    after = mark.after | {"services": [*mark.after["services"], more]}
    store.put(
        comeback.KIND, "notes", mark.model_dump(mode="json") | {"after": after, "asks": False}
    )

    async def quiet(mark):
        return True

    del log[:]
    await comeback.settle(store, ops.write, set, set(), quiet, ops.come_back, ops._tell)
    gone = {x.split()[-1] for x in log if "podman rm" in x}
    assert {NAME, "notes-extra"} <= gone
    assert not [x for x in log if "volume rm" in x]


def in_a_machine(store, ops):
    """The application as one that runs in a guest whose host passes its ports on."""
    told = []
    store.put("workload", "notes", store.get("workload", "notes") | {"guest": {"forwarded": True}})

    async def guests(op, params):
        told.append((op, params["definition"]["services"][1]["image"]))
        return {"guest": params["definition"]["guest"] | {"seen": len(told)}}

    ops.guests = guests
    return told


async def test_an_update_passes_its_ports_on_to_the_machine(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    told = in_a_machine(store, ops)
    await ops.update("notes", {"web": NEW})
    assert told[-1] == ("forward", NEW)
    assert store.get("workload", "notes")["guest"]["seen"] == len(told)


async def test_going_back_passes_the_old_ports_on_again(monkeypatch):
    _log, store, ops = setup(monkeypatch, bad_live=NEW)
    old = store.get("workload", "notes")["services"][1]["image"]
    told = in_a_machine(store, ops)
    with pytest.raises(RuntimeError):
        await ops.update("notes", {"web": NEW})
    assert told and told[-1] == ("forward", old)


class NewHost(Updating):
    """Where a move goes to: what was removed there is gone, unless it `stays`."""

    removed = stays = False

    async def run(self, argv, **kw):
        result = await super().run(argv, **kw)
        if argv[:2] == ["podman", "rm"]:
            self.removed = not self.stays
        if argv[:2] == ["podman", "inspect"] and self.removed and "State" in argv[3]:
            return Result(argv, 0, "", "")
        return result


def moving(store, ops, phase, **there_is):
    """A move of `notes` from a to b that the leader did not finish."""
    source = ops.side("linux:a")
    there = NewHost(source[0].runner.log, "b")
    for name, value in there_is.items():
        setattr(there, name, value)
    side_of = ops.side

    def side(host_id):
        if host_id != "linux:b":
            return side_of(host_id)
        found, host = side_of("linux:a")
        other = dataclasses.replace(found, host_id="linux:b", node_id="node-b", runner=there)
        return other, host

    ops.side = side
    doc = store.get("workload", "notes")
    mark = comeback.Mark(
        id="notes", host_id="linux:a", other="linux:b", phase=phase, was_running=True,
        before=doc, after=doc | {"host_id": "linux:b"},
    )  # fmt: skip
    store.put(comeback.KIND, "notes", mark.model_dump(mode="json"))
    store.put("workload", "notes", doc | {"state": "moving"})
    return source[0].runner.log


async def settled(store, ops, told=None):
    async def quiet(mark):
        return True

    async def tell(mark, why):
        raise AssertionError(why)

    await comeback.settle(store, ops.write, set, set(), quiet, ops.come_back, told or tell)


def first(log, text):
    return next(i for i, x in enumerate(log) if text in x)


async def test_a_cut_off_move_removes_the_copy_before_the_old_host_starts(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    log = moving(store, ops, comeback.Phase.DOWN)
    del log[:]
    await settled(store, ops)
    assert first(log, "b: podman rm") < first(log, "a: podman start")
    doc = store.get("workload", "notes")
    assert (doc["host_id"], doc["state"]) == ("linux:a", "running")
    assert not [x for x in log if x.startswith("a: podman volume rm")]
    assert store.list(comeback.KIND) == []


async def test_a_move_cut_off_after_the_target_proved_itself_is_finished(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    log = moving(store, ops, comeback.Phase.STARTED)
    del log[:]
    await settled(store, ops)
    assert [x for x in log if x.startswith("a: podman rm")]
    assert not [x for x in log if "volume rm" in x or "podman start" in x]
    doc = store.get("workload", "notes")
    assert (doc["host_id"], doc["state"]) == ("linux:b", "running")


async def test_the_old_host_does_not_start_while_the_copy_is_still_there(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    log = moving(store, ops, comeback.Phase.DOWN, stays=True)
    del log[:]

    await settled(store, ops, ops._tell)
    assert not [x for x in log if x.startswith("a: podman start")]
    assert store.list(comeback.KIND)[0]["asks"]
    said = store.get("workload", "notes")["message"]
    assert "eploy" not in said and "on b," in said


async def test_a_move_waits_while_either_machine_cannot_show_the_job_is_gone(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    moving(store, ops, comeback.Phase.DOWN)
    asked = []

    async def commands(self, key, stop=False, seal=False):
        asked.append(self.name)
        return [] if self.name == "a" else None

    from test_app_updates import Updating

    monkeypatch.setattr(Updating, "commands", commands, raising=False)
    mark = comeback.Mark.model_validate(store.list(comeback.KIND)[0]).model_copy(
        update={"key": "k"}
    )
    assert await ops._quiet(mark) is None
    assert asked == ["a", "b"]


def policy_of(log, host, policy):
    return [x for x in log if x.startswith(f"{host}: podman update --restart={policy}")]


async def test_a_reboot_during_a_restore_starts_nothing_on_half_written_data(monkeypatch):
    """podman-restart.service starts at boot what has the policy `always`, also a
    container that was only created (#964)."""
    log, _store, ops = setup(monkeypatch)
    record = (await ops.backup("notes")).id
    del log[:]
    await ops.restore(record)
    created = [x for x in log if x.startswith("a: podman create") and NAME in x]
    assert created and all("--restart=no" in x for x in created)
    given = first(log, f"a: podman update --restart=always {NAME}")
    assert max(i for i, x in enumerate(log) if x.startswith("copy ")) < given
    starts = [i for i, x in enumerate(log) if x.startswith("a: podman start") and NAME in x]
    assert given < starts[-1], "an older Podman would make a running one again"


async def test_the_old_host_of_a_cut_off_move_starts_again_after_a_reboot(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    log = moving(store, ops, comeback.Phase.DOWN)
    del log[:]
    await settled(store, ops)
    assert first(log, f"a: podman update --restart=always {NAME}") < first(log, "a: podman start")


async def test_one_brought_back_as_stopped_is_not_started_by_a_reboot(monkeypatch):
    log, store, ops = setup(monkeypatch)
    record = (await ops.backup("notes")).id
    doc = store.get("workload", "notes")
    mark = comeback.Mark(
        id="notes", host_id=doc["host_id"], before=doc, after=doc, was_running=False,
        phase=comeback.Phase.STARTED, backup=record,
    )  # fmt: skip
    store.put("workload", "notes", doc | {"state": "updating"})
    del log[:]
    await ops.come_back(comeback.Action.RESTORE_BACKUP, mark)
    assert first(log, f"a: podman update --restart=always {NAME}") < first(
        log, f"a: podman update --restart=no {NAME}"
    )


async def test_a_move_that_waits_names_the_machines_and_the_way_out(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    moving(store, ops, comeback.Phase.DOWN)
    mark = comeback.Mark.model_validate(store.list(comeback.KIND)[0])
    await ops._tell(mark, "waiting")
    said = store.get("workload", "notes")["message"]
    assert " a " in f" {said} " and " b " in f" {said} " and "Restart" in said


@pytest.mark.parametrize("phase", [comeback.Phase.DOWN, comeback.Phase.STARTED])
async def test_a_machine_that_left_the_fleet_is_not_waited_for(monkeypatch, phase):
    _log, store, ops = setup(monkeypatch)
    moving(store, ops, phase)
    gone = "linux:b" if phase == comeback.Phase.DOWN else "linux:a"
    store.delete("host", gone)
    side_of = ops.side

    def side(host_id):
        if host_id == gone:
            raise RuntimeError("unknown host")
        return side_of(host_id)

    ops.side = side

    async def commands(self, key, stop=False, seal=False):
        return []

    monkeypatch.setattr(Updating, "commands", commands, raising=False)
    await ops.recover(set())
    doc = store.get("workload", "notes")
    if phase == comeback.Phase.DOWN:  # it cannot be shown: a person decides
        assert store.list(comeback.KIND)[0]["asks"] and "Restart" in doc["message"]
    else:  # it runs on the new host, and the old containers do not start by themselves
        assert (doc["host_id"], store.list(comeback.KIND)) == ("linux:b", [])


def restarted(store):
    """A person pressed Restart while the move's mark was there: it runs on the old host."""
    doc = store.get("workload", "notes")
    store.put("workload", "notes", doc | {"state": "running", "message": ""})


async def test_a_copy_left_on_the_other_host_is_removed_when_that_host_is_back(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    log = moving(store, ops, comeback.Phase.DOWN)
    restarted(store)
    away = [True]

    async def quiet(mark):
        assert mark.host_id == "linux:b", "only the copy's machine has to answer"
        return not away[0]

    async def tell(mark, why):
        raise AssertionError(why)

    del log[:]
    await comeback.settle(store, ops.write, set, set(), quiet, ops.come_back, tell)
    assert store.list(comeback.KIND)[0]["cleanup"] and not log
    away[0] = False
    await comeback.settle(store, ops.write, set, set(), quiet, ops.come_back, tell)
    assert [x for x in log if x.startswith("b: podman rm")]
    # It may have run there for hours, over its fixed address: that data may be newer.
    assert not [x for x in log if "volume rm" in x]
    assert "kept" in store.get("workload", "notes")["message"]
    assert not [x for x in log if x.startswith("a: ")], "what runs is left alone"
    assert store.list(comeback.KIND) == []
    assert store.get("workload", "notes")["state"] == "running"


async def test_what_was_moved_there_meanwhile_is_not_taken_for_a_left_copy(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    log = moving(store, ops, comeback.Phase.DOWN)
    restarted(store)
    await comeback.settle(store, ops.write, set, set(), _never, ops.come_back, _never)
    doc = store.get("workload", "notes")
    store.put("workload", "notes", doc | {"host_id": "linux:b"})
    del log[:]
    await settled(store, ops)
    assert not log and store.list(comeback.KIND) == []


async def _never(*_args):
    return False


async def test_removing_a_left_copy_can_be_sealed_like_any_run(monkeypatch):
    """A leader frozen while removing it must not remove, later, what a new move made."""
    _log, store, ops = setup(monkeypatch)
    moving(store, ops, comeback.Phase.DOWN)
    restarted(store)
    keys = []

    async def quiet(mark):
        return True

    async def act(action, mark):
        keys.append((mark.key, inflight.key(), store.list(comeback.KIND)[0]["key"]))

    await comeback.settle(store, ops.write, set, set(), quiet, act, _never)
    [(mine, tagged, stored)] = keys
    assert mine and mine == tagged == stored


async def test_no_note_stays_for_a_copy_on_a_machine_that_left_the_fleet(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    moving(store, ops, comeback.Phase.DOWN)
    restarted(store)
    store.delete("host", "linux:b")
    await ops.recover(set())
    assert store.list(comeback.KIND) == []


class TakenDown(Updating):
    """The containers of notes were removed: nothing can be asked about them. Made again,
    they do not run until started."""

    made: set[str] = set()
    started = False

    async def run(self, argv, **kw):
        if argv[:2] in (["podman", "create"], ["podman", "run"]) and "--name" in argv:
            self.made = {*self.made, argv[argv.index("--name") + 1]}
        if argv[:2] == ["podman", "start"]:
            self.started = True
        if argv[:2] == ["podman", "inspect"] and argv[-1].startswith("notes-"):
            if "State" in argv[3] and not self.started:
                await super().run(argv, **kw)
                rows = [f"{n}\tfalse\tcreated\t0\t{{}}\t\n" for n in argv[4:] if n in self.made]
                return Result(argv, 0, "".join(rows), "")
            if "State" not in argv[3] and argv[-1] not in self.made:
                raise RuntimeError(f'no such object: "{argv[-1]}"')
        return await super().run(argv, **kw)


async def test_the_recommended_restore_works_once_the_containers_were_taken_down(monkeypatch):
    log, store, ops = setup(monkeypatch)
    good = (await ops.backup("notes")).id
    half_written(store, ops, good)
    side, _host = ops.side("linux:a")
    object.__setattr__(side, "runner", TakenDown(log, "a"))
    del log[:]
    done = await ops.restore(good)
    assert ops.record(done["safety_backup"]).partial, "what was there is kept"
    assert store.get("workload", "notes")["state"] == "running"
    # Nothing of the half written data is started for the safety copy.
    written = max(i for i, x in enumerate(log) if x.startswith("copy "))
    assert not [x for x in log[:written] if x.startswith("a: podman start")]


async def test_one_container_that_is_missing_is_made_again(monkeypatch):
    """Taking them down was cut off in the middle."""
    log, store, ops = setup(monkeypatch)
    good = (await ops.backup("notes")).id
    half_written(store, ops, good)
    side, _host = ops.side("linux:a")
    runner = TakenDown(log, "a")
    runner.made = {"notes-web", "notes-in-8080"}  # only the database is gone
    object.__setattr__(side, "runner", runner)
    await ops.restore(good)
    assert store.get("workload", "notes")["state"] == "running"


async def test_without_the_image_the_restore_says_why_and_changes_nothing(monkeypatch):
    log, store, ops = setup(monkeypatch)
    good = (await ops.backup("notes")).id
    half_written(store, ops, good)

    class NoImage(TakenDown):
        async def run(self, argv, **kw):
            if argv[:2] == ["podman", "pull"]:
                raise RuntimeError("no such host")
            if argv[:3] == ["podman", "image", "exists"]:
                return Result(argv, 1, "", "")
            return await super().run(argv, **kw)

    side, _host = ops.side("linux:a")
    object.__setattr__(side, "runner", NoImage(log, "a"))
    del log[:]
    with pytest.raises(RuntimeError, match=r"(?s)image.*no such host.*Nothing was changed"):
        await ops.restore(good)
    assert not [x for x in log if x.startswith("copy ") or "podman start" in x]
    assert store.list(comeback.KIND)[0]["asks"]


class Gone(BaseException):
    """The lead changes between telling and noting."""


@pytest.mark.parametrize(
    ("phase", "shown", "why"),
    [
        (comeback.Phase.WRITING, True, "ask"),
        (comeback.Phase.STARTED, None, "unproven"),
        (comeback.Phase.DOWN, True, "failed"),
    ],
)
async def test_what_a_person_is_to_do_is_said_before_nothing_more_is_done(
    monkeypatch, phase, shown, why
):
    _log, store, ops = setup(monkeypatch)
    good = (await ops.backup("notes")).id
    mark = half_written(store, ops, good).model_copy(update={"asks": False, "phase": phase})
    store.put(comeback.KIND, "notes", mark.model_dump(mode="json"))
    store.put("workload", "notes", store.get("workload", "notes") | {"state": "restoring"})
    told: list[str] = []

    async def quiet(_mark):
        return shown

    async def act(*_):
        raise RuntimeError("cannot")

    async def tell(_mark, said):
        told.append(said)
        if len(told) == 1:
            raise Gone

    with pytest.raises(Gone):
        await comeback.settle(store, ops.write, set, set(), quiet, act, tell)
    await comeback.settle(store, ops.write, set, set(), quiet, act, tell)
    assert told == [why, why]
    assert store.get(comeback.KIND, "notes")["asks"]


@pytest.mark.parametrize("state", ["restoring", "updating", "deploying", "backing-up"])
async def test_one_that_was_never_told_is_told_and_can_be_restored(monkeypatch, state):
    """A mark of 1.168.2 that says `asks` while the application still says it is busy."""
    _log, store, ops = setup(monkeypatch)
    good = (await ops.backup("notes")).id
    half_written(store, ops, good)
    store.put("workload", "notes", store.get("workload", "notes") | {"state": state})

    async def never(*_):
        raise AssertionError("nothing is done by itself")

    await comeback.settle(store, ops.write, set, set(), never, never, ops._tell)
    doc = store.get("workload", "notes")
    assert doc["state"] == "failed" and "Restore the backup" in doc["message"]
    await comeback.settle(store, ops.write, set, set(), never, never, never)  # once


async def test_half_written_data_is_restored_while_the_application_says_it_is_busy(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    good = (await ops.backup("notes")).id
    half_written(store, ops, good)
    store.put("workload", "notes", store.get("workload", "notes") | {"state": "restoring"})
    await ops.restore(good)
    assert store.list(comeback.KIND) == []
    assert store.get("workload", "notes")["state"] == "running"


async def test_a_later_job_keeps_what_a_cut_off_move_left_in_mind(monkeypatch):
    """Its own mark replaces the one of the move; the copy still has to go."""
    _log, store, ops = setup(monkeypatch)
    log = moving(store, ops, comeback.Phase.DOWN)
    doc = store.get("workload", "notes") | {"state": "running"}
    store.put("workload", "notes", doc)
    store.put(comeback.KIND, "notes", store.get(comeback.KIND, "notes") | {"cleanup": True})
    w = Workload.model_validate(doc)
    await ops._mark(w, w, running=True, backup=None)
    assert [m["other"] for m in store.list(comeback.LEFT)] == ["linux:b"]
    await comeback.clear(ops.write, "notes")  # the job ended
    store.put("node", "node-b", {"id": "node-b", "host_id": "linux:b"})
    assert bootgate.moved_from(store, "node-b") == ["notes"], "it must not start at boot"
    del log[:]

    async def out_of_reach(mark):
        return False

    await comeback.settle_left(store, ops.write, set, set(), out_of_reach, ops.come_back)
    assert not log and store.list(comeback.LEFT), "asked again later"

    async def quiet(mark):
        return True

    await comeback.settle_left(store, ops.write, set, set(), quiet, ops.come_back)
    assert [x for x in log if x.startswith("b: podman rm")]
    assert not [x for x in log if "volume rm" in x]
    assert store.list(comeback.LEFT) == []
    assert (
        "A copy left by a cut-off move on b was removed"
        in store.get("workload", "notes")["message"]
    )


async def test_a_copy_kept_apart_is_left_alone_where_the_application_now_lives(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    log = moving(store, ops, comeback.Phase.DOWN)
    await comeback.keep_left(ops.write, store, "notes")
    await comeback.clear(ops.write, "notes")
    store.put("workload", "notes", store.get("workload", "notes") | {"host_id": "linux:b"})
    del log[:]

    async def quiet(mark):
        return True

    await comeback.settle_left(store, ops.write, set, set(), quiet, ops.come_back)
    assert not log and store.list(comeback.LEFT) == []
