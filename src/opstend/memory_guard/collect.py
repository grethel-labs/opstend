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
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from opstend.logtext import one_line
from opstend.memory_guard import rank, throwaway

MOST_PROCESSES = 20_000  # looked at
MOST_GROUPS = 120  # answered: those with the most memory and those ended first
MOST_EVENTS = 20  # for the page
MOST_NEW = 200  # for the controller, which asks for what is new since it last asked
DAYS = 30
NAME_LENGTH = 60
TIMEOUT = 15
# Written by the ranker (`rank._keep_seen`).
SEEN = "run/opstend-memory-guard/seen.json"
# Written by the ranker (`rank.hold`).
HELD = "run/opstend-memory-guard/held.json"
# The kernel's own lines and those of earlyoom's unit: anything else in the journal may
# say the same words and is not believed.
_SINCE = ["-o", "json", "--no-pager", "--since", f"-{DAYS} days", "-n", str(MOST_EVENTS * 3)]
JOURNAL = [
    "/usr/bin/journalctl", "_TRANSPORT=kernel", *_SINCE,
    "-g", "[Oo]ut of memory: Killed process|oom-kill:constraint",
]  # fmt: skip
EARLY = ["/usr/bin/journalctl", "_SYSTEMD_UNIT=earlyoom.service", *_SINCE, "-g", "^sending SIG"]
# The line also carries the command line; nothing after the size is read.
SENT = re.compile(
    r'^sending (SIGTERM|SIGKILL) to process (\d+) uid -?\d+ "(.{0,64}?)": '
    r"(?:oom_score|badness) \d+, VmRSS (\d+) MiB"
)
CONTEXT = re.compile(r"^oom-kill:constraint=\w+,(?:.*?,)?task_memcg=([^,]*),task=")
# The group whose limit was reached: a container's own, or the one throwaway work shares.
LIMIT_OF = re.compile(r",oom_memcg=([^,]*),")
# Both print the user id as a signed number: one of a container with its own user
# namespace is above 2^31 and then negative.
CONTEXT_PID = re.compile(r",pid=(\d+),uid=-?\d+$")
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
    if (arc := _arc(root)) is not None:
        out["arc_reclaimable_mb"] = arc // 2**20
    return out


def _arc(root: Path) -> int | None:
    """How many bytes ZFS would give back of its cache; None without ZFS. `MemAvailable`
    does not count them."""
    text = _read(root / "proc/spl/kstat/zfs/arcstats") or ""
    found = dict(re.findall(r"^(size|c_min)\s+\d+\s+(\d+)$", text, re.MULTILINE))
    if len(found) != 2:
        return None
    return max(int(found["size"]) - int(found["c_min"]), 0)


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


def _configured(root: Path) -> dict[str, dict[str, Any]]:
    """What each guest is set to, running or not: starting one needs it."""
    out: dict[str, dict[str, Any]] = {}
    for kind, folder in (("vm", "qemu-server"), ("lxc", "lxc")):
        for conf in sorted((root / "etc/pve" / folder).glob("*.conf"))[: MOST_GROUPS * 4]:
            values: dict[str, str] = {}
            for line in (_read(conf) or "").splitlines():
                if line.startswith("["):
                    break
                key, sep, value = line.partition(":")
                if sep:
                    values[key] = value.strip()
            mb = _number(values.get("memory", "").replace("current=", ""))
            least = _number(values.get("balloon"))
            out[f"{kind}/{conf.stem}"] = {
                "mb": mb if mb is not None else (512 if kind == "vm" else None),
                "balloon": bool(least and mb and least < mb),
            }
    return out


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
        matches = [
            (f.start(), kind, f[1], f.end()) for kind, p in GROUPS if (f := p.search(cgroup))
        ]
        scope = ""
        if matches:  # the outermost group counts
            _, kind, ident, end = min(matches)
            group, scope = (kind, ident), cgroup[:end]
        # The share of each: pages several processes use are divided among them.
        pss = re.search(r"^Pss:\s+(\d+) kB", _read(folder / "smaps_rollup") or "", re.MULTILINE)
        size = int((pss or rss)[1])
        out.append(
            {"group": group, "cgroup": cgroup, "scope": scope, "comm": comm, "rss_kb": size,
             "score": score, "adj": adj}
        )  # fmt: skip
    return out, names


def _containers(run: Run, *more: str) -> dict[str, str]:
    lines = (run([*CONTAINERS, *more]) or "").splitlines()
    return {ident: name for ident, _, name in (line.partition(" ") for line in lines)}


