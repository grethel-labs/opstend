"""The data a restore without a safety backup overwrites, copied aside first (#1187):
the host's part, run as root (`opstend volume-aside`).

The copy is a volume of its own, `opstend-aside-<id>`, labelled with the application.
It is made with `cp`, which keeps owners, rights, times, extended attributes, hard links
and the holes of sparse files. Only a volume with that name and that label is removed.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from functools import partial
from typing import Any

from opstend.workloads import transfer, volume_owner

NAME = re.compile(r"^opstend-aside-[0-9a-f]{12}$")
LABEL = "opstend.aside"
# The range of host IDs the copied files follow (`volume_owner`): a container made later
# may have another one.
IDS_LABEL = "opstend.aside.ids"
RECORDS = volume_owner.RECORDS
APPLICATION = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
CP = ["cp", "--archive", "--sparse=auto", "--reflink=auto"]
LOOK_EVERY = 0.2  # seconds between two looks at the free space while the copy runs


class Refused(ValueError):
    """Why nothing was done, as a word the leader puts into the reader's language
    (`aside.explain`), with what it needs for that."""

    def __init__(self, message: str, reason: str, **numbers: int) -> None:
        super().__init__(message)
        self.said = {"reason": reason, **numbers}


def podman(*args: str) -> str:
    return subprocess.run(
        ["podman", *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _source(name: str) -> str:
    if not transfer.VOLUME.fullmatch(name) or NAME.fullmatch(name):
        raise ValueError("not a data volume of an application")
    return transfer.volume_path(name)


def _size(folder: str) -> int:
    """The room a copy of `folder` takes: what its files occupy, each counted once."""
    seen: set[tuple[int, int]] = set()
    size = 0
    for _path, info in transfer._walk(folder):
        if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) not in seen:
            seen.add((info.st_dev, info.st_ino))
            size += info.st_blocks * 512
    return size


def _free(folder: str) -> tuple[int, int]:
    return transfer._free_and_reserve(os.statvfs(folder))


def _new_volumes() -> str:
    """Where Podman makes new volumes: the disk a copy takes room on, which need not be
    the one the data is on."""
    return podman("info", "--format", "{{.Store.VolumePath}}").strip()


def _created(name: str) -> str:
    """When Podman made the volume: its record of the owners is for that volume alone."""
    found = volume_owner.volume_facts(name)
    return found[1].created if found else ""


def _volume(name: str) -> volume_owner.Volume:
    return volume_owner.Volume(name, transfer.volume_path(name), _created(name))


def _users(name: str) -> list[str]:
    return podman("ps", "--all", "--filter", f"volume={name}", "--format", "{{.Names}}").split()


def _range(name: str, records: volume_owner.Records) -> volume_owner.Maps | None:
    """The range the files of the volume follow: as recorded, else its container's."""
    if kept := records.owner(_volume(name)):
        return kept
    for container in _users(name):
        facts = volume_owner.container_facts(container)
        if facts and facts[2].uid:
            return facts[2]
    return None


def range_of(label: str) -> volume_owner.Maps | None:
    return volume_owner.Maps.parse(json.loads(label)) if label else None


def _sync(folder: str) -> None:
    """Write out the file system of `folder`, and no other: a hanging network drive
    elsewhere on the host must not hold this up."""
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if ctypes.CDLL(None, use_errno=True).syncfs(fd):
            raise OSError(ctypes.get_errno(), "syncfs")
    finally:
        os.close(fd)


def room(sources: list[str]) -> dict[str, Any]:
    """What copies of these volumes take, and what the disk they go to has and must keep
    free."""
    folders = [_source(name) for name in sources]
    where = _new_volumes()
    free, keep = _free(where)
    return {"bytes": sum(map(_size, folders)), "free": free, "keep": keep, "where": where}


def _full(free: int, keep: int) -> Refused:
    return Refused(
        f"not enough free space: {free / 1e9:.1f} GB free, {keep / 1e9:.1f} GB must stay free",
        "full",
        free=free,
        keep=keep,
    )


def _copy_files(source: str, target: str) -> None:
    """`cp`, stopped as soon as the disk has less free than it must keep."""
    with subprocess.Popen(
        [*CP, f"{source}/.", target], stderr=subprocess.PIPE, text=True
    ) as process:
        try:
            while True:
                try:
                    _, said = process.communicate(timeout=LOOK_EVERY)
                    break
                except subprocess.TimeoutExpired:
                    free, keep = _free(target)
                    if free < keep:
                        raise _full(free, keep) from None
        finally:
            if process.poll() is None:
                process.kill()
    if process.returncode:
        if said := (said or "").strip()[-500:]:
            raise OSError(said)
        raise Refused("the copy failed", "copy")


