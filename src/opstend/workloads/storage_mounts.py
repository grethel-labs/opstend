"""`opstend storage-mounts`, read only, as root: is every file system there that the
folder of the volumes is expected to lie on?

A volume that is gone and a disk that is not mounted look the same to Podman. The answer
holds a state, one mount point and the identity of the file system under the folder, never
a device, a network address or a mount option (fstab may hold passwords).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

VOLUMES = "/var/lib/containers/storage/volumes"


def _unescaped(field: str) -> str:
    return field.replace("\\040", " ").replace("\\011", "\t")


def _fstab(path: str) -> set[str]:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return set()
    out = set()
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 4 or fields[0].startswith("#") or not fields[1].startswith("/"):
            continue
        if "noauto" not in fields[3].split(","):
            out.add(_unescaped(fields[1]))
    return out


def _units(folder: str) -> set[str]:
    """`Where=` of the mount units that something wants at start."""
    base, out = Path(folder), set()
    wanted = {p.name for p in base.glob("*.wants/*.mount")}
    wanted |= {p.name for p in base.glob("*.requires/*.mount")}
    for name in wanted:
        unit = base / name
        if not unit.is_file():
            continue
        for line in unit.read_text(encoding="utf-8", errors="replace").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "Where":
                out.add(value.strip())
    return out


def _zfs() -> str:
    program = shutil.which("zfs")
    if program is None:
        return ""
    done = subprocess.run(
        [program, "list", "-H", "-o", "mountpoint,mounted,canmount"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if done.returncode != 0:
        raise OSError("zfs could not list its datasets")
    return done.stdout


def _mounted(path: str) -> list[tuple[str, str, str]]:
    """(mount point, file system type, source) of every mount, in the order made."""
    out = []
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        left, _, right = line.partition(" - ")
        kind, source = right.split()[:2]
        out.append((_unescaped(left.split()[4]), kind, source))
    return out


def _within(path: str, point: str) -> bool:
    return path == point or path.startswith(point.rstrip("/") + "/")


def _identity(folder: str, mounted: list[tuple[str, str, str]], by_uuid: str) -> str:
    """Type and UUID of the file system the folder lies on."""
    point, kind, source = "", "", ""
    for entry in mounted:
        if _within(folder, entry[0]) and len(entry[0]) >= len(point):
            point, kind, source = entry
    uuid = ""
    if source.startswith("/"):
        device = os.path.realpath(source)
        links = Path(by_uuid).glob("*")
        uuid = next((p.name for p in links if os.path.realpath(p) == device), "")
    elif kind == "zfs":
        uuid = source  # the dataset's name
    return f"{kind}:{uuid}"


def _machine(path: str) -> str:
    """Which machine this is, without telling its id."""
    return hashlib.sha256(Path(path).read_bytes().strip()).hexdigest()[:12]


def look(
    volumes: str = VOLUMES,
    *,
    fstab: str = "/etc/fstab",
    mounts: str = "/proc/self/mountinfo",
    units: str = "/etc/systemd/system",
    zfs: Callable[[], str] = _zfs,
    by_uuid: str = "/dev/disk/by-uuid",
    machine: str = "/etc/machine-id",
) -> dict[str, str]:
    """{"state": "there" | "missing" | "unknown", "mount", "id"}."""
    try:
        folder = os.path.realpath(volumes)
        mounted = _mounted(mounts)
        expected = _fstab(fstab) | _units(units)
        for line in zfs().splitlines():
            point, is_mounted, can = line.split("\t")
            if can == "on" and point.startswith("/") and is_mounted == "no":
                expected.add(point)
        points = {entry[0] for entry in mounted}
        # Above the folder, the folder itself, or one volume's own disk below it.
        missing = sorted(
            (
                p
                for p in expected
                if p != "/"
                and p not in points
                and (_within(folder, os.path.realpath(p)) or _within(os.path.realpath(p), folder))
            ),
            key=len,
        )
        ident = f"{_machine(machine)} {_identity(folder, mounted, by_uuid)}"
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return {"state": "unknown", "mount": "", "id": ""}
    if missing:
        return {"state": "missing", "mount": missing[0], "id": ident}
    return {"state": "there", "mount": "", "id": ident}


def cli() -> int:
    print(json.dumps(look()))
    return 0
