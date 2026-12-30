"""Moving an application between runtimes: order, hold time, way back, failure."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from opstend.adapters.runner import CommandError, Result
from opstend.core import inflight
from opstend.core.jobs import TookBack
from opstend.workloads import backends, closeoff, relocate
from opstend.workloads.backends.podman import PODMAN
from opstend.workloads.models import Workload
from opstend.workloads.move import Side
from test_move import Host, position, workload


class Pulls:
    def __init__(self, log):
        self.log = log

    async def __call__(self, target, volume, source, export, import_):
        mode = "delta" if "previous" in export else "full"
        self.log.append(f"copy {volume}->{import_.get('into')} {source}->{target} {mode}")
        return {"manifest": {"started": 1, "files": {}}, "bytes": 10}


def sides(log, fail=""):
    old = Side("linux:a", "node-a", "10.0.0.1", Host(log, "a"))
    new = Side("linux:b", "node-b", "10.0.0.2", Host(log, "b", fail))
    return old, new


def target_for(w, side, **kw):
    moved = w.model_copy(update={"host_id": side.host_id})
    return relocate.Target(PODMAN, side, moved, "podman", **kw)


async def test_the_old_copy_is_kept_stopped_for_the_hold_time():
    log: list[str] = []
    w = workload(address="10.0.0.60/24")
    old, new = sides(log)
    record = await relocate.relocate(
        w, old, target_for(w, new), None, Pulls(log), hold_days=14, settle=0
    )
    assert record.state == relocate.State.HELD and record.hold_days == 14
    assert (
        position(log, "full")
        < position(log, "a: podman stop")
        < position(log, "delta")
        < position(log, "b: podman start mqtt-broker")
        < position(log, "a: podman update --restart=no")
    )
    assert not any(line.startswith("a: podman rm") for line in log), "the old copy stays"
    assert not relocate.due(record)
    later = datetime.now(UTC) + timedelta(days=15)
    assert relocate.due(record, later)
    assert record.before["id"] == "mqtt"


async def test_a_hold_time_of_zero_cleans_up_at_once():
    log: list[str] = []
    w = workload()
    old, new = sides(log)
    record = await relocate.relocate(
        w, old, target_for(w, new), None, Pulls(log), hold_days=0, settle=0
    )
    assert record.state == relocate.State.DONE
    assert any(line.startswith("a: podman rm") for line in log)


async def test_a_failed_step_returns_to_the_old_copy_and_cleans_the_new_one():
    log: list[str] = []
    w = workload(address="10.0.0.60/24")
    old, new = sides(log, "podman start mqtt-broker")
    with pytest.raises(RuntimeError, match="old place again"):
        await relocate.relocate(w, old, target_for(w, new), None, Pulls(log), settle=0)
    assert position(log, "b: podman rm") < position(log, "a: address add")
    assert position(log, "a: address add") < position(log, "a: podman start mqtt-broker")


async def test_the_new_side_is_prepared_and_taken_away_when_a_step_fails():
    log: list[str] = []
    w = workload()
    old, new = sides(log, "podman create")

    async def prepare():
        log.append("prepare")
        return {"vmid": 9750}

    async def discard(purge):
        log.append(f"discard {purge}")

    target = target_for(w, new, prepare=prepare, discard=discard)
    with pytest.raises(RuntimeError):
        await relocate.relocate(w, old, target, None, Pulls(log), settle=0)
    assert position(log, "prepare") < position(log, "discard True")


async def test_reach_is_made_after_the_checks_and_undone_on_failure():
    log: list[str] = []
    w = workload()
    old, new = sides(log)

    async def reach():
        log.append("reach")

        async def undo():
            log.append("unreach")

        return undo

    record = await relocate.relocate(
        w, old, target_for(w, new, reach=reach), None, Pulls(log), settle=0
    )
    assert record.state == relocate.State.HELD
    assert position(log, "b: podman start mqtt-broker") < position(log, "reach")


async def test_ports_the_old_host_passes_on_to_a_machine_keep_starting_by_themselves():
    """The forwarder to the machine has the old one's name, on the same host (#921)."""
    log: list[str] = []
    w = workload()
    old, new = sides(log)

    async def reach():
        log.append("reach")

    await relocate.relocate(w, old, target_for(w, new, reach=reach), None, Pulls(log), settle=0)
    off = [line for line in log if line.startswith("a: podman update --restart=no")]
    assert off and not any("mqtt-in-" in line for line in off)


async def test_a_move_without_hold_time_opens_the_ports_again_after_the_old_copy_went():
    log: list[str] = []
    w = workload()
    old, new = sides(log)

    async def reach():
        log.append("reach")

    target = target_for(w, new, reach=reach)
    await relocate.relocate(w, old, target, None, Pulls(log), hold_days=0, settle=0)
    assert log.count("reach") == 2
    assert position(log, "a: podman rm") < len(log) - 1 - log[::-1].index("reach")


async def test_the_way_back_copies_the_data_back_and_starts_the_old_copy():
    log: list[str] = []
    w = workload()
    old, new = sides(log)
    target = target_for(w, new)
    record = await relocate.relocate(w, old, target, None, Pulls(log), settle=0)
    log.clear()
    before = await relocate.go_back(
        record, target.workload, old, target, None, Pulls(log), sleep=lambda _s: _nothing()
    )
    assert before.host_id == "linux:a" and record.state == relocate.State.BACK
    assert (
        position(log, "b: podman stop")
        < position(log, "copy")
        < position(log, "a: podman update --restart=always")
        < position(log, "a: podman start mqtt-broker")
        < position(log, "b: podman rm")
    )
    # The forwarder has the name of the one the new place made: it is made again.
    assert position(log, "a: podman run") < position(log, "a: podman start mqtt-broker")


async def _nothing():
    return None


async def test_the_way_back_does_not_say_again_what_was_said_before_the_move():
    """A sentence from before the move, say that data is kept in the new place, is no
    longer true once the way back took that place away."""
    w = workload()
    w.message = "What was written in the new place on b is kept there."
    old, new = sides([])
    target = target_for(w, new)
    record = await relocate.relocate(w, old, target, None, Pulls([]), settle=0)
    before = await relocate.go_back(
        record, target.workload, old, target, None, Pulls([]), sleep=lambda _s: _nothing()
    )
    assert before.message == "" and "message" not in before.i18n