def copy(source: str, target: str, application: str) -> dict[str, int]:
    """Copy the volume `source` into the new volume `target`. When it does not go through,
    the half copy is removed again; `source` is only read."""
    if not NAME.fullmatch(target) or not APPLICATION.fullmatch(application):
        raise ValueError("not a volume to set data aside in")
    folder = _source(source)
    records = volume_owner.Records(RECORDS)
    v = _volume(source)
    if records.moving(v) or records.adopting(v):
        raise Refused(
            f"the files of {source} are halfway to another range; start the application "
            "once, which finishes that",
            "moving",
        )
    closed = records.closed(v)
    ids = _range(source, records)
    size = _size(folder)
    free, keep = _free(_new_volumes())
    if free - size < keep:
        raise _full(free, keep)
    # Fails when the volume exists: what is there is never written into or removed.
    labels = ["--label", f"{LABEL}={application}"]
    if ids:
        labels += ["--label", f"{IDS_LABEL}={json.dumps(ids.as_json())}"]
    podman("volume", "create", *labels, target)
    try:
        into = transfer.volume_path(target)
        _copy_files(folder, into)
        if closed:  # its own folder is shut for the time of a move: as it was before
            _as_before(into, closed)
        _sync(into)  # what is overwritten next must not be the only copy on the disk
    except BaseException:
        with contextlib.suppress(Exception):
            podman("volume", "rm", target)
        raise
    return {"bytes": size}


def _as_before(folder: str, closed: dict[str, Any]) -> None:
    disk = volume_owner.Disk()
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        disk.chown_fd(fd, os.fstat(fd), closed["uid"], closed["gid"])
        for name, value in closed.get("xattrs", {}).items():
            disk.set_xattr(fd, name, bytes.fromhex(value))
        disk.chmod_fd(fd, closed["mode"])
    finally:
        os.close(fd)


def _labelled(target: str) -> tuple[str, str] | None:
    """(application, range) of a volume set aside; None when there is no such volume."""
    if not NAME.fullmatch(target):
        raise ValueError("not set aside by OpsTend")
    look = '{{.Name}}\t{{index .Labels "opstend.aside"}}\t{{index .Labels "opstend.aside.ids"}}'
    for line in podman("volume", "ls", "--format", look).splitlines():
        name, application, ids = [*line.split("\t"), "", ""][:3]
        if name == target:
            if not APPLICATION.fullmatch(application):
                raise ValueError(f"volume {target} was not set aside by OpsTend")
            return application, ids
    return None


def remove(target: str) -> None:
    """Remove a volume that was set aside; nothing to do when it is gone already."""
    if _labelled(target) is None:
        return
    try:
        podman("volume", "rm", target)
    except subprocess.CalledProcessError as exc:
        if "being used" not in str(exc.stderr):
            raise
        raise Refused(f"the copy {target} is in use by a container and stays", "used") from exc


def _container(volume: str, application: str) -> tuple[str, volume_owner.Maps, bool]:
    """(name, range, whether it runs) of the application's container that uses `volume`."""
    for name in _users(volume):
        facts = volume_owner.container_facts(name)
        if facts and facts[0] == application:
            return name, facts[2], bool(volume_owner.running_with(volume))
    raise ValueError(f"no container of {application} uses {volume}")


class Untouched(ValueError):
    """Putting back stopped before anything of the application's data was removed."""


def _ready(source: str, target: str, asked_for: str) -> tuple[str, str, str]:
    """(application, range of the copy, folder of the volume) of one copy that may go into
    `target`; nothing is changed."""
    found = _labelled(source)
    if found is None:
        raise ValueError(f"there is no copy {source} on this server")
    application, ids = found
    if asked_for and asked_for != application:
        raise ValueError("the copy is of another application")
    if not target.startswith(f"opstend-{application}-"):
        raise ValueError(f"{target} belongs to another application than the copy")
    folder = _source(target)
    records = volume_owner.Records(RECORDS)
    v = _volume(target)
    if records.moving(v) or records.adopting(v) or records.closed(v):
        raise ValueError(f"{target} is waiting for a move; start the application once first")
    _container(target, application)
    return application, ids, folder


def _short(pairs: list[tuple[str, str]], keep_old: bool) -> dict[str, Any] | None:
    """The disk that would fall under what it must keep free while the copies go back one
    after the other, `keep_old`: after what is there now was copied aside too."""
    disks: dict[int, str] = {}
    now: dict[int, int] = {}
    peak: dict[int, int] = {}

    def takes(folder: str, size: int) -> None:
        dev = os.stat(folder).st_dev
        disks.setdefault(dev, folder)
        now[dev] = now.get(dev, 0) + size
        peak[dev] = max(peak.get(dev, 0), now[dev])

    if keep_old:
        where = _new_volumes()
        takes(where, sum(_size(transfer.volume_path(target)) for _, target in pairs))
    for source, target in pairs:
        folder = transfer.volume_path(target)
        takes(folder, _size(transfer.volume_path(source)) - _size(folder))
    for dev, need in peak.items():
        free, keep = _free(disks[dev])
        if free - need < keep:
            return {"bytes": need, "free": free, "keep": keep, "where": disks[dev]}
    return None


