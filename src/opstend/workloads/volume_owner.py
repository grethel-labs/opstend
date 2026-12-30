"""Keep an application's data with its container when the container is made again.

Every container runs in a user namespace of its own (``--userns=auto``): Podman gives it
a free range of host IDs, and the files it writes into its volumes belong to IDs of that
range. When a container is made again (an update, a stop and start, a rebuild) Podman
may give it another range, because ranges freed meanwhile shift where the next one
fits. The files would then belong to IDs the new container does not have, and the
application could no longer write its data.

So this host keeps, per volume, the range its files follow (`RECORDS`). Before the old
container goes, it is told to end while it can still save its data; only then the data is
closed. After Podman
created a container and before it starts, ``opstend volume-owner`` moves the files
from the recorded range to the new one: each file keeps its user and group *inside*
the container, only the host IDs change. Before the old container is removed, its
range is recorded when no record is there yet (a volume of an older OpsTend).

The move is careful because it runs as root over files an application wrote:

* only volumes of an OpsTend application, named, mounted by a container of that same
  application, never a path; both ranges inside OpsTend's sub-ID range (`hostprep`);
* it walks the tree through directory descriptors and never follows a link, never
  leaves the volume's file system; each inode is changed once (hard links);
* it first checks every file and writes down where each one goes, then changes
  them: a file whose ID has no place in the new range stops it before anything
  changed, and a second run after an interruption finishes the same list;
* set-user-ID and set-group-ID bits, file capabilities (their root ID) and POSIX ACLs
  are carried over (a change of owner clears the first two);
* nothing may run with the volume meanwhile.

What it does not translate: IDs an application keeps in the contents of its files or
in extended attributes of its own (``user.*``). Those stay as they are.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import stat
import struct
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from opstend.agent_rules import HOST_IDS
from opstend.workloads.hostprep import RANGE
from opstend.workloads.transfer import VOLUME, IdMap, parse_idmap

RECORDS = Path("/var/lib/opstend/volume-owners")
# The host IDs Podman hands out to containers (`hostprep.RANGE`): first ID and how many.
POOL = (RANGE[0], RANGE[0] + RANGE[1])
CONTAINER = r"[a-z0-9][a-z0-9_.-]{0,120}"

ACL_ACCESS = "system.posix_acl_access"
ACL_DEFAULT = "system.posix_acl_default"
CAPABILITY = "security.capability"
_ACL_USER, _ACL_GROUP = 0x02, 0x08
_CAP_V3 = 0x03000000


class Refused(ValueError):
    """The move did not start or stopped before it changed anything; `reason` is one of
    the words `explain` knows, `details` what it needs to say it."""

    def __init__(self, reason: str, **details: Any) -> None:
        super().__init__(reason)
        self.reason = reason
        self.details = details


@dataclass(frozen=True)
class Maps:
    """A container's ID mappings: (id in container, id on host, how many)."""

    uid: IdMap
    gid: IdMap

    def as_json(self) -> dict[str, list[str]]:
        return {
            "uid": [f"{a}:{b}:{c}" for a, b, c in self.uid],
            "gid": [f"{a}:{b}:{c}" for a, b, c in self.gid],
        }

    @classmethod
    def parse(cls, data: dict[str, Any]) -> Maps:
        return cls(
            parse_idmap(list(data.get("uid") or [])), parse_idmap(list(data.get("gid") or []))
        )


def in_pool(ident: int) -> bool:
    return POOL[0] <= ident < POOL[1]


def check_pool(maps: Maps) -> None:
    """Both mappings non-empty and every host ID of them inside OpsTend's range."""
    for mapping in (maps.uid, maps.gid):
        if not mapping:
            raise Refused("no_range")
        for _inside, host, size in mapping:
            if not (in_pool(host) and in_pool(host + size - 1)):
                raise Refused("no_range")


def _inside(ident: int, mapping: IdMap) -> int | None:
    for inside, host, size in mapping:
        if host <= ident < host + size:
            return inside + ident - host
    return None


def _host(inside_id: int, mapping: IdMap) -> int | None:
    for inside, host, size in mapping:
        if inside <= inside_id < inside + size:
            return host + inside_id - inside
    return None


def shift(ident: int, old: IdMap, new: IdMap, path: str = "") -> int:
    """Where a host ID of the old range goes in the new one. An ID outside OpsTend's
    range (root of the host, which made the volume's folder) stays. An ID of another
    container's range, or one the new range has no place for, refuses the move."""
    if not in_pool(ident):
        return ident
    inside = _inside(ident, old)
    if inside is None:
        raise Refused("foreign", path=path)
    moved = _host(inside, new)
    if moved is None:
        raise Refused("outside", path=path, inside=inside)
    return moved


def shift_acl(blob: bytes, old: Maps, new: Maps, path: str = "") -> bytes:
    """A POSIX ACL as the kernel stores it, with its named users and groups moved."""
    if len(blob) < 4 or (len(blob) - 4) % 8:
        return blob
    out = bytearray(blob[:4])
    for at in range(4, len(blob), 8):
        tag, perm, ident = struct.unpack_from("<HHI", blob, at)
        if tag == _ACL_USER:
            ident = shift(ident, old.uid, new.uid, path)
        elif tag == _ACL_GROUP:
            ident = shift(ident, old.gid, new.gid, path)
        out += struct.pack("<HHI", tag, perm, ident)
    return bytes(out)


def shift_capability(blob: bytes, old: Maps, new: Maps, path: str = "") -> bytes:
    """File capabilities: those written in a user namespace (version 3) name the host ID
    of its root, which moves with the range."""
    if len(blob) == 24 and struct.unpack_from("<I", blob, 0)[0] & 0xFF000000 == _CAP_V3:
        rootid = struct.unpack_from("<I", blob, 20)[0]
        return blob[:20] + struct.pack("<I", shift(rootid, old.uid, new.uid, path))
    return blob


# --- the file system ---------------------------------------------------------------------