async def test_go_back_is_refused_after_the_old_copy_is_gone():
    log: list[str] = []
    w = workload()
    old, new = sides(log)
    target = target_for(w, new)
    record = await relocate.relocate(w, old, target, None, Pulls(log), hold_days=0, settle=0)
    with pytest.raises(RuntimeError, match="no old copy"):
        await relocate.go_back(record, target.workload, old, target, None, Pulls(log))


def test_hold_time_is_bounded():
    assert relocate.hold_until(0)
    with pytest.raises(ValueError, match="0 to"):
        relocate.hold_until(-1)
    with pytest.raises(ValueError, match="0 to"):
        relocate.hold_until(relocate.MAX_HOLD_DAYS + 1)


def test_applications_without_data_come_first():
    a = workload()
    b = workload(id="web", name="Web")
    b.services[0].volumes = []
    assert relocate.is_stateless(b) and not relocate.is_stateless(a)
    assert relocate.move_order([("mqtt", a), ("web", b)]) == ["web", "mqtt"]


def test_the_preview_says_what_a_person_approves():
    w = workload()
    shown = relocate.preview(
        w, "proxmox-lxc", from_runtime="podman", target_host_name="cn-0001",
        data_bytes=400_000_000, new_address="192.168.1.50", stateless=False,
        offered={"proxmox-lxc": "The Proxmox firewall of the data centre is off."},
        name_in_directory="mqtt.example.org",
    )  # fmt: skip
    assert shown["fits"] is False and shown["problems"]
    assert shown["downtime_s"] and shown["volumes"] and shown["old_copy"]["kept_days"] == 14
    assert "It gets the name mqtt.example.org in the Directory." in shown["stays_reachable"]
    assert any("ports on the host stay" in x for x in shown["stays_reachable"])


async def test_wait_running_looks_again_until_a_unit_runs():
    answers = [{}, {}, {"x": type("S", (), {"running": True})()}]

    class B:
        async def states(self, runner, names, timeout=0):
            return answers.pop(0)

    async def no_sleep(_s):
        return None

    assert await relocate.wait_running(B(), None, ["x"], sleep=no_sleep) == []
    answers[:] = [{}] * 3
    assert await relocate.wait_running(B(), None, ["x"], attempts=3, sleep=no_sleep) == ["x"]


def test_an_old_copy_that_is_due_is_proposed_for_deletion_and_needs_a_person():
    from opstend.core.audit import AuditLog
    from opstend.core.jobs import ActionRegistry, Engine
    from opstend.core.policy import Governor, Policy
    from opstend.core.store import Store
    from opstend.selfmanage.reconciler import Observations, Reconciler

    reconciler = Reconciler(Governor(Policy()), Engine(Store(), AuditLog(), ActionRegistry()))
    obs = Observations(
        relocations_due=[{"workload": "mqtt", "from_runtime": "podman"}],
        names={"mqtt": "MQTT"},
    )
    found = [p for p in reconciler.propose(obs) if p.key == "relocate-clean:mqtt"]
    assert len(found) == 1 and found[0].ask
    assert found[0].steps[0].action == "workload.relocate_clean"


async def test_vm_target_is_made_first_and_is_the_new_side(monkeypatch):
    from types import SimpleNamespace

    from opstend.workloads import guests, relocate_job
    from opstend.workloads.move import Side

    calls = []

    async def make(rt, w, host_id, log=None):
        calls.append(("make", w.runtime, host_id))
        return {"host": "vm-host", "guest": {"vmid": 9750, "kind": "proxmox-vm"}}

    async def unmake(rt, w, guest, *, purge):
        calls.append(("unmake", guest["vmid"], purge))

    monkeypatch.setattr(guests, "make", make)
    monkeypatch.setattr(guests, "unmake", unmake)
    new_side = Side("vm-host", "node-vm", "10.0.0.9", object(), ())  # type: ignore[arg-type]
    monkeypatch.setattr(relocate_job, "side_of", lambda rt, host: (new_side, None))
    w = workload().model_copy(update={"runtime": "proxmox-vm", "host_id": "pve"})
    target = relocate.Target(
        PODMAN,
        Side("pve", "n", "10.0.0.2", object(), ()),
        w,
        "proxmox-vm",  # type: ignore[arg-type]
    )
    relocate_job._guest_hooks(SimpleNamespace(), target, "pve")  # type: ignore[arg-type]
    assert target.prepare and target.discard
    kept = await target.prepare()
    assert kept["vmid"] == 9750
    assert target.side is new_side and w.host_id == "vm-host"
    await target.discard(True)
    assert calls == [("make", "proxmox-vm", "pve"), ("unmake", 9750, True)]


# -- a host whose Podman cannot change a restart policy (4.x, #901) ----------


class OldHost(Host):
    """Podman 4: no `podman update --restart`, no `create --detach`, and every container
    it makes holds a user range of its own, to which its data has to follow."""

    def __init__(self, log, name, fail=""):
        super().__init__(log, name, fail)
        self.containers = dict.fromkeys(("mqtt-broker", "mqtt-in-1883"), "the old one")

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        line = " ".join(argv)
        if argv[:2] == ["podman", "update"]:
            self.log.append(f"{self.name}: {line}")
            return Result(argv, 125, "", "Error: unknown flag: --restart")
        if "CreateCommand" in line:
            name = argv[-1]
            made = ["podman", "run", "--detach", "--name", name, "--restart=always",
                    "--network", "net", "docker.io/library/alpine:3"]  # fmt: skip
            said = {"command": made, "id": "f" * 64, "networks": {"net": {}, "link": {}}}
            return Result(argv, 0, json.dumps(said), "")
        if "volume-owner" in line:
            asked = json.loads(input_data)
            line = f"data {asked['action']} {asked['container']}"
            self.log.append(f"{self.name}: {line}")
            return Result(argv, 0, "{}", "")
        done = await super().run(argv, check=check, input_data=input_data, timeout=timeout)
        if argv[:2] == ["podman", "create"]:
            assert "--detach" not in argv, "podman create does not know --detach"
            name = argv[argv.index("--name") + 1]
            assert name not in self.containers
            self.containers[name] = "new, " + argv[2].removeprefix("--restart=")
        elif argv[:2] == ["podman", "rename"]:
            self.containers[argv[3]] = self.containers.pop(argv[2])
        elif argv[:2] == ["podman", "rm"]:
            self.containers.pop(argv[-1], None)
        return done


