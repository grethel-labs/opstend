"""Copy a Podman volume to another host while keeping its ownership meaningful.

Every container runs in its own user namespace, so files on disk are owned by IDs
that differ from host to host. The export therefore stores *container* IDs and the
import translates them into the target container's range.

A copy runs in two passes: the first one while the service is running, the second
one after it stopped, which only sends what changed since. The stream is a tar
archive whose last member is the manifest of the source; a stream without it is
incomplete and is rejected before anything gets deleted.

A sparse file is sent in full, with its holes named in a PAX header: a receiver of an
earlier release ignores the header and writes the file in full, a newer one leaves the
holes out (see `sparse`).

A backup kept with restic (see `backup_store`) is received into the application's working
copy on the keeping host. The source then remembers the manifest of the copy it last
sent there, so that the first pass of the next backup sends only what changed since.

Export and import run as root (``opstend volume-export`` / ``volume-import``
through the host agent). The import never follows symbolic links, so content
inside a volume cannot redirect writes outside of it.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import time
from collections.abc import Iterator
from typing import IO, Any

from opstend.i18n import tr
from opstend.workloads import sparse

# The second name is the data volume of the Directory's VM (`directory_serve.VOLUME`),
# which is copied whole and brought back.
VOLUME = re.compile(r"^(?:opstend-[a-z0-9][a-z0-9_.-]{0,120}|directory-ipa-data)$")
# A data volume of an application's Proxmox container: lxc:<container>/<volume name>. Its
# folder is on this host while the container is mounted (see `volume_folder`).
LXC_VOLUME = re.compile(r"^lxc:([a-z0-9][a-z0-9-]{0,62})/([a-z0-9][a-z0-9_.-]{0,60})$")
# One volume inside a backup: backup:<application>/<backup>/<volume>. A backup is a plain
# directory tree with the container's user IDs, readable by root only.
BACKUP = re.compile(
    r"^backup:([a-z0-9][a-z0-9-]{0,40})/([a-z0-9]{8,32})/(opstend-[a-z0-9][a-z0-9_.-]{0,120})$"
)
BACKUP_ROOT = "/var/lib/opstend-backups"
MANIFEST = ".opstend-manifest.json"
# What stopped the source, as the last entry of a copy. Its name leaves the folder, so a
# receiver of an earlier release refuses the copy instead of writing it.
ERROR = "../.opstend-error"
ERROR_SIZE = 3000  # room for the longest reason: an owner and how to mend it
PASSED_ON = ERROR_SIZE + 200  # what agents and nodes hand on of an error: never a cut command
UNKNOWN_OWNER = (
    "{file} belongs to user {uid} and group {gid} of the server, which its container does "
    "not know, so it cannot be copied. On that server, with the application stopped: {commands}"
)
_VALUES = "opstend-unknown-owner="
_HEARD = re.compile(r"(?:ValueError: )?the source could not read the data: " + re.escape(_VALUES))
LXC_ROOT = "/var/lib/lxc"  # where Proxmox mounts a container that stands
# In an application's backup folder, names that are never a backup's id: the working copy
# of its newest backup, what that copy holds, and the restic repository of its backups.
MIRROR = ".current"
MIRROR_STATE = ".current.json"
REPOSITORY = ".repository"
# On the application's host: the manifest of the copy last sent to the working copy,
# by volume and backup id.
SENT = ".sent"
BACKUP_ID = re.compile(r"[a-z0-9]{8,32}")
_WORKLOAD = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
# Files changed this close to the previous pass are always sent again: file system
# timestamps are coarse, so a write in the same instant could look unchanged.
RECENT_NS = 2_000_000_000
HOLES = "OPSTEND.holes"
BLOCK = 1024 * 1024

IdMap = list[tuple[int, int, int]]  # (id in container, id on host, how many)
# A copy that may be left out (a cache for a sandbox) keeps this much of the file system
# free: the larger of the two. The applications on the host need their room more.
KEEP_FREE_BYTES = 2_000_000_000
KEEP_FREE_SHARE = 0.1


def parse_idmap(entries: list[str]) -> IdMap:
    """Podman's `IDMappings` entries, for example "0:2147483647:1884"."""
    out: IdMap = []
    for entry in entries:
        inside, host, size = (int(x) for x in str(entry).split(":"))
        if inside < 0 or host < 0 or size <= 0:
            raise ValueError(f"invalid ID mapping {entry!r}")
        out.append((inside, host, size))
    return out


