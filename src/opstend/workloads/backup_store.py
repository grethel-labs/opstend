"""Backups kept on this machine, stored with restic so that each one adds only what changed.

This half runs as root on the node that keeps an application's backups (`opstend
backup-store`, through the agent). Every application has, in its backup folder:

- a restic repository (`.repository`), encrypted with a password that OpsTend keeps
  sealed in its own store and sends with each request: this machine never stores it;
- a working copy (`.current`) that the two passes of a backup write into, as before, and
  that the repository then takes a snapshot of. It holds the newest backup as plain
  files, so that the next backup only needs to send what changed, and so that the newest
  backup is restored and tested without unpacking it.

A backup that is not in the working copy any more is unpacked into its own folder while
it is read (`open`) and removed again afterwards (`close`). Backups of version 1.0 and
copies brought back from outside are such folders already and are read as they are.

A request arrives as JSON on standard input, the password included, so that it never
appears on a command line; the answer is JSON on standard output. Operations on one
application wait for each other (a file lock), and restic locks its repository too.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from opstend.workloads import offsite, transfer

OPERATIONS = ("begin", "commit", "open", "close", "delete", "survey", "purge", "space")
LOCK = ".lock"
CHECKED = ".checked"  # when `restic check` last found the repository sound
RESTORED = ".opstend-restored"  # in a backup's folder: unpacked from the repository
UNPACKING = ".unpacking-"  # a backup being unpacked, before it gets its name
CHECK_EVERY = 7 * 86400
# restic's exit code when it could not read some files: the snapshot is incomplete.
INCOMPLETE = 3


class StoreError(RuntimeError):
    pass


class Local(offsite.Restic):
    """restic on a repository in a folder of this machine. Only one operation works on an
    application's backups at a time (`locked`), so nothing waits for restic's own lock;
    one left behind by a process that died is removed (`unlock`).
    """

    def __init__(self, workload: str, password: str, run: Callable[..., Any] = subprocess.run):
        if not password:
            raise StoreError("the repository password is missing")
        self.folder = Path(transfer.workload_directory(workload)) / transfer.REPOSITORY
        super().__init__(str(self.folder), {"RESTIC_PASSWORD": password}, [], run)
        self.base = ["restic", "--repo", str(self.folder), "--no-cache"]

    def __call__(self, *args: str, check: bool = True) -> Any:
        try:
            return super().__call__(*args, check=check)
        except offsite.OffsiteError as exc:
            raise StoreError(str(exc)) from exc

    def exists(self) -> bool:
        return (self.folder / "config").is_file()

    def open_or_create(self) -> bool:
        """Whether the repository had to be created. A wrong password is reported."""
        if not self.exists():
            self.folder.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            self("init")
            return True
        self("cat", "config")  # proves the password
        self("unlock", check=False)
        return False

    def tagged(self, workload: str, backup: str) -> list[dict[str, Any]]:
        """The snapshots of one backup, oldest first (normally exactly one)."""
        found = json.loads(
            self(
                "snapshots", "--json", "--host", offsite.HOST_TAG,
                "--tag", f"app={workload},backup={backup}",
            ).stdout or "[]"
        )  # fmt: skip
        return sorted(found or [], key=lambda s: str(s.get("time", "")))


@contextlib.contextmanager
def locked(workload: str) -> Iterator[Path]:
    """Hold the lock of an application's backups on this machine; yields its folder."""
    folder = Path(transfer.workload_directory(workload))
    transfer.private_root()
    folder.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(folder / LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield folder
    finally:
        os.close(fd)


def _set_state(folder: Path, backup: str, phase: str) -> None:
    path = folder / transfer.MIRROR_STATE
    partial = folder / f"{transfer.MIRROR_STATE}.part"
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with open(fd, "w") as handle:
        json.dump({"backup": backup, "phase": phase}, handle)
    os.replace(partial, path)


def _tidy(folder: Path) -> None:
    """Remove what an operation that was cut off left: backups unpacked for reading
    and half-unpacked ones. Nobody reads them: operations on one application wait for
    each other.
    """
    for entry in folder.iterdir():
        if entry.name.startswith(UNPACKING) or (entry / RESTORED).is_file():
            shutil.rmtree(entry, ignore_errors=True)


def _names(request: dict[str, Any]) -> tuple[str, str]:
    workload, backup = str(request.get("workload", "")), str(request.get("backup", ""))
    try:
        transfer.backup_directory(workload, backup)
    except ValueError as exc:
        raise StoreError("not a backup") from exc
    return workload, backup


def begin(restic: Local, workload: str, backup: str) -> dict[str, Any]:
    """Open the working copy for a new backup. Returns the backup the working copy holds
    complete (`base`): the source sends only what changed since that one.
    """
    with locked(workload) as folder:
        _tidy(folder)
        created = restic.open_or_create()
        state = transfer.mirror_state(workload)
        base = state.get("backup", "") if state.get("phase") == "complete" else ""
        mirror = folder / transfer.MIRROR
        mirror.mkdir(mode=0o700, exist_ok=True)
        _set_state(folder, backup, "writing")
    return {"base": base, "created": created}


def commit(
    restic: Local,
    workload: str,
    backup: str,
    volumes: list[str],
    known: set[str] | None = None,
) -> dict[str, Any]:
    """Store the working copy, now complete for `backup`, as a snapshot in the repository.
    With `known`, the backups OpsTend records on this machine, it also says which
    others it holds (`orphans`); deciding about them is the leading node's part.
    """
    wanted = set(volumes)
    if not wanted or not all(
        transfer.VOLUME.fullmatch(v) and v.startswith(f"opstend-{workload}-") for v in wanted
    ):
        raise StoreError("not volumes of this application")
    with locked(workload) as folder:
        state = transfer.mirror_state(workload)
        if state != {"backup": backup, "phase": "writing"}:
            raise StoreError("the working copy is not open for this backup")
        mirror = folder / transfer.MIRROR
        # Volumes the application no longer has, and anything else, do not belong in it.
        for entry in mirror.iterdir():
            if entry.name not in wanted:
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
        missing = sorted(v for v in wanted if not (mirror / v).is_dir())
        if missing:
            raise StoreError(f"the working copy misses {', '.join(missing)}")
        done = restic(
            "backup", "--json", "--host", offsite.HOST_TAG,
            "--tag", f"opstend,app={workload},backup={backup}", str(mirror),
            check=False,
        )  # fmt: skip
        if done.returncode == INCOMPLETE:
            raise StoreError("some files of the backup could not be read")
        if done.returncode != 0:
            raise StoreError(" ".join(done.stderr.strip().splitlines()[-3:])[:600])
        summary: dict[str, Any] = {}
        for line in done.stdout.splitlines():
            if line.startswith("{") and '"summary"' in line:
                summary = json.loads(line)
        if not summary.get("snapshot_id"):
            raise StoreError("restic did not confirm the backup")
        _set_state(folder, backup, "complete")
        checked = _check(restic, folder)
        orphans = [] if known is None else unknown(restic, workload, folder, known | {backup})
    added = summary.get("data_added_packed", summary.get("data_added", 0))
    return {
        "snapshot": summary["snapshot_id"],
        "added_bytes": int(added or 0),
        "total_bytes": int(summary.get("total_bytes_processed", 0)),
        "checked": checked,
        "orphans": orphans,
    }


def unknown(
    restic: Local | None, workload: str, folder: Path, known: set[str]
) -> list[dict[str, Any]]:
    """Backups of the application on this machine that are not in `known`: snapshots in
    its repository and folders of full copies. One that was cut off is not among them;
    it is removed with its record. Without `restic` (no password, or no repository
    here) only folders are looked at.
    """
    found: dict[str, dict[str, Any]] = {}
    listed = []
    if restic is not None and restic.exists():
        listed = json.loads(
            restic(
                "snapshots", "--json", "--host", offsite.HOST_TAG, "--tag", f"app={workload}"
            ).stdout or "[]"
        )  # fmt: skip
    for item in listed or []:
        marks = dict(t.split("=", 1) for t in item.get("tags") or [] if "=" in t)
        name = marks.get("backup", "")
        if transfer.BACKUP_ID.fullmatch(name) and name not in known:
            entry = found.setdefault(name, {"backup": name, "snapshot": False, "folder": False})
            entry["snapshot"] = True
            entry.setdefault("time", str(item.get("time", "")))
    for entry_path in folder.iterdir():
        name = entry_path.name
        if (
            transfer.BACKUP_ID.fullmatch(name)
            and name not in known
            and entry_path.is_dir()
            and not entry_path.is_symlink()
            and not (entry_path / RESTORED).exists()
        ):
            entry = found.setdefault(name, {"backup": name, "snapshot": False, "folder": True})
            entry["folder"] = True
            if not entry.get("time"):
                when = entry_path.stat().st_mtime
                entry["time"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))
    return [found[name] for name in sorted(found)]


