"""What taking over a hand-made order would change. Reads only.

The setup's scripts are not interpreted: what counts is what holds now, on the values its
files name. It answers names, numbers and checksums, never what a file says.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections import Counter
from pathlib import Path
from typing import Any

from opstend.memory_guard import rank
from opstend.memory_guard.collect import _name, _read

VALUE = re.compile(r"(?<![\w.])-?\d{1,4}(?![\w.])")
SOURCES = re.compile(r"^\s*(?:\.|source)\s+(/[\w./-]+)", re.MULTILINE)
STARTS = re.compile(r"^\s*Exec\w+\s*=\s*[-@+!:]*(.+)$", re.MULTILINE)
ENVIRONMENT = re.compile(r"^\s*EnvironmentFile\s*=\s*-?(/[\w./-]+)", re.MULTILINE)
# What runs a script, not a part of the setup.
RUNNERS = ("sh", "bash", "dash", "zsh", "env", "python3", "python", "perl", "nice", "ionice")
MOST_BYTES = 256 * 1024
# What a start line's argument is read as, by its name.
SETTINGS = (".sh", ".py", ".pl", ".conf", ".cfg", ".ini", ".env", ".json", ".toml",
            ".yaml", ".yml", ".rules")  # fmt: skip
# What a script that only orders has no use for.
ELSE = ("systemctl", "kill", "pkill", "killall", "rm", "qm", "pct", "podman", "docker",
        "reboot", "shutdown", "mount", "sysctl", "nft", "iptables")  # fmt: skip
MOST = 100


def _file(root: Path, path: str) -> Path | None:
    """The file a path of the host stands for, links followed within the host's tree;
    None where there is none. Anything but an ordinary file of a sensible size raises."""
    found = root / path.lstrip("/")
    for _ in range(10):
        if not found.is_symlink():
            break
        to = os.readlink(found)
        found = root / to.lstrip("/") if to.startswith("/") else found.parent / to
    try:
        about = found.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(about.st_mode) or about.st_size > MOST_BYTES:
        raise ValueError(path)
    return found


def programs(text: str) -> list[str]:
    """The files a unit's start lines name: the program, and the script a shell is given."""
    return [
        w
        for line in STARTS.findall(text)
        for w in line.lstrip("-@+!:").split()
        if w.startswith("/") and w.rsplit("/", 1)[-1] not in RUNNERS
    ]


def _given_to_runner(text: str) -> set[str]:
    """The script a shell or interpreter is given on a start line."""
    out = set()
    for line in STARTS.findall(text):
        words = line.lstrip("-@+!:").split()
        for i, word in enumerate(words):
            if word.rsplit("/", 1)[-1] in RUNNERS:
                out.update(next(([w] for w in words[i + 1 :] if w.startswith("/")), []))
    return out


def _of_the_setup(path: str, found: Path) -> bool:
    """Run, or read as a script or settings; a log or data file would change all the time."""
    if path.startswith("/etc/") or path.endswith(SETTINGS) or found.stat().st_mode & 0o111:
        return True
    with found.open("rb") as f:
        return f.read(2) == b"#!"


def file_of(root: Path, path: str) -> Path | None:
    """As `_file`, with None for what is not to be read."""
    try:
        return _file(root, path)
    except (ValueError, OSError):
        return None


def _parts(root: Path, units: list[str]) -> tuple[list[str], list[Path]]:
    """The timers and services of the setup and its files; ValueError where it has another
    form."""
    names: list[str] = []
    files: list[Path] = []
    for unit in units:
        service = _file(root, unit)
        timer = _file(root, unit.removesuffix(".service") + ".timer")
        if service is None or timer is None or not unit.endswith(".service"):
            raise ValueError(unit)
        text = _read(service) or ""
        if not re.search(r"^\s*Type\s*=\s*oneshot\s*$", text, re.MULTILINE):
            raise ValueError(unit)
        base = unit.rsplit("/", 1)[-1].removesuffix(".service")
        names += [f"{base}.timer", f"{base}.service"]
        files += [timer, service]
        named = ENVIRONMENT.findall(text)
        # A command given as text is not a file that can be held on to.
        if any("-c" in line.split() for line in STARTS.findall(text)):
            raise ValueError(unit)
        started = {line.lstrip("-@+!:").split()[0] for line in STARTS.findall(text)}
        started |= _given_to_runner(text)
        for path in [*named, *programs(text)]:
            if (script := _file(root, path)) is None:
                continue
            if path not in named and path not in started and not _of_the_setup(path, script):
                raise ValueError(path)
            files.append(script)
            for sourced in SOURCES.findall(_read(script) or ""):
                if (more := _file(root, sourced)) is not None:
                    files.append(more)
    return names, list(dict.fromkeys(files))


