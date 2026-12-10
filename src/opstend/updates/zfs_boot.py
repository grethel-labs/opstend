"""One opt-in rollback layout: Ubuntu boot environments managed by ZFSBootMenu."""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from opstend.adapters.runner import Runner

WAY = "zfsbootmenu"
OPT_IN = "org.opstend:rollback"
OWNER = "org.opstend:host-update"
COMMAND = ["/opt/opstend/current/bin/opstend", "host-zfs-boot"]
ROOT = re.compile(r"([A-Za-z][A-Za-z0-9_-]*)/ROOT/[A-Za-z0-9][A-Za-z0-9_-]{0,80}")
NAME = re.compile(r"opstend-update-[0-9a-f]{24}")
PERSISTENT = ("/etc/opstend", "/opt/opstend", "/var/lib/opstend-backups", "/var/lib/containers")


async def remote(runner: Runner, action: str, **fields: str) -> dict[str, Any]:
    result = await runner.run(
        COMMAND,
        timeout=60,
        check=action != "probe",
        input_data=json.dumps({"action": action, **fields}).encode(),
    )
    if action == "probe" and (result.code or not result.stdout):
        return {}
    answer: dict[str, Any] = json.loads(result.stdout)
    return answer


def _read(*argv: str, optional: bool = False) -> str:
    result = subprocess.run(argv, capture_output=True, text=True, timeout=20)
    if result.returncode and not optional:
        raise ValueError(result.stderr.strip() or f"{argv[0]} returned {result.returncode}")
    return result.stdout.strip() if result.returncode == 0 else ""


def _mount(path: str) -> str:
    return _read("findmnt", "-rn", "-o", "SOURCE,FSTYPE", "--target", str(Path(path).resolve()))


def _property(dataset: str, name: str, *, optional: bool = False) -> str:
    return _read("zfs", "get", "-H", "-o", "value", name, dataset, optional=optional)


def _layout() -> tuple[str, str, str]:
    from opstend.config import Config

    mount = _mount("/")
    root, _, fs = mount.partition(" ")
    match = ROOT.fullmatch(root)
    if fs != "zfs" or match is None:
        raise ValueError("the root file system is not a ZFS boot environment")
    pool = match[1]
    if _property(pool, OPT_IN) != "zfsbootmenu":
        raise ValueError("the administrator has not enabled OpsTend rollback for this pool")
    if _property(root, "canmount") != "noauto" or _property(root, "mountpoint") != "/":
        raise ValueError("the boot environment must have mountpoint=/ and canmount=noauto")
    if re.search(r"^VERSION_ID=\"?24\.04\"?$", Path("/etc/os-release").read_text(), re.M) is None:
        raise ValueError("this ZFS boot environment layout is supported on Ubuntu 24.04")
    if any(_mount(path) != mount for path in ("/boot", "/etc", "/usr", "/var/lib/dpkg")):
        raise ValueError("the kernel, system and package database must be in the boot environment")
    configuration = Config.load("/etc/opstend/opstend.yaml")
    for path in (*PERSISTENT, configuration.data_dir):
        source, _, fs_type = _mount(path).partition(" ")
        if (
            fs_type != "zfs"
            or not source.startswith(f"{pool}/")
            or source.startswith(f"{pool}/ROOT/")
            or _property(source, "canmount") != "on"
        ):
            raise ValueError(f"{path} must be on a separately mounted, persistent ZFS dataset")
    bootfs = _read("zpool", "get", "-H", "-o", "value", "bootfs", pool)
    return pool, root, bootfs


def _operate(ask: dict[str, str]) -> dict[str, str]:
    pool, root, bootfs = _layout()
    action = ask["action"]
    if action == "probe":
        return {"root": root} if bootfs == root else {}
    name = ask["name"]
    if NAME.fullmatch(name) is None:
        raise ValueError("invalid OpsTend boot environment name")
    clone = f"{pool}/ROOT/{name}"
    source = ask.get("source", root)
    if ROOT.fullmatch(source) is None or not source.startswith(f"{pool}/ROOT/"):
        raise ValueError("the update snapshot must belong to this pool")
    snapshot = f"{source}@{name}"
    snapshot_type = _property(snapshot, "type", optional=True)
    if snapshot_type and _property(snapshot, OWNER) != name:
        raise ValueError("the snapshot does not belong to OpsTend's update")
    origin = _property(clone, "origin", optional=True)
    if origin and origin != snapshot:
        raise ValueError("the boot environment does not come from this update snapshot")
    if action == "take":
        if source != root or bootfs != root or clone == root:
            raise ValueError("the active boot environment has changed")
        if not snapshot_type:
            _read("zfs", "snapshot", "-o", f"{OWNER}={name}", snapshot)
        if not origin:
            commandline = _property(root, "org.zfsbootmenu:commandline")
            if commandline == "-":
                commandline = ""
            _read(
                "zfs",
                "clone",
                "-o",
                "mountpoint=/",
                "-o",
                "canmount=noauto",
                "-o",
                "org.zfsbootmenu:active=on",
                "-o",
                f"org.zfsbootmenu:commandline={commandline}",
                snapshot,
                clone,
            )
    elif action == "select":
        if not origin or root not in (source, clone) or bootfs not in (source, clone):
            raise ValueError("the active or default boot environment has changed")
        if bootfs != clone:
            _read("zpool", "set", f"bootfs={clone}", pool)
    elif action == "remove":
        if clone in (root, bootfs):
            raise ValueError("the boot environment is still the active or next root")
        if origin:
            _read("zfs", "destroy", clone)
        if snapshot_type:
            _read("zfs", "destroy", snapshot)
    else:
        raise ValueError("unknown ZFS boot environment command")
    return {"root": root, "source": source, "clone": clone}


def cli() -> int:
    try:
        if os.geteuid() != 0:
            raise PermissionError("this command runs through the root agent")
        # Keep the check and its mutation together when a controller retries a job.
        ask = json.loads(sys.stdin.buffer.read(4096))
        with open("/run/opstend-zfs-update.lock", "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            print(json.dumps(_operate(ask)))
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0