def fs_type(path: str | Path, mounts: str = "/proc/self/mountinfo") -> str:
    """The type of the file system `path` lies on, "" when that cannot be read."""
    real, best, kind = os.path.realpath(path), "", ""
    try:
        with open(mounts, encoding="utf-8") as lines:
            for line in lines:
                left, _, right = line.partition(" - ")
                point = left.split()[4].replace("\\040", " ")
                inside = real == point or real.startswith(point.rstrip("/") + "/")
                if inside and len(point) >= len(best):  # the later mount hides the earlier
                    best, kind = point, right.split()[0]
    except (OSError, IndexError):
        return ""
    return kind


def space(workload: str) -> dict[str, Any]:
    """Free bytes where backups are kept here, and how large the working copy of the
    application is that a next backup only has to change."""
    where = Path(transfer.BACKUP_ROOT)
    while not where.is_dir():
        where = where.parent
    info = os.statvfs(where)
    mirror = Path(transfer.workload_directory(workload)) / transfer.MIRROR
    size = 0
    if transfer.mirror_state(workload).get("phase") == "complete":
        for folder, _dirs, files in os.walk(mirror):
            for name in files:
                with contextlib.suppress(OSError):
                    found = os.lstat(os.path.join(folder, name))
                    size += found.st_size if stat.S_ISREG(found.st_mode) else 0
    free = info.f_bavail * info.f_frsize if info.f_blocks else None  # zeros: unknown
    return {"free": free, "mirror": size, "fs": fs_type(where)}


