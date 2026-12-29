"""Backups in a restic repository on the keeping host: each one adds only what changed,
only what changed crosses the network, and every backup restores, also those of 1.0."""

import asyncio
import io
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from opstend.adapters.runner import Result
from opstend.agent import check
from opstend.workloads import backup_store, backups, transfer
from opstend.workloads.backups import Backup, Format
from opstend.workloads.move import Side
from test_backups import BID, Machine, app, at, lab, new_record, operations, puller

OLDER, NEWER = "0123456789ab", "ba9876543210"
VOLUME = "opstend-notes-db"
LONG_AGO = 1_700_000_000 * 10**9


def ref(backup: str) -> str:
    return f"backup:notes/{backup}/{VOLUME}"


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "BACKUP_ROOT", str(tmp_path / "backups"))
    return tmp_path / "backups"


class FakeRestic:
    """Answers like restic on a local repository; keeps each snapshot as a copy."""

    def __init__(self, tmp: Path) -> None:
        self.kept = tmp / "kept"
        self.snapshots: list[dict] = []
        self.calls: list[list[str]] = []

    def __call__(self, argv, env, **_):
        assert argv[:2] == ["restic", "--repo"] and "--no-cache" in argv[:5]
        assert env["RESTIC_PASSWORD"] == "secret", "the password goes in the environment"
        repo, args = Path(argv[2]), argv[4:]
        self.calls.append(args)
        out = ""
        if args[0] == "init":
            repo.mkdir(parents=True)
            (repo / "config").write_text("x")
        elif args[0] == "snapshots":
            wanted = set(args[args.index("--tag") + 1].split(",")) if "--tag" in args else set()
            found = [s for s in self.snapshots if wanted <= set(s["tags"])]
            out = json.dumps(found)
        elif args[0] == "backup":
            path = args[-1]
            sid = uuid.uuid4().hex * 2
            shutil.copytree(path, self.kept / sid, symlinks=True)
            tags = args[args.index("--tag") + 1].split(",")
            self.snapshots.append({"id": sid, "time": str(len(self.snapshots)), "tags": tags,
                                   "paths": [path]})  # fmt: skip
            summary = {"message_type": "summary", "snapshot_id": sid, "data_added": 4321,
                       "total_bytes_processed": 99}  # fmt: skip
            out = json.dumps({"message_type": "status"}) + "\n" + json.dumps(summary)
        elif args[0] == "restore":
            snapshot = next(s for s in self.snapshots if s["id"] == args[1])
            target = Path(args[args.index("--target") + 1]) / snapshot["paths"][0].lstrip("/")
            shutil.copytree(self.kept / snapshot["id"], target, symlinks=True)
        elif args[0] == "forget":
            ids = [a for a in args[1:] if not a.startswith("--")]
            self.snapshots = [s for s in self.snapshots if s["id"] not in ids]
        return subprocess.CompletedProcess(argv, 0, out, "")


def request(op, backup, **more):
    return {"op": op, "workload": "notes", "backup": backup, "password": "secret", **more}


def write_backup(backup: str, content: dict[str, bytes], previous=None, source=None):
    """Both passes of a backup into the working copy, as the agent does them."""
    source = source or Path(transfer.BACKUP_ROOT).parent / "source"
    source.mkdir(exist_ok=True)
    for name, data in content.items():
        (source / name).write_bytes(data)
        # Written long ago: what changes right around a pass is always sent again.
        os.utime(source / name, ns=(LONG_AGO, LONG_AGO))
    for name in os.listdir(source):
        if name not in content:
            os.unlink(source / name)
    first = io.BytesIO()
    manifest = transfer.export(str(source), first, [], previous)
    first.seek(0)
    target = transfer.volume_path(ref(backup), create=True, mirror=True)
    got = transfer.receive(target, first, [], chown=False)
    second = io.BytesIO()
    manifest = transfer.export(str(source), second, [], manifest)
    second.seek(0)
    again = transfer.receive(target, second, [], chown=False)
    transfer.remember_sent(VOLUME, backup, manifest)
    return got["bytes"] + again["bytes"]


