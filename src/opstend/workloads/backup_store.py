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

A repository that its check, made after every backup, finds damaged is set aside as it
is (`.repository-damaged-<time>`), never removed, and a fresh one takes the newest backup
whole from the working copy (#1128). Backups that are only in the old one are still read
from there; no rule removes anything of them, a person may.

A request arrives as JSON on standard input, the password included, so that it never
appears on a command line; the answer is JSON on standard output. Operations on one
application wait for each other (a file lock), and restic locks its repository too.
"""

from __future__ import annotations

import calendar
import contextlib
import copy
import fcntl
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Protocol

from opstend.workloads import offsite, transfer

OPERATIONS = (
    "begin", "commit", "open", "close", "delete", "survey", "purge", "space", "drop_aside", "has",
    "disk_checked",
)  # fmt: skip
LOCK = ".lock"
CHECKED = ".checked"  # of earlier versions, which checked once a week
# When a damaged repository was last set aside here: deleting it does not mend the disk.
LAST_ASIDE = ".set-aside"
# When a person said they checked the disk: what was set aside until then counts no more.
DISK_CHECKED = ".disk-checked"
_USED = " used"  # behind it, once the damage found at the check is set aside
ASIDE = f"{transfer.REPOSITORY}-damaged-"  # a damaged repository, kept as it is
_ASIDE_NAME = re.compile(re.escape(ASIDE) + r"(\d{8}T\d{6}Z)")
_STAMP = "%Y%m%dT%H%M%SZ"
# A second damage this soon is the disk's: setting aside again would only fill it.
ASIDE_AGAIN = 30 * 86400
ROOM = 1.2  # times the data, for a whole backup in a fresh repository
RESTORED = ".opstend-restored"  # in a backup's folder: unpacked from the repository
UNPACKING = ".unpacking-"  # a backup being unpacked, before it gets its name
# restic's exit code when it could not read some files: the snapshot is incomplete.
INCOMPLETE = 3


log = logging.getLogger("opstend.backup_store")


class Holes(Protocol):
    """What keeps the holes of a backup (`sparse_restore`), handed in by the command."""

    NOTE: str

    def write_note(self, mirror: Path, volumes: set[str]) -> None: ...
    def read_note(self, said: str) -> Any: ...
    def refill(self, folder: Path, noted: Any) -> None: ...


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
            _clear_the_way(self.folder)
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


def _clear_the_way(repository: Path) -> None:
    """A folder where the repository belongs but without its configuration. What an
    interrupted `init` left holds no data and goes. One with any file of data, index or
    snapshots is set aside: `restic recover` may still find something in it."""
    if not repository.is_dir() or not any(repository.iterdir()):
        return
    held = (
        files or any(os.path.islink(os.path.join(top, d)) for d in dirs)
        for part in ("data", "index", "snapshots")
        for top, dirs, files in os.walk(repository / part)
    )
    if any(held):
        stamp = time.strftime(_STAMP, time.gmtime(time.time()))
        os.rename(repository, repository.with_name(ASIDE + stamp))
        (repository.parent / LAST_ASIDE).write_text(stamp)
    else:
        shutil.rmtree(repository)


def _asides(folder: Path) -> list[Path]:
    """The repositories set aside, the newest first."""
    found = (p for p in folder.glob(f"{ASIDE}*") if _ASIDE_NAME.fullmatch(p.name) and p.is_dir())
    return sorted(found, reverse=True)


def _older(restic: Local) -> list[Local]:
    """The repositories set aside beside `restic`, to read from: nothing is written there."""
    out = []
    for path in _asides(restic.folder.parent):
        old = copy.copy(restic)
        old.folder = path
        old.base = ["restic", "--repo", str(path), "--no-cache", "--no-lock"]
        out.append(old)
    return out


def _backups_in(restic: Local, workload: str) -> set[str]:
    try:
        listed = json.loads(
            restic(
                "snapshots", "--json", "--host", offsite.HOST_TAG, "--tag", f"app={workload}"
            ).stdout or "[]"
        )  # fmt: skip
    except (StoreError, ValueError):
        return set()
    marks = (dict(t.split("=", 1) for t in i.get("tags") or [] if "=" in t) for i in listed or [])
    return {m["backup"] for m in marks if transfer.BACKUP_ID.fullmatch(m.get("backup", ""))}


def _size(path: Path) -> int:
    size = 0
    for top, _dirs, files in os.walk(path):
        for name in files:
            with contextlib.suppress(OSError):
                found = os.lstat(os.path.join(top, name))
                size += found.st_size if stat.S_ISREG(found.st_mode) else 0
    return size


def _free(folder: Path) -> int | None:
    info = os.statvfs(folder)
    return info.f_bavail * info.f_frsize if info.f_blocks else None  # zeros: unknown


def _stamped(stamp: str) -> float:
    try:
        return float(calendar.timegm(time.strptime(stamp, _STAMP)))
    except ValueError:
        return 0.0


def _noted(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _last_aside(folder: Path) -> float:
    """When a repository was last set aside here, 0 if never or a person checked the disk
    since: from the note, which stays when a person deletes it, and from what lies here
    (cut off before the note)."""
    stamps = [m[1] for p in _asides(folder) if (m := _ASIDE_NAME.fullmatch(p.name))]
    stamps.append(_noted(folder / LAST_ASIDE))
    last = max(map(_stamped, stamps))
    checked = _noted(folder / DISK_CHECKED).split(" ")[0]
    return last if last > _stamped(checked) else 0.0


def disk_checked(workload: str) -> dict[str, Any]:
    """A person checked the disk: the next damaged repository is set aside again."""
    with locked(workload) as folder:
        (folder / DISK_CHECKED).write_text(time.strftime(_STAMP, time.gmtime(time.time())))
    return {"ok": True}


def _set_aside(restic: Local, folder: Path, data: Path) -> Path:
    """Put the damaged repository beside its place as it is and start a fresh one. The
    words before the colon tell the leading node what to say."""
    if time.time() - _last_aside(folder) < ASIDE_AGAIN:
        raise StoreError(
            "damaged-again: the repository of these backups is damaged again; the disk "
            "of this machine is probably failing"
        )
    free = _free(folder)
    if free is not None and free < _size(data) * ROOM:
        raise StoreError(
            "damaged-no-room: the repository of these backups is damaged and there is not "
            "enough room to start a fresh one"
        )
    stamp = time.strftime(_STAMP, time.gmtime(time.time()))
    old = folder / (ASIDE + stamp)
    os.rename(restic.folder, old)
    (folder / LAST_ASIDE).write_text(stamp)
    checked = _noted(folder / DISK_CHECKED)
    if checked and not checked.endswith(_USED):
        # What a person's check was about: it says nothing about the disk since.
        (folder / DISK_CHECKED).write_text(stamp + _USED)
    restic("init")
    return old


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


def _stored(restic: Local, arguments: tuple[str, ...]) -> Any:
    """One `restic backup`. A snapshot that misses files is taken out again at once: it
    must never be read, kept or copied as if it were the backup."""
    done = restic(*arguments, check=False)
    if done.returncode == INCOMPLETE:
        for line in done.stdout.splitlines():
            if line.startswith("{") and '"summary"' in line:
                if snapshot := json.loads(line).get("snapshot_id"):
                    restic("forget", str(snapshot), check=False)
                    # Asked of the list: a removal that did not happen is not always said.
                    listed = json.loads(restic("snapshots", "--json").stdout or "[]") or []
                    if any(str(i.get("id", "")).startswith(str(snapshot)) for i in listed):
                        raise StoreError(
                            "some files of the backup could not be read, and the incomplete "
                            "snapshot stayed in the repository"
                        )
    return done


def commit(
    restic: Local,
    workload: str,
    backup: str,
    volumes: list[str],
    known: set[str] | None = None,
    holes: Holes | None = None,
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
        try:  # where its files have holes, for unpacking it later
            if holes:
                holes.write_note(mirror, wanted)
        except OSError as exc:  # the backup is complete without it
            log.warning("the holes of a backup were not noted: %s", exc)
        arguments = (
            "backup", "--json", "--host", offsite.HOST_TAG,
            "--tag", f"opstend,app={workload},backup={backup}", str(mirror),
        )  # fmt: skip
        done = _stored(restic, arguments)
        # Looked at after every backup: a damaged repository takes a new one without
        # complaint and leaves out what it believes to hold already, or ends as if a file
        # could not be read where the listings of the last backup are gone.
        why, old = offsite.unsound(restic), None
        if why and why["kind"] == "damaged":
            old = _set_aside(restic, folder, mirror)
            done = _stored(restic, arguments)
            why = offsite.unsound(restic)
            if why and why["kind"] == "damaged":
                raise StoreError(f"damaged-again: {why['reason']}")
        if done.returncode == INCOMPLETE:
            unchecked = why and why["kind"] == "unchecked"
            doubt = (
                f", and whether the repository is damaged could not be checked: {why['reason']}"
                if why and unchecked
                else ""
            )
            raise StoreError(f"some files of the backup could not be read{doubt}")
        if done.returncode != 0:
            raise StoreError(" ".join(done.stderr.strip().splitlines()[-3:])[:600])
        summary: dict[str, Any] = {}
        for line in done.stdout.splitlines():
            if line.startswith("{") and '"summary"' in line:
                summary = json.loads(line)
        if not summary.get("snapshot_id"):
            raise StoreError("restic did not confirm the backup")
        _set_state(folder, backup, "complete")
        aside = None
        if old:
            aside = _aside_said(restic, workload, old)
        orphans = [] if known is None else unknown(restic, workload, folder, known | {backup})
    added = summary.get("data_added_packed", summary.get("data_added", 0))
    return {
        "snapshot": summary["snapshot_id"],
        "added_bytes": int(added or 0),
        "total_bytes": int(summary.get("total_bytes_processed", 0)),
        "checked": why is None,
        "orphans": orphans,
        **({"set_aside": aside} if aside else {}),
    }


def _aside_said(restic: Local, workload: str, path: Path) -> dict[str, Any]:
    """A repository set aside as the leading node keeps it: how large it is and which
    backups are only there."""
    old = next(o for o in _older(restic) if o.folder == path)
    only = _backups_in(old, workload) - _backups_in(restic, workload)
    return {"name": path.name, "bytes": _size(path), "backups": sorted(only)}


def unknown(
    restic: Local | None, workload: str, folder: Path, known: set[str]
) -> list[dict[str, Any]]:
    """Backups of the application on this machine that are not in `known`: snapshots in
    its repository and folders of full copies. One that was cut off is not among them;
    it is removed with its record. Without `restic` (no password, or no repository
    here) only folders are looked at.
    """
    found: dict[str, dict[str, Any]] = {}
    listed: list[dict[str, Any]] = []
    repositories = [] if restic is None else [restic, *_older(restic)]
    for repository in repositories:
        if not repository.exists():
            continue
        try:
            listed += json.loads(
                repository(
                    "snapshots", "--json", "--host", offsite.HOST_TAG, "--tag", f"app={workload}"
                ).stdout or "[]"
            ) or []  # fmt: skip
        except StoreError:
            if repository is restic:
                raise
    for item in listed:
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
            if restic is not None and not restic.exists():
                _clear_the_way(restic.folder)  # never removes what holds data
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
        # Without the password it cannot be said which backups are only there.
        said = {} if restic is None else {
            "aside": [_aside_said(restic, workload, p) for p in _asides(folder)]
        }  # fmt: skip
    return {"orphans": orphans, "cleared": cleared, **said}


def _holes_noted(restic: Local, snapshot: str, path: str, holes: Holes | None) -> Any:
    """The note of the holes a snapshot carries, if it has one that can be right."""
    if holes is None:
        return None
    said = restic("dump", snapshot, f"{path}/{holes.NOTE}", check=False)
    return holes.read_note(said.stdout) if said.returncode == 0 else None


def restic_keeps_holes(restic: Local) -> bool:
    """Whether this restic can restore with `--sparse` (0.15 and later)."""
    found = re.search(r"restic (\d+)\.(\d+)", restic("version", check=False).stdout or "")
    return found is not None and (int(found[1]), int(found[2])) >= (0, 15)


def open_backup(
    restic: Local, workload: str, backup: str, holes: Holes | None = None
) -> dict[str, Any]:
    """Make a backup readable as plain files (see `transfer.backup_source`)."""
    with locked(workload) as folder:
        if transfer.backup_source(workload, backup):
            return {"restored": False}
        for repository in (restic, *_older(restic)):
            if repository.exists() and (found := repository.tagged(workload, backup)):
                break
        else:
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
            noted = _holes_noted(repository, str(snapshot["id"]), paths[0], holes)
            sparse = ["--sparse"] if noted is not None and restic_keeps_holes(repository) else []
            try:
                repository("restore", str(snapshot["id"]), "--target", str(unpacking), *sparse)
            except StoreError as exc:
                if gone := getattr(exc.__cause__, "gone", ""):  # the words the leader knows
                    mark = "data-gone" if repository is restic else "data-gone-aside"
                    raise StoreError(f"{mark}: {gone}") from exc
                raise
            inside = unpacking / paths[0].lstrip("/")
            if not inside.is_dir():
                raise StoreError("the snapshot of this backup has an unexpected shape")
            if holes:
                if noted is not None:
                    holes.refill(inside, noted)
                (inside / holes.NOTE).unlink(missing_ok=True)
            (inside / RESTORED).touch(mode=0o600)
            os.replace(inside, transfer.backup_directory(workload, backup))
        finally:
            shutil.rmtree(unpacking, ignore_errors=True)
    return {"restored": True}


def has(
    workload: str, backup: str, password: str, run: Callable[..., Any] = subprocess.run
) -> dict[str, Any]:
    """Whether this machine holds the backup: as plain files, in its repository or in one
    set aside. Only looks: a replaced machine gets nothing created by being asked."""
    if transfer.backup_source(workload, backup):
        return {"held": True}
    if not password:
        return {"held": False}
    restic = Local(workload, password, run)
    if restic.exists() and restic.tagged(workload, backup):
        return {"held": True}
    for old in _older(restic):
        # One that was set aside and cannot even be listed gives nothing back.
        with contextlib.suppress(StoreError):
            if old.exists() and old.tagged(workload, backup):
                return {"held": True}
    return {"held": False}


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
        older = [(o, o.tagged(workload, backup)) for o in _older(restic) if o.exists()]
        if rule and any(found for _, found in older):
            return {"deleted": False, "forgotten": 0, "aside": True}
        if rule and restic.exists() and (why := offsite.unsound(restic)):
            return {"deleted": False, "forgotten": 0, "held": why}
        deleted = transfer.delete_backup(workload, backup)
        forgotten = 0
        for old, found in older:
            if not found:
                continue
            old.base = [a for a in old.base if a != "--no-lock"]  # a person asked
            try:
                old("forget", *(str(s["id"]) for s in found), "--prune")
            except StoreError:  # damaged: the snapshot is gone, pruning is not possible
                if old.tagged(workload, backup):
                    raise
            forgotten += len(found)
        if restic.exists():
            ids = [str(s["id"]) for s in restic.tagged(workload, backup)]
            if ids:
                try:
                    restic("forget", *ids, "--prune")
                except StoreError:
                    # A damaged repository loses the snapshot and then fails to prune.
                    if restic.tagged(workload, backup):
                        raise
                forgotten += len(ids)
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


def drop_aside(workload: str, name: str) -> dict[str, Any]:
    """Remove one repository set aside, as a whole: only when a person says so."""
    if not _ASIDE_NAME.fullmatch(name):
        raise StoreError("not a repository set aside")
    with locked(workload) as folder:
        path = folder / name
        if not path.is_dir() or path.is_symlink():
            return {"removed": False}
        shutil.rmtree(path)
    return {"removed": True}


def _workload(request: dict[str, Any]) -> str:
    workload = str(request.get("workload", ""))
    try:
        transfer.workload_directory(workload)
    except ValueError as exc:
        raise StoreError("not an application") from exc
    return workload


def handle(
    request: dict[str, Any],
    run: Callable[..., Any] = subprocess.run,
    holes: Holes | None = None,
) -> dict[str, Any]:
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
    if operation == "disk_checked":
        return disk_checked(_workload(request))
    if operation == "drop_aside":
        return drop_aside(_workload(request), str(request.get("name", "")))
    if operation == "survey":
        workload = _workload(request)
        password = str(request.get("password") or "")
        found = Local(workload, password, run) if password else None
        return survey(found, workload, set(known or []))
    workload, backup = _names(request)
    if operation == "has":
        return has(workload, backup, str(request.get("password") or ""), run)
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
            holes,
        )
    if operation == "open":
        return open_backup(restic, workload, backup, holes)
    return delete(restic, workload, backup, bool(request.get("rule")))


def cli(holes: Holes | None = None) -> int:
    """`opstend backup-store`: one request as a line of JSON on stdin."""
    try:
        request = json.loads(sys.stdin.readline())
        if request.get("op") == "begin":
            offsite.ensure_restic()
        answer = handle(request, holes=holes)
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
