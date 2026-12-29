#!/usr/bin/python3
"""The ranker of the memory guard: sets `oom_score_adj` of what the settings name.

Run by a timer of the host's own, copied out of OpsTend, so it goes on when OpsTend is
slow, gone or removed. It needs only Python. It writes nothing but `oom_score_adj`: of the
guests, containers and services the settings name, and of the host's basic services (small
ones a package brought). What it changes it notes. Anything else it writes only to take
back a protection that was inherited from those (`MARKS`). What is never ended (-1000)
stays so.

    rank.py rank|restore
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

CONFIG = Path("/etc/opstend/memory-guard.json")
BEFORE = Path("/run/opstend-memory-guard/before.json")
PODMAN = ["/usr/bin/podman", "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}"]
NEVER = -1000
# How long and how many processes are remembered for the events.
SEEN_FOR, SEEN_MOST = 3600, 200
MOST_PROCESSES = 100_000
# What held the memory: every run of the last minutes, then one per five minutes, so an
# event can say who was large just before it and how that one grew.
HELD_EVERY_RUN, HELD_STEP, HELD_FOR = 900, 300, 4500
HELD_MOST, HELD_LEAST = 40, 64 << 20
# Graphics memory is looked for only where this much of the system's is taken by it.
GTT_LEAST = 256 << 20
# One off the design's -900 and -950: a process that carries one of these outside what gets
# it can only have inherited it from there.
BASE = -899
OPSTEND = -949
MARKS = (BASE, OPSTEND)
# A basic service that holds more than this share of the memory is left as it is: ending
# it would free much. Never below the floor, so a small host keeps its services.
SHARE_PCT = 5
FLOOR = 512 << 20
# Units whose name is new each time: what is kept of them is kept for their folder.
TRANSIENT = re.compile(r"(session|run)-[\w-]+\.(scope|service)")
GPU = ("/dev/kfd", "/dev/dri/renderD", "/dev/nvidia")
# From the start of the path: a guest or container can make groups inside its own.
SERVICE = re.compile(r"^/system\.slice/(?:[^/]+\.slice/)*([^/]{1,200})\.service(?=/|$)")
GROUPS = (
    ("vm", re.compile(r"^/qemu\.slice/(\d{1,9})\.scope(?=/|$)")),
    ("lxc", re.compile(r"^/lxc/(\d{1,9})(?=/|$)")),
    # The second place: OpsTend's slice for throwaway work (`throwaway.SLICE`).
    (
        "container",
        re.compile(
            r"^/(?:machine\.slice|opstend\.slice/opstend-throwaway\.slice)"
            r"/libpod-([0-9a-f]{64})\.scope(?=/|$)"
        ),
    ),
    ("service", SERVICE),
)

Run = Callable[[list[str]], str | None]


def _run(argv: list[str]) -> str | None:
    try:
        done = subprocess.run(argv, capture_output=True, timeout=10, env={}, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.decode(errors="replace") if done.returncode == 0 else None


def _read(path: Path) -> str:
    try:
        with path.open("rb") as f:
            return f.read(1 << 16).decode(errors="replace")
    except OSError:
        return ""


def _started(folder: Path) -> str:
    """When a process started: its number alone may be another one's by now."""
    fields = _read(folder / "stat").rpartition(")")[2].split()
    return fields[19] if len(fields) > 19 else ""


def _guest(root: Path, kind: str, ident: str) -> tuple[str, set[str]]:
    folder, key = ("qemu-server", "name") if kind == "vm" else ("lxc", "hostname")
    values: dict[str, str] = {}
    for line in _read(root / f"etc/pve/{folder}/{ident}.conf").splitlines():
        if line.startswith("["):
            break
        name, sep, value = line.partition(":")
        if sep:
            values[name] = value.strip()
    return values.get(key, ""), set(re.split(r"[;, ]+", values.get("tags", "")))


