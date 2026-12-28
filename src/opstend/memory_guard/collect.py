"""`opstend memory-facts`: who holds the memory of this host, for the page that shows it.

A root command of the agent that only reads. It takes no argument and no input, reads
fixed places, opens nothing for writing, and bounds what it answers. Names of processes
and guests are chosen by others: they are cut to one short line. Command lines are never
read, they can hold passwords.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from opstend.logtext import one_line
from opstend.memory_guard import rank

MOST_PROCESSES = 20_000  # looked at
MOST_GROUPS = 120  # answered: those with the most memory and those ended first
MOST_EVENTS = 20
NAME_LENGTH = 60
TIMEOUT = 15
JOURNAL = [
    "/usr/bin/journalctl", "_TRANSPORT=kernel", "-o", "json", "--no-pager", "--since",
    "-30 days", "-g", "[Oo]ut of memory: Killed process", "-n", str(MOST_EVENTS),
]  # fmt: skip
CONTAINERS = ["/usr/bin/podman", "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}"]
KILLED = re.compile(r"Killed process (\d+) \((.*)\) total-vm:\d+kB, anon-rss:(\d+)kB")
# The guests' and containers' own patterns are the ranker's: they count from the start of
# the path, so what a guest makes inside its own group stays the guest's.
GROUPS = (
    *(g for g in rank.GROUPS if g[0] != "service"),
    ("service", re.compile(r"/([A-Za-z0-9_.@:\\-]{1,100}\.service)(?:/|$)")),
)

# What a command printed; None when it is not there or failed.
Run = Callable[[list[str]], str | None]


def _run(argv: list[str]) -> str | None:
    try:
        done = subprocess.run(argv, capture_output=True, timeout=TIMEOUT, env={}, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout[: 1 << 20].decode(errors="replace") if done.returncode in (0, 1) else None


def _read(path: Path) -> str | None:
    try:
        with path.open("rb") as f:
            return f.read(1 << 16).decode(errors="replace")
    except OSError:
        return None


def _number(text: str | None) -> int | None:
    try:
        return int(str(text).split()[0])
    except (ValueError, IndexError):
        return None


def _name(text: str) -> str:
    return one_line(text.strip(), NAME_LENGTH)


def _memory(root: Path) -> dict[str, int | None]:
    values = {}
    for line in (_read(root / "proc/meminfo") or "").splitlines():
        key, _, rest = line.partition(":")
        values[key] = _number(rest)

    def mb(kb: int | None) -> int | None:
        return None if kb is None else kb // 1024

    out = {"total_mb": mb(values.get("MemTotal")), "available_mb": mb(values.get("MemAvailable"))}
    for kind in ("used", "total"):
        found = [
            _number(_read(node / f"device/mem_info_gtt_{kind}"))
            for node in sorted((root / "sys/class/drm").glob("renderD*"))[:8]
        ]
        known = [n for n in found if n is not None]
        out[f"gtt_{kind}_mb"] = sum(known) // 2**20 if known else None
    return out


def _conf(path: Path, name_key: str) -> tuple[str, list[str]]:
    """Name and tags of a guest, from its settings before the first snapshot."""
    values: dict[str, str] = {}
    for line in (_read(path) or "").splitlines():
        if line.startswith("["):
            break
        key, sep, value = line.partition(":")
        if sep:
            values[key] = value.strip()
    tags = [_name(t) for t in re.split(r"[;, ]+", values.get("tags", "")) if t][:10]
    return _name(values.get(name_key, "")), tags


def _processes(root: Path) -> tuple[list[dict[str, Any]], set[str]]:
    """Each process that holds memory of its own, and the names of all of them."""
    out, names = [], set()
    looked = 0
    for folder in (root / "proc").iterdir():
        own = folder.name == str(os.getpid())  # it would list itself
        if own or not folder.name.isdigit() or looked >= MOST_PROCESSES:
            continue
        looked += 1
        comm = (_read(folder / "comm") or "").strip()
        names.add(comm)
        status = _read(folder / "status") or ""
        rss = re.search(r"^VmRSS:\s+(\d+) kB", status, re.MULTILINE)
        score = _number(_read(folder / "oom_score"))
        adj = _number(_read(folder / "oom_score_adj"))
        if rss is None or score is None or adj is None:  # a kernel thread, or one that ended
            continue
        group = ("process", folder.name)
        cgroup = (_read(folder / "cgroup") or "").strip().rpartition("::")[2]
        matches = [(f.start(), kind, f[1]) for kind, p in GROUPS if (f := p.search(cgroup))]
        if matches:  # the outermost group counts
            group = min(matches)[1:]
        # The share of each: pages several processes use are divided among them.
        pss = re.search(r"^Pss:\s+(\d+) kB", _read(folder / "smaps_rollup") or "", re.MULTILINE)
        size = int((pss or rss)[1])
        out.append(
            {"group": group, "cgroup": cgroup, "comm": comm, "rss_kb": size, "score": score,
             "adj": adj}
        )  # fmt: skip
    return out, names


def _groups(root: Path, processes: list[dict[str, Any]], run: Run) -> list[dict[str, Any]]:
    containers: dict[str, str] = {}
    if any(p["group"][0] == "container" for p in processes):
        for line in (run(CONTAINERS) or "").splitlines():
            ident, _, name = line.partition(" ")
            containers[ident] = name
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for p in processes:
        kind, ident = p["group"]
        g = out.get(p["group"])
        if g is None:
            name, tags = p["comm"], list[str]()
            if kind == "vm":
                name, tags = _conf(root / f"etc/pve/qemu-server/{ident}.conf", "name")
            elif kind == "lxc":
                name, tags = _conf(root / f"etc/pve/lxc/{ident}.conf", "hostname")
            elif kind == "container":
                name, ident = containers.get(ident, ""), ident[:12]
            elif kind == "service":
                name = ident
            g = out[p["group"]] = {
                "kind": kind, "id": ident, "name": _name(name), "tags": tags,
                "rss_kb": 0, "score": -1, "adj": 0, "processes": 0,
            }  # fmt: skip
            if kind == "service":
                g["base"] = rank.basic(root, p["cgroup"])
        g["rss_kb"] += p["rss_kb"]
        g["processes"] += 1
        if p["score"] > g["score"]:  # the kernel takes processes: the first of the group
            g["score"], g["adj"] = p["score"], p["adj"]
    return sorted(out.values(), key=lambda g: (-g["score"], -g["rss_kb"]))


def _events(run: Run) -> list[dict[str, Any]] | None:
    printed = run(JOURNAL)
    if printed is None:
        return None
    out = []
    for line in printed.splitlines()[:MOST_EVENTS]:
        try:
            entry = json.loads(line)
            message = str(entry["MESSAGE"])
            found = KILLED.search(message)
            at = int(entry["__REALTIME_TIMESTAMP"]) // 1_000_000
        except (ValueError, KeyError, TypeError):
            continue
        if found:
            out.append(
                {
                    "at": at,
                    "pid": int(found[1]),
                    "name": _name(found[2]),
                    "rss_mb": int(found[3]) // 1024,
                    "limit": message.startswith("Memory cgroup"),
                }
            )
    return sorted(out, key=lambda e: -e["at"])


def collect(root: Path = Path("/"), run: Run = _run) -> dict[str, Any]:
    processes, names = _processes(root)
    groups = _groups(root, processes, run)
    most = sorted(groups, key=lambda g: -g["rss_kb"])[: MOST_GROUPS - 20]
    kept = [g for g in groups if g in most or g in groups[:20]]
    left = [g for g in groups if g not in kept]
    for g in kept:
        g["rss_mb"] = g.pop("rss_kb") // 1024
    return {
        "format": 1,
        "at": int(time.time()),
        "memory": _memory(root),
        "groups": kept,
        "left_out": {"groups": len(left), "rss_mb": sum(g["rss_kb"] for g in left) // 1024},
        "guard": {"earlyoom": "earlyoom" in names, "oomd": "systemd-oomd" in names},
        "events": _events(run),
    }


def cli() -> int:
    print(json.dumps(collect()))
    return 0
