#!/usr/bin/python3
"""The ranker of the memory guard: sets `oom_score_adj` of what the settings name.

Run by a timer of the host's own, copied out of OpsTend, so it goes on when OpsTend is
slow, gone or removed. It needs only Python. It writes nothing but `oom_score_adj` of the
guests, containers and services the settings name, and notes what was there before. What
is not named is never written, and neither is what is never ended (-1000).

    rank.py rank|restore
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

CONFIG = Path("/etc/opstend/memory-guard.json")
BEFORE = Path("/run/opstend-memory-guard/before.json")
PODMAN = ["/usr/bin/podman", "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}"]
NEVER = -1000
MOST_PROCESSES = 100_000
GROUPS = (
    ("vm", re.compile(r"/qemu\.slice/(\d{1,9})\.scope")),
    ("lxc", re.compile(r"/lxc/(\d{1,9})(?:/|$)")),
    ("container", re.compile(r"libpod-([0-9a-f]{64})\.scope")),
    ("service", re.compile(r"/system\.slice/([A-Za-z0-9_.@-]{1,100})\.service(?:/|$)")),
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


def _wanted(config: dict[str, Any], kind: str, name: str, tags: set[str]) -> int | None:
    if kind == "service":
        return next((adj for p, adj in config["services"] if name.startswith(p)), None)
    for prefix, adj in config["prefixes"]:
        if name.startswith(prefix):
            return int(adj)
    for tag, adj in config["tags"]:  # the first that the guest carries
        if tag in tags or (tag.endswith("-") and any(t.startswith(tag) for t in tags)):
            return int(adj)
    found = config["names"].get(name)
    return None if found is None else int(found)


def _noted(before: Path) -> dict[str, list[Any]]:
    try:
        return dict(json.loads(before.read_text()))
    except (OSError, ValueError):
        return {}


def _note(before: Path, noted: dict[str, list[Any]]) -> None:
    before.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    part = before.with_suffix(".new")
    part.write_text(json.dumps(noted))
    os.replace(part, before)


def rank(config: dict[str, Any], before: Path, root: Path = Path("/"), run: Run = _run) -> int:
    """How many processes got another value."""
    guests: dict[tuple[str, str], int | None] = {}
    containers: dict[str, str] | None = None
    noted = _noted(before)
    writes: list[tuple[Path, int]] = []
    seen: set[str] = set()
    looked = 0
    for folder in (root / "proc").iterdir():
        if not folder.name.isdigit() or looked >= MOST_PROCESSES:
            continue
        looked += 1
        cgroup = _read(folder / "cgroup").strip().rpartition("::")[2]
        if (key := _group(cgroup)) is None:
            continue
        kind, ident = key
        if key not in guests:
            name, tags = ident, set[str]()
            if kind in ("vm", "lxc"):
                name, tags = _guest(root, kind, ident)
            elif kind == "container":
                if containers is None:
                    lines = (run(PODMAN) or "").splitlines()
                    containers = dict(line.split(" ", 1) for line in lines if " " in line)
                name = containers.get(ident, "")
            guests[key] = _wanted(config, kind, name, tags)
        wanted = guests[key]
        if wanted is None:
            continue
        seen.add(folder.name)
        try:
            now = int(_read(folder / "oom_score_adj"))
        except ValueError:
            continue
        if now in (wanted, NEVER):
            continue
        started = _started(folder)
        if folder.name not in noted or noted[folder.name][0] != started:
            noted[folder.name] = [started, now]
        writes.append((folder / "oom_score_adj", wanted))
    if not writes:
        return 0
    # Noted before it is written: a stop in between leaves nothing without its way back.
    _note(before, {pid: was for pid, was in noted.items() if pid in seen})
    changed = 0
    for path, wanted in writes:
        try:
            path.write_text(f"{wanted}\n")
            changed += 1
        except OSError:  # it ended meanwhile
            continue
    return changed


def restore(before: Path, root: Path = Path("/")) -> None:
    for pid, (started, was) in _noted(before).items():
        folder = root / "proc" / str(int(pid))
        if _started(folder) == started:
            try:
                (folder / "oom_score_adj").write_text(f"{int(was)}\n")
            except OSError:
                continue
    before.unlink(missing_ok=True)


def main(argv: list[str]) -> int:
    if argv == ["restore"]:
        restore(BEFORE)
        return 0
    if argv != ["rank"]:
        print("rank.py rank|restore", file=sys.stderr)
        return 2
    try:
        config = json.loads(CONFIG.read_text())
        if config["format"] != 1:
            raise ValueError("unknown format")
    except (OSError, ValueError, KeyError) as exc:
        print(f"no settings, nothing written: {exc}", file=sys.stderr)
        return 1
    print(f"changed {rank(config, BEFORE)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
