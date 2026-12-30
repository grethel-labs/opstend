"""The room a backup takes when it is unpacked from the repository (#1264).

restic keeps a hole as zeros. `restic restore --sparse` leaves out every run of zeros,
also in files that were preallocated or written with zeros on purpose. So a backup
carries a note of the holes its working copy had, and after unpacking everything that is
no noted hole is allocated again. A noted hole is punched where it holds zeros only:
restic leaves out whole pieces of its own, an older one nothing. No content changes.

The note lies beside the volumes of the backup, never in one. It comes from a repository
that may be damaged: what cannot be right counts as no note.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import logging
import os
import stat
from pathlib import Path
from typing import Any

from opstend.workloads import sparse, transfer

log = logging.getLogger("opstend.sparse")

NOTE = "opstend-holes.json"
FILES = 10_000  # files with holes a note names; beyond it there is no note
SIZE = 4 * 1024 * 1024  # characters of a note

Noted = dict[str, dict[str, str]]  # volume -> file -> its holes (`sparse.encode`)


def write_note(mirror: Path, volumes: list[str] | set[str]) -> None:
    """Note the holes of the working copy `mirror`, when it has any and they fit a note."""
    noted: Noted = {}
    files = 0
    for volume in sorted(volumes):
        root = str(mirror / volume)
        for rel, info in transfer._walk(root):
            if not stat.S_ISREG(info.st_mode) or info.st_blocks * 512 >= info.st_size:
                continue
            path = os.path.join(root, rel)
            with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as handle:
                if found := sparse.holes(handle.fileno(), info.st_size):
                    noted.setdefault(volume, {})[rel] = sparse.encode(found)
                    files += 1
            if files > FILES:
                return
    said = json.dumps({"version": 1, "volumes": noted})
    if not noted or len(said) > SIZE:
        return
    fd = os.open(mirror / NOTE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with open(fd, "w") as handle:
        handle.write(said)


def _relative(path: str) -> bool:
    return not any(part in ("", ".", "..") for part in path.split("/"))


def read_note(said: str) -> Noted | None:
    """The note as written by `write_note`, or None when it cannot be that."""
    if len(said) > SIZE:
        return None
    try:
        found: Any = json.loads(said)
        if found["version"] != 1:
            return None
        noted: Noted = found["volumes"]
        if sum(len(files) for files in noted.values()) > FILES:
            return None
        for volume, files in noted.items():
            if not transfer.VOLUME.fullmatch(volume):
                return None
            for rel, holes in files.items():
                if not _relative(rel):
                    return None
                sparse.parse(holes, 1 << 62)  # their form; their fit is seen on the file
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None
    return noted


def _allocate(fd: int, offset: int, length: int, mode: int = 0) -> None:
    """The system call itself: `posix_fallocate` of the C library writes zeros where the
    file system has none."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.fallocate.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int64, ctypes.c_int64]
    if libc.fallocate(fd, mode, offset, length):
        raise OSError(ctypes.get_errno(), "fallocate")


_KEEP_SIZE, _PUNCH_HOLE = 1, 2
BLOCK = 1024 * 1024


def _punch(fd: int, offset: int, length: int) -> None:
    """Give up the room of a noted hole, only where nothing but zeros is."""
    end = offset + length
    with contextlib.suppress(OSError):  # a file system that cannot: it keeps the room
        while offset < end and (data := os.pread(fd, min(BLOCK, end - offset), offset)):
            if data == bytes(len(data)):
                _allocate(fd, offset, len(data), _KEEP_SIZE | _PUNCH_HOLE)
            offset += len(data)


def _files(folder: Path, noted: Noted) -> list[tuple[str, os.stat_result, sparse.Holes]]:
    """Every file of the volumes under `folder` with its noted holes. Raises ValueError
    when a hole does not fit its file."""
    found = []
    for entry in sorted(os.scandir(folder), key=lambda e: e.name):
        if not entry.is_dir(follow_symlinks=False):
            continue
        for rel, info in transfer._walk(entry.path):
            if stat.S_ISREG(info.st_mode):
                said = noted.get(entry.name, {}).get(rel)
                holes = sparse.parse(said, info.st_size) if said else []
                found.append((os.path.join(entry.path, rel), info, holes))
    return found


def _refill(path: str, info: os.stat_result, holes: sparse.Holes) -> None:
    wanted = info.st_size - sum(length for _, length in holes)
    missing = max(wanted - info.st_blocks * 512, 0)
    if not missing and not holes:
        return
    with open(os.open(path, os.O_RDWR | os.O_NOFOLLOW), "r+b") as handle:
        fd = handle.fileno()
        free, keep = transfer._free_and_reserve(os.fstatvfs(fd))
        if missing and free - missing < keep:
            raise ValueError("not enough free space to allocate the files again")
        # Writing takes a program's file capabilities away: they are put back.
        try:
            capability = os.getxattr(fd, "security.capability")
        except OSError:
            capability = None
        at = 0
        try:
            for offset, length in [*holes, (info.st_size, 0)]:
                _punch(fd, offset, length)  # first: what it frees may be needed below
                if missing and offset > at:
                    _allocate(fd, at, offset - at)
                at = offset + length
        finally:
            if capability is not None:
                os.setxattr(fd, "security.capability", capability)
            os.utime(fd, ns=(info.st_atime_ns, info.st_mtime_ns))


def refill(folder: Path, noted: Noted) -> None:
    """Allocate again what `restic restore --sparse` left out of the backup unpacked into
    `folder` and is no noted hole. What cannot be allocated stays as it is: its content is
    right either way."""
    try:
        files = _files(folder, noted)
    except ValueError:  # the note is not of these files: all of them in full
        files = _files(folder, {})
    failed = ""
    for path, info, holes in files:
        try:
            _refill(path, info, holes)
        except (OSError, ValueError) as exc:
            failed = failed or str(exc)
    if failed:
        log.warning("some unpacked files take less room than in the backup: %s", failed)
