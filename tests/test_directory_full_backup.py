"""The Directory's backups leave the fleet (#1327): backup records without an application,
and the full state of the Directory's data volume."""
# ruff: noqa: F811 (the fixtures are imported)

import asyncio
import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from opstend import directory, directory_backup, directory_realm, directory_serve, directory_vm
from opstend.adapters.runner import Result
from opstend.core.jobs import Job, JobError, JobState
from opstend.workloads import backups, offsite, transfer
from opstend.workloads.backups import Backup, BackupKind, VolumeCopy
from test_directory_backup import NAME, VM, Fleet, rt, wire  # noqa: F401  (the fixture)
from test_offsite_verify import repo, state  # noqa: F401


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


async def test_backup_records_without_an_application_are_left_alone(rt):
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
IMAGE_ID = "c" * 64


class Vm:
    """systemd and Podman of the Directory's VM, as far as stop and resume use them."""

    def __init__(self, *, timer_fails=False, start_fails=False, stops_as="inactive", volume=""):
        self.state, self.timer, self.calls = "active", False, []
        self.timer_fails, self.start_fails = timer_fails, start_fails
        self.stops_as, self.volume = stops_as, volume

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        out, code = "", 0
        if argv[0] == "systemd-run":
            code = 1 if self.timer_fails else 0
            self.timer = not code
        elif argv[:2] == ["systemctl", "stop"]:
            if argv[2] == UNIT:
                self.state = self.stops_as
            elif argv[2].endswith(".timer"):
                self.timer = False
        elif argv[:2] == ["systemctl", "start"]:
            code = 1 if self.start_fails else 0
            self.state = "failed" if code else "active"
        elif argv[:2] == ["systemctl", "is-active"]:
            timer = "active" if self.timer else "inactive"
            out = timer if argv[2].endswith(".timer") else self.state
        elif argv[:3] == ["podman", "volume", "inspect"]:
            out = str(self.volume)
        elif argv[:3] == ["podman", "image", "inspect"]:
            out = "884000000"
        elif argv[:2] == ["podman", "inspect"] and argv[3] == "{{.Image}}":
            out = IMAGE_ID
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


def test_the_running_image_is_saved_with_room_checked_first(installed, tmp_path, monkeypatch):
    out_dir = tmp_path / "image"
    out_dir.mkdir()
    vm = Vm(volume=out_dir)
    out = ask(vm, "save-image")
    assert out == {"volume": directory_serve.IMAGE_VOLUME, "image_id": IMAGE_ID}
    saved = vm.calls[vm.index("podman", "save")]
    assert saved[-1] == IMAGE_ID and "oci-dir" in saved and vm.state == "active"
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(1, 1, 10))
    full = Vm(volume=out_dir)
    with pytest.raises(RuntimeError, match="room"):
        ask(full, "save-image")
    assert not [c for c in full.calls if c[:2] == ["podman", "save"]]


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


def test_a_directory_that_had_to_be_killed_is_not_one_state(installed):
    vm = Vm(stops_as="failed")
    with pytest.raises(RuntimeError, match="cleanly"):
        ask(vm, "stop")
    assert ask(vm, "resume") == {"held": False}


def test_without_its_armed_timer_nothing_says_it_stood_still(installed):
    vm = Vm()
    ask(vm, "stop")
    vm.timer = False  # it fired, and what it started has stopped again
    assert ask(vm, "resume") == {"held": False}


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

    def __init__(self, data, keep, restore_code=0, loaded=IMAGE_ID):
        super().__init__()
        self.loaded = loaded
        self.state, self.data, self.keep = "inactive", data, keep
        self.restore_code, self.stdin = restore_code, []

    def __call__(self, argv, **kw):
        if argv[:3] == ["podman", "volume", "inspect"]:
            self.calls.append(argv)
            folder = self.data if argv[3] == directory_serve.VOLUME else self.keep
            return subprocess.CompletedProcess(argv, 0, f"{folder}\n", "")
        if argv[:3] == ["podman", "image", "inspect"]:
            self.calls.append(argv)
            code = 0 if argv[-1] == self.loaded else 125
            return subprocess.CompletedProcess(argv, code, f"{self.loaded}\n", "")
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


