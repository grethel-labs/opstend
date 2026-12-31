"""The Directory's backups leave the fleet (#1327): backup records without an application,
and the full state of the Directory's data volume."""

import json
import subprocess

import pytest

from opstend import directory_backup, directory_serve
from opstend.workloads import backups
from opstend.workloads.backups import Backup, BackupKind
from test_directory_backup import NAME, rt  # noqa: F401  (the fixture)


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
            idmap = '{"UidMap": ["0:2147483647:65536"]}'
            out = idmap if "IDMappings" in argv[3] else IMAGE_NAME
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


# --- on the new VM: bringing the whole state back -----------------------------------

OLD_IMAGE = "quay.io/freeipa/freeipa-server:almalinux-9@sha256:" + "a" * 64
SETTINGS = {
    "fqdn": "ipa01.ipa.home.arpa",
    "address": "10.0.0.20",
    "clients": ["10.0.0.0/24"],
    "forwarders": ["10.0.0.1"],
}
MANAGER = "m" * 32


class NewVm(Vm):
    """A fresh VM: no container yet, two volumes it can hand out."""

    def __init__(self, data, keep, restore_code=0):
        super().__init__()
        self.state, self.data, self.keep = "inactive", data, keep
        self.restore_code, self.stdin = restore_code, []

    def __call__(self, argv, **kw):
        if argv[:3] == ["podman", "volume", "inspect"]:
            self.calls.append(argv)
            folder = self.data if argv[3] == directory_serve.VOLUME else self.keep
            return subprocess.CompletedProcess(argv, 0, f"{folder}\n", "")
        if "ipa-restore" in argv:
            self.calls.append(argv)
            self.stdin.append(kw.get("input"))
            return subprocess.CompletedProcess(argv, self.restore_code, "", "refused")
        if argv[:4] == ["podman", "exec", directory_serve.NAME, "cat"]:
            self.calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "-----BEGIN CERTIFICATE-----\n", "")
        return super().__call__(argv, **kw)


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    for name in ("INSTALLED", "QUADLET", "FIREWALL", "SYSCTL"):
        monkeypatch.setattr(directory_serve, name, tmp_path / name.lower())
    monkeypatch.setattr(directory_serve, "_prepare", lambda _req, _run: None)
    data, keep = tmp_path / "data", tmp_path / "keep"
    data.mkdir()
    keep.mkdir()
    return data, keep


def restore_request(action, **more):
    return directory_serve.Request(action=action, **SETTINGS, image=OLD_IMAGE, **more)


def test_the_new_vm_makes_an_empty_volume_and_says_its_user_ids(fresh):
    vm = NewVm(*fresh)
    out = directory_serve.handle(restore_request("prepare-restore"), vm)
    assert out == {"volume": directory_serve.VOLUME, "idmap": ["0:2147483647:65536"]}
    assert not directory_serve.INSTALLED.exists()
    probe = vm.calls[vm.index("podman", "create")]
    assert "--userns=auto:size=65536" in probe and probe[-1] == OLD_IMAGE
    assert vm.index("podman", "volume", "create") < vm.index("podman", "create")


def test_prepare_refuses_where_a_directory_is_installed(fresh):
    directory_serve.INSTALLED.write_text("{}")
    vm = NewVm(*fresh)
    with pytest.raises(RuntimeError, match="already"):
        directory_serve.handle(restore_request("prepare-restore"), vm)
    assert not vm.calls


def test_the_restored_directory_starts_with_the_image_of_the_copy(fresh):
    (fresh[0] / "etc").mkdir()
    vm = NewVm(*fresh)
    out = directory_serve.handle(restore_request("start-restored"), vm, lambda _s: None)
    assert "BEGIN CERTIFICATE" in out["ca_pem"]
    assert f"Image={OLD_IMAGE}\n" in directory_serve.QUADLET.read_text()
    assert directory_serve.INSTALLED.exists() and vm.state == "active"
    assert not [c for c in vm.calls if c[:3] == ["podman", "secret", "create"]]


def test_an_empty_volume_is_never_started(fresh):
    vm = NewVm(*fresh)
    with pytest.raises(RuntimeError, match="empty"):
        directory_serve.handle(restore_request("start-restored"), vm)
    assert not directory_serve.INSTALLED.exists()


def test_the_newer_data_goes_in_with_ipa_restore(fresh):
    data, keep = fresh
    (data / "var/lib/ipa").mkdir(parents=True)
    (keep / "ipa-data").mkdir()
    (keep / "ipa-data" / "ipa-data.tar").write_bytes(b"x")
    (keep / "backup.json").write_text(json.dumps({"name": NAME}))
    directory_serve.INSTALLED.write_text("{}")
    vm = NewVm(data, keep)
    out = directory_serve.handle(
        directory_serve.Request(action="restore-data", manager_password=MANAGER), vm
    )
    assert out == {"backup": NAME}
    assert vm.stdin == [f"{MANAGER}\nyes\n"]
    assert not any(MANAGER in a for c in vm.calls for a in c), "never an argument"
    assert not (data / "var/lib/ipa/backup" / NAME).exists(), "no copy stays in the volume"


@pytest.mark.parametrize("image", ["", "docker.io/evil/ipa@sha256:" + "a" * 64,
                                   "quay.io/freeipa/freeipa-server:almalinux-9"])  # fmt: skip
def test_only_a_pinned_freeipa_image_is_started(image):
    with pytest.raises(ValueError, match="image"):
        directory_serve.Request(action="start-restored", **SETTINGS, image=image).checked()
