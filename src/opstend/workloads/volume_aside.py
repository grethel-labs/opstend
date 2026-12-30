"""The data a restore without a safety backup overwrites, copied aside first (#1187):
the host's part, run as root (`opstend volume-aside`).

The copy is a volume of its own, `opstend-aside-<id>`, labelled with the application.
It is made with `cp`, which keeps owners, rights, times, extended attributes, hard links
and the holes of sparse files. Only a volume with that name and that label is removed.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import stat
import subprocess
import sys
from typing import Any

from opstend.workloads import transfer

NAME = re.compile(r"^opstend-aside-[0-9a-f]{12}$")
LABEL = "opstend.aside"
APPLICATION = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
CP = ["cp", "--archive", "--sparse=auto", "--reflink=auto"]
LOOK_EVERY = 0.2  # seconds between two looks at the free space while the copy runs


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


def room(sources: list[str]) -> dict[str, int]:
    """What copies of these volumes take, and what their disk has and must keep free."""
    folders = [_source(name) for name in sources]
    free, keep = _free(folders[0])
    return {"bytes": sum(map(_size, folders)), "free": free, "keep": keep}


def _full(free: int, keep: int) -> ValueError:
    return ValueError(
        f"not enough free space: {free / 1e9:.1f} GB free, {keep / 1e9:.1f} GB must stay free"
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
        raise OSError((said or "").strip()[-500:] or "the copy failed")


def copy(source: str, target: str, application: str) -> dict[str, int]:
    """Copy the volume `source` into the new volume `target`. When it does not go through,
    the half copy is removed again; `source` is only read."""
    if not NAME.fullmatch(target) or not APPLICATION.fullmatch(application):
        raise ValueError("not a volume to set data aside in")
    folder = _source(source)
    size = _size(folder)
    free, keep = _free(folder)
    if free - size < keep:
        raise _full(free, keep)
    # Fails when the volume exists: what is there is never written into or removed.
    podman("volume", "create", "--label", f"{LABEL}={application}", target)
    try:
        _copy_files(folder, transfer.volume_path(target))
        os.sync()  # what is overwritten next must not be the only copy on the disk
    except BaseException:
        with contextlib.suppress(Exception):
            podman("volume", "rm", target)
        raise
    return {"bytes": size}


def remove(target: str) -> None:
    """Remove a volume that was set aside; nothing to do when it is gone already."""
    if not NAME.fullmatch(target):
        raise ValueError("not set aside by OpsTend")
    look = '{{.Name}}\t{{index .Labels "opstend.aside"}}'
    listed = podman("volume", "ls", "--format", look).splitlines()
    for line in listed:
        name, _, label = line.partition("\t")
        if name == target:
            if not APPLICATION.fullmatch(label):
                raise ValueError(f"volume {target} was not set aside by OpsTend")
            podman("volume", "rm", target)


def cli() -> int:
    """`opstend volume-aside`: {"op": "room"|"copy"|"remove", ...} on standard input."""
    try:
        asked: dict[str, Any] = json.loads(sys.stdin.readline())
        out: dict[str, Any] = {}
        if asked["op"] == "room":
            out = dict(room([str(s) for s in asked["sources"]]))
        elif asked["op"] == "copy":
            out = dict(copy(str(asked["source"]), str(asked["target"]), str(asked["application"])))
        elif asked["op"] == "remove":
            remove(str(asked["target"]))
        else:
            raise ValueError("unknown operation")
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as exc:
        print(str(getattr(exc, "stderr", "") or exc).strip()[-500:], file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0
