"""Part 8c: nightly backups of the Directory OpsTend runs in its own VM, made while it
runs and kept with restic on another node, the newest seven."""

import asyncio
import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from opstend import directory, directory_backup, directory_serve
from opstend.adapters.runner import Result
from opstend.config import Config
from opstend.core.jobs import Job, JobState
from opstend.runtime import Runtime

VM = {"server": "node-pve", "vmid": 9301, "node": "node-ipa01", "host": "linux:ipa01",
      "fqdn": "ipa01.ipa.home.arpa", "address": "10.0.0.20"}  # fmt: skip
NAME = "ipa-data-2026-12-13-02-00-00"


# --- on the VM -------------------------------------------------------------------------


@pytest.fixture
def vm(tmp_path, monkeypatch):
    monkeypatch.setattr(directory_serve, "INSTALLED", tmp_path / "installed")
    (tmp_path / "installed").write_text("{}\n")
    data = tmp_path / "data"
    made = data / "var/lib/ipa/backup" / NAME
    made.mkdir(parents=True)
    (made / "header").write_text("[ipa]\n")
    (made / "ipa-data.tar").write_bytes(b"x" * 1000)
    keep = tmp_path / "keep"
    keep.mkdir()
    (keep / "ipa-data").mkdir()
    (keep / "ipa-data" / "old.tar").write_bytes(b"old")
    return data, keep


class VmHost:
    def __init__(self, data, keep, said=f"Backed up to /var/lib/ipa/backup/{NAME}\n", code=0):
        self.data, self.keep, self.said, self.code = data, keep, said, code
        self.calls: list[list[str]] = []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        out, rc = "", 0
        if argv[:3] == ["podman", "exec", directory_serve.NAME] and argv[3] == "ipa-backup":
            out, rc = self.said, self.code
        elif argv[:3] == ["podman", "volume", "create"]:
            if "--ignore" in argv:  # Podman 4.3, the one of Debian 12
                return subprocess.CompletedProcess(argv, 125, "", "Error: unknown flag: --ignore")
            said = f"Error: volume with name {argv[-1]} already exists: volume already exists"
            return subprocess.CompletedProcess(argv, 125, "", said)  # from last night
        elif argv[:3] == ["podman", "volume", "inspect"]:
            out = str(self.data if argv[3] == directory_serve.VOLUME else self.keep) + "\n"
        return subprocess.CompletedProcess(argv, rc, out, "")


def test_the_vm_backs_up_while_running_and_keeps_only_the_newest(vm):
    data, keep = vm
    host = VmHost(data, keep)
    out = directory_serve.handle(directory_serve.Request(action="backup"), host)
    assert out == {"backup": NAME, "bytes": 1006, "volume": directory_serve.BACKUP_VOLUME}
    assert ["podman", "exec", "directory-ipa", "ipa-backup", "--data", "--online"] in host.calls
    assert sorted(p.name for p in (keep / "ipa-data").iterdir()) == ["header", "ipa-data.tar"]
    assert json.loads((keep / "backup.json").read_text())["name"] == NAME
    assert (keep / "ipa-data" / "ipa-data.tar").stat().st_mode & 0o077 == 0
    assert host.calls[-1] == ["podman", "exec", "directory-ipa", "rm", "-rf",
                              f"/var/lib/ipa/backup/{NAME}"]  # fmt: skip


@pytest.mark.parametrize(
    ("said", "code"),
    [
        ("Backed up to /var/lib/ipa/backup/../../../etc\n", 0),
        ("", 1),
        (f"Backed up to /var/lib/ipa/backup/{NAME}\n", 1),
    ],
)
def test_a_failed_or_strange_ipa_backup_changes_nothing(vm, said, code):
    data, keep = vm
    with pytest.raises(RuntimeError, match="ipa-backup failed"):
        directory_serve.handle(
            directory_serve.Request(action="backup"), VmHost(data, keep, said, code)
        )
    assert (keep / "ipa-data" / "old.tar").exists()


def test_no_backup_before_the_directory_is_installed(vm, tmp_path):
    (tmp_path / "installed").unlink()
    with pytest.raises(RuntimeError, match="not installed"):
        directory_serve.handle(directory_serve.Request(action="backup"), VmHost(*vm))


# --- the job ---------------------------------------------------------------------------


@pytest.fixture
async def rt(tmp_path):
    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    for name, platform in (("ipa01", "linux"), ("keep", "linux"), ("pve", "linux")):
        await rt.write({"op": "put", "kind": "host", "id": f"linux:{name}",
                        "data": {"id": f"linux:{name}", "platform": platform}})  # fmt: skip
        await rt.write({"op": "put", "kind": "node", "id": f"node-{name}",
                        "data": {"id": f"node-{name}", "name": name, "state": "healthy",
                                 "address": "10.0.0.9:8443", "host_id": f"linux:{name}"}})  # fmt: skip
    await rt.write({"op": "put", "kind": directory.KIND, "id": "vm", "data": VM})
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": {"mode": "directory", "managed": {"vm": 9301}}})  # fmt: skip
    yield rt
    await rt.stop()