def _group(cgroup: str) -> tuple[str, str] | None:
    for kind, pattern in GROUPS:
        if found := pattern.search(cgroup):
            return kind, found[1]
    return None


def kept_path(cgroup: str) -> str | None:
    """The path on the host that a kept value may be said for; None inside a guest or a
    container, which name their own groups."""
    if (key := _group(cgroup)) and key[0] != "service":
        return None
    head, _, leaf = cgroup.rpartition("/")
    found = TRANSIENT.fullmatch(leaf)
    return f"{head}/{found[1]}-*.{found[2]}" if found else cgroup


def _wanted(config: dict[str, Any], kind: str, name: str, tags: set[str]) -> int | None:
    if kind == "service":
        return next((adj for p, adj in config["services"] if name.startswith(p)), None)
    # A guest's name alone is anybody's choice: it counts with OpsTend's mark on the guest.
    ours = kind == "container" or any(t.startswith("wl-") or t == "opstend-vm" for t in tags)
    for prefix, adj in config["prefixes"]:
        if ours and name.startswith(prefix):
            return int(adj)
    for tag, adj in config["tags"]:  # the first that the guest carries
        if tag in tags or (tag.endswith("-") and any(t.startswith(tag) for t in tags)):
            return int(adj)
    found = config["names"].get(name)
    return None if found is None else int(found)


def _packaged(root: Path, unit: str) -> bool:
    """A package brought the unit, and nobody replaced it with a file of their own."""
    names = [unit]
    if "@" in unit:
        names.append(f"{unit.partition('@')[0]}@.service")
    for name in names:
        own = root / "etc/systemd/system" / name
        if own.is_file() and not own.is_symlink():
            return False
    folders = ("usr/lib/systemd/system", "lib/systemd/system")
    return any((root / f / n).is_file() for f in folders for n in names)


def _uses_gpu(root: Path, folder: Path) -> bool:
    """Graphics memory is not counted in a service's own, so such a one may be large."""
    for procs in [folder / "cgroup.procs", *folder.glob("*/cgroup.procs")]:
        for pid in _read(procs).split()[:200]:
            try:
                open_files = list((root / "proc" / pid / "fd").iterdir())[:1000]
            except OSError:
                continue
            for entry in open_files:
                try:
                    if os.readlink(entry).startswith(GPU):
                        return True
                except OSError:
                    continue
    return False