def old_sides(log, fail=""):
    old = Side("linux:a", "node-a", "10.0.0.1", OldHost(log, "a", fail))
    new = Side("linux:b", "node-b", "10.0.0.2", Host(log, "b"))
    return old, new


async def test_an_old_podman_creates_the_old_copy_again_so_that_it_does_not_start():
    log: list[str] = []
    w = workload()
    old, new = old_sides(log)
    record = await relocate.relocate(
        w, old, target_for(w, new), None, Pulls(log), hold_days=14, settle=0
    )
    assert record.state == relocate.State.HELD
    assert old.runner.containers == {"mqtt-broker": "new, no", "mqtt-in-1883": "new, no"}
    assert any("network connect" in line and "link" in line for line in log)
    # The data is closed before the old one is set aside, and follows the new one before
    # the old one goes.
    assert (
        position(log, "a: data prepare mqtt-broker")
        < position(log, "a: podman rename mqtt-broker mqtt-broker-opstend-aside")
        < position(log, "a: podman create --restart=no")
        < position(log, "a: data follow mqtt-broker")
        < position(log, "a: podman rm mqtt-broker-opstend-aside")
    )


@pytest.mark.parametrize("failing", ["create --restart=no", "network connect", "data follow"])
@pytest.mark.parametrize("state, back", [("running", "always"), ("stopped", "no")])
async def test_an_old_copy_that_cannot_be_kept_off_fails_the_move_and_comes_back(
    failing, state, back
):
    log: list[str] = []
    w = workload(state=state)
    old, new = old_sides(log, "" if failing == "data follow" else failing)
    if failing == "data follow":  # the new range fails once; giving the data back works
        real, failed = old.runner.run, []

        async def run(argv, **kw):
            if "volume-owner" in argv and b'"follow"' in kw["input_data"] and not failed:
                failed.append(True)
                raise RuntimeError("boom")
            return await real(argv, **kw)

        old.runner.run = run
    with pytest.raises(RuntimeError, match="old place again"):
        await relocate.relocate(w, old, target_for(w, new), None, Pulls(log), settle=0)
    # What stood there stands again, or was made again with the rule it had: never nothing.
    kept = old.runner.containers
    assert set(kept) == {"mqtt-broker", "mqtt-in-1883"}
    rules = [x for x in log if x.startswith("a: podman create --restart=")]
    if back == "no":
        assert not any("--restart=always" in x for x in rules)
    elif failing == "create --restart=no":
        assert set(kept.values()) == {"new, always"}
    assert log.index("a: data follow mqtt-broker") > position(log, "a: data prepare")


async def test_a_way_back_of_the_containers_that_fails_is_said():
    log: list[str] = []
    old, _new = old_sides(log, "create --restart=no")
    real = old.runner.run

    async def run(argv, **kw):
        if argv[:2] == ["podman", "rename"] and argv[2].endswith("-opstend-aside"):
            raise CommandError(argv, 125, "name in use")
        return await real(argv, **kw)

    old.runner.run = run
    with pytest.raises(RuntimeError, match="Putting the containers back as they were failed"):
        await relocate._set_policies(PODMAN, old.runner, workload(), ["mqtt-broker"], "no")
    assert "mqtt-broker-opstend-aside" in old.runner.containers, "nothing is lost"


def no_removal(log, host="a"):
    return not any(x.startswith(f"{host}: ") and (" rm " in x or "rm -f" in x) for x in log)


@pytest.mark.parametrize("ended", [RuntimeError, asyncio.CancelledError])
async def test_a_new_place_that_could_not_be_made_takes_nothing_away_from_the_old_one(ended):
    """Seen live: making the VM failed, and the clean-up removed "the new units" while the
    new place was still the old host: the application's containers and data were gone."""
    log: list[str] = []
    w = workload()
    old, _new = sides(log)
    discarded: list[bool] = []

    async def prepare():
        raise ended("no tool to make the cloud-init disk")

    async def discard(purge):
        discarded.append(purge)

    # Until `prepare` has made the guest, the new side is the old host itself.
    target = relocate.Target(PODMAN, old, w, "libvirt-vm", prepare=prepare, discard=discard)
    with pytest.raises((RuntimeError, asyncio.CancelledError)):
        await relocate.relocate(w, old, target, None, Pulls(log), settle=0)
    assert discarded == [True], "what was half made goes"
    assert no_removal(log), log


async def test_units_that_fail_in_a_new_vm_are_removed_there_only():
    log: list[str] = []
    w = workload()
    old, new = sides(log, "podman create")
    target = relocate.Target(PODMAN, old, w.model_copy(), "libvirt-vm")

    async def prepare():
        target.side = new
        return {"vmid": 9750}

    async def discard(purge):
        log.append(f"discard {purge}")

    target.prepare, target.discard = prepare, discard
    with pytest.raises(RuntimeError):
        await relocate.relocate(w, old, target, None, Pulls(log), settle=0)
    assert not no_removal(log, "b") and no_removal(log), log


@pytest.mark.parametrize("elsewhere", [False, True])
async def test_a_move_that_fails_before_making_anything_removes_nothing(monkeypatch, elsewhere):
    log: list[str] = []
    w = workload()
    old, new = sides(log)

    def refuse(*_args, **_kwargs):
        raise RuntimeError("no plan")

    monkeypatch.setattr(type(PODMAN), "create_plan", refuse)
    side = new if elsewhere else old
    with pytest.raises(RuntimeError):
        await relocate.relocate(
            w, old, relocate.Target(PODMAN, side, w, "podman"), None, Pulls(log), settle=0
        )
    assert no_removal(log) and no_removal(log, "b"), log


