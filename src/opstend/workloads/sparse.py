"""Where a file has holes (#1264), for a copy that keeps them.

A hole is what no extent of the file system covers (FIEMAP). `SEEK_HOLE` is not asked for
that: ext4 and XFS answer it with "hole" for room a program preallocated and has not
written yet, as long as nobody has read it. ZFS has no FIEMAP and preallocates nothing,
so there `SEEK_HOLE` is right. Where neither is known, a file has no holes and is copied
in full.
"""

from __future__ import annotations

import errno
import fcntl
import heapq
import itertools
import os
import struct
from collections.abc import Iterator

LEAST = 64 * 1024  # a smaller gap is not worth naming
MOST = 1000  # holes named for one file, the largest; the others are copied as data
EXTENTS = 200_000  # extents looked at for one file; the same holds beyond
PAGE = 512  # extents asked for at once

_FS_IOC_FIEMAP = 0xC020660B
_SYNC, _LAST = 1, 1
_ASK = struct.Struct("=QQIIII")  # start, length, flags, mapped, count, reserved
_EXTENT = struct.Struct("=QQQQQIIII")  # logical, physical, length, 2x, flags, 3x

Holes = list[tuple[int, int]]  # (offset, length), sorted


def _extents(fd: int, size: int) -> Iterator[tuple[int, int]]:
    """(offset, length) of what the file has room for, preallocated room included."""
    start = 0
    while start < size:
        buffer = bytearray(_ASK.size + PAGE * _EXTENT.size)
        _ASK.pack_into(buffer, 0, start, size - start, _SYNC, 0, PAGE, 0)
        fcntl.ioctl(fd, _FS_IOC_FIEMAP, buffer)
        mapped = _ASK.unpack_from(buffer)[3]
        for index in range(mapped):
            found = _EXTENT.unpack_from(buffer, _ASK.size + index * _EXTENT.size)
            offset, length, flags = found[0], found[2], found[5]
            yield offset, length
            start = offset + length
        if not mapped or flags & _LAST:
            return


def _on_zfs(fd: int) -> bool:
    device = os.fstat(fd).st_dev
    number = f"{os.major(device)}:{os.minor(device)}"
    with open("/proc/self/mountinfo") as mounts:
        for line in mounts:
            before, _, after = line.partition(" - ")
            if before.split()[2] == number:
                return after.split()[0] == "zfs"
    return False


def _seek_data(fd: int, size: int) -> Iterator[tuple[int, int]]:
    """(offset, length) of the data, as `SEEK_DATA` tells it."""
    at = 0
    while at < size:
        try:
            start = os.lseek(fd, at, os.SEEK_DATA)
        except OSError as exc:
            if exc.errno == errno.ENXIO:  # a hole up to the end
                return
            raise
        at = os.lseek(fd, start, os.SEEK_HOLE)
        yield start, at - start


def _gaps(used: Iterator[tuple[int, int]], size: int) -> Holes:
    found: Holes = []
    end = 0
    for looked, (offset, length) in enumerate(used, 1):
        if min(offset, size) - end >= LEAST:
            found.append((end, min(offset, size) - end))
        end = max(end, offset + length)
        if looked >= EXTENTS:
            break  # the rest of the file is copied as data
    else:
        if size - end >= LEAST:
            found.append((end, size - end))
    return sorted(heapq.nlargest(MOST, found, key=lambda hole: hole[1]))


def holes(fd: int, size: int) -> Holes:
    """The holes of the open file `fd` of `size` bytes; the position of `fd` stays."""
    info = os.fstat(fd)
    if size < LEAST or info.st_blocks * 512 >= info.st_size:  # nothing is left out of it
        return []
    at = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        try:
            return _gaps(_extents(fd, size), size)
        except OSError as exc:
            if exc.errno not in (errno.EOPNOTSUPP, errno.ENOTTY) or not _on_zfs(fd):
                return []
        return _gaps(_seek_data(fd, size), size)
    except OSError:
        return []
    finally:
        os.lseek(fd, at, os.SEEK_SET)


def encode(found: Holes) -> str:
    return ",".join(f"{offset}:{length}" for offset, length in found)


def parse(said: str, size: int) -> Holes:
    """The holes another computer named for a file of `size` bytes: in order, apart from
    each other, inside the file and not too many, or nothing of the copy is taken."""
    found: Holes = []
    end = 0
    for part in itertools.islice(said.split(","), MOST + 1):
        offset, sep, length = part.partition(":")
        if not (sep and offset.isdecimal() and length.isdecimal()):
            raise ValueError("the copy names holes that are not numbers")
        start, count = int(offset), int(length)
        if start < end or not count or start + count > size:
            raise ValueError("the copy names holes that do not fit the file")
        found.append((start, count))
        end = start + count
    if len(found) > MOST:
        raise ValueError("the copy names too many holes")
    return found