class Disk:
    """The calls that read or change owners. Tests stand in for it: only root may give a
    file to another user."""

    def owner(self, info: os.stat_result) -> tuple[int, int]:
        return info.st_uid, info.st_gid

    def xattrs(self, fd: int) -> dict[str, bytes]:
        found: dict[str, bytes] = {}
        try:
            names = os.listxattr(fd)
        except OSError:
            return found
        for name in (ACL_ACCESS, ACL_DEFAULT, CAPABILITY):
            if name in names:
                with contextlib.suppress(OSError):
                    found[name] = os.getxattr(fd, name)
        return found

    def chown_fd(self, fd: int, info: os.stat_result, uid: int, gid: int) -> None:
        os.fchown(fd, uid, gid)

    def chown_at(self, parent: int, name: str, info: os.stat_result, uid: int, gid: int) -> None:
        os.chown(name, uid, gid, dir_fd=parent, follow_symlinks=False)

    def set_xattr(self, fd: int, name: str, value: bytes) -> None:
        os.setxattr(fd, name, value)

    def chmod_fd(self, fd: int, mode: int) -> None:
        os.fchmod(fd, mode)

    # Through the descriptor itself (also an O_PATH one, and of a link): no name is
    # looked up again, so nothing can be swapped in between.
    def give(self, fd: int, uid: int, gid: int) -> None:
        os.chown(f"/proc/self/fd/{fd}", uid, gid)

    def disarm(self, fd: int, mode: int) -> None:
        """No set-user-ID, set-group-ID or file capability stays on what changed owner."""
        at = f"/proc/self/fd/{fd}"
        if mode & (stat.S_ISUID | stat.S_ISGID):
            os.chmod(at, stat.S_IMODE(mode) & ~(stat.S_ISUID | stat.S_ISGID))
        with contextlib.suppress(OSError):
            os.removexattr(at, CAPABILITY)

    def mount(self, fd: int) -> str:
        """The mount a descriptor lies in: a bind mount has the same device number."""
        with open(f"/proc/self/fdinfo/{fd}") as fh:
            return next((ln.split()[1] for ln in fh if ln.startswith("mnt_id:")), "")


@dataclass
class Entry:
    parent: int | None  # directory descriptor; None for the volume's own folder
    name: str
    info: os.stat_result
    path: str


_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC


def _tree(root: int) -> Iterator[Entry]:
    """Every inode of the volume once, the folder itself first. Directories are opened
    from their parent's descriptor without following a link; another file system
    mounted inside is not entered."""
    top = os.fstat(root)
    yield Entry(None, ".", top, ".")
    seen = {top.st_ino}
    stack: list[tuple[int, str]] = [(root, "")]
    try:
        yield from _below(root, top, seen, stack)
    finally:
        for fd, _where in stack:  # left open when the walk stopped early
            if fd != root:
                os.close(fd)


def _below(
    root: int, top: os.stat_result, seen: set[int], stack: list[tuple[int, str]]
) -> Iterator[Entry]:
    while stack:
        fd, where = stack.pop()
        try:
            with os.scandir(fd) as found:
                entries = sorted(found, key=lambda e: e.name)
            for item in entries:
                info = item.stat(follow_symlinks=False)
                path = f"{where}/{item.name}" if where else item.name
                if info.st_dev != top.st_dev:
                    continue  # a mount inside the volume: not its data
                if info.st_ino in seen:
                    continue  # a hard link to an inode already listed
                seen.add(info.st_ino)
                yield Entry(fd, item.name, info, path)
                if stat.S_ISDIR(info.st_mode):
                    child = os.open(item.name, _DIR, dir_fd=fd)
                    if not _same(os.fstat(child), info):
                        os.close(child)
                        raise Refused("changed", path=path)
                    stack.append((child, path))
        finally:
            if fd != root:
                os.close(fd)


def _same(a: os.stat_result, b: os.stat_result) -> bool:
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


@contextlib.contextmanager
def _opened(entry: Entry) -> Iterator[int | None]:
    """A descriptor of a directory or regular file (None for a link or a device: those
    are changed by name, without following)."""
    if entry.parent is None or not (
        stat.S_ISDIR(entry.info.st_mode) or stat.S_ISREG(entry.info.st_mode)
    ):
        yield None
        return
    flags = _DIR if stat.S_ISDIR(entry.info.st_mode) else _FILE
    fd = os.open(entry.name, flags, dir_fd=entry.parent)
    try:
        if not _same(os.fstat(fd), entry.info):
            raise Refused("changed", path=entry.path)
        yield fd
    finally:
        os.close(fd)


# --- what to change, then changing it -----------------------------------------------------


def survey(
    root: int, old: Maps, new: Maps, disk: Disk, closed: bool = False
) -> dict[str, list[Any]]:
    """Where every inode goes, by inode number: [uid, gid, mode or -1, {xattr: hex}, uid
    and gid before]. Only inodes that change are listed. Raises `Refused` before anything
    changed. A `closed` volume's own folder is left out: it moves when it opens."""
    out: dict[str, list[Any]] = {}
    for entry in _tree(root):
        if closed and entry.parent is None:
            continue
        uid, gid = disk.owner(entry.info)
        to_uid = shift(uid, old.uid, new.uid, entry.path)
        to_gid = shift(gid, old.gid, new.gid, entry.path)
        extra: dict[str, str] = {}
        with _opened(entry) as fd:
            handle = root if entry.parent is None else fd
            if handle is not None:
                for name, value in disk.xattrs(handle).items():
                    moved = (
                        shift_capability(value, old, new, entry.path)
                        if name == CAPABILITY
                        else shift_acl(value, old, new, entry.path)
                    )
                    # A change of owner removes the capabilities: they are written again.
                    if moved != value or name == CAPABILITY:
                        extra[name] = moved.hex()
        if (to_uid, to_gid) == (uid, gid) and not extra:
            continue
        mode = entry.info.st_mode
        keep = stat.S_IMODE(mode) if mode & (stat.S_ISUID | stat.S_ISGID) else -1
        out[str(entry.info.st_ino)] = [to_uid, to_gid, keep, extra, uid, gid]
    return out