async def test_an_ended_move_does_not_leave_the_application_moving(monkeypatch):
    from types import SimpleNamespace

    from opstend.workloads import relocate_job

    w = workload()
    saved: list[str] = []

    async def ended(*_args, **_kwargs):
        raise asyncio.CancelledError

    async def save(doc):
        saved.append(doc["state"])

    job = relocate_job.Relocate.__new__(relocate_job.Relocate)

    async def write(_command):
        pass

    job.rt = SimpleNamespace(store=None, vault=None, pull_volume=None, write=write)
    monkeypatch.setattr(relocate_job, "_workload", lambda *_: w)
    monkeypatch.setattr(relocate_job, "refusal", lambda *_: "")
    monkeypatch.setattr(relocate_job, "record_of", lambda *_: None)
    monkeypatch.setattr(relocate_job, "side_of", lambda *_: (None, None))
    monkeypatch.setattr(relocate, "relocate", ended)
    for name, value in (("_offered", lambda _w: {}), ("_target", lambda *_: None),
                        ("_days", lambda _p: 1), ("_save", save)):  # fmt: skip
        monkeypatch.setattr(job, name, value)
    with pytest.raises(asyncio.CancelledError):
        await job.run(
            {"runtime": "libvirt-vm"}, SimpleNamespace(log=None, job=SimpleNamespace(id="j"))
        )
    assert saved == ["moving", "running"]


async def test_a_move_ended_during_the_last_copy_starts_the_application_again():
    """Ended, and once more while it goes back: the old copy runs, the new place is gone."""
    log: list[str] = []
    passes: list[int] = []
    commands = inflight.Commands()
    again: list[asyncio.Task] = []

    class Counted(Host):
        @inflight.counted
        async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
            if again:
                asyncio.get_running_loop().call_soon(again.pop().cancel)
                await asyncio.sleep(0)
            return await super().run(
                argv, check=check, input_data=input_data, timeout=timeout, env=env
            )

    old = Side("linux:a", "node-a", "10.0.0.1", Counted(log, "a"))
    new = Side("linux:b", "node-b", "10.0.0.2", Counted(log, "b"))

    async def pull(*args):
        passes.append(1)
        if len(passes) == 2:  # the application is stopped: a person ends the job
            commands.stop = True
            again.append(job)
            raise asyncio.CancelledError
        return {"manifest": {}, "bytes": 0}

    async def moving():
        inflight.CURRENT.set(commands)
        w = workload()
        await relocate.relocate(w, old, target_for(w, new), None, pull, hold_days=7, settle=0)

    job = asyncio.create_task(moving())
    with pytest.raises(asyncio.CancelledError):
        await job
    assert position(log, "b: podman rm") < position(log, "a: podman start mqtt-broker")


async def test_a_way_back_ended_during_the_copy_leaves_the_new_place_running():
    log: list[str] = []
    w = workload()
    old, new = sides(log)
    record = await relocate.relocate(
        w, old, target_for(w, new), None, Pulls(log), hold_days=7, settle=0
    )
    log.clear()

    async def pull(*args):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await relocate.go_back(
            record, target_for(w, new).workload, old, target_for(w, new), None, pull
        )
    assert position(log, "b: podman stop") < position(log, "b: podman start mqtt-broker")
    assert not any(line.startswith(("b: podman rm", "a: podman start")) for line in log)
    assert record.state == relocate.State.HELD


# -- the way back: the new place stays whole until the old copy runs and is noted (#914) --


async def moved_to_a_machine(log, runtime="libvirt-vm"):
    w = workload()
    old, new = sides(log)
    target = target_for(w, new)
    target.runtime = runtime
    record = await relocate.relocate(w, old, target, None, Pulls(log), settle=0)
    log.clear()

    async def discard(purge):
        log.append(f"discard {purge}")

    target.discard = discard
    return w, old, new, target, record


def back(record, target, old, log, pull=None):
    async def commit(before):
        log.append(f"note {before.host_id} {record.state}")

    return relocate.go_back(
        record,
        target.workload,
        old,
        target,
        None,
        pull or Pulls(log),
        sleep=lambda _s: _nothing(),
        commit=commit,
    )


@pytest.mark.parametrize("runtime", ["libvirt-vm", "proxmox-vm", "proxmox-lxc"])
async def test_the_new_place_goes_only_after_the_old_copy_runs_and_is_noted(runtime):
    log: list[str] = []
    _w, old, _new, target, record = await moved_to_a_machine(log, runtime)
    await back(record, target, old, log)
    assert (
        position(log, "a: podman start mqtt-broker")
        < position(log, "note linux:a back")
        < position(log, "b: podman rm")
        < position(log, "discard True")
    )


@pytest.mark.parametrize("ended", [RuntimeError, asyncio.CancelledError])
async def test_an_old_copy_that_does_not_start_leaves_the_application_in_the_new_place(ended):
    log: list[str] = []
    _w, old, _new, target, record = await moved_to_a_machine(log)
    real = old.runner.run

    async def run(argv, **kw):
        if argv[:3] == ["podman", "start", "mqtt-broker"]:
            raise ended("boom")
        return await real(argv, **kw)

    old.runner.run = run
    with pytest.raises((RuntimeError, asyncio.CancelledError)):
        await back(record, target, old, log)
    assert record.state == relocate.State.HELD
    assert position(log, "a: podman update --restart=no") < position(
        log, "b: podman start mqtt-broker"
    )
    assert not any(x.startswith(("note", "discard", "b: podman rm")) for x in log), log


async def test_a_machine_that_cannot_be_removed_stays_noted_and_the_application_runs():
    log: list[str] = []
    _w, old, _new, target, record = await moved_to_a_machine(log)
    record.guest = {"vmid": 9750}

    async def discard(purge):
        raise RuntimeError("the node still answers")

    target.discard = discard
    await back(record, target, old, log)
    assert record.state == relocate.State.LEFT and record.guest == {"vmid": 9750}
    assert "could not be removed" in record.message and "still answers" in record.message
    assert position(log, "a: podman start mqtt-broker") > 0