def test_the_new_vm_takes_the_image_out_of_the_copy_and_says_its_user_ids(fresh):
    vm = NewVm(*fresh)
    out = directory_serve.handle(restore_request("prepare-restore"), vm)
    assert out == {"volume": directory_serve.IMAGE_VOLUME}
    assert not [c for c in vm.calls if c[:2] in (["podman", "create"], ["podman", "pull"])]
    out = directory_serve.handle(restore_request("load-image", image_id=IMAGE_ID), vm)
    assert out == {"volume": directory_serve.VOLUME, "idmap": ["0:2147483647:65536"]}
    assert not directory_serve.INSTALLED.exists()
    probe = vm.calls[vm.index("podman", "create")]
    assert "--userns=auto:size=65536" in probe and probe[-1] == IMAGE_ID
    assert vm.index("podman", "load") < vm.index("podman", "create")


def test_another_image_than_the_copy_names_is_never_started(fresh):
    vm = NewVm(*fresh, loaded="d" * 64)
    with pytest.raises(RuntimeError, match="image"):
        directory_serve.handle(restore_request("load-image", image_id=IMAGE_ID), vm)
    assert not [c for c in vm.calls if c[:2] == ["podman", "create"]]


def test_prepare_refuses_where_a_directory_is_installed(fresh):
    directory_serve.INSTALLED.write_text("{}")
    vm = NewVm(*fresh)
    with pytest.raises(RuntimeError, match="already"):
        directory_serve.handle(restore_request("prepare-restore"), vm)
    assert not vm.calls


def test_the_restored_directory_starts_with_the_image_of_the_copy(fresh):
    (fresh[0] / "etc").mkdir()
    vm = NewVm(*fresh)
    request = restore_request("start-restored", image_id=IMAGE_ID)
    out = directory_serve.handle(request, vm, lambda _s: None)
    assert "BEGIN CERTIFICATE" in out["ca_pem"]
    assert f"Image={IMAGE_ID}\n" in directory_serve.QUADLET.read_text()
    assert json.loads(directory_serve.INSTALLED.read_text())["image"] == OLD_IMAGE
    assert directory_serve.INSTALLED.exists() and vm.state == "active"
    assert not [c for c in vm.calls if c[:3] == ["podman", "secret", "create"]]


def test_an_empty_volume_is_never_started(fresh):
    vm = NewVm(*fresh)
    with pytest.raises(RuntimeError, match="empty"):
        directory_serve.handle(restore_request("start-restored", image_id=IMAGE_ID), vm)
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


# --- the job: the whole state -------------------------------------------------------

WHOLE = {"etc/ipa/ca.crt": [33188, 10], "etc/dirsrv/x/dse.ldif": [33188, 20],
         "var/lib/pki/a/key": [33188, 30]}  # fmt: skip


class Whole(Fleet):
    """The fleet as the job sees it, with a VM that can stand still."""

    def __init__(
        self, *, ids=True, held=True, files=WHOLE, fail_pass=0, fail_stop=False,
        fail_resume=False,
    ):  # fmt: skip
        super().__init__()
        self.ids, self.held, self.files = ids, held, files
        self.fail_pass, self.fail_stop, self.log = fail_pass, fail_stop, []
        self.fail_resume = fail_resume

    def runner_for(self, node):
        inner, fleet = super().runner_for(node), self

        class Agent:
            async def run(self, argv, **kw):
                asked = json.loads(kw["input_data"])
                if argv[1] != "directory-serve":
                    fleet.log.append(f"{asked['op']} {asked.get('workload')}")
                    return await inner.run(argv, **kw)
                action = asked["action"]
                if action == "backup":
                    return await inner.run(argv, **kw)
                fleet.log.append(action)
                if action == "ids" and not fleet.ids:
                    return Result(argv, 2, "", "invalid request: action")
                if action == "stop" and fleet.fail_stop:
                    return Result(argv, 1, "", "the wake timer could not be set")
                if action == "save-image":
                    out = {"volume": directory_serve.IMAGE_VOLUME, "image_id": IMAGE_ID}
                    return Result(argv, 0, json.dumps(out), "")
                if action == "resume" and fleet.fail_resume:
                    return Result(argv, 1, "", "the unit failed")
                out = {"idmap": ["0:100000:65536"], "image": directory_serve.IMAGE}
                if action == "resume":
                    out = {"held": fleet.held}
                return Result(argv, 0, json.dumps(out), "")

        return Agent()

    async def pull_volume(self, target, volume, source, export, into):
        if volume == directory_serve.IMAGE_VOLUME:
            self.log.append("image")
            return {"manifest": {"files": {"image/index.json": [33188, 7]}}, "bytes": 7}
        if volume != directory_serve.VOLUME:
            return await super().pull_volume(target, volume, source, export, into)
        number = 2 if "previous" in export else 1
        self.log.append(f"pass {number}")
        self.pulled.append((target, volume, source, export, into))
        if number == self.fail_pass:
            raise RuntimeError("no room left on the device")
        return {"manifest": {"files": self.files}, "bytes": 60}