def apply(
    root: int, plan: dict[str, list[Any]], disk: Disk, settled: bool = False
) -> tuple[int, int]:
    """Give every listed inode its new owner; doing it twice changes nothing more. An
    inode whose owner is neither the one listed before nor the new one is not the file
    that was listed (its number was used again): it stays, and is counted.
    Returns (changed, left as they were)."""
    changed = skipped = 0
    for entry in _tree(root):
        target = plan.get(str(entry.info.st_ino))
        if target is None:
            continue
        uid, gid, mode, extra, before_uid, before_gid = target[:6]
        if disk.owner(entry.info) not in ((before_uid, before_gid), (uid, gid)):
            skipped += 1
            continue
        if settled and disk.owner(entry.info) == (uid, gid) and not extra and mode < 0:
            continue  # going back: what was never changed is not touched
        with _opened(entry) as fd:
            handle = root if entry.parent is None else fd
            if handle is not None:
                disk.chown_fd(handle, entry.info, uid, gid)
                for name in (CAPABILITY, ACL_ACCESS, ACL_DEFAULT):
                    if name in extra:
                        disk.set_xattr(handle, name, bytes.fromhex(extra[name]))
                if mode >= 0:
                    disk.chmod_fd(handle, mode)
            elif entry.parent is not None:
                disk.chown_at(entry.parent, entry.name, entry.info, uid, gid)
        changed += 1
    return changed, skipped


def _fits(uid: int, gid: int, maps: Maps) -> bool:
    return not (in_pool(uid) and _inside(uid, maps.uid) is None) and not (
        in_pool(gid) and _inside(gid, maps.gid) is None
    )


def foreign(root: int, maps: Maps, disk: Disk, closed: dict[str, Any] | None = None) -> str | None:
    """The first file that belongs to a container range other than `maps`, if any. Of
    a `closed` volume its own folder counts with the owner it had before."""
    for entry in _tree(root):
        if closed is not None and entry.parent is None:
            uid, gid = closed["uid"], closed["gid"]
        else:
            uid, gid = disk.owner(entry.info)
        if not _fits(uid, gid, maps):
            return entry.path
    return None


# --- the record per volume ----------------------------------------------------------------


@dataclass
class Volume:
    name: str
    folder: str
    created: str