def to_container(ident: int, mapping: IdMap) -> int:
    for inside, host, size in mapping:
        if host <= ident < host + size:
            return inside + ident - host
    return 0 if mapping else ident  # created by the host (root of the volume)


def to_host(ident: int, mapping: IdMap) -> int:
    if not mapping:
        return ident
    for inside, host, size in mapping:
        if inside <= ident < inside + size:
            return host + ident - inside
    raise ValueError(f"user {ident} does not exist in the target container")


def backup_directory(workload: str, backup: str) -> str:
    if not _WORKLOAD.fullmatch(workload) or not BACKUP_ID.fullmatch(backup):
        raise ValueError("not a backup")
    return os.path.join(BACKUP_ROOT, workload, backup)


def workload_directory(workload: str) -> str:
    """Where the backups of one application are kept on this host."""
    if not _WORKLOAD.fullmatch(workload):
        raise ValueError("not an application")
    return os.path.join(BACKUP_ROOT, workload)


def mirror_directory(workload: str) -> str:
    return os.path.join(workload_directory(workload), MIRROR)


def mirror_state(workload: str) -> dict[str, Any]:
    """{"backup": id, "phase": "writing" | "complete"}, or {} without a working copy."""
    path = os.path.join(workload_directory(workload), MIRROR_STATE)
    try:
        with open(path) as handle:
            found = json.load(handle)
    except (FileNotFoundError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def backup_source(workload: str, backup: str) -> str | None:
    """The folder that holds a backup on this host as plain files: its own folder (a
    backup of version 1.0, one brought back from outside, or one taken out of the
    repository for a while), or the working copy while that holds exactly this backup.
    """
    plain = backup_directory(workload, backup)
    if os.path.isdir(plain):
        return plain
    state = mirror_state(workload)
    if state.get("backup") == backup and state.get("phase") == "complete":
        mirror = mirror_directory(workload)
        if os.path.isdir(mirror):
            return mirror
    return None


def delete_backup(workload: str, backup: str) -> bool:
    path = backup_directory(workload, backup)
    if not os.path.isdir(path):
        return False
    shutil.rmtree(path)
    with contextlib.suppress(OSError):  # the application's folder, once empty
        os.rmdir(os.path.dirname(path))
    return True


def private_root() -> None:
    # Only root may look inside: the files belong to users that mean nothing on this
    # host, and some may be set-user-ID inside the application.
    os.makedirs(BACKUP_ROOT, mode=0o700, exist_ok=True)
    os.chmod(BACKUP_ROOT, 0o700)


def _backup_path(match: re.Match[str], create: bool, mirror: bool = False) -> str:
    workload, backup, volume = match.groups()
    backup_directory(workload, backup)  # checks the names
    if mirror:
        # Into the working copy, and only while it is being written for this backup.
        state = mirror_state(workload)
        if state.get("backup") != backup or state.get("phase") != "writing":
            raise ValueError("the working copy is not open for this backup")
        path = os.path.join(mirror_directory(workload), volume)
        if create:
            private_root()
            os.makedirs(path, mode=0o700, exist_ok=True)
    elif create:
        path = os.path.join(backup_directory(workload, backup), volume)
        private_root()
        os.makedirs(path, mode=0o700, exist_ok=True)
    else:
        folder = backup_source(workload, backup)
        path = os.path.join(folder, volume) if folder else ""
    if not path or not os.path.isdir(path):
        raise ValueError("this backup is not on this machine")
    return path


def volume_path(name: str, create: bool = False, mirror: bool = False) -> str:
    """The directory of an OpsTend volume, or of a volume in a backup, on this host.
    `mirror` writes a backup into the application's working copy (see `backup_store`).
    """
    found = BACKUP.fullmatch(name)
    if found:
        return _backup_path(found, create, mirror)
    if not VOLUME.fullmatch(name):
        raise ValueError("not an OpsTend volume")
    out = subprocess.run(
        ["podman", "volume", "inspect", "--format", "{{.Mountpoint}}", name],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if not out.startswith("/") or not os.path.isdir(out):
        raise ValueError(f"volume {name} has no data directory")
    return out


@contextlib.contextmanager
def volume_folder(name: str, create: bool = False, mirror: bool = False) -> Iterator[str]:
    """The directory of a volume for the time it is read or written: `volume_path`, or for
    a data volume of a Proxmox container its folder, mounted for that time."""
    found = LXC_VOLUME.fullmatch(name)
    if found is None:
        yield volume_path(name, create=create, mirror=mirror)
        return
    from opstend.proxmox import lxc_guest

    try:
        with lxc_guest.volume_dir(lxc_guest.real_ctx(), found[1], found[2]) as place:
            yield str(place)
    except lxc_guest.Refused as exc:
        raise ValueError(str(exc)) from exc


def _walk(root: str, rel: str = "") -> Iterator[tuple[str, os.stat_result]]:
    with os.scandir(os.path.join(root, rel) if rel else root) as entries:
        for entry in sorted(entries, key=lambda e: e.name):
            path = f"{rel}/{entry.name}" if rel else entry.name
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue  # removed while the service is running
            yield path, info
            if stat.S_ISDIR(info.st_mode):
                try:
                    yield from _walk(root, path)
                except FileNotFoundError:
                    continue


def _signature(info: os.stat_result) -> list[int]:
    return [
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        info.st_uid,
        info.st_gid,
    ]


def _pieces(at: int, count: int, holes: sparse.Holes) -> Iterator[tuple[int, int, bool]]:
    """(from, to, is a hole) of the `count` bytes at `at`, as offsets within them."""
    done = 0
    for offset, length in holes:
        start, end = max(offset - at, 0), min(offset + length - at, count)
        if start >= end:
            continue
        if start > done:
            yield done, start, False
        yield start, end, True
        done = end
    if done < count:
        yield done, count, False


def _zeros(data: bytes | memoryview) -> bool:
    return data == bytes(len(data))


class _Exact(io.RawIOBase):
    """Exactly `size` bytes of a file that may change while it is read. Where a hole was
    named, zeros are sent; `filled` says that the file had something else there."""

    def __init__(self, handle: IO[bytes], size: int, holes: sparse.Holes) -> None:
        self.handle, self.left, self.size, self.holes = handle, size, size, holes
        self.filled = False

    def readable(self) -> bool:
        return True

    def read(self, count: int = -1) -> bytes:
        count = self.left if count < 0 else min(count, self.left)
        data = self.handle.read(count)
        if len(data) < count:  # shrunk: pad; the second pass sends the final content
            data += b"\0" * (count - len(data))
        for start, end, hole in _pieces(self.size - self.left, len(data), self.holes):
            if hole and not _zeros(data[start:end]):  # written since the holes were looked up
                data = data[:start] + bytes(end - start) + data[end:]  # as announced
                self.filled = True
        self.left -= len(data)
        return data


def send_error(out: IO[bytes], text: str) -> None:
    """Tell the receiver of a copy why there is none."""
    body = text[:ERROR_SIZE].encode()
    with tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        end = tarfile.TarInfo(ERROR)
        end.size = len(body)
        tar.addfile(end, io.BytesIO(body))


def _commands(folder: str, vmid: Any, uid: int | None, gid: int | None, base: int) -> str:
    """What mends an owner. A person runs it as root: it carries the folder of a volume and
    numbers, never a name the application chose, and follows no link inside the folder."""
    mend = [
        f"`find {shlex.quote(folder)} -xdev -{test} {ident} -execdir {tool} -h {base} {{}} +`"
        for test, tool, ident in (("uid", "chown", uid), ("gid", "chgrp", gid))
        if ident is not None
    ]
    return " ".join([f"`pct mount {vmid}`", *mend, f"`pct unmount {vmid}`"])


class OwnerUnknown(ValueError):
    """A file whose owner the container does not know. `values` are what travels to the
    leader: numbers, the folder and the file's name, never a command."""

    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values
        super().__init__(
            UNKNOWN_OWNER.format(
                **values,
                commands=_commands(
                    values["folder"],
                    "<ID>" if values["vmid"] is None else values["vmid"],
                    values["uid"] if values["mend_uid"] else None,
                    values["gid"] if values["mend_gid"] else None,
                    values["base"],
                ),
            )
        )


def _printable(name: str) -> str:
    shown = name if name.isprintable() else ascii(name)
    if len(shown) > 120:  # the end names the file
        shown = "…" + shown[-120:]
    return shown.replace("`", "'")


def _unknown_owner(root: str, full: str, info: os.stat_result, idmap: IdMap) -> OwnerUnknown:
    """What stands in the way of a copy of `full`."""
    found = re.search(r"/(\d+)/rootfs(?:/|$)", root)
    return OwnerUnknown(
        {
            "vmid": int(found[1]) if found else None,
            "folder": os.path.normpath(root),
            "uid": info.st_uid,
            "gid": info.st_gid,
            "mend_uid": not _named(info.st_uid, idmap),
            "mend_gid": not _named(info.st_gid, idmap),
            "base": idmap[0][1],
            "file": _printable(full),
        }
    )


def told(exc: BaseException) -> str:
    """What the receiver of a copy hears. Values stand at the very start, where no name of
    a file can put them; agents and nodes hand the line on as it is."""
    text = str(getattr(exc, "stderr", "") or exc).strip()
    if isinstance(exc, OwnerUnknown):
        return f"{_VALUES}{json.dumps(exc.values)} {text}"
    return text.replace(_VALUES, "opstend unknown owner ")


def _number(value: Any) -> bool:
    return type(value) is int and value >= 0


def _checked_commands(values: Any) -> str | None:
    """The command for what another node said, built here; None if anything is off."""
    if not isinstance(values, dict):
        return None
    vmid, folder = values.get("vmid"), values.get("folder")
    uid, gid, base = (values.get(key) for key in ("uid", "gid", "base"))
    if not all(_number(x) for x in (vmid, uid, gid, base)) or not isinstance(folder, str):
        return None
    if not folder.isprintable() or "`" in folder or os.path.normpath(folder) != folder:
        return None
    if not f"{folder}/".startswith(f"{LXC_ROOT}/{vmid}/rootfs/"):
        return None
    return _commands(
        folder,
        vmid,
        uid if values.get("mend_uid", True) else None,
        gid if values.get("mend_gid", True) else None,
        values["base"],
    )


def explained(message: str) -> str | None:
    """A known reason at the start of an error that came through the chain, to be
    translated. Anywhere else the same words are only text, perhaps a file's name."""
    heard = _HEARD.match(message)
    if not heard:
        return None
    try:
        values, _ = json.JSONDecoder().raw_decode(message, heard.end())
    except ValueError:
        values = None
    commands = _checked_commands(values)
    if commands is None:
        return tr(
            "A file of the application belongs to a user its container does not know, so "
            "it cannot be copied. The log of OpsTend on the server that holds it says which."
        )
    return tr(
        UNKNOWN_OWNER,
        file=_printable(str(values.get("file", ""))),
        uid=values["uid"],
        gid=values["gid"],
        commands=commands,
    )


def from_older_node(detail: str) -> bool:
    """Whether a node of an earlier release refused the entry that says why."""
    return detail.removeprefix("ValueError: ") == f"unsafe path in the copy: {ERROR!r}"


def _named(ident: int, idmap: IdMap) -> bool:
    return any(host <= ident < host + size for _, host, size in idmap)


def export(
    root: str,
    out: IO[bytes],
    idmap: IdMap,
    previous: dict[str, Any] | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Write the tar stream of `root`; returns the manifest that ends it. With `strict`, a
    file of a user that `idmap` does not name ends the copy (else it becomes root's)."""
    started = time.time_ns()
    known: dict[str, list[int]] = (previous or {}).get("files", {})
    recent = int((previous or {}).get("started", 0)) - RECENT_NS
    manifest: dict[str, list[int]] = {}
    with tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        top = os.stat(root)
        entries = [(".", top), *_walk(root)]
        for path, info in entries:
            kind = info.st_mode
            if stat.S_ISSOCK(kind) or stat.S_ISCHR(kind) or stat.S_ISBLK(kind):
                continue  # recreated by the service itself
            if strict and not (_named(info.st_uid, idmap) and _named(info.st_gid, idmap)):
                if path == "lost+found" and not os.listdir(os.path.join(root, path)):
                    continue  # the file system's own, made again by a check of it
                raise _unknown_owner(root, os.path.join(root, path), info, idmap)
            signature = _signature(info)
            manifest[path] = signature
            unchanged = known.get(path) == signature and info.st_mtime_ns < recent
            if unchanged and not stat.S_ISDIR(kind):
                continue
            # Owner, mode and time only: no extended attributes or ACLs. Do not add ACLs
            # as they are: they name host user ids, and a container with another id range
            # cannot use them (FreeIPA's ipa-dnskeysyncd then does not start).
            member = tarfile.TarInfo(path)
            member.mode = stat.S_IMODE(kind)
            member.uid = to_container(info.st_uid, idmap)
            member.gid = to_container(info.st_gid, idmap)
            member.pax_headers = {"OPSTEND.mtime_ns": str(info.st_mtime_ns)}
            full = os.path.join(root, path)
            try:
                if stat.S_ISDIR(kind):
                    member.type = tarfile.DIRTYPE
                    tar.addfile(member)
                elif stat.S_ISLNK(kind):
                    member.type = tarfile.SYMTYPE
                    member.linkname = os.readlink(full)
                    tar.addfile(member)
                elif stat.S_ISFIFO(kind):
                    member.type = tarfile.FIFOTYPE
                    tar.addfile(member)
                else:
                    with open(os.open(full, os.O_RDONLY | os.O_NOFOLLOW), "rb") as handle:
                        member.size = os.fstat(handle.fileno()).st_size
                        if found := sparse.holes(handle.fileno(), member.size):
                            member.pax_headers[HOLES] = sparse.encode(found)
                        data = _Exact(handle, member.size, found)
                        tar.addfile(member, data)
                        if data.filled:
                            # There was data where the map had a hole. The same file once
                            # more, in full: it replaces the first at any receiver.
                            handle.seek(0)
                            member.pax_headers = {"OPSTEND.mtime_ns": str(info.st_mtime_ns)}
                            member.size = os.fstat(handle.fileno()).st_size
                            tar.addfile(member, _Exact(handle, member.size, []))
            except FileNotFoundError:
                del manifest[path]
        result = {"started": started, "files": manifest}
        body = json.dumps(result).encode()
        end = tarfile.TarInfo(MANIFEST)
        end.size = len(body)
        tar.addfile(end, io.BytesIO(body))
    return result


def data_size(manifest: dict[str, Any]) -> int:
    """How many bytes the regular files of a manifest hold: the size of the data, however
    little of it a pass had to send.
    """
    total = 0
    for signature in (manifest or {}).get("files", {}).values():
        if len(signature) >= 2 and stat.S_ISREG(int(signature[0])):
            total += int(signature[1])
    return total


def _sent_path(volume: str, backup: str) -> str:
    if not VOLUME.fullmatch(volume) or not BACKUP_ID.fullmatch(backup):
        raise ValueError("not a backup of a volume")
    return os.path.join(BACKUP_ROOT, SENT, volume, f"{backup}.json")


def sent_manifest(volume: str, backup: str) -> dict[str, Any] | None:
    """The manifest this host sent last for `volume` into backup `backup`, if it kept it."""
    try:
        with open(_sent_path(volume, backup)) as handle:
            found = json.load(handle)
    except (FileNotFoundError, ValueError):
        return None
    return found if isinstance(found, dict) and isinstance(found.get("files"), dict) else None


def remember_sent(volume: str, backup: str, manifest: dict[str, Any]) -> None:
    """Keep the manifest of the copy just sent, and only that one, for the next backup."""
    path = _sent_path(volume, backup)
    private_root()
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    for old in os.listdir(folder):
        os.unlink(os.path.join(folder, old))
    partial = f"{path}.part"
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with open(fd, "w") as handle:
        json.dump(manifest, handle)
    os.replace(partial, path)


def _parts(name: str) -> list[str]:
    parts = name.split("/")
    if name.startswith("/") or any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"unsafe path in the copy: {name!r}")
    return parts


def _remove(parent: int, name: str) -> None:
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(info.st_mode):
        shutil.rmtree(name, dir_fd=parent)
    else:
        os.unlink(name, dir_fd=parent)


def _open_dir(parent: int, name: str) -> int:
    """Enter a directory without following links; anything else in the way is replaced."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        return os.open(name, flags, dir_fd=parent)
    except FileNotFoundError:
        os.mkdir(name, 0o700, dir_fd=parent)
    except (NotADirectoryError, OSError):
        _remove(parent, name)
        os.mkdir(name, 0o700, dir_fd=parent)
    return os.open(name, flags, dir_fd=parent)


def _parent_of(root: int, parts: list[str]) -> int:
    current = os.dup(root)
    for part in parts[:-1]:
        following = _open_dir(current, part)
        os.close(current)
        current = following
    return current


def _free_and_reserve(info: os.statvfs_result) -> tuple[int, int]:
    """Free bytes of a file system, and how many of them a copy that may be left out
    leaves for the applications."""
    if not info.f_blocks:  # some file systems answer with zeros: unknown, not full
        raise ValueError("the size of the file system is not told")
    free = info.f_bavail * info.f_frsize
    return free, max(KEEP_FREE_BYTES, int(info.f_blocks * info.f_frsize * KEEP_FREE_SHARE))


def _room(directory: int, wanted: int) -> None:
    """Refuse to write `wanted` bytes when less than the reserve would stay free."""
    free, keep = _free_and_reserve(os.fstatvfs(directory))
    if free - wanted < keep:
        raise ValueError(
            f"not enough free space: {free / 1e9:.1f} GB free, {keep / 1e9:.1f} GB must stay free"
        )


def _mount_of(path: str) -> str:
    """The mount point of the file system `path` lies on."""
    path = os.path.realpath(path)
    while not os.path.ismount(path):
        path = os.path.dirname(path)
    return path


def _left_out(path: str, info: os.stat_result) -> int:
    """How many bytes of the file at `path` a copy does not write."""
    if info.st_blocks * 512 >= info.st_size:
        return 0
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            return sum(length for _, length in sparse.holes(handle.fileno(), info.st_size))
    except OSError:  # gone meanwhile: counted in full
        return 0


def _write(source: IO[bytes], target: IO[bytes], size: int, holes: sparse.Holes) -> None:
    """Write a file of `size` bytes and leave its holes out."""
    at = 0
    while chunk := source.read(BLOCK):
        data = memoryview(chunk)
        for start, end, hole in _pieces(at, len(chunk), holes):
            if not hole:
                target.seek(at + start)
                target.write(data[start:end])
            elif not _zeros(data[start:end]):
                raise ValueError("the copy has data where it names holes")
        at += len(chunk)
    target.truncate(size)


def room(source: str, target: str) -> dict[str, Any]:
    """What a copy of the directory `source` into `target` needs and has: the size of the
    regular files in `source` without their holes (symbolic links are neither followed nor counted), the free
    space where `target` lies and the reserve `_room` keeps there. Asked before a copy that
    may be left out, so that one that cannot fit is not started at all.
    """
    size = files = 0
    for path, info in _walk(source):
        if stat.S_ISREG(info.st_mode):
            size += info.st_size - _left_out(os.path.join(source, path), info)
            files += 1
    top = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        system = os.fstatvfs(top)
        free, keep = _free_and_reserve(system)
    finally:
        os.close(top)
    return {
        "bytes": size,
        "files": files,
        "free": free,
        "keep": keep,
        # For the log, when the room is short: where, and whether the blocks are
        # in use or only held back from the applications.
        "mount": _mount_of(target),
        "unused": system.f_bfree * system.f_frsize,
        "total": system.f_blocks * system.f_frsize,
    }


def receive(
    root: str, source: IO[bytes], idmap: IdMap, chown: bool = True, keep_free: bool = False
) -> dict[str, Any]:
    """Apply an export stream to a directory; returns the source manifest and counters.
    With `keep_free` it stops before the file system gets fuller than `_room` allows.
    """
    top = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    manifest: dict[str, Any] | None = None
    directories: list[tuple[str, int]] = []
    files = size = 0
    try:
        with tarfile.open(fileobj=source, mode="r|") as tar:
            for member in tar:
                if member.name == ERROR:
                    said = tar.extractfile(member)
                    why = said.read(ERROR_SIZE).decode(errors="replace") if said else ""
                    raise ValueError(f"the source could not read the data: {why}")
                if member.name == MANIFEST:
                    handle = tar.extractfile(member)
                    manifest = json.load(handle) if handle else None
                    continue
                if manifest is not None:
                    raise ValueError("data after the manifest")
                mtime = int(member.pax_headers.get("OPSTEND.mtime_ns", 0))
                owner = (to_host(member.uid, idmap), to_host(member.gid, idmap))
                if member.name == ".":
                    if chown:
                        os.fchown(top, *owner)
                    os.fchmod(top, member.mode)
                    directories.append((".", mtime))
                    continue
                parts = _parts(member.name)
                parent, name = _parent_of(top, parts), parts[-1]
                try:
                    if member.isdir():
                        fd = _open_dir(parent, name)
                        if chown:
                            os.fchown(fd, *owner)
                        os.fchmod(fd, member.mode)
                        os.close(fd)
                        directories.append((member.name, mtime))
                        continue
                    _remove(parent, name)
                    if member.issym():
                        os.symlink(member.linkname, name, dir_fd=parent)
                    elif member.isfifo():
                        os.mkfifo(name, member.mode, dir_fd=parent)
                    elif member.isreg():
                        named = member.pax_headers.get(HOLES)
                        holes = sparse.parse(named, member.size) if named else []
                        if keep_free:
                            _room(top, member.size - sum(length for _, length in holes))
                        fd = os.open(
                            name,
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                            0o600,
                            dir_fd=parent,
                        )
                        data = tar.extractfile(member)
                        with open(fd, "wb") as target:
                            if data:
                                _write(data, target, member.size, holes)
                            if chown:
                                os.fchown(target.fileno(), *owner)
                            os.fchmod(target.fileno(), member.mode)
                        files += 1
                        size += member.size
                    else:
                        raise ValueError(f"unsupported entry {member.name!r}")
                    if chown and not member.isreg():
                        os.chown(name, *owner, dir_fd=parent, follow_symlinks=False)
                    os.utime(name, ns=(mtime, mtime), dir_fd=parent, follow_symlinks=False)
                finally:
                    os.close(parent)
        if manifest is None:
            raise ValueError("the copy is incomplete (no manifest); nothing was deleted")
        _prune(top, "", set(manifest["files"]))
        for path, mtime in reversed(directories):
            if path == ".":
                os.utime(top, ns=(mtime, mtime))
                continue
            parts = _parts(path)
            parent = _parent_of(top, parts)
            os.utime(parts[-1], ns=(mtime, mtime), dir_fd=parent, follow_symlinks=False)
            os.close(parent)
    finally:
        os.close(top)
    return {"manifest": manifest, "files": files, "bytes": size}


def _prune(directory: int, prefix: str, keep: set[str]) -> None:
    """Delete what the source no longer has."""
    for name in os.listdir(directory):
        path = f"{prefix}{name}"
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if path not in keep:
            _remove(directory, name)
        elif stat.S_ISDIR(info.st_mode):
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            try:
                _prune(fd, f"{path}/", keep)
            finally:
                os.close(fd)


# --- command line (run as root by the agent) --------------------------------------------


def _options(stream: IO[bytes]) -> dict[str, Any]:
    """One line of JSON in front of the data."""
    line = stream.readline()
    data: dict[str, Any] = json.loads(line or b"{}")
    return data


def cli_export(volume: str) -> int:
    options = _options(sys.stdin.buffer)
    from opstend.builder import hostside

    if hostside.image_id(volume):  # an image built from source, not a volume
        return hostside.export(volume, sys.stdout.buffer)
    # A container's volume is remembered by the application's name for it.
    sent_as = str(options.get("sent_as") or volume)
    previous = options.get("previous")
    if previous is None and isinstance(options.get("base"), str):
        # The first pass of a backup into a working copy that holds backup `base`: what
        # was sent for it is there already, unless this host no longer knows what that was.
        previous = sent_manifest(sent_as, options["base"])
    try:
        with volume_folder(volume) as root:
            manifest = export(
                root,
                sys.stdout.buffer,
                parse_idmap(options.get("idmap", [])),
                previous,
                strict=LXC_VOLUME.fullmatch(volume) is not None,
            )
    except Exception as exc:
        print(str(getattr(exc, "stderr", "") or exc).strip()[-ERROR_SIZE:], file=sys.stderr)
        send_error(sys.stdout.buffer, told(exc))
        sys.stdout.buffer.flush()
        return 1
    sys.stdout.buffer.flush()
    if isinstance(options.get("keep_as"), str):
        remember_sent(sent_as, options["keep_as"], manifest)
    return 0


def cli_import(volume: str) -> int:
    options = _options(sys.stdin.buffer)
    from opstend.builder import hostside

    if hostside.image_id(volume):
        print(json.dumps(hostside.receive(volume, options, sys.stdin.buffer)))
        return 0
    with volume_folder(volume, create=True, mirror=options.get("mirror") is True) as root:
        result = receive(
            root,
            sys.stdin.buffer,
            parse_idmap(options.get("idmap", [])),
            keep_free=options.get("keep_free") is True,
        )
    # Swallow the tar padding so the sender does not see a closed pipe.
    while sys.stdin.buffer.read(1024 * 1024):
        pass
    print(json.dumps(result))
    return 0


def cli_room() -> int:
    """`opstend volume-room`: {"source", "target"} on standard input, both volumes of
    OpsTend on this host (never a backup, never a path); answers `room` as JSON."""
    request = json.loads(sys.stdin.readline() or "{}")
    source, target = str(request.get("source", "")), str(request.get("target", ""))
    if not (VOLUME.fullmatch(source) and VOLUME.fullmatch(target)):
        raise ValueError("not an OpsTend volume")
    print(json.dumps(room(volume_path(source), volume_path(target))))
    return 0


def cli_delete_backup() -> int:
    request = json.loads(sys.stdin.buffer.readline() or b"{}")
    deleted = delete_backup(str(request.get("workload", "")), str(request.get("backup", "")))
    print(json.dumps({"deleted": deleted}))
    return 0