async def test_taking_a_new_place_on_the_same_host_away_leaves_the_old_ways_in():
    """There the two places share the names of what passes the ports on."""
    log: list[str] = []
    w = workload()
    old, _new = sides(log)
    target = target_for(w, old)
    record = await relocate.relocate(w, old, target, None, Pulls(log), settle=0)
    log.clear()
    await back(record, target, old, log)
    after = log[max(i for i, x in enumerate(log) if x.startswith("a: podman rm")) :]
    assert any(x.startswith("a: podman start mqtt-broker") for x in after), after


async def test_the_old_copy_is_never_cleaned_up_where_the_application_runs():
    """A way back cut off between its two notes: the record still says an old copy is kept,
    and the application already runs there."""
    from types import SimpleNamespace

    from opstend.core.jobs import JobError
    from opstend.workloads import relocate_job

    w = workload()
    record = relocate.Relocation(
        workload=w.id, from_runtime="podman", to_runtime="libvirt-vm",
        from_host=w.host_id, to_host="linux:vm", state=relocate.State.HELD,
    )  # fmt: skip
    store = SimpleNamespace(
        get=lambda kind, _id: (w if kind == "workload" else record).model_dump(mode="json")
    )
    job = relocate_job.Clean(SimpleNamespace(store=store))
    with pytest.raises(JobError, match="no old copy"):
        job._record({"workload": w.id})


async def test_the_way_back_waits_for_a_machine_that_was_just_started(monkeypatch):
    """Seen live: the machine was off, was started, and nothing answered yet."""
    from opstend.workloads import relocate_job

    asked: list[int] = []

    class Booting:
        async def run(self, argv, **kw):
            asked.append(1)
            if len(asked) < 3:
                raise ConnectionError("All connection attempts failed")

    async def at_once(_seconds):
        return None

    monkeypatch.setattr(relocate_job.asyncio, "sleep", at_once)
    await relocate_job._answers(Booting())
    assert len(asked) == 3


@pytest.mark.parametrize(
    "there, says",
    [(True, ""), (False, "does not hold its data"), (None, "could not be checked")],
)
async def test_the_old_copy_goes_only_once_the_new_place_holds_the_data(monkeypatch, there, says):
    """By hand and when its time is over alike: both are this job."""
    from types import SimpleNamespace

    from opstend.core.jobs import JobError
    from opstend.workloads import relocate_job

    log: list[str] = []
    old, _new = sides(log)
    w = workload()
    w.state = "stopped"  # a person stopped it: that alone is no reason to keep the old copy

    async def run(argv, **kw):
        if there is None:
            raise ConnectionError("the node is not reachable")
        return Result(argv, 0 if there or argv[:3] != ["podman", "volume", "exists"] else 1, "", "")

    old.runner.run = run
    monkeypatch.setattr(relocate_job, "side_of", lambda *_: (old, None))
    job = relocate_job.Clean(SimpleNamespace(store=None))
    if says:
        with pytest.raises(JobError, match=says):
            await job._data_is_there(w)
    else:
        await job._data_is_there(w)


# -- a new place on the same host, with no published ports of its own (LXC) ------------


@pytest.mark.parametrize("failing", ["", "podman start mqtt-broker"])
async def test_a_failed_way_back_on_the_same_host_gives_the_new_place_its_ports_again(
    monkeypatch, failing
):
    """The old copy's forwarders, of the same names, had replaced those of the new place
    and were stopped with it: without them it runs and nobody reaches it."""
    log: list[str] = []
    w = workload()
    old, _new = sides(log)
    target = target_for(w, old)
    record = await relocate.relocate(w, old, target, None, Pulls(log), settle=0)
    target.workload.runtime = "proxmox-lxc"
    log.clear()

    async def forward(moved, _runner, _bind):
        log.append(f"forwarders to {moved.runtime}")

    monkeypatch.setattr(relocate.manager, "forward_ports", forward)
    real, starts = old.runner.run, []

    async def run(argv, **kw):
        if argv[:3] == ["podman", "start", "mqtt-broker"]:
            starts.append(1)
            # The old copy does not start; with `failing`, the new place does not either.
            if len(starts) == 1 or failing:
                log.append("a: failed start")
                raise RuntimeError("boom")
        return await real(argv, **kw)

    old.runner.run = run
    with pytest.raises(RuntimeError):
        await back(record, target, old, log)
    stopped = max(i for i, x in enumerate(log) if x.startswith("a: podman stop"))
    assert "forwarders to proxmox-lxc" in log[stopped:], log


async def test_a_move_fetches_the_forwarders_image_before_the_application_stops(monkeypatch):
    log: list[str] = []
    w = workload()
    old, _new = sides(log)

    async def fetch(moved, _runner):
        log.append(f"fetch for {moved.id}")

    monkeypatch.setattr(relocate.manager, "fetch_forwarder", fetch)
    await relocate.relocate(w, old, target_for(w, old), None, Pulls(log), settle=0)
    stop = next(i for i, x in enumerate(log) if x.startswith("a: podman stop"))
    assert log.index(f"fetch for {w.id}") < stop


@pytest.mark.parametrize("missing", [False, True])
async def test_removing_what_is_left_on_the_same_host_leaves_the_ports_of_the_old_copy(
    monkeypatch, missing
):
    from types import SimpleNamespace

    from opstend.workloads import relocate_job

    log: list[str] = []
    w = workload()
    old = Side("linux:a", "node-a", "10.0.0.1", Ports(log))
    if missing:
        old.runner.gone.add("mqtt-in-1883")
    record = relocate.Relocation(
        workload=w.id, from_runtime="podman", to_runtime="proxmox-lxc",
        from_host=w.host_id, to_host=w.host_id, state=relocate.State.LEFT,
        before=w.model_dump(mode="json"),
    )  # fmt: skip
    store = SimpleNamespace(get=lambda *_: w.model_dump(mode="json"))
    monkeypatch.setattr(relocate_job, "side_of", lambda *_: (old, None))
    await relocate_job.Clean(SimpleNamespace(store=store, vault=None))._remove_left(record)
    assert not any("podman rm" in x and "mqtt-in-1883" in x for x in log), log
    made = [x for x in log if "--name mqtt-in-1883" in x]
    assert bool(made) is missing, log
    assert old.runner.gone == set()