def survey(restic: Local | None, workload: str, known: set[str]) -> dict[str, Any]:
    """What this machine holds of the application besides the backups OpsTend records
    here (`known`), also when no backup is made here any more (the application moved,
    or its backups are kept elsewhere now). The leading node asks every machine
    regularly and decides about each one, as after a backup.

    When nothing of the application is recorded or left here, the working copy (plain
    files, as large as its data) and an empty repository are of no use and are removed.
    A backup being written now is never touched.
    """
    folder = Path(transfer.workload_directory(workload))
    if not folder.is_dir():
        return {"orphans": [], "cleared": False}
    with locked(workload) as folder:
        if restic is not None and restic.exists():
            restic("unlock", check=False)
        orphans = unknown(restic, workload, folder, known)
        cleared = False
        writing = transfer.mirror_state(workload).get("phase") == "writing"
        if not known and not orphans and not writing:
            empty = restic is not None and (
                not restic.exists()
                or json.loads(restic("snapshots", "--json").stdout or "[]") == []
            )
            if restic is not None and empty:
                for name in (transfer.MIRROR, transfer.MIRROR_STATE, CHECKED, transfer.REPOSITORY):
                    path = folder / name
                    if path.is_dir() and not path.is_symlink():
                        shutil.rmtree(path)
                        cleared = True
                    elif path.exists() or path.is_symlink():
                        path.unlink()
                        cleared = True
    return {"orphans": orphans, "cleared": cleared}


def _check(restic: Local, folder: Path, now: Callable[[], float] = time.time) -> bool:
    """Once a week restic checks that the repository is sound; whether it did now. A
    damaged repository fails the backup, so that a person learns of it.
    """
    marker = folder / CHECKED
    with contextlib.suppress(FileNotFoundError):
        if now() - marker.stat().st_mtime < CHECK_EVERY:
            return False
    found = restic("check", check=False)
    if found.returncode != 0:
        reason = " ".join((found.stderr or found.stdout).strip().splitlines()[-3:])[:400]
        raise StoreError(f"the repository of these backups is damaged: {reason}")
    marker.touch(mode=0o600)
    os.utime(marker, (now(), now()))
    return True


def open_backup(restic: Local, workload: str, backup: str) -> dict[str, Any]:
    """Make a backup readable as plain files (see `transfer.backup_source`)."""
    with locked(workload) as folder:
        if transfer.backup_source(workload, backup):
            return {"restored": False}
        found = restic.tagged(workload, backup)
        if not found:
            raise StoreError("this backup is not on this machine")
        snapshot = found[-1]
        paths = [str(p) for p in snapshot.get("paths") or []]
        # Only the shape `commit` makes: a snapshot of this application's working copy.
        if paths != [transfer.mirror_directory(workload)]:
            raise StoreError("the snapshot of this backup has an unexpected shape")
        unpacking = folder / f"{UNPACKING}{backup}"
        shutil.rmtree(unpacking, ignore_errors=True)
        unpacking.mkdir(mode=0o700)
        try:
            # restic puts the snapshot's folder under the target with its full path.
            restic("restore", str(snapshot["id"]), "--target", str(unpacking))
            inside = unpacking / paths[0].lstrip("/")
            if not inside.is_dir():
                raise StoreError("the snapshot of this backup has an unexpected shape")
            (inside / RESTORED).touch(mode=0o600)
            os.replace(inside, transfer.backup_directory(workload, backup))
        finally:
            shutil.rmtree(unpacking, ignore_errors=True)
    return {"restored": True}