async def run_full(rt, monkeypatch, fleet, ca="a" * 64):
    doc = rt.store.get(directory.KIND, directory.SETTINGS)
    if not ca or not (doc.get("connection") or {}).get("ca_sha256"):
        await rt.write(
            {"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
             "data": {**doc, "connection": {"ca_sha256": ca} if ca else {}}}
        )  # fmt: skip
    wire(rt, monkeypatch, fleet)
    job = await rt.engine.preview(
        Job(title="t", category="system", target=directory_backup.TARGET,
            steps=[directory_backup.step(VM, full=True)], requested_by="opstend")
    )  # fmt: skip
    await rt.engine.approve(job.id, "opstend", job.fingerprint)
    await rt.dispatch()
    async with asyncio.timeout(5):
        while rt.engine.get(job.id).state not in (
            JobState.SUCCEEDED, JobState.FAILED, JobState.ROLLED_BACK
        ):  # fmt: skip
            await asyncio.sleep(0.01)
        # Its target is free only once its task ended: the next job would not start before.
        while job.id in rt._active:
            await asyncio.sleep(0.01)
    return rt.engine.get(job.id)


async def test_the_whole_state_is_copied_while_the_directory_stands_still(rt, monkeypatch):
    fleet = Whole()
    await rt.write(
        {"op": "put", "kind": "host", "id": VM["host"],
         "data": {"id": VM["host"], "tags": ["arch=arm64"]}}
    )  # fmt: skip
    done = await run_full(rt, monkeypatch, fleet)
    assert done.state == JobState.SUCCEEDED, done.steps[0].error
    steps = ("ids", "save-image", "image", "pass", "stop", "resume")
    order = [x for x in fleet.log if x.split()[0] in steps]
    assert order == ["ids", "save-image", "image", "pass 1", "stop", "pass 2", "resume"]
    [full] = directory_backup.full_records(rt)
    about = full.workload["settings"]
    assert about["image"] == directory_serve.IMAGE and about["fqdn"] == VM["fqdn"]
    assert about["arch"] == "arm64"
    assert full.bytes == 67 and full.node_id == "node-keep"
    assert [v.name for v in full.volumes] == ["data", "image"] and about["image_id"] == IMAGE_ID
    [commit] = [a for _, a in fleet.store if a["op"] == "commit" and "full" in a["workload"]]
    assert commit["volumes"] == [v.volume for v in full.volumes]
    second = [p for p in fleet.pulled if p[1] == directory_serve.VOLUME][1]
    assert second[3]["idmap"] == ["0:100000:65536"] and second[3]["keep_as"] == full.id
    keys = [a["password"] for _, a in fleet.store]
    assert not any(k in json.dumps(rt.store.list("job") + rt.store.list("backup")) for k in keys)