def _values(files: list[Path]) -> set[int]:
    """The numbers the setup's files name where they speak of the adjustment."""
    out: set[int] = set()
    for path in files:
        for line in (_read(path) or "").splitlines():
            code = line.partition("#")[0]
            if "adj" in code.lower():
                out.update(int(n) for n in VALUE.findall(code) if abs(int(n)) <= 1000)
    return out - {0, rank.NEVER}


def _unit_says(root: Path, unit: str) -> int | None:
    """The value the unit's own files give it: nobody's setup."""
    names = [unit, f"{unit.partition('@')[0]}@.service"] if "@" in unit else [unit]
    value = None
    for folder in ("lib", "usr/lib", "run", "etc"):
        base = root / folder / "systemd/system"
        for name in reversed(names):
            for path in [base / name, *sorted((base / f"{name}.d").glob("*.conf"))]:
                said = re.findall(r"^\s*OOMScoreAdjust\s*=\s*(-?\d+)", _read(path) or "", re.M)
                value = int(said[-1]) if said else value
    return value


def look(root: Path, writers: list[str]) -> dict[str, Any]:
    try:
        if not writers:
            raise ValueError("nothing")
        units, files = _parts(root, writers)
    except (ValueError, OSError):
        return {"form": "other", "units": [_name(w) for w in writers]}
    values = _values(files)
    checksums = [
        {"path": "/" + str(f.relative_to(root)), "sha": hashlib.sha256(f.read_bytes()).hexdigest()}
        for f in files
    ]
    extra: set[str] = set()
    for path in files:
        if path.suffix in (".service", ".timer"):
            continue
        code = "\n".join(line.partition("#")[0] for line in (_read(path) or "").splitlines())
        extra.update(w for w in ELSE if re.search(rf"(?:^|[;&|(]|\bthen|\bdo)\s*{w}\s", code, re.M))

    running: dict[tuple[str, str], int] = {}
    others: dict[str, list[tuple[str, int]]] = {}
    for folder, cgroup, adj in rank._processes(root):
        if key := rank._group(cgroup):
            if key[0] in ("vm", "lxc"):
                # What the host itself runs for the guest, not what runs inside it.
                running.setdefault(key, adj)
                continue
        if (where := rank.kept_path(cgroup)) is None:
            continue
        unit = cgroup.rsplit("/", 1)[-1]
        if adj in values and not unit.startswith("opstend") and adj != _unit_says(root, unit):
            others.setdefault(where, []).append(((_read(folder / "comm") or "").strip(), adj))
    guests = []
    for kind, where in (("vm", "qemu-server"), ("lxc", "lxc")):
        for conf in sorted((root / "etc/pve" / where).glob("*.conf")):
            name, tags = rank._guest(root, kind, conf.stem)
            now = running.get((kind, conf.stem))
            guests.append({
                "kind": kind, "id": conf.stem, "name": _name(name),
                "tags": sorted(t for t in tags if t)[:20],
                "running": now is not None, "adj": now,
            })  # fmt: skip
    kept = []
    for where, found in sorted(others.items()):
        rest = Counter(adj for _, adj in found).most_common(1)[0][0]
        apart = sorted({(_name(comm), adj) for comm, adj in found if adj != rest})
        kept.append({
            "path": where, "adj": rest,
            "except": [{"name": c, "adj": a} for c, a in apart][:20],
        })  # fmt: skip
    return {
        "form": "ok",
        "units": units,
        "files": checksums,
        "sum": hashlib.sha256("".join(f["sha"] for f in checksums).encode()).hexdigest(),
        "extra": sorted(extra),
        "guests": guests[:MOST],
        "kept": kept[:MOST],
    }