def _write(path: Path, data: dict[str, Any]) -> None:
    """Atomically, root's alone (0600)."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(data, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    # The new name has to survive a power cut too: what follows relies on it.
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def _read(path: Path) -> dict[str, Any] | None:
    try:
        with open(path) as handle:
            data = json.load(handle)
    except (FileNotFoundError, ValueError):
        return None
    return data if isinstance(data, dict) else None


class Records:
    """What this host knows about the owners of its volumes' files."""

    def __init__(self, folder: Path = RECORDS) -> None:
        self.folder = folder

    def _path(self, volume: str, kind: str) -> Path:
        return self.folder / f"{volume}.{kind}"

    @contextlib.contextmanager
    def locked(self, volume: str) -> Iterator[None]:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self._path(volume, "lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def owner(self, v: Volume) -> Maps | None:
        """The range the files follow; a record of an earlier volume of that name is
        not this volume's."""
        data = _read(self._path(v.name, "json"))
        if not data or data.get("created") != v.created:
            return None
        return Maps.parse(data)

    def keep(self, v: Volume, maps: Maps) -> None:
        _write(self._path(v.name, "json"), {"created": v.created, **maps.as_json()})

    def moving(self, v: Volume) -> dict[str, Any] | None:
        data = _read(self._path(v.name, "moving"))
        return data if data and data.get("created") == v.created else None

    def start_move(self, v: Volume, to: Maps, plan: dict[str, list[Any]], **more: Any) -> None:
        _write(
            self._path(v.name, "moving"),
            {"created": v.created, "to": to.as_json(), "plan": plan, **more},
        )

    def end_move(self, v: Volume, to: Maps) -> None:
        self.keep(v, to)
        with contextlib.suppress(FileNotFoundError):
            self._path(v.name, "moving").unlink()

    def adopting(self, v: Volume) -> dict[str, Any] | None:
        """The list of a move into a new container's own range (`volume_adopt`)."""
        data = _read(self._path(v.name, "adopting"))
        return data if data and data.get("created") == v.created else None

    def start_adopt(self, v: Volume, journal: dict[str, Any]) -> None:
        _write(self._path(v.name, "adopting"), {**journal, "created": v.created})

    def end_adopt(self, v: Volume) -> None:
        with contextlib.suppress(FileNotFoundError):
            self._path(v.name, "adopting").unlink()

    def closed(self, v: Volume) -> dict[str, Any] | None:
        """How the volume's own folder was before it was closed, if it is closed."""
        data = _read(self._path(v.name, "closed"))
        return data if data and data.get("created") == v.created else None

    def keep_closed(self, v: Volume, folder: dict[str, Any]) -> None:
        _write(self._path(v.name, "closed"), {**folder, "created": v.created})

    def opened(self, v: Volume) -> None:
        with contextlib.suppress(FileNotFoundError):
            self._path(v.name, "closed").unlink()

    def forget(self, volume: str) -> bool:
        """Drop what is known of a volume that is gone; whether anything was known."""
        known = False
        with self.locked(volume):
            for kind in ("json", "moving", "closed", "adopting"):
                with contextlib.suppress(FileNotFoundError):
                    self._path(volume, kind).unlink()
                    known = True
        with contextlib.suppress(FileNotFoundError):
            self._path(volume, "lock").unlink()
        return known


@contextlib.contextmanager
def _root(folder: str) -> Iterator[int]:
    fd = os.open(folder, _DIR)
    try:
        yield fd
    finally:
        os.close(fd)


def close(
    v: Volume, records: Records, disk: Disk, by: str = "", *, ran: list[str] | None = None
) -> dict[str, Any]:
    """Before the container is made again: take the volume's own folder away from every
    container (root of the host owns it, nobody may enter) until `follow` gave the files
    to the new range. Whatever starts meanwhile (Podman after a reboot, `--restart`)
    then finds its data closed instead of writing beside half-moved files. How the
    folder was is written down first, with the container it waits for (`by`, see
    `settle`) and which ones were stopped for this (`ran`, see `_open_as_before`);
    closing twice keeps the first."""
    with records.locked(v.name), _root(v.folder) as root:
        if records.closed(v) is not None:
            return {"closed": False}
        info = os.fstat(root)
        uid, gid = disk.owner(info)
        attrs = {k: x.hex() for k, x in disk.xattrs(root).items() if k != CAPABILITY}
        records.keep_closed(v, {"uid": uid, "gid": gid, "mode": stat.S_IMODE(info.st_mode),
                                "xattrs": attrs, "by": by, "ran": ran or []})  # fmt: skip
        disk.chown_fd(root, info, 0, 0)
        disk.chmod_fd(root, 0)
        return {"closed": True}


def _reopen(v: Volume, root: int, records: Records, disk: Disk) -> None:
    folder = records.closed(v)
    if folder is None:
        return
    disk.chown_fd(root, os.fstat(root), folder["uid"], folder["gid"])
    for name, value in folder.get("xattrs", {}).items():
        disk.set_xattr(root, name, bytes.fromhex(value))
    disk.chmod_fd(root, folder["mode"])
    records.opened(v)


def _moved_folder(folder: dict[str, Any], old: Maps, new: Maps) -> dict[str, Any]:
    """A closed folder as it is to open in the new range."""
    attrs = {k: shift_acl(bytes.fromhex(x), old, new, ".").hex()
             for k, x in folder.get("xattrs", {}).items()}  # fmt: skip
    return {
        "uid": shift(folder["uid"], old.uid, new.uid, "."),
        "gid": shift(folder["gid"], old.gid, new.gid, "."),
        "mode": folder["mode"],
        "xattrs": attrs,
        "by": folder.get("by", ""),
    }


def open_again(v: Volume, records: Records, disk: Disk) -> dict[str, Any]:
    """Undo `close` when nothing was moved (a plan that failed before). While a move is
    half done the volume stays closed: the next `follow` finishes it."""
    with records.locked(v.name), _root(v.folder) as root:
        if records.moving(v) is not None or records.adopting(v) is not None:
            raise Refused("moving")
        _reopen(v, root, records, disk)
        return {"closed": False}


def follow(
    v: Volume,
    new: Maps,
    records: Records,
    disk: Disk,
    in_use: Callable[[], list[str]],
    by: str = "",
) -> dict[str, Any]:
    """Make the volume's files follow `new`: finish a move that was interrupted, then
    move from the recorded range, then open the volume (`close`). Without a record
    nothing is guessed: the files must already follow `new` (a new volume, or the same
    range again). A refusal leaves a closed volume closed."""
    check_pool(new)
    with records.locked(v.name), _root(v.folder) as root:
        if records.adopting(v) is not None:
            raise Refused("adopting")  # only the job that started it finishes it
        moved = skipped = 0
        started = records.moving(v)
        if started is not None:
            _not_in_use(in_use)
            done, left = apply(root, started["plan"], disk)
            moved, skipped = moved + done, skipped + left
            if "folder" in started:
                records.keep_closed(v, started["folder"])
            records.end_move(v, Maps.parse(started["to"]))
        old = records.owner(v)
        folder = records.closed(v)
        if old is None:
            _not_in_use(in_use)
            if (path := foreign(root, new, disk, folder)) is not None:
                raise Refused("unknown", path=path)
            records.keep(v, new)
        elif old != new:
            check_pool(old)
            _not_in_use(in_use)
            plan = survey(root, old, new, disk, closed=folder is not None)  # refuses first
            moving: dict[str, Any] = {}
            if folder is not None:
                moving["folder"] = _moved_folder(folder, old, new)
            records.start_move(v, new, plan, by=by, **moving)
            done, left = apply(root, plan, disk)
            moved, skipped = moved + done, skipped + left
            if folder is not None:
                records.keep_closed(v, moving["folder"])
            records.end_move(v, new)
        _reopen(v, root, records, disk)
        return {"moved": moved, "left": skipped}


def waits_for(v: Volume, records: Records) -> str | None:
    """The container a closed or half-moved volume waits for; None when it is open."""
    started = records.moving(v) or records.adopting(v)
    if started is not None:
        return str(started.get("by", ""))
    folder = records.closed(v)
    return None if folder is None else str(folder.get("by", ""))


def remember(v: Volume, maps: Maps, records: Records, disk: Disk) -> dict[str, Any]:
    """Before a container is removed: record its range for a volume that has no record
    yet, when the files follow it. A volume whose files do not is left unrecorded: the
    next `follow` then says so instead of moving them by a guess."""
    check_pool(maps)
    with records.locked(v.name):
        started = records.moving(v) or records.adopting(v)
        if records.owner(v) is not None or started is not None:
            return {"recorded": False}
        with _root(v.folder) as root:
            if foreign(root, maps, disk, records.closed(v)) is not None:
                return {"recorded": False}
        records.keep(v, maps)
        return {"recorded": True}


def _not_in_use(in_use: Callable[[], list[str]]) -> None:
    if running := in_use():
        raise Refused("in_use", containers=", ".join(sorted(running))[:200])


# --- data an earlier OpsTend left in another range (before #579) ---------------------------


def _single(mapping: IdMap) -> tuple[int, int] | None:
    """(host start, size) of a mapping that starts at 0 in one piece, as `--userns=auto`
    gives; None for anything else."""
    return (mapping[0][1], mapping[0][2]) if len(mapping) == 1 and mapping[0][0] == 0 else None


def lost_owner(root: int, new: Maps, disk: Disk, inside: tuple[int, int]) -> Maps | None:
    """The range the files of a volume follow when it is not the container's: an earlier
    container's range of the same size, found from the volume's own folder. Podman gave
    that folder the owner its mount point has in the image (`inside`, which the new
    container shows the same), so the old range starts that far below the folder's
    owner. None when the folder is the container's own, or when not every file fits
    that one range (then nothing can tell whose they were)."""
    uid, gid = _single(new.uid), _single(new.gid)
    if uid is None or gid is None:
        return None
    owner = disk.owner(os.fstat(root))
    if not in_pool(owner[0]) or _inside(owner[0], new.uid) is not None:
        return None
    old = Maps([(0, owner[0] - inside[0], uid[1])], [(0, owner[1] - inside[1], gid[1])])
    if not (in_pool(old.uid[0][1]) and in_pool(old.gid[0][1])):
        return None
    if not (in_pool(old.uid[0][1] + uid[1] - 1) and in_pool(old.gid[0][1] + gid[1] - 1)):
        return None
    return old if foreign(root, old, disk) is None else None


def measure(root: int, maps: Maps, disk: Disk) -> dict[str, int]:
    """How many entries of the volume do not follow `maps`, and their size."""
    files = size = 0
    for entry in _tree(root):
        if not _fits(*disk.owner(entry.info), maps):
            files += 1
            size += entry.info.st_size if stat.S_ISREG(entry.info.st_mode) else 0
    return {"files": files, "bytes": size}


def looks_lost(root: int, maps: Maps, disk: Disk) -> bool:
    """A quick look: the volume's own folder or one directly in it does not follow
    `maps` (data an earlier container left, see `lost_owner`)."""
    if not _fits(*disk.owner(os.fstat(root)), maps):
        return True
    with os.scandir(root) as found:
        for n, item in enumerate(found):
            if n >= 200:
                break
            if not _fits(*disk.owner(item.stat(follow_symlinks=False)), maps):
                return True
    return False


def give_back(
    v: Volume,
    new: Maps,
    records: Records,
    disk: Disk,
    in_use: Callable[[], list[str]],
    inside: tuple[int, int],
    by: str,
) -> dict[str, Any]:
    """The job "give the data back": the files of an earlier range move to the
    container's, like after an update (`follow`), with the volume closed meanwhile. A
    volume whose owner is recorded, or whose files fit no single range, is refused."""
    _not_in_use(in_use)
    with records.locked(v.name), _root(v.folder) as root:
        if records.moving(v) or records.closed(v) or records.adopting(v):
            raise Refused("moving")  # a start finishes that first (`settle`)
        if records.owner(v) is not None and records.owner(v) != new:
            raise Refused("recorded")
        if not looks_lost(root, new, disk) and foreign(root, new, disk) is None:
            return {"moved": 0, "left": 0}
        old = lost_owner(root, new, disk, inside)
        if old is None:
            raise Refused("unknown", path=foreign(root, new, disk) or ".")
        records.keep(v, old)
    close(v, records, disk, by=by)
    return follow(v, new, records, disk, in_use, by=by)


# --- what a copy without protection wrote (#689) -----------------------------------------


def take_back(root: int, maps: Maps, disk: Disk) -> tuple[int, list[dict[str, str]]]:
    """Give what a container without a user namespace of its own wrote into a volume
    (host IDs below `HOST_IDS`) to the same IDs of the original's range. The original
    keeps running: every step goes through descriptors, and no link is followed. Its
    own files lie in its range and are never touched. The volume's folder counts too:
    a copy that ran has made it root's. Returns (changed, what was left and why); a second run changes nothing."""
    moved, left = 0, []
    top, mount = os.fstat(root), disk.mount(root)
    uid, gid = disk.owner(top)
    if uid < HOST_IDS or gid < HOST_IDS:
        to_uid = _host(uid, maps.uid) if uid < HOST_IDS else uid
        to_gid = _host(gid, maps.gid) if gid < HOST_IDS else gid
        if to_uid is None or to_gid is None:
            left.append({"path": ".", "why": "range"})
        else:
            disk.give(root, to_uid, to_gid)
            disk.disarm(root, top.st_mode)
            moved += 1
    stack = [(os.dup(root), "")]
    try:
        while stack:
            folder, where = stack.pop()
            try:
                for name in sorted(os.listdir(folder)):
                    path = f"{where}/{name}" if where else name
                    try:
                        fd = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=folder)
                    except FileNotFoundError:
                        continue  # the original removed it meanwhile
                    try:
                        info = os.fstat(fd)
                        if info.st_dev != top.st_dev or disk.mount(fd) != mount:
                            left.append({"path": path, "why": "mount"})
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            stack.append((os.open(".", _DIR, dir_fd=fd), path))
                        uid, gid = disk.owner(info)
                        if uid >= HOST_IDS and gid >= HOST_IDS:
                            continue
                        kind = stat.S_IFMT(info.st_mode)
                        if kind not in (stat.S_IFREG, stat.S_IFDIR, stat.S_IFLNK):
                            left.append({"path": path, "why": "special"})
                            continue
                        if kind == stat.S_IFREG and info.st_nlink > 1:
                            left.append({"path": path, "why": "linked"})
                            continue
                        to_uid = _host(uid, maps.uid) if uid < HOST_IDS else uid
                        to_gid = _host(gid, maps.gid) if gid < HOST_IDS else gid
                        if to_uid is None or to_gid is None:
                            left.append({"path": path, "why": "range"})
                            continue
                        disk.give(fd, to_uid, to_gid)
                        if kind != stat.S_IFLNK:
                            disk.disarm(fd, info.st_mode)
                        moved += 1
                    finally:
                        os.close(fd)
            finally:
                os.close(folder)
    finally:
        for folder, _ in stack:
            os.close(folder)
    return moved, left