@pytest.mark.parametrize(
    ("fleet", "stopped", "said"),
    [
        (Whole(ids=False), False, "Update OpsTend"),
        (Whole(fail_pass=1), False, "no room"),
        (Whole(fail_stop=True), True, "wake timer"),
        (Whole(fail_pass=2), True, "no room"),
        (Whole(held=False), True, "had started again"),
        (Whole(files={"etc/ipa/ca.crt": [33188, 1]}), False, "does not hold the Directory"),
    ],
    ids=["old VM", "no room", "no timer", "cut off", "woken", "not a realm"],
)
async def test_a_copy_that_is_not_whole_is_never_recorded(
    rt,
    monkeypatch,
    fleet,
    stopped,
    said,
):
    done = await run_full(rt, monkeypatch, fleet)
    assert done.state == JobState.SUCCEEDED, "the data backup of the night counts"
    assert said in done.steps[0].output["full_error"]
    assert directory_backup.full_records(rt) == []
    assert ("resume" in fleet.log) is stopped, "whatever was stopped is started again"
    if "ids" in fleet.log and fleet.ids:
        assert f"delete {directory_backup.FULL}" in fleet.log
    assert len(directory_backup.records(rt)) == 1


async def test_a_directory_that_does_not_start_again_fails_the_job(rt, monkeypatch):
    done = await run_full(rt, monkeypatch, Whole(fail_resume=True))
    assert done.state != JobState.SUCCEEDED and "start again" in done.steps[0].error


async def test_without_the_authority_no_copy_is_made(rt, monkeypatch):
    fleet = Whole()
    done = await run_full(rt, monkeypatch, fleet, ca="")
    assert "certificate authority" in done.steps[0].output["full_error"]
    assert "stop" not in fleet.log and directory_backup.full_records(rt) == []


async def test_a_failing_whole_copy_is_tried_once_a_night_then_weekly_with_a_finding(
    rt, monkeypatch
):
    now = datetime.now(UTC)
    for tried in (1, 2, 3):
        await run_full(rt, monkeypatch, Whole(fail_pass=1))
        assert not directory_backup.full_due(rt, now + timedelta(hours=6))
        assert directory_backup.full_due(rt, now + timedelta(hours=24)) is (tried < 3)
        assert bool(directory_backup.notices(rt)) is (tried >= 3)
    [notice] = directory_backup.notices(rt)
    assert "no room" in str(notice.detail)
    assert directory_backup.full_due(rt, now + timedelta(days=8))
    await run_full(rt, monkeypatch, Whole())
    assert directory_backup.notices(rt) == []


async def make_node(rt, name, **labels):
    host = f"linux:{name}"
    await rt.write({"op": "put", "kind": "host", "id": host,
                    "data": {"id": host, "platform": "linux"}})  # fmt: skip
    await rt.write(
        {"op": "put", "kind": "node", "id": f"node-{name}",
         "data": {"id": f"node-{name}", "name": name, "state": "healthy", "labels": labels,
                  "address": "10.0.0.8:8443", "host_id": host}}
    )  # fmt: skip


async def drop_node(rt, name):
    await rt.write({"op": "delete", "kind": "node", "id": f"node-{name}"})


async def test_the_keys_are_never_kept_on_a_machine_that_is_only_managed(rt):
    for name in ("keep", "pve"):
        await drop_node(rt, name)
    await make_node(rt, "away", external="yes")  # elsewhere: only managed
    assert directory_backup.keeper(rt, "node-ipa01", whole=True) is None
    assert directory_backup.keeper(rt, "node-ipa01").id == "node-away"
    await make_node(rt, "far", external="yes", trust="member")
    assert directory_backup.keeper(rt, "node-ipa01", whole=True).id == "node-far"
    await make_node(rt, "home")
    assert directory_backup.keeper(rt, "node-ipa01", whole=True).id == "node-home"


async def test_the_preview_says_when_the_keys_are_kept_elsewhere(rt, monkeypatch):
    for name in ("keep", "pve"):
        await drop_node(rt, name)
    await make_node(rt, "far", external="yes", trust="member")
    wire(rt, monkeypatch, Whole())
    text = await directory_backup.BackUp(rt).preview({"vmid": VM["vmid"], "full": True}, None)
    assert "far" in text and "another site" in text


async def test_two_whole_copies_are_kept(rt, monkeypatch):
    for _ in range(3):
        await run_full(rt, monkeypatch, Whole())
    assert len(directory_backup.full_records(rt)) == 2