def test_the_newest_backup_is_a_working_copy_and_older_ones_are_unpacked(root, tmp_path):
    restic = FakeRestic(tmp_path)
    begun = backup_store.handle(request("begin", OLDER), restic)
    assert begun == {"base": "", "created": True}
    assert restic.calls[0] == ["init"]
    write_backup(OLDER, {"a": b"first"})
    done = backup_store.handle(request("commit", OLDER, volumes=[VOLUME]), restic)
    assert done["added_bytes"] == 4321 and done["checked"]
    backup = next(c for c in restic.calls if c[0] == "backup")
    assert "opstend,app=notes,backup=" + OLDER in backup
    assert backup[-1] == str(root / "notes" / ".current")
    # The newest backup is read where it is: nothing is unpacked.
    assert transfer.backup_source("notes", OLDER) == str(root / "notes" / ".current")
    assert backup_store.handle(request("open", OLDER), restic) == {"restored": False}

    assert backup_store.handle(request("begin", NEWER), restic)["base"] == OLDER
    assert transfer.backup_source("notes", OLDER) is None, "being written: not the old one"
    write_backup(NEWER, {"a": b"second"})
    backup_store.handle(request("commit", NEWER, volumes=[VOLUME]), restic)
    assert any(c[0] == "check" for c in restic.calls[-3:]), "checked after every backup"

    assert backup_store.handle(request("open", OLDER), restic) == {"restored": True}
    older = transfer.volume_path(ref(OLDER))
    assert older == str(root / "notes" / OLDER / VOLUME)
    assert Path(older, "a").read_bytes() == b"first"
    assert Path(transfer.volume_path(ref(NEWER)), "a").read_bytes() == b"second"
    assert backup_store.handle(request("close", OLDER), restic) == {"removed": True}
    assert not (root / "notes" / OLDER).exists()

    restic.snapshots[0]["paths"] = ["/etc"]  # nothing commit makes
    with pytest.raises(backup_store.StoreError, match="unexpected shape"):
        backup_store.handle(request("open", OLDER), restic)
    gone = backup_store.handle(request("delete", OLDER), restic)
    assert gone["forgotten"] == 1 and restic.calls[-1][0] == "forget"
    assert "--prune" in restic.calls[-1]
    assert [s["tags"][-1] for s in restic.snapshots] == [f"backup={NEWER}"]


def test_what_an_interrupted_operation_left_is_removed_by_the_next_backup(root, tmp_path):
    restic = FakeRestic(tmp_path)
    backup_store.handle(request("begin", OLDER), restic)
    write_backup(OLDER, {"a": b"x"})
    backup_store.handle(request("commit", OLDER, volumes=[VOLUME]), restic)
    backup_store.handle(request("begin", NEWER), restic)
    backup_store.handle(request("open", OLDER), restic)  # and the job ends here
    (root / "notes" / ".unpacking-ffffffffffff").mkdir()
    # A cut-off backup gives no base: the next one sends everything.
    assert backup_store.handle(request("begin", "cccccccccccc"), restic)["base"] == ""
    assert not (root / "notes" / OLDER).exists()
    assert not (root / "notes" / ".unpacking-ffffffffffff").exists()


def test_the_store_refuses_what_is_not_a_backup_of_this_application(root, tmp_path):
    restic = FakeRestic(tmp_path)
    for bad in ({"workload": "../x"}, {"backup": "../../etc"}, {"op": "rm"}):
        with pytest.raises((backup_store.StoreError, ValueError)):
            backup_store.handle({**request("begin", OLDER), **bad}, restic)
    with pytest.raises(backup_store.StoreError, match="password"):
        backup_store.handle({**request("begin", OLDER), "password": ""}, restic)
    with pytest.raises(backup_store.StoreError, match="not open"):
        backup_store.handle(request("commit", OLDER, volumes=[VOLUME]), restic)
    with pytest.raises(ValueError, match="not open"):
        transfer.volume_path(ref(OLDER), create=True, mirror=True)
    backup_store.handle(request("begin", OLDER), restic)
    for volumes in (["opstend-other-db"], ["../x"], [], "opstend-notes-db"):
        with pytest.raises(backup_store.StoreError):
            backup_store.handle(request("commit", OLDER, volumes=volumes), restic)
    with pytest.raises(ValueError, match="not open"):
        transfer.volume_path(ref(NEWER), create=True, mirror=True)


def test_a_damaged_repository_fails_the_backup(root, tmp_path):
    restic = FakeRestic(tmp_path)

    def damaged(argv, env, **kw):
        if argv[4] == "check":
            return subprocess.CompletedProcess(argv, 1, "", "pack 1234 is damaged")
        return restic(argv, env, **kw)

    backup_store.handle(request("begin", OLDER), damaged)
    write_backup(OLDER, {"a": b"x"})
    with pytest.raises(backup_store.StoreError, match="damaged"):
        backup_store.handle(request("commit", OLDER, volumes=[VOLUME]), damaged)


