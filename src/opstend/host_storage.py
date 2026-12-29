"""`opstend storage-facts`, read only, as root: how the disks of this host are divided.

The answer is a flat list of blocks, each naming the blocks it lies on: disk, partition,
device, group, pool, volume, filesystem. A number that cannot be had is null, never 0.

It always answers: every program runs on its own with a time limit and is left behind if
it does not end (a process stuck on dead storage cannot be killed), network file systems
are never touched, and LVM is asked without locks, which activates and writes nothing.
Names are foreign text: cut and stripped. Nothing of a guest's configuration leaves but
its id, name and disks.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable
from typing import Any

MAX_NODES = 400
MAX_NAME = 128
EACH_S, ALL_S = 10.0, 30.0  # one program; the whole command
NETWORK = {"nfs", "nfs4", "cifs", "smb3", "smbfs", "ceph", "glusterfs", "9p", "virtiofs", "afs"}
LOCAL = {"ext2", "ext3", "ext4", "xfs", "btrfs", "vfat", "exfat", "f2fs", "ntfs", "ntfs3"}
# What lives on the filesystem that holds these folders.
HOLDS = {
    "system": "/",
    "apps": "/var/lib/containers/storage/volumes",
    "backups": "/var/lib/opstend-backups",
    "opstend": "/var/lib/opstend",
}
LVM = ["--reportformat", "json", "--units", "b", "--nosuffix", "--nolocking"]
GUESTS = [
    "find", "/etc/pve/qemu-server", "/etc/pve/lxc", "-maxdepth", "1", "-name", "*.conf",
    "-exec", "grep", "-H", "-E",
    r"^(\[|name:|hostname:|rootfs:|mp[0-9]+:|(scsi|virtio|sata|ide|efidisk|tpmstate)[0-9]+:)",
    "{}", "+",
]  # fmt: skip

Probe = Callable[[list[str], float], "str | None"]


def probe(argv: list[str], seconds: float) -> str | None:
    """A program's output; "" when it is not installed, None when it failed or did not end
    in time. Then it is killed and not waited for."""
    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"LC_ALL": "C", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"},
        )
    except FileNotFoundError:
        return ""
    except OSError:
        return None
    try:
        out, _ = process.communicate(timeout=seconds)
    except subprocess.TimeoutExpired:
        process.kill()
        if process.stdout:
            process.stdout.close()
        return None
    return out.decode(errors="replace") if process.returncode == 0 else None


def _text(value: object) -> str:
    return "".join(c for c in str(value or "") if c.isprintable())[:MAX_NAME]


def _number(value: object) -> int | None:
    try:
        return int(float(str(value)))
    except (ValueError, OverflowError):
        return None


def _percent(value: object) -> float | None:
    try:
        return float(str(value))
    except ValueError:
        return None


def _unescaped(field: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), field)


class _Found:
    def __init__(self) -> None:
        self.nodes: list[dict[str, Any]] = []
        self.unknown: list[dict[str, str]] = []
        self.truncated = False

    def add(self, kind: str, name: object, on: list[int], **more: Any) -> int | None:
        if len(self.nodes) >= MAX_NODES:
            self.truncated = True
            return None
        new = len(self.nodes)
        node: dict[str, Any] = {"id": new, "kind": kind, "name": _text(name), "on": on}
        node |= {"size": None, "used": None, "assigned": None} | more
        self.nodes.append(node)
        return new

    def missing(self, source: str) -> None:
        if not any(u["source"] == source for u in self.unknown):
            self.unknown.append({"source": source})


def _devices(found: _Found, text: str | None) -> tuple[dict[str, int], dict[str, Any]]:
    """Disks, partitions and device-mapper targets other than LVM volumes. Returns the
    ids by "major:minor" and what each device holds (file system and label)."""
    numbers: dict[str, int] = {}
    holds: dict[str, Any] = {}
    if not text:
        found.missing("disks")
        return numbers, holds
    try:
        top = json.loads(text)["blockdevices"]
    except (ValueError, KeyError, TypeError):
        found.missing("disks")
        return numbers, holds

    def walk(entry: dict[str, Any], on: list[int]) -> None:
        kind, number = entry.get("type"), str(entry.get("maj:min") or "")
        if kind in ("loop", "rom", "ram") or str(entry.get("name", "")).startswith(("zd", "ram")):
            return
        holds[number] = entry
        here = on
        if kind != "lvm":  # LVM's volumes come from `lvs`
            if number in numbers:  # an array over several disks is one block on all of them
                node = found.nodes[numbers[number]]
                node["on"] = sorted({*node["on"], *on})
                return
            word = {"disk": "disk", "part": "partition"}.get(str(kind), "device")
            new = found.add(word, entry.get("name"), on, size=_number(entry.get("size")))
            if new is None:
                return
            numbers[number], here = new, [new]
        for child in entry.get("children") or []:
            walk(child, here)

    for entry in top:
        walk(entry, [])
    return numbers, holds


def _rows(run: Probe, argv: list[str], kind: str) -> list[dict[str, Any]] | None:
    """None: did not answer. A host without the program has none."""
    text = run(argv, EACH_S)
    if text is None:
        return None
    try:
        return list(json.loads(text)["report"][0][kind]) if text else []
    except (ValueError, KeyError, IndexError, TypeError):
        return None


def _lvm(
    found: _Found, run: Probe, numbers: dict[str, int], holds: dict[str, Any]
) -> dict[str, int]:
    """Groups, pools and volumes. Returns the ids of the volumes by "major:minor"."""
    pvs = _rows(run, ["pvs", *LVM, "-o", "pv_name,vg_name"], "pv")
    vgs = _rows(run, ["vgs", *LVM, "-o", "vg_name,vg_size,vg_free"], "vg")
    fields = "lv_name,vg_name,lv_size,lv_attr,pool_lv,data_percent,metadata_percent,lv_dm_path"
    lvs = _rows(run, ["lvs", *LVM, "-o", fields], "lv")
    if pvs is None or vgs is None or lvs is None:
        found.missing("lvm")
    by_name = {f"/dev/{found.nodes[i]['name']}": i for i in numbers.values()}
    # /dev/mapper/<name> and the name `lsblk` gives the same volume.
    mapped = {e.get("name"): number for number, e in holds.items() if e.get("type") == "lvm"}
    groups: dict[str, int] = {}
    for row in vgs or []:
        name = str(row.get("vg_name"))
        size, free = _number(row.get("vg_size")), _number(row.get("vg_free"))
        on = [
            by_name[p["pv_name"]]
            for p in pvs or []
            if p.get("vg_name") == name and p.get("pv_name") in by_name
        ]
        assigned = size - free if size is not None and free is not None else None
        new = found.add("group", name, on, size=size, assigned=assigned)
        if new is not None:
            groups[name] = new
    volumes: dict[str, int] = {}
    pools: dict[tuple[str, str], int] = {}
    # Pools first: a thin volume lies on its pool.
    for lv in sorted(lvs or [], key=lambda x: not str(x.get("lv_attr")).startswith("t")):
        vg, name = str(lv.get("vg_name")), str(lv.get("lv_name"))
        if vg not in groups:
            continue
        size = _number(lv.get("lv_size"))
        written = _percent(lv.get("data_percent"))
        used = int(size * written / 100) if size is not None and written is not None else None
        pool = pools.get((vg, str(lv.get("pool_lv"))))
        if str(lv.get("lv_attr")).startswith("t"):
            new = found.add(
                "pool", name, [groups[vg]], size=size, used=used, assigned=0,
                metadata_percent=_percent(lv.get("metadata_percent")),
            )  # fmt: skip
            if new is not None:
                pools[(vg, name)] = new
            continue
        on = [groups[vg] if pool is None else pool]
        new = found.add("volume", name, on, size=size, used=used, guest=None)
        if pool is not None and size is not None:
            found.nodes[pool]["assigned"] += size
        number = mapped.get(str(lv.get("lv_dm_path", "")).removeprefix("/dev/mapper/"))
        if new is not None and number:
            volumes[number] = new
    return volumes


def _zfs(found: _Found, run: Probe, numbers: dict[str, int], holds: dict[str, Any]) -> set[str]:
    """Pools and datasets. Returns the mount points that are datasets."""
    mounted: set[str] = set()
    text = run(["zpool", "list", "-H", "-p", "-o", "name,size,alloc,free,health"], EACH_S)
    if text is None:
        found.missing("zfs")
        return mounted
    for line in text.splitlines():
        name, size, used, free, health = (line.split("\t") + [""] * 5)[:5]
        on = [
            numbers[n]
            for n, e in holds.items()
            if e.get("fstype") == "zfs_member" and e.get("label") == name and n in numbers
        ]
        pool = found.add(
            "pool", name, on, size=_number(size), used=_number(used), free=_number(free),
            health=_text(health),
        )  # fmt: skip
        if pool is None or health == "SUSPENDED":
            found.missing("zfs")  # asking for its datasets would hang
            continue
        columns = "name,used,available,mountpoint,type,volsize"
        datasets = run(["zfs", "list", "-H", "-p", "-r", "-o", columns, name], EACH_S)
        if datasets is None:
            found.missing("zfs")
            continue
        for row in datasets.splitlines():
            full, used, _free, point, kind, volsize = (row.split("\t") + [""] * 6)[:6]
            if full == name:
                if point.startswith("/"):
                    mounted.add(point)
                continue
            if kind == "volume":
                found.add(
                    "volume", full, [pool], size=_number(volsize), used=_number(used),
                    shared_free=True, guest=None,
                )  # fmt: skip
            else:
                mounted.add(point)
                found.add(
                    "filesystem", full, [pool], used=_number(used), shared_free=True, guest=None,
                    mount=_text(point) if point.startswith("/") else "", fstype="zfs", holds=[],
                )  # fmt: skip
    return mounted


def _mounts(text: str) -> list[tuple[str, str, str, str]]:
    """("major:minor", mount point, type, source), the last mount on a point wins."""
    out: dict[str, tuple[str, str, str, str]] = {}
    for line in text.splitlines():
        left, _, right = line.partition(" - ")
        fields, kind = left.split(), right.split()
        if len(fields) > 4 and kind:
            point = _unescaped(fields[4])
            source = _unescaped(kind[1]) if len(kind) > 1 else ""
            out[point] = (fields[2], point, kind[0], source)
    return list(out.values())


def _usage(run: Probe, point: str, seconds: float) -> tuple[int | None, int | None, int | None]:
    """(size, used, free for services) of a mounted local file system."""
    text = run(["stat", "-f", "-c", "%S %b %f %a", "--", point], seconds)
    try:
        block, blocks, free, available = (int(x) for x in (text or "").split())
    except ValueError:
        return None, None, None
    return block * blocks, block * (blocks - free), block * available


def _filesystems(
    found: _Found,
    run: Probe,
    mounts: str,
    devices: dict[str, int],
    holds: dict[str, Any],
    left: Callable[[], float],
) -> None:
    table = _mounts(mounts)
    points = [point for _n, point, _k, _s in table]
    lives: dict[str, list[str]] = {}
    for what, folder in HOLDS.items():
        inside = [p for p in points if folder == p or folder.startswith(p.rstrip("/") + "/")]
        if inside:
            lives.setdefault(max(inside, key=len), []).append(what)
    # btrfs numbers its mounts itself (0:53): such a mount is found by its source.
    sources = {
        f"{folder}{e.get('name')}": number
        for number, e in holds.items()
        for folder in ("/dev/", "/dev/mapper/")
    }
    # One block per filesystem, whatever it is mounted on more than once.
    mounted: dict[str, list[str]] = {}
    kinds: dict[str, str] = {}
    for number, point, kind, source in table:
        if kind in NETWORK or kind.startswith("fuse.ssh"):
            found.add("network", point, [], mount=_text(point), fstype=_text(kind), holds=[])
        elif kind == "zfs":
            for node in found.nodes:
                if node["kind"] == "filesystem" and node.get("mount") == _text(point):
                    node["holds"] = lives.get(point, [])
        elif kind in LOCAL:
            key = number if number in devices else sources.get(source, number)
            mounted.setdefault(key, []).append(point)
            kinds[key] = kind

    def lying_on(number: str) -> tuple[list[int], set[str]]:
        """The blocks a filesystem on this device lies on, and the numbers of its
        devices. Only btrfs spans devices under one UUID: a clone or a snapshot of
        another filesystem keeps the UUID and is still its own."""
        entry = holds.get(number) or {}
        uuid = entry.get("uuid") if entry.get("fstype") == "btrfs" else None
        all_of = {n for n, e in holds.items() if uuid and e.get("uuid") == uuid} or {number}
        return sorted(devices[n] for n in all_of if n in devices), all_of

    seen: set[str] = set()
    for number, under in mounted.items():
        on, its = lying_on(number)
        seen |= its
        point, kind = min(under, key=len), kinds[number]
        size, used, free = _usage(run, point, left())
        found.add(
            "filesystem", point, on, size=size, used=used, free=free, mount=_text(point),
            fstype=_text(kind), holds=sorted({w for p in under for w in lives.get(p, [])}),
        )  # fmt: skip
    for number, entry in holds.items():  # a file system, or swap, that is not mounted
        kind = str(entry.get("fstype") or "")
        if number in seen or number not in devices or not kind or kind.endswith("_member"):
            continue
        if kind == "crypto_LUKS":
            continue
        on, its = lying_on(number)
        seen |= its
        word = "swap" if kind == "swap" else "filesystem"
        found.add(word, entry.get("label"), on, mount="", fstype=kind, holds=[])


def _guests(found: _Found, text: str | None) -> None:
    """Which guest each volume belongs to, from the current part of its configuration."""
    if text is None:
        found.missing("guests")
        return
    names: dict[str, str] = {}
    disks: dict[str, str] = {}
    past: set[str] = set()  # configurations from here on: their snapshots
    for line in text.splitlines():
        path, _, rest = line.partition(":")
        guest = path.rsplit("/", 1)[-1].removesuffix(".conf")
        if not guest.isdigit() or guest in past:
            continue
        key, _, value = rest.partition(":")
        if rest.startswith("["):
            past.add(guest)
        elif key in ("name", "hostname"):
            names[guest] = _text(value.strip())
        else:
            volume = value.strip().split(",")[0].partition(":")[2]
            if volume:
                disks[volume.rsplit("/", 1)[-1]] = guest
    for node in found.nodes:
        owner = disks.get(node["name"].rsplit("/", 1)[-1])
        if owner and node["kind"] in ("volume", "filesystem"):
            node["guest"] = {"id": owner, "name": names.get(owner, "")}


def collect(run: Probe = probe, *, mounts: str | None = None, pve: bool | None = None) -> dict:
    ends = time.monotonic() + ALL_S

    def left() -> float:
        return max(0.5, min(EACH_S, ends - time.monotonic()))

    def timed(argv: list[str], _seconds: float) -> str | None:
        return run(argv, left())

    found = _Found()
    columns = "NAME,TYPE,SIZE,FSTYPE,LABEL,UUID,MAJ:MIN"
    numbers, holds = _devices(found, timed(["lsblk", "-J", "-b", "-o", columns], EACH_S))
    volumes = _lvm(found, timed, numbers, holds)
    _zfs(found, timed, numbers, holds)
    if mounts is None:
        mounts = timed(["cat", "/proc/self/mountinfo"], EACH_S)
        if mounts is None:
            found.missing("filesystems")
    _filesystems(found, timed, mounts or "", numbers | volumes, holds, left)
    if pve is None:
        pve = timed(["test", "-d", "/etc/pve/qemu-server"], EACH_S) is not None
    if pve:
        _guests(found, timed(GUESTS, EACH_S))
    return {
        "format": 1,
        "nodes": found.nodes,
        "unknown": found.unknown,
        "truncated": found.truncated,
    }


def cli() -> int:
    print(json.dumps(collect()))
    return 0
