"""Removing an application with its data deletes its backups on every machine that holds
one, also on a machine that is away at the time; without that, its backups stay."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from opstend import actions
from opstend.actions import LiveBackend
from opstend.adapters.runner import Result
from opstend.core.models import NodeState
from opstend.secrets import DataKey, Vault
from opstend.workloads import backup_ops, backup_store, backups, transfer
from opstend.workloads.backups import Backup, BackupKind, Format, VolumeCopy
from test_backups import app, cluster

KEPT, BEFORE_UPDATE, FETCHED = "0123456789ab", "1123456789ab", "2123456789ab"
VOLUME = "opstend-notes-db"


class Disk:
    """A machine with OpsTend's backup store on a folder of its own."""

    def __init__(self, log, name, root: Path):
        self.log, self.name, self.root = log, name, root

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        if argv[1:] == ["backup-store"]:
            asked = json.loads(input_data)
            self.log.append(f"{self.name}: store {asked['op']}")
            before = transfer.BACKUP_ROOT
            transfer.BACKUP_ROOT = str(self.root)
            try:
                answer = backup_store.handle(asked)
            except backup_store.StoreError as exc:
                return Result(argv, 1, "", str(exc))
            finally:
                transfer.BACKUP_ROOT = before
            return Result(argv, 0, json.dumps(answer) + "\n", "")
        self.log.append(f"{self.name}: {' '.join(argv[:3])}")
        return Result(argv, 0, "", "")

    def files(self) -> list[str]:
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*"))


def fill(root: Path, *paths: str) -> None:
    for path in paths:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("x")


@pytest.fixture
def fleet(tmp_path):
    """notes ran on a and keeps its backups on b; c kept them before and is away."""
    log: list[str] = []
    store = cluster(
        ("a", "home", NodeState.HEALTHY, False),
        ("b", "home", NodeState.HEALTHY, False),
        ("c", "home", NodeState.DOWN, False),
    )
    w = app()
    store.put("workload", w.id, w)
    disks = {name: Disk(log, name, tmp_path / name) for name in "abc"}
    # Where it ran: what it remembers of the copies it sent, and a copy brought back.
    fill(tmp_path / "a", f".sent/{VOLUME}/{KEPT}.json", f"notes/{FETCHED}/{VOLUME}/table")
    # The keeping host: repository, working copy, a backup unpacked for reading, lock.
    fill(
        tmp_path / "b",
        "notes/.repository/config",
        "notes/.repository/data/00/0011",
        f"notes/.current/{VOLUME}/table",
        "notes/.current.json",
        "notes/.checked",
        "notes/.lock",
        f"notes/{BEFORE_UPDATE}/{VOLUME}/table",
    )
    fill(tmp_path / "c", "notes/.repository/config", f"notes/.current/{VOLUME}/table")
    for disk in disks.values():  # another application, which stays
        fill(disk.root, "wiki/.repository/config", ".sent/opstend-wiki-data/333333333333.json")
    for record_id, node, kind, form in (
        (KEPT, "b", BackupKind.SCHEDULED, Format.RESTIC),
        (BEFORE_UPDATE, "b", BackupKind.BEFORE_UPDATE, Format.RESTIC),
        (FETCHED, "a", BackupKind.FETCHED, Format.TREE),
    ):
        record = Backup(id=record_id, workload_id="notes", name="Notes", kind=kind,
                        state="complete", host_id="linux:a", stored_on=f"linux:{node}",
                        node_id=f"node-{node}", format=form,
                        volumes=[VolumeCopy(volume=VOLUME, name="db")])  # fmt: skip
        store.put("backup", record_id, record)

    async def write(command):
        return store.apply(command)

    backend = LiveBackend(store, {}, {}, {f"linux:{n}": SimpleNamespace(runner=d)
                                         for n, d in disks.items()})  # fmt: skip
    backend.vault, backend.write = Vault(store, DataKey.generate()), write
    return SimpleNamespace(store=store, disks=disks, backend=backend, log=log, w=w)


async def key(fleet):
    return await fleet.backend.backup_ops().key("notes", create=True)


async def test_removing_with_the_data_leaves_nothing_of_its_backups_on_any_machine(fleet):
    await key(fleet)
    done = await fleet.backend.call("workload.remove", {"workload": "notes", "purge": True})
    assert done["backups_deleted"] == 3 and done["machines_later"] == ["node-c"]
    for name in "ab":
        left = fleet.disks[name].files()
        assert not [f for f in left if f.startswith("notes") or VOLUME in f], left
        assert "wiki/.repository/config" in left, "another application keeps its backups"
        assert ".sent/opstend-wiki-data/333333333333.json" in left
    assert fleet.store.list("backup") == [], "no record points to what is gone"
    assert fleet.store.get("secret", backups.key_id("notes")) is None, "nor its password"
    # c was away: it still holds them, and no new backup of this name goes there.
    assert "notes/.repository/config" in fleet.disks["c"].files()
    fleet.store.put("node", "node-c", fleet.store.get("node", "node-c") | {"state": "healthy"})
    fleet.store.put("node", "node-b", fleet.store.get("node", "node-b") | {"state": "down"})
    assert backup_ops.storage_node(fleet.store, fleet.w).id == "node-a"
    # Once it is back, the next round empties it too, and the work is done.
    await fleet.backend.backup_ops().survey(set(), {}, 0.0)
    left = fleet.disks["c"].files()
    assert not [f for f in left if f.startswith("notes")], left
    assert "wiki/.repository/config" in left
    assert fleet.store.list(backup_ops.PURGE) == []
    assert backup_ops.storage_node(fleet.store, fleet.w).id == "node-c"