class Ports(Host):
    """A host on which the forwarders that were removed are gone until they are made again.
    `closed`: they are made again, and still nothing answers."""

    def __init__(self, log, closed=False):
        super().__init__(log, "a")
        self.gone, self.closed = set(), closed

    async def run(self, argv, **kw):
        if argv[:2] == ["podman", "rm"]:
            self.gone.add(argv[-1])
        elif "--name" in argv:
            self.gone.discard(argv[argv.index("--name") + 1])
        done = await super().run(argv, **kw)
        if "ingress-probe" in argv and (self.closed or "mqtt-in-1883" in self.gone):
            return Result(argv, 1, "", "nothing answers")
        if "State.Running" in " ".join(argv):
            lines = [f"{n}\ttrue\trunning\t0\t{{}}\t" for n in argv[4:] if n not in self.gone]
            return Result(argv, 0, "\n".join(lines), "")
        return done


@pytest.mark.parametrize("closed", [False, True])
async def test_a_new_place_on_the_same_host_that_fails_early_leaves_the_ports_open(
    monkeypatch, closed
):
    """Seen live: the Proxmox container could not be made, and removing it took the
    forwarder of the same name, which the running application still used."""
    log: list[str] = []
    w = workload()
    old = Side("linux:a", "node-a", "10.0.0.1", Ports(log, closed))
    there = backends.load("proxmox-lxc", {})

    async def refuse(plan, *_args, **_kwargs):
        if "destroy" in str(plan):
            return log.append("new units gone")
        raise RuntimeError("no access")

    async def at_once(_seconds):
        return None

    monkeypatch.setattr(there, "execute", refuse)
    monkeypatch.setattr(relocate.manager.asyncio, "sleep", at_once)
    moved = w.model_copy(update={"runtime": "proxmox-lxc"})
    target = relocate.Target(there, old, moved, "proxmox-lxc")
    with pytest.raises(RuntimeError, match="no access") as failed:
        await relocate.relocate(w, old, target, None, Pulls(log), settle=0)
    assert "a: podman stop" not in " ".join(log), "it ran all the time"
    assert "new units gone" in log
    assert not any("podman rm" in x for x in log), "the running application uses them"
    assert any("ingress-probe" in x for x in log), "measured, not assumed"
    assert isinstance(failed.value, TookBack) is not closed
    assert ("Its ports do not answer" in str(failed.value)) is closed


def test_every_place_an_application_can_move_to_has_the_access_it_needs(monkeypatch):
    """Seen live: the move gave the backend of the new place its own context, without the
    Proxmox access, and it said there was none."""
    from types import SimpleNamespace

    from opstend.workloads import relocate_job

    clients = [object()]
    monkeypatch.setitem(backends.CONTEXT, "proxmox", lambda: clients)
    w = workload()
    job = relocate_job.Relocate(SimpleNamespace(store=None))
    target = job._target(w, "proxmox-lxc", None)
    assert target.backend.proxmox() is clients


async def test_a_forwarder_that_went_with_a_failed_move_is_made_again():
    log: list[str] = []
    w = workload()
    old = Side("linux:a", "node-a", "10.0.0.1", Ports(log))
    old.runner.gone.add("mqtt-in-1883")
    await relocate._ways_in_again(PODMAN, w, old, None, None)
    assert old.runner.gone == set()
    assert any("ingress-probe" in x for x in log)


# -- what a failed move says (#906): "taken back" only when it really was ------


def failing_on(runner, *words):
    real = runner.run

    async def run(argv, **kw):
        if any(word in " ".join(argv) for word in words):
            raise CommandError(argv, 125, "no")
        return await real(argv, **kw)

    runner.run = run


async def moved_and_failed(old, new, w, **kw):
    with pytest.raises(RuntimeError) as failed:
        await relocate.relocate(
            w, old, target_for(w, new, **kw), None, Pulls([]), settle=0, sleep=no_sleep
        )
    return failed.value


async def no_sleep(_seconds):
    return None


@pytest.mark.parametrize("step", ["podman create", "podman start mqtt-broker"])
async def test_a_move_that_came_back_cleanly_counts_as_taken_back(step):
    old, new = sides([], step)
    error = await moved_and_failed(old, new, workload(address="10.0.0.60/24"))
    assert isinstance(error, TookBack)


@pytest.mark.parametrize(
    ("step", "also"),
    [
        ("podman create", "podman rm"),  # the new units could not be removed
        ("podman start mqtt-broker", "podman rm"),
    ],
)
async def test_a_move_that_left_something_new_behind_does_not(step, also):
    old, new = sides([], step)
    failing_on(new.runner, also)
    error = await moved_and_failed(old, new, workload())
    assert not isinstance(error, TookBack)


async def test_a_move_whose_old_copy_does_not_start_again_does_not():
    old, new = sides([], "podman start mqtt-broker")
    failing_on(old.runner, "podman start mqtt-broker")
    error = await moved_and_failed(old, new, workload())
    assert not isinstance(error, TookBack)


async def test_a_new_machine_that_could_not_be_removed_is_not_taken_back():
    old, new = sides([])

    async def prepare():
        error = RuntimeError("boom")
        error.left_behind = True
        raise error

    async def discard(purge):
        return None

    error = await moved_and_failed(old, new, workload(), prepare=prepare, discard=discard)
    assert not isinstance(error, TookBack)


# -- into a virtual machine: the forwarder is a part of the new place (#921) ---


def vm_target(w, side, runtime):
    moved = w.model_copy(update={"host_id": side.host_id, "runtime": runtime})
    return relocate.Target(backends.load(runtime, {}), side, moved, runtime)


@pytest.mark.parametrize("runtime", ["libvirt-vm", "proxmox-vm"])
async def test_a_move_into_a_virtual_machine_starts_the_forwarder_and_back_stops_it(runtime):
    log: list[str] = []
    w = workload()
    old, new = sides(log)
    target = vm_target(w, new, runtime)
    record = await relocate.relocate(w, old, target, None, Pulls(log), settle=0)
    assert any(x.startswith("b: podman start") and "mqtt-in-1883" in x for x in log)

    log.clear()
    await relocate.go_back(
        record, target.workload, old, target, None, Pulls(log), sleep=lambda _s: _nothing()
    )
    assert any(x.startswith("b: podman stop") and "mqtt-in-1883" in x for x in log)