def basic(root: Path, cgroup: str) -> str:
    """Whether the service of this cgroup is a basic one of the host: "yes", "big" or
    "gpu" for one that would be but is left as it is, else ""."""
    found = SERVICE.search(cgroup)
    if found is None or not _packaged(root, f"{found[1]}.service"):
        return ""
    folder = root / f"sys/fs/cgroup{cgroup[: found.end()]}"
    total = re.search(r"^MemTotal:\s+(\d+) kB", _read(root / "proc/meminfo"), re.MULTILINE)
    held = re.findall(r"^(?:anon|shmem) (\d+)$", _read(folder / "memory.stat"), re.MULTILINE)
    if total is None or not held:
        return ""
    if sum(map(int, held)) > max(int(total[1]) * 1024 * SHARE_PCT // 100, FLOOR):
        return "big"
    return "gpu" if _uses_gpu(root, folder) else "yes"


def _noted(before: Path) -> dict[str, dict[str, list[Any]]]:
    try:
        kept = json.loads(before.read_text())
        return {"pids": dict(kept["pids"]), "groups": dict(kept["groups"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"pids": {}, "groups": {}}


def _note(before: Path, noted: dict[str, dict[str, list[Any]]]) -> None:
    part = before.with_suffix(".new")
    part.write_text(json.dumps(noted))
    os.replace(part, before)


@contextlib.contextmanager
def _alone(before: Path) -> Iterator[None]:
    """One at a time: two runs would overwrite what each other noted."""
    before.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    with before.with_suffix(".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _was(noted: dict[str, dict[str, list[Any]]], folder: Path, cgroup: str, now: int) -> int:
    """The value from before OpsTend; the kernel's own when nothing was noted."""
    if (own := noted["pids"].get(folder.name)) and own[0] == _started(folder):
        return int(own[1])
    if (group := noted["groups"].get(cgroup)) and group[0] == now:
        return int(group[1])
    return 0 if now in MARKS else now


def _processes(root: Path) -> Iterator[tuple[Path, str, int]]:
    looked = 0
    for folder in (root / "proc").iterdir():
        if not folder.name.isdigit() or looked >= MOST_PROCESSES:
            continue
        looked += 1
        cgroup = _read(folder / "cgroup").strip().rpartition("::")[2]
        try:
            yield folder, cgroup, int(_read(folder / "oom_score_adj"))
        except ValueError:  # it ended meanwhile
            continue


def _write(path: Path, value: int) -> bool:
    try:
        path.write_text(f"{value}\n")
    except OSError:  # it ended meanwhile
        return False
    return True


STATE = Path("/etc/opstend/memory-guard/takeover.json")
PHASES = ("preparing", "ours", "restoring")
PREPARING_FOR = 3600  # seconds after which an unfinished takeover is given up
SYSTEMCTL = "/usr/bin/systemctl"
OWN_TIMER = "opstend-memory-rank.timer"


class Unknown(Exception):
    """The state of a takeover cannot be read: nothing is written and nothing switched."""


def taking(path: Path) -> dict[str, Any] | None:
    """Where the takeover of a hand-made order stands; None where there is none."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None
    try:
        state = json.loads(text)
        if state["phase"] not in PHASES:
            raise ValueError("phase")
        for timer in state["timers"]:
            timer["name"], timer["service"], timer["enabled"], timer["active"]
        int(state["since"])
    except (ValueError, KeyError, TypeError) as exc:
        raise Unknown(str(path)) from exc
    return dict(state)


def save(path: Path, state: dict[str, Any]) -> None:
    """Whole or not at all, and on the disk: it is what decides after a restart."""
    part = path.with_suffix(".new")
    with part.open("w") as f:
        json.dump(state, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, path)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def theirs_back(timers: list[dict[str, Any]], run: Run) -> bool:
    """Their timers as they were; whether that worked."""
    ok = True
    for timer in timers:
        if timer["enabled"]:
            ok = run([SYSTEMCTL, "enable", timer["name"]]) is not None and ok
        if timer["active"]:
            ok = run([SYSTEMCTL, "start", timer["name"]]) is not None and ok
    return ok


def _runs(name: str, run: Run) -> bool:
    return (
        run([SYSTEMCTL, "is-active", name]) is not None
        or run([SYSTEMCTL, "is-enabled", name]) is not None
    )


def _theirs_off(state: dict[str, Any], run: Run) -> bool:
    """Stops their timers and waits for a run of theirs that is under way."""
    for timer in state["timers"]:
        if run([SYSTEMCTL, "disable", "--now", timer["name"]]) is None:
            return False
        for _ in range(10):  # the unit of the ranker has 20 seconds
            said = run([SYSTEMCTL, "show", "-p", "ActiveState", "--value", timer["service"]])
            if said is not None and said.strip() not in ("activating", "active", "deactivating"):
                break
            time.sleep(1)
        else:
            return False
    return True


def cycle(
    config: dict[str, Any],
    before: Path,
    path: Path = STATE,
    root: Path = Path("/"),
    run: Run = _run,
    now: int | None = None,
) -> int:
    """One run of the timer. While a hand-made order is taken over, exactly one of the two
    writes: theirs until the state says "ours", ours once their timers are off."""
    state = taking(path)
    if state is None:
        return _rank(config, before, root, run)
    if state["phase"] == "ours" and (path.parent / "rescued").is_file():
        # The rescue switched theirs on again after this kept failing.
        save(path, {**state, "phase": "restoring", "failed": True})
        return 0
    if state["phase"] == "preparing":
        if (time.time() if now is None else now) - state["since"] > PREPARING_FOR:
            run([SYSTEMCTL, "disable", "--now", OWN_TIMER])
        return 0
    if state["phase"] == "restoring":
        theirs_back(state["timers"], run)
        return 0
    if state.get("returned"):
        return 0
    if state.get("taken"):
        if any(_runs(t["name"], run) for t in state["timers"]):
            save(path, {**state, "returned": True})  # somebody's choice: said, not fought
            return 0
        return _rank(config, before, root, run)
    if not _theirs_off(state, run):
        theirs_back(state["timers"], run)
        return 0
    failed = True
    try:
        refused: list[Path] = []
        changed = _rank(config, before, root, run, refused)
        failed = bool(refused)
    finally:
        if failed:
            save(path, {**state, "phase": "restoring", "failed": True})
            theirs_back(state["timers"], run)
    if not failed:
        save(path, {**state, "taken": True})
    return changed


def own_sum() -> str:
    """Which ranker this is: a host's copy follows the installed one."""
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def values(root: Path = Path("/")) -> dict[str, int]:
    return {folder.name: now for folder, _, now in _processes(root)}


def rank(config: dict[str, Any], before: Path, root: Path = Path("/"), run: Run = _run) -> int:
    """How many processes got another value."""
    with _alone(before):
        return _rank(config, before, root, run)


def _rank(
    config: dict[str, Any],
    before: Path,
    root: Path,
    run: Run,
    refused: list[Path] | None = None,
    dry: bool = False,
) -> int:
    kept = {k["path"]: k for k in config.get("kept", [])}
    wanted_of: dict[str, int | None] = {}
    containers: dict[str, str] | None = None
    noted = _noted(before)
    writes: list[tuple[Path, int]] = []
    pids: set[str] = set()
    cgroups: set[str] = set()
    groups: dict[str, dict[str, Any]] = {}
    alive: list[tuple[Path, dict[str, Any]]] = []
    for folder, cgroup, now in _processes(root):
        if cgroup not in wanted_of:
            wanted = None
            if key := _group(cgroup):
                kind, ident = key
                name, tags = ident, set[str]()
                if kind in ("vm", "lxc"):
                    name, tags = _guest(root, kind, ident)
                elif kind == "container":
                    if containers is None:
                        lines = (run(PODMAN) or "").splitlines()
                        containers = dict(line.split(" ", 1) for line in lines if " " in line)
                    name = containers.get(ident, "")
                groups[cgroup] = {
                    "kind": kind, "id": ident[:12] if kind == "container" else ident,
                    "name": name, "tags": sorted(t for t in tags if t)[:20],
                }  # fmt: skip
                wanted = config.get("guests", {}).get(f"{kind}/{ident}")
                if wanted is None:
                    wanted = _wanted(config, kind, name, tags)
                if wanted is None and kind == "service" and basic(root, cgroup) == "yes":
                    wanted = BASE
            wanted_of[cgroup] = wanted
        wanted = wanted_of[cgroup]
        # What a podman of OpsTend starts inherits its value (`adapters.runner`).
        if wanted == OPSTEND and _read(folder / "comm").strip() == "podman":
            wanted = None
        alive.append((folder, groups.get(cgroup, {})))
        if own := kept.get(kept_path(cgroup) or ""):
            wanted = own["except"].get(_read(folder / "comm").strip(), own["adj"])
        pids.add(folder.name)
        cgroups.add(cgroup)
        if wanted is None:
            if now in MARKS:
                writes.append((folder / "oom_score_adj", _was(noted, folder, cgroup, now)))
            continue
        if now in (wanted, NEVER) or (wanted == BASE and now < BASE and now != OPSTEND):
            continue
        was = _was(noted, folder, cgroup, now)
        noted["pids"][folder.name] = [_started(folder), was]
        noted["groups"].setdefault(cgroup, [wanted, was])
        writes.append((folder / "oom_score_adj", wanted))
    if dry:
        return len(writes)
    with contextlib.suppress(OSError):  # an event then says less, the order stays
        _keep_seen(before.with_name("seen.json"), root, alive)
    with contextlib.suppress(OSError):
        hold(before.with_name("held.json"), root, int(time.time()), run)
    if not writes:
        return 0
    # Noted before it is written: a stop in between leaves nothing without its way back.
    _note(
        before,
        {
            "pids": {p: v for p, v in noted["pids"].items() if p in pids},
            "groups": {c: v for c, v in noted["groups"].items() if c in cgroups},
        },
    )
    done = 0
    for path, value in writes:
        if _write(path, value) and _read(path).strip() == str(value):
            done += 1
        elif refused is not None and (path.parent / "cgroup").exists():  # it still runs
            refused.append(path)
    return done


def _booted(root: Path) -> float:
    found = re.search(r"^btime (\d+)", _read(root / "proc/stat"), re.MULTILINE)
    return float(found[1]) if found else 0.0


def _keep_seen(path: Path, root: Path, alive: list[tuple[Path, dict[str, Any]]]) -> None:
    """What could be ended next, so an event can say what it was once it is gone. Only
    root reads it; it is empty again after a restart of the host."""
    now, booted = int(time.time()), _booted(root)
    tick = os.sysconf("SC_CLK_TCK")
    try:
        kept = {p: e for p, e in json.loads(path.read_text()).items() if now - e["at"] < SEEN_FOR}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        kept = {}
    scored = []
    for folder, group in alive:
        score = _read(folder / "oom_score").strip()
        started = _started(folder)
        if score.isdigit() and started.isdigit():
            scored.append((int(score), folder.name, int(started), group))
    for _, pid, ticks, group in sorted(scored, key=lambda s: -s[0])[:SEEN_MOST]:
        comm = _read(root / f"proc/{pid}/comm").strip()[:60]
        kept[pid] = {"start": int(booted + ticks / tick), "at": now, "comm": comm, **group}
    kept = dict(sorted(kept.items(), key=lambda e: -e[1]["at"])[: SEEN_MOST * 2])
    part = path.with_suffix(".part")
    with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(kept, f)
    os.replace(part, path)


def _graphics(folder: Path, seen: set[str]) -> tuple[int, int]:
    """(taken from the system, on the card) in bytes, as the driver says per open device."""
    taken = card = 0
    try:
        open_files = list((folder / "fd").iterdir())[:256]
    except OSError:
        return 0, 0
    for entry in open_files:
        try:
            if not os.readlink(entry).startswith("/dev/dri/"):
                continue
        except OSError:
            continue
        said = dict(
            re.findall(r"^(drm-[\w-]+):\s+(\d+)", _read(folder / "fdinfo" / entry.name), re.M)
        )
        client = said.get("drm-client-id")
        if client is None or client in seen:
            continue
        seen.add(client)
        taken += 1024 * int(said.get("drm-resident-gtt", said.get("drm-memory-gtt", 0)))
        card += 1024 * int(said.get("drm-resident-vram", said.get("drm-memory-vram", 0)))
    return taken, card


def _own_memory(folder: Path) -> int:
    """Without the page cache: the kernel gives that back before it ends anything."""
    found = re.findall(r"^(?:anon|shmem) (\d+)$", _read(folder / "memory.stat"), re.MULTILINE)
    return sum(map(int, found))


def held_runs(path: Path) -> list[dict[str, Any]]:
    try:
        return [r for r in json.loads(path.read_text())["runs"] if "at" in r and "groups" in r]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def hold(path: Path, root: Path, now: int, run: Run = _run) -> None:
    """Notes the largest groups. A group is a guest, a container or a unit; sessions and
    transient runs of one folder count together."""
    drm = (root / "sys/class/drm").glob("renderD*/device/mem_info_gtt_used")
    graphics = sum(int(t) for f in drm if (t := _read(f).strip()).isdigit()) > GTT_LEAST
    groups: dict[str, list[Any]] = {}  # key: kind, id, name, bytes, bytes on the card
    counted: set[str] = set()
    clients: set[str] = set()
    containers: dict[str, str] | None = None
    for folder, cgroup, _ in _processes(root):
        if len(cgroup) < 2:  # the kernel's own threads
            continue
        kind, ident, own = "other", "", cgroup
        for name, pattern in GROUPS:
            if found := pattern.search(cgroup):
                kind, ident, own = name, found[1], cgroup[: found.end()]
                break
        key = kept_path(own) or own if kind == "other" else own
        if key not in groups:
            label = key.rsplit("/", 1)[-1]
            if kind in ("vm", "lxc"):
                label = _guest(root, kind, ident)[0]
            elif kind == "container":
                if containers is None:
                    lines = (run(PODMAN) or "").splitlines()
                    containers = dict(line.split(" ", 1) for line in lines if " " in line)
                label, ident = containers.get(ident, ""), ident[:12]
            elif kind == "service":
                label = ident
            groups[key] = [kind, ident, label[:60], 0, 0]
        if own not in counted:
            counted.add(own)
            groups[key][3] += _own_memory(root / f"sys/fs/cgroup{own}")
        if graphics:
            taken, card = _graphics(folder, clients)
            groups[key][3] += taken
            groups[key][4] += card
    largest = sorted(groups.items(), key=lambda g: -g[1][3])[:HELD_MOST]
    this = {
        "at": now,
        "groups": [
            [key, kind, ident, label, size >> 20, card >> 20]
            for key, (kind, ident, label, size, card) in largest
            if size >= HELD_LEAST
        ],
    }
    keep, steps = [], set()
    for old in held_runs(path):
        age = now - old["at"]
        step = old["at"] // HELD_STEP
        if 0 < age <= HELD_EVERY_RUN:
            keep.append(old)
        elif HELD_EVERY_RUN < age <= HELD_FOR and step not in steps:
            keep.append(old)
            steps.add(step)
    part = path.with_suffix(".part")
    with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump({"runs": [*keep, this]}, f)
    os.replace(part, path)


def restore(
    before: Path, root: Path = Path("/"), unchanged_from: dict[str, int] | None = None
) -> None:
    """`unchanged_from`: only where the value is still the one of then (`values`)."""
    with _alone(before):
        noted = _noted(before)
        for folder, cgroup, now in _processes(root):
            if unchanged_from is not None and unchanged_from.get(folder.name) != now:
                continue
            was = _was(noted, folder, cgroup, now)
            if was != now:
                _write(folder / "oom_score_adj", was)
        before.unlink(missing_ok=True)


def main(argv: list[str]) -> int:
    if argv == ["restore"]:
        restore(BEFORE)
        return 0
    if argv not in (["rank"], ["check"]):
        print("rank.py rank|restore|check", file=sys.stderr)
        return 2
    # The settings are read in turn: a run that waited for switching off finds none.
    with _alone(BEFORE):
        try:
            config = json.loads(CONFIG.read_text())
            if config["format"] != 1:
                raise ValueError("unknown format")
        except (OSError, ValueError, KeyError) as exc:
            print(f"no settings, nothing written: {exc}", file=sys.stderr)
            return 1
        try:
            if argv == ["check"]:  # reads and computes all of it, writes nothing
                _rank(config, BEFORE, Path("/"), _run, dry=True)
                return 0
            print(f"changed {cycle(config, BEFORE)}")
            BEFORE.with_name("failed").unlink(missing_ok=True)
        except Unknown as exc:
            print(f"takeover state unreadable, nothing written: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