def test_the_next_backup_sends_only_what_changed_since_the_working_copy(root, monkeypatch):
    source = root.parent / "source"
    source.mkdir()
    (source / "big").write_bytes(b"b" * 100_000)
    (source / "small").write_bytes(b"1")
    os.utime(source / "big", ns=(1, 1))
    monkeypatch.setattr(transfer, "volume_path", lambda *_a, **_k: str(source))

    def export(options):
        out = io.BytesIO()
        stdin = io.BytesIO(json.dumps(options).encode() + b"\n")
        monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=stdin))
        monkeypatch.setattr("sys.stdout", SimpleNamespace(buffer=out))
        assert transfer.cli_export(VOLUME) == 0
        out.seek(0)
        return out

    full = export({"idmap": [], "keep_as": OLDER})
    assert transfer.sent_manifest(VOLUME, OLDER) is not None
    (source / "small").write_bytes(b"22")
    later = export({"idmap": [], "base": OLDER})
    assert len(later.getvalue()) < 20_000 < len(full.getvalue())
    unknown = export({"idmap": [], "base": NEWER})  # not what this host sent last
    assert len(unknown.getvalue()) > 100_000
    export({"idmap": [], "previous": {"files": {}}, "keep_as": NEWER})
    assert transfer.sent_manifest(VOLUME, OLDER) is None, "only the last one is kept"
    with pytest.raises(ValueError):
        transfer.remember_sent("../x", OLDER, {"files": {}})


# --- the upgrade: backups of version 1.0 ------------------------------------------------


def test_a_backup_of_version_1_0_is_read_as_it_is_beside_the_repository(root, tmp_path):
    plain = root / "notes" / OLDER / VOLUME
    plain.mkdir(parents=True)
    (plain / "a").write_text("from 1.0")
    restic = FakeRestic(tmp_path)
    backup_store.handle(request("begin", NEWER), restic)
    write_backup(NEWER, {"a": b"new"})
    backup_store.handle(request("commit", NEWER, volumes=[VOLUME]), restic)
    assert backup_store.handle(request("open", OLDER), restic) == {"restored": False}
    assert Path(transfer.volume_path(ref(OLDER)), "a").read_text() == "from 1.0"
    assert backup_store.handle(request("close", OLDER), restic) == {"removed": False}
    assert (plain / "a").exists(), "a full copy is never removed for having been read"
    gone = backup_store.handle(request("delete", OLDER), restic)
    assert gone == {"deleted": True, "forgotten": 0} and not plain.exists()


def test_a_record_of_version_1_0_is_a_full_copy_and_reads_without_the_store():
    w = app()
    stored = new_record(w).model_dump(mode="json")
    for field in ("format", "repo_snapshot", "added_bytes"):
        stored.pop(field)
    for copy in stored["volumes"]:
        copy.pop("sent", None)
    record = Backup.model_validate(stored)
    assert record.format == Format.TREE and record.added_bytes is None

    log = []
    keeper = Side("linux:b", "node-b", "10.0.0.2", Machine(log, "b"))

    async def read():
        async with backups.opened(record, keeper, "secret"):
            log.append("read")

    asyncio.run(read())
    assert log == ["read"], "nothing asked of the keeping host"


# --- the leading node ---------------------------------------------------------------------


class Keeper(Machine):
    """The keeping host, with OpsTend's backup store."""

    def __init__(self, log, base="", refuse=False):
        super().__init__(log, "b")
        self.base, self.refuse, self.asked = base, refuse, []

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        if argv[1:] == ["backup-store"]:
            asked = json.loads(input_data)
            assert asked.pop("password") == self.key, "the application's own password"
            self.asked.append(asked)
            self.log.append(f"store {asked['op']} {asked['backup']}")
            if self.refuse:
                return Result(argv, 1, "", "opstend is not allowed through the agent")
            answer = {"base": self.base, "created": not self.base}
            if asked["op"] == "commit":
                answer = {"snapshot": "f" * 64, "added_bytes": 1234}
            return Result(argv, 0, json.dumps(answer) + "\n", "")
        return await super().run(argv, check=check, input_data=input_data, timeout=timeout)


def options_log(log):
    passes = []

    async def pull(target, volume, source, out, into):
        passes.append((dict(out), dict(into)))
        log.append(f"copy {volume} {source}->{target} into {into['into']}")
        files = {".": [0o40755, 0, 0, 0, 0, 0], "a": [0o100644, 5000, 0, 0, 0, 0]}
        return {"manifest": {"files": files}, "bytes": 7 if out.get("base") else 5000}

    return passes, pull