async def test_the_whole_state_is_due_weekly_and_after_a_change(rt, monkeypatch):
    now = datetime.now(UTC)
    assert directory_backup.full_due(rt, now)
    await run_full(rt, monkeypatch, Whole())
    assert not directory_backup.full_due(rt, now + timedelta(days=1))
    assert directory_backup.full_due(rt, now + timedelta(days=8))
    settings = rt.store.get(directory.KIND, directory.SETTINGS)
    await rt.write(
        {"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
         "data": {**settings, "connection": {"ca_sha256": "b" * 64}}}
    )  # fmt: skip
    assert directory_backup.full_due(rt, now + timedelta(days=1)), "another authority"


# --- outside the fleet ---------------------------------------------------------------


async def test_both_go_to_the_storage_locations_like_an_applications(rt, monkeypatch):
    from opstend.selfmanage.backups import propose

    await run_full(rt, monkeypatch, Whole())
    records = rt.store.list("backup")
    proposals = propose(
        [], records, datetime.now(UTC), "UTC", str, [("l1", "Outside", {"node-keep"})]
    )
    pushed = [p.steps[0] for p in proposals if p.steps]
    assert {s.action for s in pushed} == {"workload.offsite_push"}
    assert {s.params["workload"] for s in pushed} == {
        directory_backup.WORKLOAD,
        directory_backup.FULL,
    }
    rt.store.put("storage_location", "l1", {"id": "l1", "name": "Outside",
                 "kind": "sftp", "target": {"kind": "sftp", "host": "backup.example",
                 "user": "u", "path": "/b"}, "secrets": {}})  # fmt: skip
    for step in pushed:
        job = await rt.engine.preview(
            Job(title="t", category="backup", target=f"workload/{step.params['workload']}",
                steps=[step], requested_by="opstend")
        )  # fmt: skip
        assert job.title


@pytest.mark.skipif(shutil.which("restic") is None, reason="needs restic")
def test_thinning_the_nightly_copies_leaves_the_whole_ones(repo):
    for ident in (directory_backup.WORKLOAD, directory_backup.FULL):
        for number in range(3):
            backup = f"{number:012x}"
            folder = Path(transfer.backup_directory(ident, backup))
            folder.mkdir(parents=True)
            (folder / "data").write_text(f"{ident} {number}")
            record = {"id": backup, "workload_id": ident}
            offsite.push(repo, {"workload": ident, "backup": backup, "record": record})
    offsite.forget(repo, {"workload": directory_backup.WORKLOAD, "keep": {"daily": 1}})
    left = [s["workload"] for s in repo.snapshots()]
    assert left.count(directory_backup.FULL) == 3
    assert left.count(directory_backup.WORKLOAD) < 3


# --- bringing it back -----------------------------------------------------------------

PEM = "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
SEEN = {"server": "node-pve", "bridge": "vmbr0", "gateway": "10.0.0.1",
        "address": "10.0.0.20/24", "fqdn": VM["fqdn"]}  # fmt: skip


async def a_copy(rt, ident, workload, age, image=None, node="node-keep", outside=None, fetched=""):
    record = a_record(ident, workload)
    record.node_id, record.outside = node, outside
    if fetched:  # brought back from a location: the record of the original, held here
        original = Backup.model_validate(rt.store.get(backups.KIND, fetched))
        record.kind, record.fetched_from = BackupKind.FETCHED, fetched
        record.created_at = original.created_at
    else:
        record.created_at = datetime.now(UTC) - timedelta(days=age)
    record.format = "tree"
    name = directory_backup.FULL_VOLUME if workload == directory_backup.FULL else (
        directory_serve.BACKUP_VOLUME
    )  # fmt: skip
    record.volumes = [VolumeCopy(volume=name, name="data")]
    if workload == directory_backup.FULL:
        record.volumes.append(VolumeCopy(volume=directory_backup.IMAGE_COPY, name="image"))
    record.workload["settings"] = {
        "image": image or directory_serve.IMAGE,
        "fqdn": VM["fqdn"],
        "address": VM["address"],
        "ca_sha256": directory_realm.ca_sha256(PEM),
        "image_id": IMAGE_ID,
    }
    await rt.write(
        {"op": "put", "kind": backups.KIND, "id": ident, "data": record.model_dump(mode="json")}
    )