def look_back(
    pairs: list[tuple[str, str]], application: str, keep_old: bool = False
) -> dict[str, Any]:
    """Whether these copies can go back, before anything is stopped: {"why": ""}, or "room"
    when they can but what is there now cannot be kept as well."""
    for source, target in pairs:
        _ready(source, target, application)
    if (short := _short(pairs, False)) is not None:
        raise _full(short["free"], short["keep"])
    if keep_old and (short := _short(pairs, True)) is not None:
        return {"why": "room", **short}
    return {"why": ""}


def put_back(pairs: list[tuple[str, str]], asked_for: str = "") -> None:
    """Put copies back: what is in each volume now is replaced by its copy, and its files
    move to the range of the application's container. The copies stay. All of them are
    looked at before the first file is removed. For a person (`opstend volume-aside-back`)
    and for the job “Put back”, which names the application (`asked_for`) and waits for a
    person too."""
    begun = False
    try:
        prepared = []
        for source, target in pairs:
            application, ids, folder = _ready(source, target, asked_for)
            container, now, running = _container(target, application)
            if running:
                raise ValueError("Stop the application first: it uses the volume")
            prepared.append((source, target, ids, folder, container, now))
        if (short := _short(pairs, False)) is not None:
            raise _full(short["free"], short["keep"])
        for source, target, ids, folder, container, now in prepared:
            begun = True
            _replace(source, target, ids, folder, container, now)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        if begun:
            raise
        raise Untouched(str(getattr(exc, "stderr", "") or exc).strip()[-500:]) from exc


def _replace(
    source: str, target: str, ids: str, folder: str, container: str, now: volume_owner.Maps
) -> None:
    records = volume_owner.Records(RECORDS)
    v = _volume(target)
    with os.scandir(folder) as there:
        for item in there:
            if item.is_dir(follow_symlinks=False):
                shutil.rmtree(item.path)
            else:
                os.unlink(item.path)
    _copy_files(transfer.volume_path(source), folder)
    if old := range_of(ids):
        records.keep(v, old)
        volume_owner.follow(
            v,
            now,
            records,
            volume_owner.Disk(),
            partial(volume_owner.running_with, target),
            by=container,
        )
    _sync(folder)


def cli_back(source: str, target: str, replace: bool = False) -> int:
    if not replace:
        print(
            f"This replaces what {target} holds now with {source}. What is there now is not "
            "kept. Stop the application first, then run the command with --replace.",
            file=sys.stderr,
        )
        return 1
    try:
        put_back([(source, target)])
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(str(getattr(exc, "stderr", "") or exc).strip()[-500:], file=sys.stderr)
        return 1
    print(f"{target} holds the data of {source} again. Start the application in OpsTend.")
    return 0


def cli() -> int:
    """`opstend volume-aside`: {"op": "room"|"copy"|"remove"|"back", ...} on standard
    input. Every name is checked by its own function; none is a path."""
    try:
        asked: dict[str, Any] = json.loads(sys.stdin.readline())
        out: dict[str, Any] = {}
        if asked["op"] == "room":
            out = dict(room([str(s) for s in asked["sources"]]))
        elif asked["op"] == "copy":
            out = dict(copy(str(asked["source"]), str(asked["target"]), str(asked["application"])))
        elif asked["op"] == "remove":
            remove(str(asked["target"]))
        elif asked["op"] == "back":
            pairs = [(str(p["copy"]), str(p["volume"])) for p in asked["pairs"]]
            application = str(asked["application"])
            if not APPLICATION.fullmatch(application) or not pairs:
                raise ValueError("nothing to put back")
            if asked["check"]:
                try:
                    out = look_back(pairs, application, bool(asked["keep"]))
                except Refused:
                    raise
                except (ValueError, OSError, subprocess.CalledProcessError) as exc:
                    raise Untouched(str(getattr(exc, "stderr", "") or exc)[-500:]) from exc
            else:
                put_back(pairs, application)
        else:
            raise ValueError("unknown operation")
    except Refused as exc:
        print(json.dumps(exc.said), file=sys.stderr)
        return 1
    except Untouched as exc:
        print(json.dumps({"reason": "untouched", "error": str(exc)}), file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as exc:
        print(str(getattr(exc, "stderr", "") or exc).strip()[-500:], file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0