class Fleet:
    """The VM's agent and the keeping node's backup store."""

    def __init__(self, fail_pull=False):
        self.store: list[tuple[str, dict]] = []
        self.pulled: list[tuple] = []
        self.fail_pull = fail_pull

    def runner_for(self, node):
        fleet = self

        class Agent:
            async def run(self, argv, **kw):
                asked = json.loads(kw["input_data"])
                if argv[1] == "directory-serve":
                    assert node == "node-ipa01" and asked == {"action": "backup"}
                    out = {"backup": NAME, "bytes": 1006, "volume": directory_serve.BACKUP_VOLUME}
                    return Result(argv, 0, json.dumps(out), "")
                assert argv[1] == "backup-store"
                fleet.store.append((node, asked))
                out = {"snapshot": "abc123"} if asked["op"] == "commit" else {}
                return Result(argv, 0, json.dumps(out), "")

        return Agent()

    async def pull_volume(self, target, volume, source, export, into):
        self.pulled.append((target, volume, source, export, into))
        if self.fail_pull:
            raise RuntimeError("the stream broke")
        return {"manifest": {}, "bytes": 1006}


def wire(rt, monkeypatch, fleet):
    monkeypatch.setattr(rt, "runner_for", fleet.runner_for)
    monkeypatch.setattr(rt, "pull_volume", fleet.pull_volume)


async def run_job(rt):
    job = await rt.engine.preview(Job(title="t", category="system", target=directory_backup.TARGET,
                                      steps=[directory_backup.step(VM)], requested_by="opstend"))  # fmt: skip
    await rt.engine.approve(job.id, "opstend", job.fingerprint)
    await rt.dispatch()
    async with asyncio.timeout(5):
        while rt.engine.get(job.id).state not in (JobState.SUCCEEDED, JobState.FAILED,
                                                   JobState.ROLLED_BACK):  # fmt: skip
            await asyncio.sleep(0.01)
    return rt.engine.get(job.id)


async def test_a_backup_goes_into_restic_on_another_node(rt, monkeypatch):
    fleet = Fleet()
    wire(rt, monkeypatch, fleet)
    done = await run_job(rt)
    assert done.state == JobState.SUCCEEDED, done.steps[0].error
    [kept] = directory_backup.records(rt)
    assert kept["node"] == "node-keep" and kept["snapshot"] == "abc123" and kept["bytes"] == 1006
    target, volume, source, export, into = fleet.pulled[0]
    assert export == {"idmap": []}  # the files keep root as owner
    assert (target, volume, source) == ("node-keep", directory_serve.BACKUP_VOLUME, "node-ipa01")
    assert into == {"into": f"backup:directory-realm/{kept['id']}/{directory_serve.BACKUP_VOLUME}",
                    "idmap": [], "mirror": True}  # fmt: skip
    assert [a["op"] for _, a in fleet.store] == ["begin", "commit"]
    key = fleet.store[0][1]["password"]
    assert key and key not in json.dumps(rt.store.list(directory.KIND) + rt.store.list("job"))


async def test_a_failed_copy_leaves_no_half_backup(rt, monkeypatch):
    fleet = Fleet(fail_pull=True)
    wire(rt, monkeypatch, fleet)
    done = await run_job(rt)
    assert done.state != JobState.SUCCEEDED
    assert [a["op"] for _, a in fleet.store] == ["begin", "delete"]
    assert directory_backup.records(rt) == []


async def test_the_newest_seven_are_kept(rt, monkeypatch):
    old = [{"id": f"{n:016x}", "node": "node-keep", "name": "x", "bytes": 1, "snapshot": "s",
            "created_at": (datetime(2026, 12, 1, tzinfo=UTC) + timedelta(days=n)).isoformat()}
           for n in range(7)]  # fmt: skip
    await rt.write({"op": "put", "kind": directory.KIND, "id": "backups", "data": {"backups": old}})
    fleet = Fleet()
    wire(rt, monkeypatch, fleet)
    await run_job(rt)
    left = directory_backup.records(rt)
    assert len(left) == 7 and old[0]["id"] not in {r["id"] for r in left}
    assert ("node-keep", "delete") in {(n, a["op"]) for n, a in fleet.store}
    assert next(a for _, a in fleet.store if a["op"] == "delete")["backup"] == old[0]["id"]


async def test_an_application_of_that_name_is_never_overwritten(rt, monkeypatch):
    wire(rt, monkeypatch, Fleet())
    await rt.write({"op": "put", "kind": "workload", "id": "directory-realm",
                    "data": {"id": "directory-realm"}})  # fmt: skip
    done = await run_job(rt)
    assert "directory-realm" in (done.steps[0].error or "")


async def test_proposed_at_night_and_at_once_without_any(rt):
    rt.governor.policy.window.timezone = "UTC"
    day = datetime(2026, 12, 13, 14, 0, tzinfo=UTC)
    night = datetime(2026, 12, 14, 2, 0, tzinfo=UTC)
    assert directory_backup.wanted(rt, day)[0]["reason"] == "no backup yet"
    made = {"id": "a" * 16, "node": "node-keep", "name": "x", "bytes": 1, "snapshot": "s",
            "created_at": (day - timedelta(hours=1)).isoformat()}  # fmt: skip
    await rt.write(
        {"op": "put", "kind": directory.KIND, "id": "backups", "data": {"backups": [made]}}
    )
    assert directory_backup.wanted(rt, day) == []
    assert directory_backup.wanted(rt, night) == []  # 13 hours later: too soon
    assert directory_backup.wanted(rt, night + timedelta(days=1))[0]["ask"] is False
    assert directory_backup.wanted(rt, night + timedelta(days=1, hours=10)) == []  # day again
    assert directory_backup.wanted(rt, day + timedelta(days=3))  # overdue: any hour


async def test_nothing_is_proposed_for_a_directory_opstend_does_not_run(rt):
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": {"mode": "own"}})  # fmt: skip
    assert directory_backup.wanted(rt) == []