@pytest.fixture
async def lost(rt):
    """After the loss: copies are held by a node, no Directory runs."""
    await a_copy(rt, "f" * 12, directory_backup.FULL, age=5)
    await a_copy(rt, "d" * 12, directory_backup.WORKLOAD, age=1)
    await directory_realm.passwords(rt)
    return rt


def settings(**more):
    return directory_vm.Settings(**{**SEEN, "restore": "f" * 12, **more})


@pytest.mark.parametrize(
    ("changed", "said"),
    [
        ({"fqdn": "ipa02.ipa.home.arpa"}, "under its own name"),
        ({"address": "10.0.0.21/24"}, "old address"),
        ({"restore": "d" * 12}, "no complete copy"),
    ],
)
async def test_what_cannot_be_restored_is_refused_before_anything_is_created(lost, changed, said):
    with pytest.raises(JobError, match=said):
        directory_vm.job(lost, settings(**changed), "boss")


async def test_a_server_with_another_processor_is_refused_before_anything_is_created(lost):
    record = lost.store.get(backups.KIND, "f" * 12)
    record["workload"]["settings"]["arch"] = "arm64"
    host = lost.store.get("host", "linux:pve")
    await lost.write(
        {"op": "put", "kind": "host", "id": "linux:pve", "data": {**host, "tags": ["arch=amd64"]}}
    )
    await lost.write({"op": "put", "kind": backups.KIND, "id": "f" * 12, "data": record})
    with pytest.raises(JobError, match="arm64"):
        directory_vm.job(lost, settings(), "boss")


async def test_newer_data_of_another_version_is_refused_not_tried(lost):
    await a_copy(lost, "e" * 12, directory_backup.WORKLOAD, age=0, image=OLD_IMAGE)
    with pytest.raises(JobError, match="another version"):
        directory_vm.job(lost, settings(), "boss")
    assert directory_vm.job(lost, settings(newer_data=False), "boss")


async def test_the_preview_names_both_times_and_newest_data_is_the_default(lost):
    job = directory_vm.job(lost, settings(), "boss")
    assert [s.action for s in job.steps] == ["directory.vm", "directory.restore"]
    full, data = directory_realm.chosen(lost, "f" * 12, True)
    text = directory_realm.restore_said(lost, "f" * 12, True)
    assert f"{full.created_at:%Y-%m-%d %H:%M}" in text
    assert f"{data.created_at:%Y-%m-%d %H:%M}" in text
    without = directory_realm.restore_said(lost, "f" * 12, False)
    assert "deleted or locked since then are back" in without


class Restoring:
    def __init__(self, ca=PEM, fails=None, holds=True):
        self.asked, self.pulled, self.ca = [], [], ca
        self.fails, self.holds = fails, holds

    def runner_for(self, node):
        outer = self

        class Agent:
            async def run(self, argv, **kw):
                asked = json.loads(kw["input_data"])
                outer.asked.append((node, argv, asked))
                out = {"idmap": ["0:100000:65536"], "ca_pem": outer.ca, "held": outer.holds}
                if outer.fails and asked.get("action") == outer.fails:
                    return Result(argv, 1, "", "it did not work")
                return Result(argv, 0, json.dumps(out), "")

        return Agent()

    async def pull_volume(self, target, volume, source, export, into):
        self.pulled.append((target, volume, source, into))
        return {"manifest": {}, "bytes": 1}


async def restore(rt, monkeypatch, fleet, selected=None):
    selected = [] if selected is None else selected

    async def select(_rt, doc, pem):
        selected.append(doc["fqdn"])

    class Ops:
        async def key(self, _workload):
            return "the-repository-password"

        def storage(self, _record):
            return None

    monkeypatch.setattr(directory_realm, "select", select)
    monkeypatch.setattr(rt.backend, "backup_ops", Ops, raising=False)
    wire(rt, monkeypatch, fleet)
    step = directory_realm.restore_step(VM["fqdn"], "f" * 12, True)
    action = directory_realm.Restore(rt)
    return await action.run(step.params, None), selected