def reclaim(original: str, copy: str, disk: Disk) -> dict[str, Any]:
    """The volumes a copy without protection shares with its original. Everything is
    read from Podman here: the caller only names the two containers."""
    ours, theirs = container_facts(original), container_facts(copy)
    if ours is None or theirs is None or not ours[0] or ours[0] != theirs[0]:
        raise Refused("copy_other")
    # Only a stopped copy that has no range of its own.
    if theirs[1]:
        raise Refused("copy_runs")
    if theirs[2].uid or theirs[2].gid:
        raise Refused("copy_mapped")
    check_pool(ours[2])
    moved, left, done = 0, [], set()
    for name in sorted(ours[3] & theirs[3]):
        if not name.startswith(f"opstend-{ours[0]}-"):
            continue
        found = volume_facts(name)
        if found is None or found[0] != ours[0]:
            continue
        done.add(name)
        with _root(found[1].folder) as root:
            changed, stayed = take_back(root, ours[2], disk)
        moved += changed
        left += [{**x, "path": f"{name}/{x['path']}"} for x in stayed]
    return {
        "moved": moved,
        "left": left[:200],
        "more": max(0, len(left) - 200),
        # What the copy also mounts and nobody touched: the job names it to a person.
        "skipped": sorted(theirs[3] - done),
    }