async def test_a_backup_goes_into_the_repository_and_sends_only_what_changed(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    source = Side("linux:a", "node-a", "10.0.0.1", Machine(log, "a"))
    keeper = Keeper(log, base=OLDER)
    keeper.key = "secret"
    storage = Side("linux:b", "node-b", "10.0.0.2", keeper)
    passes, pull = options_log(log)
    w = app()
    record = new_record(w)
    record.id = NEWER
    done = await backups.create(w, record, source, storage, pull, key="secret")
    assert done.format == Format.RESTIC and done.repo_snapshot == "f" * 64
    assert done.added_bytes == 1234 and done.bytes == 5000, "the data's size, and what it added"
    assert done.volumes[0].sent == 5007
    (first, into1), (second, into2) = passes
    assert first.get("base") == OLDER and "previous" not in first
    assert second.get("keep_as") == NEWER and "previous" in second and "base" not in second
    assert into1["mirror"] is True and into2["mirror"] is True
    assert at(log, "store begin") < at(log, "copy opstend-notes-db")
    # The snapshot is stored once the application runs again.
    assert at(log, "podman start notes-db") < at(log, "store commit")
    assert keeper.asked[-1]["volumes"] == [VOLUME]


async def test_a_host_without_the_store_keeps_a_full_copy_as_before(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    source = Side("linux:a", "node-a", "10.0.0.1", Machine(log, "a"))
    keeper = Keeper(log, refuse=True)
    keeper.key = "secret"
    storage = Side("linux:b", "node-b", "10.0.0.2", keeper)
    passes, pull = options_log(log)
    w = app()
    done = await backups.create(w, new_record(w), source, storage, pull, key="secret")
    assert done.format == Format.TREE and done.added_bytes is None
    assert all("mirror" not in into and "base" not in out for out, into in passes)


async def test_an_older_backup_is_unpacked_to_restore_it_and_removed_afterwards(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store, record = lab()
    record.format, record.repo_snapshot = Format.RESTIC, "e" * 64
    store.put("backup", record.id, record)
    source = Side("linux:a", "node-a", "10.0.0.1", Machine(log, "a"))
    keeper = Keeper(log)
    storage = Side("linux:b", "node-b", "10.0.0.2", keeper)
    ops = operations(log, store, source, storage, puller(log))
    keeper.key = await ops.key("notes", create=True)
    assert store.get("secret", backups.key_id("notes"))["owner"] == "backups"
    assert "sealed" in store.get("secret", backups.key_id("notes")), "inside, never OpenBao"
    await ops.restore(record.id)
    reading = at(log, f"copy backup:notes/{BID}/opstend-notes-db node-b->node-a")
    assert at(log, f"store open {BID}") < reading < at(log, f"store close {BID}")
    await ops.delete(record.id)
    assert log[-1] == f"store delete {BID}"


def test_the_agent_runs_the_backup_store_and_nothing_more_of_restic():
    check(["/opt/opstend/current/bin/opstend", "backup-store"])
    check(["opstend", "backup-store"])
    for argv in (
        ["opstend", "backup-store", "--password", "x"],
        ["opstend", "backup-store", "begin"],
        ["restic", "-r", "/var/lib/opstend-backups/notes/.repository", "init"],
        ["restic", "-r", "/var/lib/opstend-backups/notes/.repository", "restore", "latest",
         "--target", "/"],
        ["restic", "-r", "/var/lib/opstend-backups/notes/.repository", "forget", "--prune",
         "--keep-last", "1"],
        ["restic", "--repo=/var/lib/../lib/opstend-backups/notes/.repository", "snapshots"],
        ["restic", "-r", "/var/lib/opstend-backups/notes/.repository", "backup",
         "/var/lib/containers/storage/volumes/opstend-notes-db/_data"],
        ["restic", "-r", "/var/lib/opstend-backups/notes/.repository", "dump", "latest", "/"],
    ):  # fmt: skip
        with pytest.raises(PermissionError):
            check(argv)
    # Backups of guests to a repository of their own stay as they were.
    check(["restic", "-r", "/srv/backup", "snapshots", "--json"])


# --- with a real restic -------------------------------------------------------------------


@pytest.mark.restic
def test_two_backups_of_the_same_data_take_little_more_than_one(root, monkeypatch, capsys):
    """CI sets RESTIC: the binary, from the oldest and the newest release hosts get."""
    binary = os.environ.get("RESTIC") or shutil.which("restic")
    if not binary:
        pytest.skip("restic is not here; CI runs it")
    folder = root.parent / "bin"
    folder.mkdir()
    (folder / "restic").symlink_to(binary)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(root.parent))
    data = {"table": os.urandom(8_000_000), "log": b"line 1\n", "settings": b"a=1\n"}
    source = root.parent / "source"

    def store(op, backup, **more):
        return backup_store.handle(request(op, backup, **more))

    assert store("begin", OLDER)["base"] == ""
    sent_first = write_backup(OLDER, data, source=source)
    first = store("commit", OLDER, volumes=[VOLUME])
    os.mkfifo(source / "pipe")  # made by the application; stays a pipe
    os.symlink("settings", source / "link")
    changed = {**data, "log": b"line 1\nline 2\n", "pipe": None, "link": None}
    base = store("begin", NEWER)["base"]
    assert base == OLDER
    previous = transfer.sent_manifest(VOLUME, base)
    content = {k: v for k, v in changed.items() if v is not None}
    for name, value in content.items():
        if (source / name).read_bytes() != value:
            (source / name).write_bytes(value)
    second_in = io.BytesIO()
    manifest = transfer.export(str(source), second_in, [], previous)
    second_in.seek(0)
    mirror = transfer.volume_path(ref(NEWER), create=True, mirror=True)
    sent_second = transfer.receive(mirror, second_in, [], chown=False)["bytes"]
    last = io.BytesIO()
    manifest = transfer.export(str(source), last, [], manifest)
    last.seek(0)
    sent_second += transfer.receive(mirror, last, [], chown=False)["bytes"]
    # Recorded here: only the newer one (the older one's record moved, say).
    second = store("commit", NEWER, volumes=[VOLUME], known=[NEWER])
    assert [(o["backup"], o["snapshot"], o["folder"]) for o in second["orphans"]] == [
        (OLDER, True, False)
    ], "restic's own answer names the backup no record knows"
    size = transfer.data_size(manifest)
    with capsys.disabled():
        print(
            f"\nrestic {subprocess.run([binary, 'version'], capture_output=True, text=True).stdout.strip()}"
            f"\ndata {size} bytes; first backup sent {sent_first}, added {first['added_bytes']};"
            f" second sent {sent_second}, added {second['added_bytes']}"
        )
    assert sent_first >= 8_000_000 and first["added_bytes"] > 4_000_000
    assert sent_second < 1000, "only the changed file crossed the network"
    assert second["added_bytes"] < 100_000, "the second backup added only what changed"

    # The older backup comes back exactly as it was, unpacked beside the working copy.
    assert store("open", OLDER) == {"restored": True}
    older = Path(transfer.volume_path(ref(OLDER)))
    assert {p.name: p.read_bytes() for p in older.iterdir()} == data
    store("close", OLDER)
    assert not older.exists()
    newer = Path(transfer.volume_path(ref(NEWER)))
    assert (newer / "pipe").is_fifo() and os.readlink(newer / "link") == "settings"
    assert (newer / "log").read_bytes() == b"line 1\nline 2\n"

    # Deleting the older one forgets its snapshot; the newer one still restores.
    assert store("delete", OLDER)["forgotten"] == 1
    store("begin", "cccccccccccc")  # the working copy no longer holds the newer one
    assert store("open", NEWER) == {"restored": True}
    again = Path(transfer.volume_path(ref(NEWER)))
    assert (again / "log").read_bytes() == b"line 1\nline 2\n" and (again / "pipe").is_fifo()
    assert (again / "table").read_bytes() == data["table"]
    store("close", NEWER)

    # Asked later, with no record on this machine (the application moved away): restic
    # names what is left, and once it is gone, the unused working copy goes too.
    def survey():
        return backup_store.handle({**request("survey", ""), "known": []})

    assert [o["backup"] for o in survey()["orphans"]] == [NEWER]
    assert store("delete", NEWER)["forgotten"] == 1
    assert survey() == {"orphans": [], "cleared": False, "aside": []}, "a backup is being written"
    backup_store._set_state(root / "notes", "cccccccccccc", "complete")  # it ended, say
    assert survey() == {"orphans": [], "cleared": True, "aside": []}
    assert not (root / "notes" / transfer.REPOSITORY).exists()
    assert not (root / "notes" / transfer.MIRROR).exists()


# --- copies brought back, and backups no record names --------------------------------------


def test_the_keeping_host_says_which_backups_no_record_names(root, tmp_path):
    restic = FakeRestic(tmp_path)
    for backup in (OLDER, NEWER):
        backup_store.handle(request("begin", backup), restic)
        write_backup(backup, {"a": backup.encode()})
        backup_store.handle(request("commit", backup, volumes=[VOLUME]), restic)
    full_copy = root / "notes" / "cccccccccccc" / VOLUME  # a full copy of version 1.0
    full_copy.mkdir(parents=True)
    backup_store.handle(request("open", OLDER), restic)  # unpacked for reading: not one
    third = "dddddddddddd"
    backup_store.handle(request("begin", third), restic)
    write_backup(third, {"a": b"3"})
    done = backup_store.handle(request("commit", third, volumes=[VOLUME], known=[NEWER]), restic)
    found = {o["backup"]: (o["snapshot"], o["folder"]) for o in done["orphans"]}
    assert found == {OLDER: (True, False), "cccccccccccc": (False, True)}
    assert all(o["time"] for o in done["orphans"])
    assert len(restic.snapshots) == 3, "nothing is removed here: the leading node decides"
    without = backup_store.handle(request("begin", "eeeeeeeeeeee"), restic)
    assert without["base"] == third
    write_backup("eeeeeeeeeeee", {"a": b"4"})
    answer = backup_store.handle(request("commit", "eeeeeeeeeeee", volumes=[VOLUME]), restic)
    assert answer["orphans"] == [], "an older leading node does not ask"
    with pytest.raises(backup_store.StoreError, match="not backups"):
        backup_store.handle({**request("commit", "eeeeeeeeeeee", volumes=[VOLUME]),
                             "known": ["../x"]}, restic)  # fmt: skip


def test_a_machine_says_what_it_keeps_also_when_no_backup_is_made_there(root, tmp_path):
    restic = FakeRestic(tmp_path)
    for backup in (OLDER, NEWER):
        backup_store.handle(request("begin", backup), restic)
        write_backup(backup, {"a": backup.encode()})
        backup_store.handle(request("commit", backup, volumes=[VOLUME]), restic)
    (root / "notes" / "cccccccccccc" / VOLUME).mkdir(parents=True)  # a full copy of 1.0

    def survey(known, keyed=True):
        asked = {"op": "survey", "workload": "notes", "known": known}
        asked["password"] = request("survey", "")["password"] if keyed else ""
        return backup_store.handle(asked, restic)

    answer = survey([NEWER])
    found = {o["backup"]: (o["snapshot"], o["folder"]) for o in answer["orphans"]}
    assert found == {OLDER: (True, False), "cccccccccccc": (False, True)}
    assert answer["cleared"] is False and len(restic.snapshots) == 2, "nothing removed here"
    # Without the password (an application with backups of 1.0 only): folders only.
    assert [o["backup"] for o in survey([], keyed=False)["orphans"]] == ["cccccccccccc"]
    # Nothing of the application on this machine: nothing is made either.
    other = {"op": "survey", "workload": "other", "password": "secret", "known": []}
    assert backup_store.handle(other, restic) == {"orphans": [], "cleared": False}
    assert not (root / "other").exists()
    with pytest.raises(backup_store.StoreError, match="not an application"):
        backup_store.handle({**other, "workload": "../x"}, restic)
    with pytest.raises(backup_store.StoreError, match="not backups"):
        survey(["../x"])
    # Once the leftovers are gone, the unused working copy and the empty repository go too.
    backup_store.handle(request("delete", OLDER), restic)
    backup_store.handle(request("delete", NEWER), restic)
    shutil.rmtree(root / "notes" / "cccccccccccc")
    assert (root / "notes" / transfer.MIRROR / VOLUME).is_dir()
    assert survey([]) == {"orphans": [], "cleared": True, "aside": []}
    left = sorted(p.name for p in (root / "notes").iterdir())
    assert left == [backup_store.LOCK], left


def test_a_backup_being_written_is_never_cleared(root, tmp_path):
    restic = FakeRestic(tmp_path)
    backup_store.handle(request("begin", OLDER), restic)
    write_backup(OLDER, {"a": b"1"})
    asked = {"op": "survey", "workload": "notes", "password": "secret", "known": []}
    assert backup_store.handle(asked, restic)["cleared"] is False
    assert (root / "notes" / transfer.MIRROR / VOLUME / "a").read_bytes() == b"1"
    backup_store.handle(request("commit", OLDER, volumes=[VOLUME]), restic)


class Keeping(Keeper):
    """A keeping host that also reaches the storage outside and holds unrecorded data."""

    def __init__(self, log, orphans=(), stored_as=True):
        super().__init__(log)
        self.orphans, self.stored_as, self.fetched = list(orphans), stored_as, []

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        if argv[1:] == ["offsite"]:
            asked = json.loads(input_data)
            self.fetched.append(asked)
            record = json.loads(self.travelling)
            answer = {"snapshot": "ab12" * 16, "workload": "notes", "backup": BID,
                      "record": record}  # fmt: skip
            if self.stored_as:
                answer["stored_as"] = asked["as"]
            return Result(argv, 0, json.dumps(answer) + "\n", "")
        if argv[1:] == ["backup-store"] and json.loads(input_data)["op"] == "commit":
            result = await super().run(argv, input_data=input_data)
            answer = json.loads(result.stdout) | {"orphans": self.orphans}
            return Result(argv, 0, json.dumps(answer) + "\n", "")
        return await super().run(argv, check=check, input_data=input_data, timeout=timeout)


def first(store):
    from opstend.workloads import locations

    return locations.targets(store)[0][0].id


async def keeping_lab(log, **keeping):
    from opstend.workloads import locations, outside

    store, record = lab()
    record.format, record.repo_snapshot = Format.RESTIC, "e" * 64
    store.put("backup", record.id, record)
    source = Side("linux:a", "node-a", "10.0.0.1", Machine(log, "a"))
    keeper = Keeping(log, **keeping)
    keeper.travelling = record.model_dump_json(exclude={"sandbox", "outside"})
    storage = Side("linux:b", "node-b", "10.0.0.2", keeper)
    ops = operations(log, store, source, storage, puller(log))
    keeper.key = await ops.key("notes", create=True)
    target = {"kind": "sftp", "host": "backup.example", "user": "u", "path": "/b"}
    store.set_meta(outside.META, json.dumps({"target": target, "secrets": {}, "keep": {}}))
    for op in locations.migration(store):  # the single storage became the first location
        store.apply(op)
    return store, record, ops, keeper


async def test_a_copy_brought_back_is_a_backup_of_its_own_beside_the_original():
    log = []
    store, record, ops, keeper = await keeping_lab(log)
    before = store.get("backup", record.id)
    done = await ops.fetch_outside("notes", "ab12ab12", "node-b", first(store))
    assert done["backup"] != record.id
    assert store.get("backup", record.id) == before, "the original keeps its record"
    fetched = store.get("backup", done["backup"])
    assert fetched["kind"] == "fetched" and fetched["fetched_from"] == record.id
    assert fetched["format"] == "tree" and fetched["repo_snapshot"] == ""
    assert fetched["node_id"] == "node-b" and fetched["state"] == "complete"
    assert fetched["created_at"] == before["created_at"], "the time of its data"
    assert keeper.fetched[-1]["as"] == done["backup"], "unpacked into a folder of its own"


async def test_a_copy_of_a_backup_that_is_gone_is_brought_back_from_what_travelled():
    log = []
    store, record, ops, _keeper = await keeping_lab(log)
    store.delete("backup", record.id)  # thinned out since
    done = await ops.fetch_outside("notes", "ab12ab12", "node-b", first(store))
    fetched = store.get("backup", done["backup"])
    assert fetched["kind"] == "fetched" and fetched["fetched_from"] == record.id
    assert fetched["workload"]["services"][1]["image"] == "ghcr.io/acme/notes:2.0"
    assert store.get("backup", record.id) is None


async def test_an_older_machine_never_takes_over_a_record_when_bringing_a_copy_back():
    log = []
    store, record, ops, _keeper = await keeping_lab(log, stored_as=False)
    before = store.get("backup", record.id)
    with pytest.raises(RuntimeError, match="still kept in the fleet"):
        await ops.fetch_outside("notes", "ab12ab12", "node-b", first(store))
    assert store.get("backup", record.id) == before
    assert len(store.list("backup")) == 1


async def test_leftovers_go_and_data_without_any_record_is_shown(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    moved, lost = "ffffffffffff", "aaaaaaaaaaaa"
    orphans = [
        {"backup": moved, "snapshot": True, "folder": False, "time": "2026-12-01T03:00:00Z"},
        {"backup": lost, "snapshot": False, "folder": True,
         "time": "2026-11-20T03:00:00.123456789+01:00"},
    ]  # fmt: skip
    store, record, ops, keeper = await keeping_lab(log, orphans=orphans)
    # A copy brought back from outside by version 1.0 took over the record of `moved`.
    elsewhere = record.model_copy(update={"id": moved, "node_id": "node-a", "stored_on": "linux:a"})
    store.put("backup", moved, elsewhere)
    made = await ops.backup("notes", "manual")
    commit = next(a for a in keeper.asked if a["op"] == "commit")
    assert commit["known"] == sorted({record.id, made.id}), "what is recorded on that machine"
    assert f"store delete {moved}" in log, "the leftover is removed where it lies"
    assert store.get("backup", moved)["node_id"] == "node-a", "its record stays as it is"
    found = Backup.model_validate(store.get("backup", lost))
    assert found.kind == "found" and found.state == "found" and found.format == "tree"
    assert found.node_id == "node-b" and found.created_at.day == 20
    assert f"store delete {lost}" not in log, "kept until a person deletes it"
    assert lost not in [b.id for b in backups.expired(ops.records("notes"), 0)]
    await ops.delete(lost)
    assert log[-1] == f"store delete {lost}" and store.get("backup", lost) is None


class Holding(Machine):
    """A machine that holds backups of the application besides those recorded there."""

    def __init__(self, log, name, orphans=()):
        super().__init__(log, name)
        self.orphans, self.key, self.asked, self.refuse = list(orphans), "", [], False

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        if argv[1:] == ["backup-store"]:
            asked = json.loads(input_data)
            assert asked.pop("password") == self.key
            self.asked.append(asked)
            self.log.append(f"{self.name}: store {asked['op']} {asked.get('backup', '')}".strip())
            if self.refuse:  # away, or an older version that does not know the question
                return Result(argv, 1, "", "unknown operation")
            if asked["op"] == "delete":
                self.orphans = [o for o in self.orphans if o["backup"] != asked["backup"]]
                return Result(argv, 0, json.dumps({"deleted": True}) + "\n", "")
            left = [o for o in self.orphans if o["backup"] not in asked["known"]]
            answer = {"orphans": left, "cleared": False}
            return Result(argv, 0, json.dumps(answer) + "\n", "")
        return await super().run(argv, check=check, input_data=input_data, timeout=timeout)


async def test_a_leftover_on_a_machine_the_application_left_is_found_without_a_new_backup():
    log = []
    moved, lost = "ffffffffffff", "aaaaaaaaaaaa"
    store, record = lab()  # its backups are kept on b now
    record.format, record.repo_snapshot = Format.RESTIC, "e" * 64
    store.put("backup", record.id, record)
    # a kept its backups before. A copy brought back by an earlier version took over the
    # record of `moved`, so its snapshot on a has no record there; `lost` has none at all.
    elsewhere = record.model_copy(update={"id": moved, "format": Format.TREE})
    store.put("backup", moved, elsewhere)
    old = Holding(log, "a", orphans=[
        {"backup": moved, "snapshot": True, "folder": False, "time": "2026-12-01T03:00:00Z"},
        {"backup": lost, "snapshot": True, "folder": False, "time": "2026-11-20T03:00:00Z"},
    ])  # fmt: skip
    keeping = Holding(log, "b")
    ops = operations(log, store, Side("linux:a", "node-a", "10.0.0.1", old),
                     Side("linux:b", "node-b", "10.0.0.2", keeping), puller(log))  # fmt: skip
    old.key = keeping.key = await ops.key("notes", create=True)
    surveyed: dict = {}
    await ops.survey(set(), surveyed, 1000.0)
    assert "a: store delete ffffffffffff" in log, "the leftover is removed where it lies"
    assert store.get("backup", moved)["node_id"] == "node-b", "its record stays as it is"
    found = Backup.model_validate(store.get("backup", lost))
    assert found.state == "found" and found.node_id == "node-a" and found.format == "restic"
    assert next(a for a in keeping.asked if a["op"] == "survey")["known"] == [BID, moved]
    assert "a: store delete aaaaaaaaaaaa" not in log, "kept until a person deletes it"
    # Once a day per machine; the next round within a day asks nobody.
    asked = len(old.asked) + len(keeping.asked)
    await ops.survey(set(), surveyed, 1000.0 + 3600)
    assert len(old.asked) + len(keeping.asked) == asked
    # A machine that could not answer is asked again in the next round.
    old.refuse, retry = True, {}
    await ops.survey(set(), retry, 0.0)
    assert ("notes", "node-a") not in retry and ("notes", "node-b") in retry
    old.refuse, before = False, len(old.asked)
    await ops.survey(set(), retry, 60.0)
    assert len(old.asked) == before + 1 and retry[("notes", "node-a")] == 60.0


async def test_an_application_a_job_works_on_waits_for_the_next_round():
    log = []
    store, _record = lab()
    old = Holding(log, "a", orphans=[{"backup": "ffffffffffff", "snapshot": True,
                                      "folder": False, "time": ""}])  # fmt: skip
    ops = operations(log, store, Side("linux:a", "node-a", "10.0.0.1", old),
                     Side("linux:b", "node-b", "10.0.0.2", Holding(log, "b")), puller(log))  # fmt: skip
    surveyed: dict = {}
    await ops.survey({"workload/notes"}, surveyed, 0.0)
    assert old.asked == [] and surveyed == {}
    await ops.survey(set(), surveyed, 0.0)
    assert old.asked and surveyed[("notes", "node-a")] == 0.0
    found = store.get("backup", "ffffffffffff")
    assert found["state"] == "found", "a time restic did not give is now"


def test_the_rule_removes_nothing_from_a_damaged_repository_a_person_still_may(root, tmp_path):
    restic = FakeRestic(tmp_path)
    broken = [False]

    def run(argv, env, **kw):
        if argv[4] == "check" and broken[0]:
            return subprocess.CompletedProcess(argv, 1, "", "Fatal: repository contains errors")
        return restic(argv, env, **kw)

    backup_store.handle(request("begin", OLDER), run)
    write_backup(OLDER, {"a": b"x"})
    backup_store.handle(request("commit", OLDER, volumes=[VOLUME]), run)
    broken[0] = True
    answer = backup_store.handle(request("delete", OLDER, rule=True), run)
    assert answer["held"]["kind"] == "damaged" and answer["forgotten"] == 0
    assert len(restic.snapshots) == 1
    answer = backup_store.handle(request("delete", OLDER), run)
    assert answer["forgotten"] == 1 and "held" not in answer and not restic.snapshots