def test_a_proxmox_container_has_no_forwarder_of_its_own():
    there = backends.load("proxmox-lxc", {})
    assert not [n for n in relocate.names_of(there, workload()) if "-in-" in n]


async def test_the_host_of_the_new_place_is_said_before_anything_is_made_there():
    """Its node may then read the application's secrets when the units are made (#934)."""
    log: list[str] = []
    w = workload()
    old, new = sides(log)

    async def prepare():
        log.append("prepare")
        return {"vmid": 9750}

    async def placed(host):
        log.append(f"placed {host}")

    target = target_for(w, new, prepare=prepare)
    await relocate.relocate(w, old, target, None, Pulls(log), settle=0, placed=placed)
    assert position(log, "prepare") < position(log, "placed linux:b")
    assert position(log, "placed linux:b") < position(log, "b: podman create")


async def test_data_that_cannot_be_read_while_it_runs_is_copied_once_while_stopped(monkeypatch):
    monkeypatch.setattr(relocate, "read_only_stopped", lambda _backend: True)
    log: list[str] = []
    w = workload()
    old, new = sides(log)
    await relocate.relocate(w, old, target_for(w, new), None, Pulls(log), settle=0)
    copies = [x for x in log if x.startswith("copy ")]
    assert copies and all(x.endswith("full") for x in copies)
    assert position(log, "a: podman stop") < position(log, "copy ")


# -- a note that still says "old copy kept", and the application runs in the old place ------------


def noted(w: Any) -> tuple[Any, list[dict[str, Any]]]:
    """The application is back in its old place (a restore put it there, or a way back was
    cut off), and the note of the move still says that an old copy is kept."""
    from types import SimpleNamespace

    record = relocate.Relocation(
        workload=w.id, from_runtime="podman", to_runtime="proxmox-lxc",
        from_host=w.host_id, to_host=w.host_id, state=relocate.State.HELD,
        before=w.model_dump(mode="json"),
    )  # fmt: skip
    written: list[dict[str, Any]] = []

    async def write(command):
        written.append(command)

    def get(kind, _id):
        found = {"workload": w, relocate.KIND: record}.get(kind)
        return found.model_dump(mode="json") if found else None

    store = SimpleNamespace(get=get, list=lambda _kind: [], version=lambda *_: 0)
    return SimpleNamespace(store=store, write=write, vault=None), written


async def test_there_is_no_way_back_to_the_place_where_it_runs():
    """Going back would stop it and then take "the new place" away: the running one."""
    from opstend.core.jobs import JobError
    from opstend.workloads import relocate_job

    w = workload()
    rt, written = noted(w)
    with pytest.raises(JobError, match="runs in its old place"):
        await relocate_job.Back(rt).run({"workload": w.id}, None)  # type: ignore[arg-type]
    assert written == []


async def test_cleaning_up_there_only_removes_the_note(monkeypatch):
    from opstend.workloads import relocate_job

    w = workload()
    rt, written = noted(w)
    monkeypatch.setattr(relocate_job, "side_of", lambda *_: pytest.fail("nothing is touched"))
    job = relocate_job.Clean(rt)

    said = await job.preview({"workload": w.id}, None)  # type: ignore[arg-type]
    await job.run({"workload": w.id}, None)  # type: ignore[arg-type]

    assert "Nothing is deleted" in said
    [command] = written
    assert command["kind"] == relocate.KIND and command["data"]["state"] == relocate.State.DONE


async def test_a_way_back_to_a_copy_that_is_gone_changes_nothing(monkeypatch):
    from opstend.core.jobs import JobError
    from opstend.workloads import relocate_job

    log: list[str] = []
    old, _new = sides(log)
    w = workload()
    rt, written = noted(w)
    moved = w.model_copy(update={"runtime": "proxmox-lxc"})
    get = rt.store.get
    rt.store.get = lambda kind, i: (
        moved.model_dump(mode="json") if kind == "workload" else get(kind, i)
    )

    async def run(argv, **kw):
        log.append(" ".join(argv))
        return Result(argv, 1 if argv[:3] == ["podman", "volume", "exists"] else 0, "", "")

    old.runner.run = run
    monkeypatch.setattr(relocate_job, "side_of", lambda *_: (old, None))
    with pytest.raises(JobError, match=r"old copy .* is not there"):
        await relocate_job.Back(rt).run({"workload": w.id}, None)  # type: ignore[arg-type]
    assert written == []
    assert all("podman volume exists" in x for x in log), log


def test_a_note_for_the_place_where_it_runs_is_not_an_old_copy():
    w = workload()
    record = relocate.Relocation(
        workload=w.id, from_runtime="podman", to_runtime="proxmox-lxc",
        from_host=w.host_id, to_host=w.host_id, state=relocate.State.HELD,
    )  # fmt: skip
    assert relocate.in_old_place(record, w)
    assert not relocate.in_old_place(record, w.model_copy(update={"runtime": "proxmox-lxc"}))
    assert not relocate.in_old_place(record, w.model_copy(update={"host_id": "linux:other"}))


async def test_the_way_back_brings_no_more_access_than_today():
    """Closed off in the new place: closed off in the old one, whose containers are made
    again before anything of it starts."""
    log: list[str] = []
    w = workload()
    old, new = sides(log)
    target = target_for(w, new)
    record = await relocate.relocate(w, old, target, None, Pulls(log), settle=0)
    doc = target.workload.model_dump(mode="json")
    closeoff.close(doc)
    now = Workload.model_validate(doc)
    log.clear()

    async def remake(was, before):
        assert was.closed_off is None and before.closed_off == now.closed_off
        log.append("remake")

    before = await relocate.go_back(
        record, now, old, target, None, Pulls(log), sleep=lambda _s: _nothing(), remake=remake
    )

    assert before.closed_off == now.closed_off
    assert {str(p.exposure) for s in before.services for p in s.ports} == {"internal"}
    assert position(log, "remake") < position(log, "a: podman start mqtt-broker")