def _held_itself(root: Path, scope: str) -> int | None:
    """What a container holds that the kernel cannot give back as it does the page cache:
    its own and its shared memory, in MB, a MB begun counting as one. None where its
    control group does not say. `scope` is the container's group, not the one its
    processes sit in."""
    held = rank._own_memory(root / f"sys/fs/cgroup{scope}")
    return -(-held // 2**20) if held else None


def _groups(
    root: Path, processes: list[dict[str, Any]], containers: dict[str, str]
) -> list[dict[str, Any]]:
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
            if kind == "container" and (held := _held_itself(root, p["scope"])) is not None:
                g["own_mb"] = held
        g["rss_kb"] += p["rss_kb"]
        g["processes"] += 1
        if p["score"] > g["score"]:  # the kernel takes processes: the first of the group
            g["score"], g["adj"] = p["score"], p["adj"]
    return sorted(out.values(), key=lambda g: (-g["score"], -g["rss_kb"]))


def _entries(printed: str) -> list[tuple[int, str]]:
    """(second, message), oldest first: journalctl may print them the other way round."""
    found = []
    for line in printed.splitlines():
        try:
            entry = json.loads(line)
            found.append((int(entry["__REALTIME_TIMESTAMP"]), str(entry["MESSAGE"])[:2000]))
        except (ValueError, KeyError, TypeError):
            continue
    return [(at // 1_000_000, message) for at, message in sorted(found, key=lambda e: e[0])]


def _what(root: Path, cgroup: str, containers: dict[str, str]) -> dict[str, Any] | None:
    """The guest, container or unit a control group belongs to."""
    for kind, pattern in GROUPS:
        if found := pattern.search(cgroup):
            ident, name, tags = found[1], "", list[str]()
            if kind == "vm":
                name, tags = _conf(root / f"etc/pve/qemu-server/{ident}.conf", "name")
            elif kind == "lxc":
                name, tags = _conf(root / f"etc/pve/lxc/{ident}.conf", "hostname")
            elif kind == "container":
                name, ident = containers.get(ident, ""), ident[:12]
            else:
                name = ident
            return {"kind": kind, "id": _name(ident), "name": _name(name), "tags": tags}
    return None


def _kernel(printed: str, root: Path, containers: dict[str, str]) -> Iterator[dict[str, Any]]:
    groups: dict[int, str] = {}
    shared: set[int] = set()
    for at, message in _entries(printed):
        if (context := CONTEXT.search(message)) and (pid := CONTEXT_PID.search(message)):
            groups[int(pid[1])] = context[1]
            if (of := LIMIT_OF.search(message)) and of[1] == throwaway.CGROUP:
                shared.add(int(pid[1]))
        elif found := KILLED.search(message):
            ceiling = {"ceiling": True} if int(found[1]) in shared else {}
            yield {
                **ceiling,
                "at": at, "actor": "kernel", "pid": int(found[1]), "name": _name(found[2]),
                "rss_mb": int(found[3]) // 1024, "hard": True,
                # At the limit of one group, not because the machine was out of memory.
                "limit": message.startswith("Memory cgroup"),
                "group": _what(root, groups.pop(int(found[1]), ""), containers),
            }  # fmt: skip


def _alive(root: Path, pid: str, start: int) -> bool:
    """Whether the process that was seen under this number still runs."""
    booted = re.search(r"^btime (\d+)", _read(root / "proc/stat") or "", re.MULTILINE)
    ticks = rank._started(root / "proc" / pid)
    if booted is None or not ticks.isdigit():
        return False
    return abs(int(int(booted[1]) + int(ticks) / os.sysconf("SC_CLK_TCK")) - start) <= 1


def _early(printed: str, root: Path, seen: Path) -> Iterator[dict[str, Any]]:
    """earlyoom writes the command line into its own line, unchanged: one with a line
    break makes up lines of its unit (seen live). So a line is believed with a name only
    where the ranker saw that process under that number and name, and it runs no more."""
    try:
        known = dict(json.loads(_read(seen) or "{}"))
    except (ValueError, TypeError):
        known = {}
    last: dict[int, dict[str, Any]] = {}
    for at, message in _entries(printed):
        if not (found := SENT.match(message)):
            continue
        pid = int(found[2])
        # Asked again and then killed: one event, at the time it was first asked.
        if (event := last.get(pid)) and at - event["seen"] < 120:
            event["seen"] = at
            event["hard"] = event["hard"] or found[1] == "SIGKILL"
            continue
        was = known.get(found[2])
        if not isinstance(was, dict):
            was = {}
        sure = (
            bool(was)
            and isinstance(was.get("start"), int)
            and was["start"] <= at
            and was.get("comm") == _name(found[3])
            and not _alive(root, found[2], was["start"])
        )
        group = None
        if sure and was.get("kind"):
            group = {k: was.get(k) for k in ("kind", "id", "name", "tags")}
        last[pid] = {
            "at": at, "seen": at, "actor": "earlyoom", "pid": pid,
            "name": _name(found[3]) if sure else "",
            "rss_mb": int(found[4]) if sure else 0,
            "hard": found[1] == "SIGKILL", "limit": False, "group": group,
        }  # fmt: skip
        yield last[pid]


def held(path: Path, at: int) -> list[dict[str, Any]] | None:
    """The three groups that held the most just before `at`, and by how much each grew in
    the hour before; None where the ranker did not look then."""
    runs = rank.held_runs(path)
    before = [r for r in runs if 0 < at - r["at"] <= rank.HELD_STEP + 60]
    if not before:
        return None
    last = max(before, key=lambda r: r["at"])
    # The one closest to an hour before; less than half an hour says little.
    back = [r for r in runs if 1800 <= last["at"] - r["at"] <= 3900]
    old = min(back, key=lambda r: abs(last["at"] - r["at"] - 3600), default=None)
    was = {g[0]: g[4] for g in old["groups"]} if old else {}
    return [
        {
            "kind": kind, "id": _name(ident), "name": _name(name), "mb": mb, "vram_mb": vram,
            "grew_mb": mb - was[key] if key in was else None,
            "minutes": round((last["at"] - old["at"]) / 60) if key in was and old else None,
        }
        for key, kind, ident, name, mb, vram in last["groups"][:3]
    ]  # fmt: skip


def _events(
    root: Path, run: Run, seen: Path, since: int | None = None, most: int = MOST_EVENTS
) -> list[dict[str, Any]] | None:
    def asked(command: list[str]) -> list[str]:
        out = list(command)
        out[out.index("-n") + 1] = str(most * 3)
        if since is not None:
            out[out.index("--since") + 1] = f"@{since}"
        return out

    printed = run(asked(JOURNAL))
    if printed is None:
        return None
    early = list(_early(run(asked(EARLY)) or "", root, seen))
    for event in early:
        del event["seen"]
    # What was ended is often not running any more: its name is asked for among all, and
    # only where a container was ended.
    containers = _containers(run, "-a") if "/libpod-" in printed else {}
    out = [*_kernel(printed, root, containers), *early]
    out = sorted(out, key=lambda e: (-e["at"], e["pid"]))[:most]
    for event in out:
        # At one group's own ceiling, who else was large says nothing.
        if not event["limit"] and (found := held(root / HELD, event["at"])):
            event["held"] = found
    return out


def events(
    since: int, root: Path = Path("/"), run: Run = _run, seen: Path | None = None
) -> dict[str, Any]:
    """Only what was ended since then: reads no process and no memory."""
    since = max(since, int(time.time()) - DAYS * 86400)
    return {"format": 1, "events": _events(root, run, seen or root / SEEN, since, MOST_NEW)}


def quick(root: Path = Path("/")) -> dict[str, Any]:
    """What a start needs to know: reads no process and no journal."""
    return {"format": 1, "memory": _memory(root), "configured": _configured(root)}


def collect(root: Path = Path("/"), run: Run = _run, seen: Path | None = None) -> dict[str, Any]:
    processes, names = _processes(root)
    containers = _containers(run)
    groups = _groups(root, processes, containers)
    # A container may hold much that none of its processes has mapped.
    most = sorted(groups, key=lambda g: -max(g["rss_kb"], g.get("own_mb", 0) * 1024))
    most = most[: MOST_GROUPS - 20]
    kept = [g for g in groups if g in most or g in groups[:20]]
    left = [g for g in groups if g not in kept]
    for g in kept:
        g["rss_mb"] = g.pop("rss_kb") // 1024
    return {
        "format": 1,
        "at": int(time.time()),
        "memory": _memory(root),
        "configured": _configured(root),
        "groups": kept,
        "left_out": {"groups": len(left), "rss_mb": sum(g["rss_kb"] for g in left) // 1024},
        "guard": {"earlyoom": "earlyoom" in names, "oomd": "systemd-oomd" in names},
        "events": _events(root, run, seen or root / SEEN),
    }


def cli(only_events: bool = False, only_quick: bool = False) -> int:
    if only_quick:
        print(json.dumps(quick()))
        return 0
    if not only_events:
        print(json.dumps(collect()))
        return 0
    try:
        since = int(json.loads(sys.stdin.buffer.read(1 << 10))["since"])
    except (ValueError, KeyError, TypeError) as exc:
        print(f"invalid request: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(events(since)))
    return 0