async def test_the_files_are_passed_on_and_the_vm_is_given_no_access(lost, monkeypatch):
    await lost.write(
        {"op": "put", "kind": directory.KIND, "id": "vm",
         "data": {**VM, "network": "10.0.0.20/24", "nameservers": ["10.0.0.1"]}}
    )  # fmt: skip
    fleet = Restoring()
    out, selected = await restore(lost, monkeypatch, fleet)
    assert out["data"] == "d" * 12 and selected == [VM["fqdn"]]
    asked = [(n, argv, a) for n, argv, a in fleet.asked if argv[1] == "directory-serve"]
    assert [a["action"] for _, _, a in asked] == [
        "prepare-restore", "load-image", "start-restored", "restore-data"
    ]  # fmt: skip
    assert all(node == VM["node"] for node, _, _ in asked)
    assert all(node == "node-keep" for node, argv, _ in fleet.asked if argv[1] != "directory-serve")
    image, whole, data = fleet.pulled
    assert image[1].endswith(directory_backup.IMAGE_COPY)
    assert image[3] == {"into": directory_serve.IMAGE_VOLUME, "idmap": []}
    assert whole[1].startswith("backup:directory-realm-full/") and whole[2] == "node-keep"
    assert whole[3] == {"into": directory_serve.VOLUME, "idmap": ["0:100000:65536"]}
    assert data[3] == {"into": directory_serve.BACKUP_VOLUME, "idmap": []}
    sent = json.dumps([a for _, _, a in asked])
    assert "the-repository-password" not in sent
    assert "secrets" not in sent and "password" not in json.dumps([a for _, _, a in asked[:3]])


async def test_another_certificate_authority_is_never_selected(lost, monkeypatch):
    await lost.write(
        {"op": "put", "kind": directory.KIND, "id": "vm",
         "data": {**VM, "network": "10.0.0.20/24", "nameservers": ["10.0.0.1"]}}
    )  # fmt: skip
    other = "-----BEGIN CERTIFICATE-----\nBBBB\n-----END CERTIFICATE-----\n"
    with pytest.raises(JobError, match="another certificate authority"):
        await restore(lost, monkeypatch, Restoring(ca=other))


async def a_new_vm(rt):
    await rt.write(
        {"op": "put", "kind": directory.KIND, "id": "vm",
         "data": {**VM, "network": "10.0.0.20/24", "nameservers": ["10.0.0.1"]}}
    )  # fmt: skip


async def test_data_that_does_not_go_in_leaves_nothing_selected(lost, monkeypatch):
    await a_new_vm(lost)
    selected = []
    with pytest.raises(JobError):
        await restore(lost, monkeypatch, Restoring(fails="restore-data"), selected)
    assert selected == []


async def test_a_holder_without_the_files_is_found_before_the_vm_is_touched(lost, monkeypatch):
    await a_new_vm(lost)
    fleet = Restoring(holds=False)
    with pytest.raises(JobError, match="no longer has"):
        await restore(lost, monkeypatch, fleet)
    assert not [a for _, argv, a in fleet.asked if argv[1] == "directory-serve"]


async def test_the_preview_of_the_new_vm_asks_whether_the_copy_is_still_there(lost, monkeypatch):
    class Ops:
        async def key(self, _workload):
            return "the-repository-password"

    monkeypatch.setattr(lost.backend, "backup_ops", Ops, raising=False)
    wire(lost, monkeypatch, Restoring(holds=False))
    action = directory_vm.MakeVm(lost)
    monkeypatch.setattr(action, "_refusal", lambda _s: None)
    with pytest.raises(JobError, match="no longer has"):
        await action.preview(settings().model_dump(), None)


async def test_copies_on_lost_machines_are_neither_offered_nor_taken(lost):
    await a_copy(lost, "a" * 12, directory_backup.FULL, age=2, node="node-gone")
    assert [c["id"] for c in directory_backup.whole_copies(lost)] == ["f" * 12]
    with pytest.raises(JobError, match="Bring back"):
        directory_vm.job(lost, settings(restore="a" * 12), "boss")