@pytest.mark.parametrize("stopped", [False, True])
async def test_the_way_back_runs_as_it_does_today(stopped):
    log: list[str] = []
    w = workload()
    old, new = sides(log)
    target = target_for(w, new)
    record = await relocate.relocate(w, old, target, None, Pulls(log), settle=0)
    now = target.workload.model_copy(
        update={"state": "stopped" if stopped else "running", "keep_stopped": stopped}
    )
    log.clear()

    async def remake(was, before):
        log.append("remake")

    await relocate.go_back(
        record, now, old, target, None, Pulls(log), sleep=lambda _s: _nothing(), remake=remake
    )

    assert any(x.startswith("a: podman start mqtt-broker") for x in log) is not stopped
    assert "remake" not in log  # nothing about its access changed


# -- removing one copy never takes what passes the ports of the running one on ----------------


OWN = ("mqtt-in-1883", "opstend-mqtt-in-1883-config")


def place(w, kind, host="linux:a"):
    """The application in one of its places on the server `host`."""
    if kind == "podman":
        return w.model_copy(update={"runtime": "", "host_id": host})
    if kind == "proxmox-lxc":
        return w.model_copy(update={"runtime": kind, "host_id": host})
    passed: dict[str, Any] = {"host": host, "ports": [1883]}
    if kind == "libvirt-vm":
        passed["way"] = "host"
    guest = {"address": "10.0.0.9", "forwarded": passed}
    return w.model_copy(update={"runtime": kind, "host_id": "linux:vm", "guest": guest})


PLACES = ("podman", "proxmox-lxc", "proxmox-vm")


@pytest.mark.parametrize(("old", "new"), [(a, b) for a in PLACES[:2] for b in PLACES if a != b])
async def test_the_old_copy_leaves_the_forwarders_of_the_running_one(old, new):
    """Seen live: the clean-up of a Proxmox container took the forwarder Podman had made
    under the same name, and nobody reached the application for 84 seconds."""
    log: list[str] = []
    w = workload()
    here = Side("linux:a", "node-a", "10.0.0.1", Ports(log))
    before, now = place(w, old), place(w, new)
    await relocate.clean_up_old(before, backends.backend_for(before), here, now)
    assert not any(line.endswith(OWN) for line in log), log
    # Its network goes with whatever of the old copy is still in it, unless it is shared.
    gin, own = "opstend-wl-mqtt-gin", "opstend-wl-mqtt-in"
    gone = {name for name in (gin, own) if f"a: podman network rm -f {name}" in log}
    assert gone == ({own} if old == "podman" else {gin} if new == "podman" else set())


@pytest.mark.parametrize(
    ("old", "now"),
    [
        ("podman", None),
        ("proxmox-lxc", None),
        ("podman", place(workload(), "podman", "linux:b")),
        ("podman", place(workload(), "libvirt-vm")),
    ],
)
async def test_what_nobody_uses_any_more_goes_whole(old, now):
    log: list[str] = []
    before = place(workload(), old)
    here = Side("linux:a", "node-a", "10.0.0.1", Ports(log))
    await relocate.clean_up_old(before, backends.backend_for(before), here, now)
    for name in OWN:
        assert any(line.endswith(name) and " rm" in line for line in log), log


@pytest.mark.parametrize("new", PLACES)
@pytest.mark.parametrize("missing", [False, True])
async def test_the_ports_are_asked_and_only_made_again_where_they_are_missing(
    monkeypatch, new, missing
):
    log: list[str] = []
    now = place(workload(), new)
    here = Side("linux:a", "node-a", "10.0.0.1", Ports(log))
    if missing:
        here.runner.gone.add("mqtt-in-1883")
    made: list[str] = []

    async def again(*_args):
        made.append("again")
        here.runner.gone.clear()

    monkeypatch.setattr(relocate, "old_ways_in", again)
    await relocate.ports_stay(now, here, None, again if now.guest else None)
    assert made == (["again"] if missing else [])
    assert any("ingress-probe" in line for line in log)
    assert not any("podman run" in line for line in log)


async def test_what_was_let_through_a_ufw_stays_for_the_new_place():
    log: list[str] = []
    w = workload(opens={"ports": ["1883/tcp"], "out": False})
    here = Side("linux:a", "node-a", "10.0.0.1", Ports(log))
    before = place(w, "podman")
    backend = backends.backend_for(before)
    await relocate.clean_up_old(before, backend, here, place(w, "proxmox-lxc"))
    assert not any("guest-forward" in line for line in log)
    await relocate.clean_up_old(before, backend, here)
    assert any("guest-forward" in line for line in log)


async def test_a_port_that_stays_shut_after_the_old_copy_went_is_said(monkeypatch):
    """The move is done and the old copy gone: it must be noted where it runs now."""
    log: list[str] = []
    w = workload()
    old, new = sides(log)

    async def shut(*_args):
        raise RuntimeError("nothing answers")

    monkeypatch.setattr(relocate, "ports_stay", shut)
    record = await relocate.relocate(
        w, old, target_for(w, new), None, Pulls(log), hold_days=0, settle=0
    )
    assert record.state == relocate.State.DONE
    assert "its ports do not answer" in record.message and "nothing answers" in record.message


@pytest.mark.parametrize("kind", ["podman", "proxmox-lxc"])
def test_every_step_of_a_removal_names_one_thing_at_its_end(kind):
    """`guest_forward.leaves` goes by that name: one step for several would be left out, or
    run, as a whole."""
    from opstend.workloads import guest_forward

    w = workload(
        secrets={"KEY": "id"},
        connections=[{"to_workload": "db", "to_service": "db", "port": 5432}],
    )
    w.services.append(w.services[0].model_copy(update={"name": "second"}))
    w = place(w, kind)
    steps = [*backends.backend_for(w).removal_plan(w, True), *guest_forward.removal_plan(w)]
    removed = [cmd.argv for cmd in steps if cmd.argv[0] == "podman" and "rm" in cmd.argv[1:3]]
    assert removed
    for argv in removed:
        rest = argv[argv.index("rm") + 1 :]
        if "--time" in rest:
            at = rest.index("--time")
            del rest[at : at + 2]
        assert [x for x in rest if not x.startswith("-")] == argv[-1:], argv