def kept_machine(fleet, name):
    """Make node `name` the switched-off virtual machine of another application's kept data."""
    other = app().model_dump(mode="json")
    machine = {"kind": "proxmox-vm", "name": f"vm-{name}", "host": f"linux:{name}"}
    other.update(id="other", state="removed", has_data=True, guest=machine,
                 host_id=f"linux:{name}")  # fmt: skip
    fleet.store.put("workload", "other", other)


@pytest.mark.parametrize(("node", "waited"), [("c", []), ("b", ["node-b"])])
async def test_the_switched_off_machine_of_kept_data_is_waited_for_only_with_a_copy(
    fleet, monkeypatch, node, waited
):
    """b keeps backups of notes and is owed their deletion; c's fixture copies are removed
    from the records' point of view: no record names it."""
    monkeypatch.setattr(actions, "PURGE_WAIT_S", 0)
    fleet.store.put("node", "node-c", fleet.store.get("node", "node-c") | {"state": "healthy"})
    kept_machine(fleet, node)
    fleet.store.put(
        "node", f"node-{node}", fleet.store.get("node", f"node-{node}") | {"state": "down"}
    )
    await key(fleet)
    done = await fleet.backend.call("workload.remove", {"workload": "notes", "purge": True})
    assert done["machines_later"] == waited


async def test_a_machine_that_cannot_answer_yet_is_tried_again(fleet, monkeypatch):
    monkeypatch.setattr(actions, "PURGE_WAIT_S", 0)  # the job waits, then says what is left
    fleet.store.put("node", "node-c", fleet.store.get("node", "node-c") | {"state": "healthy"})
    refuse = fleet.disks["c"].run

    async def older(argv, **kw):  # an older version: it does not know the operation
        if argv[1:] == ["backup-store"]:
            return Result(argv, 1, "", "unknown operation")
        return await refuse(argv, **kw)

    fleet.disks["c"].run = older
    done = await fleet.backend.call("workload.remove", {"workload": "notes", "purge": True})
    assert done["machines_later"] == ["node-c"] and done[actions.NOTE]
    await fleet.backend.backup_ops().survey(set(), {}, 0.0)
    assert fleet.store.get(backup_ops.PURGE, "notes")["pending"] == ["node-c"]
    fleet.disks["c"].run = refuse
    await fleet.backend.backup_ops().survey(set(), {}, 0.0)
    assert fleet.store.get(backup_ops.PURGE, "notes") is None
    assert not [f for f in fleet.disks["c"].files() if f.startswith("notes")]
    # A machine that left the fleet meanwhile is not waited for.
    await fleet.backend.backup_ops().purge(fleet.w)
    fleet.store.delete("node", "node-c")
    await fleet.backend.backup_ops().survey(set(), {}, 0.0)
    assert fleet.store.get(backup_ops.PURGE, "notes") is None


async def test_removing_and_keeping_the_data_keeps_every_backup(fleet):
    await key(fleet)
    before = {name: disk.files() for name, disk in fleet.disks.items()}
    await fleet.backend.call("workload.remove", {"workload": "notes", "purge": False})
    assert {name: disk.files() for name, disk in fleet.disks.items()} == before
    assert sorted(b["id"] for b in fleet.store.list("backup")) == [KEPT, BEFORE_UPDATE, FETCHED]
    assert fleet.store.get("secret", backups.key_id("notes")) is not None
    assert not [line for line in fleet.log if "store" in line]
    assert fleet.store.list(backup_ops.PURGE) == []


def test_the_store_purges_only_what_belongs_to_the_application(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "BACKUP_ROOT", str(tmp_path))
    fill(tmp_path, "notes/.lock", ".sent/opstend-notes-db/0123456789ab.json",
         ".sent/opstend-wiki-data/0123456789ab.json")  # fmt: skip
    asked = {"op": "purge", "workload": "notes", "volumes": [VOLUME]}
    assert backup_store.handle(asked) == {"removed": True, "sent": 1}
    assert sorted(p.name for p in tmp_path.iterdir()) == [".sent"]
    assert [p.name for p in (tmp_path / ".sent").iterdir()] == ["opstend-wiki-data"]
    assert backup_store.handle(asked) == {"removed": False, "sent": 0}, "nothing left"
    with pytest.raises(backup_store.StoreError, match="not volumes"):
        backup_store.handle({**asked, "volumes": ["opstend-wiki-data"]})
    with pytest.raises(backup_store.StoreError, match="not an application"):
        backup_store.handle({**asked, "workload": "../x", "volumes": []})
