"""What taking over a hand-made order would change. Reads only.

The setup's scripts are not interpreted: what counts is what holds now, on the values its
files name. It answers names, numbers and checksums, never what a file says.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path
from typing import Any

from opstend.memory_guard import rank
from opstend.memory_guard.collect import _name, _read

VALUE = re.compile(r"(?<![\w.])-?\d{1,4}(?![\w.])")
SOURCES = re.compile(r"^\s*(?:\.|source)\s+(/[\w./-]+)", re.MULTILINE)
STARTS = re.compile(r"^\s*Exec\w+\s*=\s*[-@+!:]*(/[\w./-]+)", re.MULTILINE)
# What a script that only orders has no use for.
ELSE = ("systemctl", "kill", "pkill", "killall", "rm", "qm", "pct", "podman", "docker",
        "reboot", "shutdown", "mount", "sysctl", "nft", "iptables")  # fmt: skip
MOST = 100


def _parts(root: Path, units: list[str]) -> tuple[list[str], list[Path]] | None:
    """The timers and services of the setup and its files; None where it has another form."""
    names: list[str] = []
    files: list[Path] = []
    for unit in units:
        service = root / unit.lstrip("/")
        timer = service.with_suffix(".timer")
        text = _read(service) or ""
        if (
            service.suffix != ".service"
            or not timer.is_file()
            or not re.search(r"^\s*Type\s*=\s*oneshot\s*$", text, re.MULTILINE)
        ):
            return None
        names += [timer.name, service.name]
        files += [timer, service]
        for program in STARTS.findall(text):
            script = root / program.lstrip("/")
            if not script.is_file():
                continue
            files.append(script)
            sourced = SOURCES.findall(_read(script) or "")
            files += [root / s.lstrip("/") for s in sourced if (root / s.lstrip("/")).is_file()]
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
    parts = _parts(root, writers)
    if parts is None or not writers:
        return {"form": "other", "units": [_name(w) for w in writers]}
    units, files = parts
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
        unit = cgroup.rsplit("/", 1)[-1]
        if adj in values and not unit.startswith("opstend") and adj != _unit_says(root, unit):
            others.setdefault(unit, []).append(((_read(folder / "comm") or "").strip(), adj))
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
    for unit, found in sorted(others.items()):
        rest = Counter(adj for _, adj in found).most_common(1)[0][0]
        apart = sorted({(_name(comm), adj) for comm, adj in found if adj != rest})
        kept.append({
            "unit": _name(unit), "adj": rest,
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