# --- Podman and the command line (run as root by the agent) --------------------------------


def _podman(*args: str) -> Any:
    out = subprocess.run(
        ["podman", *args],  # noqa: S607
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if out.returncode != 0:
        return None
    return json.loads(out.stdout or "null")


def container_facts(container: str) -> tuple[str, bool, Maps, set[str]] | None:
    """(application, running, mappings, volumes it mounts) of an OpsTend container."""
    found = _podman("container", "inspect", "--format", "json", container)
    if not found:
        return None
    data = found[0]
    labels = (data.get("Config") or {}).get("Labels") or {}
    maps = (data.get("HostConfig") or {}).get("IDMappings") or {}
    mounts = {m.get("Name", "") for m in data.get("Mounts") or [] if m.get("Type") == "volume"}
    return (
        str(labels.get("opstend.workload", "")),
        bool((data.get("State") or {}).get("Running")),
        Maps(parse_idmap(maps.get("UidMap") or []), parse_idmap(maps.get("GidMap") or [])),
        mounts,
    )


def volume_facts(volume: str) -> tuple[str, Volume] | None:
    found = _podman("volume", "inspect", "--format", "json", volume)
    if not found:
        return None
    data = found[0]
    folder = str(data.get("Mountpoint", ""))
    if not folder.startswith("/") or not os.path.isdir(folder):
        return None
    labels = data.get("Labels") or {}
    return str(labels.get("opstend.workload", "")), Volume(
        volume, folder, str(data.get("CreatedAt", ""))
    )


def running_with(volume: str) -> list[str]:
    """Containers that run with this volume now."""
    out = subprocess.run(
        ["podman", "ps", "--filter", f"volume={volume}", "--format", "{{.Names}}"],  # noqa: S607
        check=False, capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    if out.returncode != 0:
        return ["?"]  # Podman could not say: as if something ran
    return out.stdout.split()


def mount_point_owner(container: str, volume: str, maps: Maps) -> tuple[int, int]:
    """The owner, inside the container, that its image gives the place the volume is
    mounted at: Podman gave a new volume's folder that owner (`lost_owner`). Root of
    the container where the image has no such folder, where a link is on the way, or
    where it cannot be read."""
    found = _podman("container", "inspect", "--format", "json", container)
    dest = next(
        (str(m.get("Destination", "")) for m in (found or [{}])[0].get("Mounts") or []
         if m.get("Name") == volume),
        "",
    )  # fmt: skip
    out = subprocess.run(
        ["podman", "mount", container],  # noqa: S607
        check=False, capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    if out.returncode != 0:
        return (0, 0)
    try:
        info = owner_below(out.stdout.strip(), dest)
        if info is None:
            return (0, 0)
        uid, gid = _inside(info.st_uid, maps.uid), _inside(info.st_gid, maps.gid)
        return (uid or 0, gid or 0)
    finally:
        subprocess.run(
            ["podman", "unmount", container],  # noqa: S607
            check=False, capture_output=True, text=True, timeout=120,
        )  # fmt: skip


def owner_below(top: str, dest: str) -> os.stat_result | None:
    """`dest` below the folder `top`, one part at a time from its descriptor, never
    following a link (the container's file system decides what a link means, not the
    host's); None for a link, a missing part or anything else odd."""
    parts = [x for x in dest.split("/") if x]
    if not top.startswith("/") or not parts or any(x in (".", "..") for x in parts):
        return None
    try:
        fd = os.open(top, _DIR)
    except OSError:
        return None
    try:
        for part in parts[:-1]:
            try:
                nxt = os.open(part, _DIR, dir_fd=fd)  # O_NOFOLLOW: a link fails here
            except OSError:
                return None
            os.close(fd)
            fd = nxt
        try:
            info = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
        except OSError:
            return None
        return None if stat.S_ISLNK(info.st_mode) else info
    finally:
        os.close(fd)


def look(
    v: Volume, maps: Maps, disk: Disk, inside: tuple[int, int], quick: bool = False
) -> dict[str, Any]:
    """`quick`: only whether data looks lost (`looks_lost`), without walking the volume."""
    with _root(v.folder) as root:
        if not looks_lost(root, maps, disk):
            return {"lost": False}
        if quick:
            return {"lost": True}
        known = lost_owner(root, maps, disk, inside) is not None
        return {"lost": True, "known": known, **measure(root, maps, disk)}


def stop(container: str) -> None:
    subprocess.run(
        ["podman", "stop", "--time", str(GRACE_S), container],  # noqa: S607
        check=False, capture_output=True, text=True, timeout=120,
    )  # fmt: skip


ACTIONS = ("prepare", "follow", "remember", "open", "settle", "forget", "look", "give_back")
REFUSED = 3  # the exit code of a refusal


# How long a container may take to end and save its data: what it asks for itself, at least
# what the other ways of OpsTend to stop an application give it, and no longer than a step
# of a plan may take.
GRACE_S, LONGEST_S = 30, 600


def _that_save(app: str, container: str, volumes: list[Volume]) -> list[str]:
    """The containers of `app` that run with these volumes now: `container` and what shares
    its data. Each of them could not save anything any more once the data is closed."""
    names = {container, *(n for v in volumes for n in running_with(v.name))}
    found = {n: container_facts(n) for n in sorted(names) if re.fullmatch(CONTAINER, n)}
    return [n for n, facts in found.items() if facts is not None and facts[0] == app and facts[1]]


def stop_to_save(containers: list[str]) -> list[str]:
    """Before the data of running containers is closed: end them, so that they write what
    they still keep in memory. Refuses when one does not end, and lets the others run on.
    Returns their IDs: another container may have their name when they start again."""
    grace, ids = GRACE_S, []
    for name in containers:
        found = (_podman("container", "inspect", "--format", "json", name) or [{}])[0]
        asked = (found.get("Config") or {}).get("StopTimeout")
        grace = max(grace, min(int(asked or 0), LONGEST_S))
        ids.append(str(found.get("Id") or name))
    with contextlib.suppress(subprocess.TimeoutExpired):  # what still runs is looked at below
        subprocess.run(
            ["podman", "stop", "--time", str(grace), *containers],  # noqa: S607
            check=False, capture_output=True, text=True, timeout=grace + 120,
        )  # fmt: skip
    if any((now := container_facts(name)) is not None and now[1] for name in containers):
        _run_again(ids)
        raise Refused("runs_on")
    return ids


def _run_again(containers: list[str]) -> None:
    """Start what was stopped to save its data, as far as it is still there."""
    for name in containers:
        there = container_facts(name)
        if there is not None and not there[1]:
            subprocess.run(
                ["podman", "start", name],  # noqa: S607
                check=False, capture_output=True, text=True, timeout=300,
            )  # fmt: skip


def _close_all(
    container: str, volumes: list[Volume], records: Records, disk: Disk, app: str
) -> dict[str, Any]:
    """The end of `prepare`: what runs with the data saves it and ends, then it is closed.
    If that fails half way, everything is as before."""
    running = _that_save(app, container, volumes)
    ran = stop_to_save(running) if running else []
    try:
        return {v.name: close(v, records, disk, by=container, ran=ran) for v in volumes}
    except BaseException:
        _open_as_before(volumes, records, disk, ran)
        raise


def _open_as_before(
    volumes: list[Volume], records: Records, disk: Disk, ran: list[str] | None = None
) -> dict[str, Any]:
    """`open`: every volume first, then the containers that were stopped for closing them."""
    noted = [n for v in volumes for n in (records.closed(v) or {}).get("ran") or []]
    out = {v.name: open_again(v, records, disk) for v in volumes}
    _run_again(list(dict.fromkeys([*(ran or []), *noted])))
    return out


def settle(
    container: str,
    facts: tuple[str, bool, Maps, set[str]],
    records: Records,
    disk: Disk,
) -> dict[str, Any]:
    """Before a container starts: finish what a plan left between `prepare` and `follow`
    (the agent died, the host rebooted). Its volumes that are closed or half moved for
    it are given to it now; a container Podman started meanwhile (`--restart=always`
    at boot) is stopped for that first. Volumes that wait for nothing, or for another
    container, are left alone: a start is then only a start."""
    app, running, maps, mounted = facts
    waiting: list[Volume] = []
    for name in sorted(mounted):
        found = volume_facts(name)
        if found is None or not found[0] or found[0] != app:
            continue
        if not name.startswith(f"opstend-{app}-"):
            continue
        if waits_for(found[1], records) == container:
            waiting.append(found[1])
    if not waiting:
        return {"volumes": {}}
    if running:
        stop(container)
    out: dict[str, Any] = {}
    for v in waiting:
        out[v.name] = follow(v, maps, records, disk, partial(running_with, v.name), by=container)
    return {"volumes": out}


def handle(
    request: dict[str, Any], records: Records | None = None, disk: Disk | None = None
) -> dict[str, Any]:
    """`{"action": …, "container": name, "volumes": [names]}`, actions:

    * ``prepare`` before the container is made: `remember` while it still exists, let what
      runs with the data save it and end (`stop_to_save`), then `close` each volume;
    * ``follow`` after it was made, before it starts;
    * ``remember`` before it is removed;
    * ``open`` undoes `prepare` when the plan failed before anything moved, and starts what
      was stopped for it again;
    * ``settle`` before a container starts: `follow` for what waits for it (no volumes
      asked: the container's own are looked at);
    * ``forget`` after volumes were deleted: their records go, of a volume that is gone
      only;
    * ``look`` changes nothing: which volumes hold data of an earlier range (`looks_lost`),
      how much, and whether its owner can be told;
    * ``give_back`` with the container stopped: such data moves to its range
      (`give_back`).
    """
    records, disk = records or Records(), disk or Disk()
    action, container = request.get("action"), str(request.get("container", ""))
    from opstend.workloads import volume_adopt

    if action in volume_adopt.ACTIONS:
        return volume_adopt.handle(request, records, disk)
    volumes = request.get("volumes")
    if action == "reclaim":
        copy = str(request.get("copy", ""))
        if not re.fullmatch(CONTAINER, container) or not re.fullmatch(CONTAINER, copy):
            raise Refused("request")
        return reclaim(container, copy, disk)
    if action not in ACTIONS or not re.fullmatch(CONTAINER, container):
        raise Refused("request")
    if action == "settle":
        made = container_facts(container)
        if made is None or not made[0]:
            raise Refused("request")
        return settle(container, made, records, disk)
    if (
        not isinstance(volumes, list)
        or not volumes
        or not all(isinstance(x, str) and VOLUME.fullmatch(x) for x in volumes)
    ):
        raise Refused("request")
    if action == "forget":
        gone = [name for name in volumes if volume_facts(name) is None]
        return {"forgotten": [name for name in gone if records.forget(name)]}
    facts = container_facts(container)
    if facts is None and action in ("follow", "remember", "look", "give_back"):
        if action == "remember":
            return {"volumes": {}}  # nothing to remember: the container is gone already
        raise Refused("request")
    out: dict[str, Any] = {}
    asked: list[Volume] = []
    for name in volumes:
        found = volume_facts(name)
        if found is None or not name.startswith(f"opstend-{found[0]}-") or not found[0]:
            raise Refused("request", volume=name)
        app, v = found
        if facts is not None and (facts[0] != app or name not in facts[3]):
            raise Refused("request", volume=name)
        if facts is None and not container.startswith(f"{app}-"):
            # Not made yet (or gone): only its own application's volumes, by name.
            raise Refused("request", volume=name)
        asked.append(v)
        if action in ("look", "give_back"):
            if facts is None:
                raise Refused("request")
            quick = action == "look" and request.get("quick") is True
            inside = (0, 0) if quick else mount_point_owner(container, name, facts[2])
            if action == "look":
                out[name] = look(v, facts[2], disk, inside, quick=request.get("quick") is True)
                continue
            running = facts[1]

            def busy(name: str = name, running: bool = running) -> list[str]:
                return [*running_with(name), *([container] if running else [])]

            out[name] = give_back(v, facts[2], records, disk, busy, inside, by=container)
            continue
        if action in ("prepare", "remember") and facts is not None:
            out[name] = remember(v, facts[2], records, disk)
        if action != "follow":
            continue
        if facts is None:
            raise Refused("request")
        running = facts[1]

        def in_use(name: str = name, running: bool = running) -> list[str]:
            return [*running_with(name), *([container] if running else [])]

        out[name] = follow(v, facts[2], records, disk, in_use, by=container)
    # Only once every volume was looked at: a refusal leaves the application running.
    if action == "prepare":
        for name, closed in _close_all(container, asked, records, disk, app).items():
            out[name] = {**out.get(name, {}), **closed}
    if action == "open":
        out = _open_as_before(asked, records, disk)
    return {"volumes": out}


def cli() -> int:
    """`opstend volume-owner`: the request as one line of JSON on standard input. On a
    refusal it prints {"refused": reason, ...} and ends with 3."""
    try:
        request = json.loads(sys.stdin.readline() or "{}")
        if not isinstance(request, dict):
            raise Refused("request")
        print(json.dumps(handle(request)))
        return 0
    except Refused as exc:
        print(json.dumps({"refused": exc.reason, **exc.details}), file=sys.stderr)
        return REFUSED


def explain(stderr: str, service: str) -> str:
    """What a refusal means, for people (the core translates; the host only names it)."""
    from opstend.i18n import tr

    try:
        said = json.loads(stderr.strip().splitlines()[-1])
    except (ValueError, IndexError):
        said = {}
    reason = said.get("refused") if isinstance(said, dict) else None
    path = str(said.get("path", ""))[:120] if isinstance(said, dict) else ""
    if reason == "unknown" or reason == "foreign":
        return tr(
            "The data of {service} belongs to a user range its container does not have, so it could not write it. OpsTend changed nothing. Where it can tell whose the files were, it offers a job to give them back; otherwise restoring the newest backup gives the data its right owner. (First such file: {path})",
            service=service, path=path or "–",
        )  # fmt: skip
    if reason == "adopting":
        return tr(
            "The data of {service} is being moved to a new container. Finish that job first.",
            service=service,
        )
    if reason == "stranger":
        return tr(
            "{name} uses the same data and was not made by OpsTend. Remove it first; nothing was changed.",
            name=str(said.get("name", ""))[:120],
        )  # fmt: skip
    if reason == "other_volume":
        return tr(
            "{name} does not use the same volumes as {service}, so they cannot be moved together. Nothing was changed.",
            name=str(said.get("name", ""))[:120], service=service,
        )  # fmt: skip
    if reason == "host_access":
        return tr(
            "{name} reaches folders, the network or everything of the host, which a protected container may not. Nothing was changed.",
            name=str(said.get("name", ""))[:120],
        )  # fmt: skip
    if reason == "mounted":
        return tr(
            "Something is mounted inside the data of {service}. Nothing was changed. (Place: {path})",
            service=service, path=path or "–",
        )  # fmt: skip
    if reason == "disk":
        return tr(
            "The host did not let OpsTend change the owner of a file of {service}: {why}",
            service=service, why=str(said.get("why", ""))[:200] or "–",
        )  # fmt: skip
    if reason == "outside":
        return tr(
            "A file of {service} belongs to a user that its new container does not have: the new container got a smaller user range. OpsTend changed nothing. (File: {path})",
            service=service, path=path or "–",
        )  # fmt: skip
    if reason == "in_use":
        return tr(
            "The data of {service} could not be given to its new container: other containers use it right now ({containers}). Try again when they are done.",
            service=service, containers=str(said.get("containers", ""))[:200] or "–",
        )  # fmt: skip
    if reason == "runs_on":
        return tr(
            "{service} did not end when it was told to, so its container was not replaced: it could not have saved its data. Nothing was changed. Try again, or restart its host first.",
            service=service,
        )  # fmt: skip
    if reason == "moving":
        return tr(
            "The data of {service} is only partly given to its new container; it stays closed to every container until that is finished. Start the application again to finish it.",
            service=service,
        )  # fmt: skip
    if reason == "recorded":
        return tr(
            "The owner of the data of {service} is recorded: a start or an update gives it to its container, no job is needed for it.",
            service=service,
        )  # fmt: skip
    if reason == "changed":
        return tr(
            "The data of {service} changed while OpsTend gave it to its new container. Nothing should run with it meanwhile; try again.",
            service=service,
        )  # fmt: skip
    if reason == "copy_runs":
        return tr(
            "The old copy {service} still runs, so its files cannot be given to another user. Stop it, then try again.",
            service=service,
        )  # fmt: skip
    if reason == "copy_mapped":
        return tr(
            "The old copy {service} already has a user range of its own, so there is nothing to create anew. Look for findings again.",
            service=service,
        )  # fmt: skip
    if reason == "copy_other":
        return tr(
            "The old copy {service} and its original do not belong to the same application, so no files are given from one to the other. Remove the old copy instead.",
            service=service,
        )  # fmt: skip
    if reason == "request" and said.get("volume"):
        return tr(
            "The data of {service} could not be given to its new container: the volume {volume} exists, but was not made for this application. OpsTend changed nothing. Remove or rename that volume on the host, then try again.",
            service=service, volume=str(said["volume"])[:80],
        )  # fmt: skip
    return tr(
        "The data of {service} could not be given to its new container: {why}",
        service=service, why=(stderr.strip()[:200] or "–"),
    )  # fmt: skip