async def test_newer_data_that_lies_only_outside_is_asked_for_first(lost):
    lost.store.put("storage_location", "l1", {"id": "l1", "name": "Far away",
                   "kind": "sftp", "target": {"kind": "sftp", "host": "backup.example",
                   "user": "u", "path": "/b"}, "secrets": {}})  # fmt: skip
    outside = {"l1": {"state": "copied", "at": datetime.now(UTC).isoformat(), "snapshot": "1"}}
    await a_copy(
        lost, "b" * 12, directory_backup.WORKLOAD, age=0, node="node-gone", outside=outside
    )
    with pytest.raises(JobError, match="Far away") as refused:
        directory_vm.job(lost, settings(), "boss")
    assert "What is there" in str(refused.value)
    assert directory_vm.job(lost, settings(newer_data=False), "boss")
    # brought back: the same moment, now held by a node
    await a_copy(lost, "c" * 12, directory_backup.WORKLOAD, age=0, fetched="b" * 12)
    assert directory_realm.chosen(lost, "f" * 12, True)[1].id == "c" * 12


async def test_a_copy_without_its_image_is_refused(lost):
    record = lost.store.get(backups.KIND, "f" * 12)
    record["volumes"] = record["volumes"][:1]
    await lost.write({"op": "put", "kind": backups.KIND, "id": "f" * 12, "data": record})
    with pytest.raises(JobError, match="image"):
        directory_vm.job(lost, settings(), "boss")


async def test_the_page_says_whether_the_last_whole_copy_holds_the_image(rt, monkeypatch):
    assert directory_backup.last_whole(rt) is None
    await run_full(rt, monkeypatch, Whole())
    assert directory_backup.last_whole(rt)["image"] is True


async def test_a_copy_without_its_authority_is_refused_before_anything_is_created(lost):
    record = lost.store.get(backups.KIND, "f" * 12)
    record["workload"]["settings"]["ca_sha256"] = ""
    await lost.write({"op": "put", "kind": backups.KIND, "id": "f" * 12, "data": record})
    with pytest.raises(JobError, match="certificate authority"):
        directory_vm.job(lost, settings(), "boss")


@pytest.mark.parametrize(("restore_of", "kept"), [("f" * 12, True), ("", False)])
async def test_undoing_a_restore_keeps_the_passwords_that_open_the_copy(
    lost, monkeypatch, restore_of, kept
):
    async def server(*_a, **_k):
        return {}

    monkeypatch.setattr(directory_vm, "_on_server", server)
    await directory_vm.MakeVm(lost)._undo(settings(restore=restore_of), {"vmid": 9302})
    assert directory_realm.has_secret(lost, directory_realm.MANAGER_SECRET) is kept


@pytest.mark.parametrize(
    "image",
    [
        "ghcr.io/grethel-labs/directory-freeipa@sha256:" + "b" * 64,
        OLD_IMAGE,
    ],
    ids=["the mirror", "a copy made with the quay name"],
)
def test_a_restore_takes_a_pinned_image_from_either_registry(image):
    req = directory_serve.Request(action="load-image", **SETTINGS, image=image, image_id="c" * 64)
    assert req.checked().image == image


def test_a_restore_takes_no_other_image():
    foreign = "ghcr.io/someone/directory-freeipa@sha256:" + "b" * 64
    req = directory_serve.Request(action="load-image", **SETTINGS, image=foreign, image_id="c" * 64)
    with pytest.raises(ValueError):
        req.checked()


async def test_a_copy_brought_back_stands_in_for_the_record_it_was_made_of(lost):
    """#1327: after the loss of the controller its successor has the same name, so the
    old records seem to be held by it, though their files are gone."""
    await a_copy(lost, "c" * 12, directory_backup.FULL, age=0, fetched="f" * 12)
    await a_copy(lost, "b" * 12, directory_backup.WORKLOAD, age=0, fetched="d" * 12)
    assert [c["id"] for c in directory_backup.whole_copies(lost)] == ["c" * 12]
    full = directory_realm._record(lost, "c" * 12, directory_backup.FULL)
    assert directory_realm.newer_data(lost, full).id == "b" * 12