def close_backup(workload: str, backup: str) -> dict[str, Any]:
    """Remove a backup unpacked for reading; never one that is kept as plain files."""
    with locked(workload):
        directory = Path(transfer.backup_directory(workload, backup))
        if (directory / RESTORED).is_file():
            shutil.rmtree(directory)
            return {"removed": True}
    return {"removed": False}


def delete(restic: Local, workload: str, backup: str, rule: bool = False) -> dict[str, Any]:
    """Delete a backup in any form: its folder and its snapshots, whose data restic then
    removes as far as no other backup uses it. With `rule` (what is kept says so, no
    person) nothing is deleted unless the repository passes its check (#1128).
    """
    with locked(workload):
        if restic.exists():
            restic("unlock", check=False)
        if rule and restic.exists() and (why := offsite.unsound(restic)):
            return {"deleted": False, "forgotten": 0, "held": why}
        deleted = transfer.delete_backup(workload, backup)
        forgotten = 0
        if restic.exists():
            ids = [str(s["id"]) for s in restic.tagged(workload, backup)]
            if ids:
                try:
                    restic("forget", *ids, "--prune")
                except StoreError:
                    # A damaged repository loses the snapshot and then fails to prune.
                    if restic.tagged(workload, backup):
                        raise
                forgotten = len(ids)
    return {"deleted": deleted, "forgotten": forgotten, **({"held": None} if rule else {})}


def purge(workload: str, volumes: list[str]) -> dict[str, Any]:
    """Remove everything of the application this machine keeps: its whole backup folder
    (repository, working copy, unpacked and fetched backups, full copies of 1.0, lock)
    and, where it ran, what it remembers of the copies it sent (`volumes`). Only when
    the application is removed with its data.
    """
    if not all(
        transfer.VOLUME.fullmatch(v) and v.startswith(f"opstend-{workload}-") for v in volumes
    ):
        raise StoreError("not volumes of this application")
    folder = Path(transfer.workload_directory(workload))
    removed = False
    if folder.is_dir() and not folder.is_symlink():
        with locked(workload):
            shutil.rmtree(folder)
        removed = True
    sent = 0
    for volume in volumes:
        remembered = Path(transfer.BACKUP_ROOT) / transfer.SENT / volume
        if remembered.is_dir() and not remembered.is_symlink():
            shutil.rmtree(remembered)
            sent += 1
    return {"removed": removed, "sent": sent}


def _workload(request: dict[str, Any]) -> str:
    workload = str(request.get("workload", ""))
    try:
        transfer.workload_directory(workload)
    except ValueError as exc:
        raise StoreError("not an application") from exc
    return workload


def handle(request: dict[str, Any], run: Callable[..., Any] = subprocess.run) -> dict[str, Any]:
    operation = request.get("op")
    if operation not in OPERATIONS:
        raise StoreError("unknown operation")
    known = request.get("known")
    if known is not None and not (
        isinstance(known, list)
        and all(isinstance(k, str) and transfer.BACKUP_ID.fullmatch(k) for k in known)
    ):
        raise StoreError("not backups of this application")
    if operation == "purge":
        volumes = request.get("volumes") or []
        if not isinstance(volumes, list) or not all(isinstance(v, str) for v in volumes):
            raise StoreError("not volumes of this application")
        return purge(_workload(request), volumes)
    if operation == "space":
        return space(_workload(request))
    if operation == "survey":
        workload = _workload(request)
        password = str(request.get("password") or "")
        found = Local(workload, password, run) if password else None
        return survey(found, workload, set(known or []))
    workload, backup = _names(request)
    if operation == "close":
        return close_backup(workload, backup)
    restic = Local(workload, str(request.get("password") or ""), run)
    if operation == "begin":
        return begin(restic, workload, backup)
    if operation == "commit":
        volumes = request.get("volumes")
        if not isinstance(volumes, list):
            raise StoreError("not volumes of this application")
        return commit(
            restic,
            workload,
            backup,
            [str(v) for v in volumes],
            None if known is None else set(known),
        )
    if operation == "open":
        return open_backup(restic, workload, backup)
    return delete(restic, workload, backup, bool(request.get("rule")))


def cli() -> int:
    """`opstend backup-store`: one request as a line of JSON on stdin."""
    try:
        request = json.loads(sys.stdin.readline())
        if request.get("op") == "begin":
            offsite.ensure_restic()
        answer = handle(request)
    except (
        StoreError,
        offsite.OffsiteError,
        ValueError,
        OSError,
        subprocess.TimeoutExpired,
    ) as exc:
        print(str(exc)[:600], file=sys.stderr)
        return 1
    print(json.dumps(answer))
    return 0
