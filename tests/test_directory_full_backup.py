"""The Directory's backups leave the fleet (#1327): backup records without an application,
and the full state of the Directory's data volume."""

import subprocess

import pytest

from opstend import directory_backup, directory_serve
from opstend.workloads import backups
from opstend.workloads.backups import Backup, BackupKind
from test_directory_backup import rt  # noqa: F401  (the fixture)


def a_record(ident, workload, state="complete"):
    return Backup(
        id=ident,
        workload_id=workload,
        name="Directory",
        kind=BackupKind.SCHEDULED,
        state=state,
        host_id="linux:ipa01",
        stored_on="linux:keep",
        node_id="node-keep",
        workload={"id": workload, "name": "Directory", "services": []},
    )


async def test_backup_records_without_an_application_are_left_alone(rt):  # noqa: F811
    """What a controller of an earlier version does with the records: nothing."""
    from opstend.disaster import copies

    made = [
        a_record("aaaaaaaaaaaa", "directory-realm"),
        a_record("bbbbbbbbbbbb", "directory-realm-full"),
    ]
    for record in made:
        await rt.write(
            {"op": "put", "kind": backups.KIND, "id": record.id,
             "data": record.model_dump(mode="json")}
        )  # fmt: skip
    await rt._recover_backups()
    await rt._survey_backups()
    await rt._look_for_data()
    await rt.dispatch()
    copies.overview(rt)
    directory_backup.records(rt)
    assert sorted(d["id"] for d in rt.store.list(backups.KIND)) == [r.id for r in made]
    assert {d["state"] for d in rt.store.list(backups.KIND)} == {"complete"}


# --- on the VM: the Directory stands still for the second pass -------------------------

UNIT = directory_serve.UNIT
IMAGE_NAME = directory_serve.IMAGE


class Vm:
    """systemd and Podman of the Directory's VM, as far as stop and resume use them."""

    def __init__(self, *, timer_fails=False, start_fails=False):
        self.state, self.timer, self.calls = "active", False, []
        self.timer_fails, self.start_fails = timer_fails, start_fails

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        out, code = "", 0
        if argv[0] == "systemd-run":
            code = 1 if self.timer_fails else 0
            self.timer = not code
        elif argv[:2] == ["systemctl", "stop"]:
            if argv[2] == UNIT:
                self.state = "inactive"
            elif argv[2].endswith(".timer"):
                self.timer = False
        elif argv[:2] == ["systemctl", "start"]:
            code = 1 if self.start_fails else 0
            self.state = "failed" if code else "active"
        elif argv[:2] == ["systemctl", "is-active"]:
            out = self.state
        elif argv[:2] == ["podman", "inspect"]:
            if "IDMappings" in argv[3]:
                out = '{"UidMap": ["0:2147483647:65536"]}'
            else:
                out = IMAGE_NAME
        return subprocess.CompletedProcess(argv, code, out + "\n", "")

    def index(self, *start):
        return next(i for i, c in enumerate(self.calls) if c[: len(start)] == list(start))


@pytest.fixture
def installed(tmp_path, monkeypatch):
    monkeypatch.setattr(directory_serve, "INSTALLED", tmp_path / "installed")
    (tmp_path / "installed").write_text("{}\n")


def ask(vm, action):
    return directory_serve.handle(directory_serve.Request(action=action), vm, lambda _s: None)


def test_the_wake_timer_is_armed_before_the_directory_is_stopped(installed):
    vm = Vm()
    out = ask(vm, "stop")
    assert out["idmap"] == ["0:2147483647:65536"] and out["image"] == IMAGE_NAME
    assert vm.state == "inactive" and vm.timer
    assert vm.index("systemd-run") < vm.index("systemctl", "stop", UNIT)
    assert vm.calls[vm.index("systemd-run")][-3:] == ["/usr/bin/systemctl", "start", UNIT]


def test_without_the_wake_timer_the_directory_is_not_stopped(installed):
    vm = Vm(timer_fails=True)
    with pytest.raises(RuntimeError, match="not stopped"):
        ask(vm, "stop")
    assert vm.state == "active"


def test_resume_starts_it_and_removes_the_timer(installed):
    vm = Vm()
    ask(vm, "stop")
    assert ask(vm, "resume") == {"held": True}
    assert vm.state == "active" and not vm.timer


def test_a_directory_that_was_woken_meanwhile_did_not_stand_still(installed):
    vm = Vm()
    ask(vm, "stop")
    vm.state = "active"  # the timer fired while the copy ran
    assert ask(vm, "resume") == {"held": False}
    assert vm.state == "active" and not vm.timer


def test_the_timer_stays_armed_when_the_directory_does_not_start(installed):
    vm = Vm(start_fails=True)
    ask(vm, "stop")
    with pytest.raises(RuntimeError):
        ask(vm, "resume")
    assert vm.timer
