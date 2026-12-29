"""`opstend memory-guard-apply --inspect`: what already guards this host's memory.

It only reads fixed places and writes nothing. It answers names of files and units, the
limits of slices and earlyoom's settings, never the content of a script or a unit.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from opstend.memory_guard import takeover, takeover_apply
from opstend.memory_guard.collect import _name, _read

MOST_FILES = 500
# What makes earlyoom somebody's own setup: levels and choices, not the package's defaults.
TUNED = re.compile(r"(^|\s)(-[msMS]\b|-[msMS]\d|--prefer|--avoid|--ignore)")
MOST_FOUND = 40
SETTINGS = ("etc/default/earlyoom", "etc/sysconfig/earlyoom", "etc/conf.d/earlyoom")
UNITS = ("etc/systemd/system", "etc/systemd/system.control")
ADJUSTS = re.compile(r"oom_score_adj|^\s*OOMScoreAdjust\s*=", re.MULTILINE)


def _unit_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for folder in UNITS:
        for pattern in ("*.service", "*.slice", "*.service.d/*.conf", "*.slice.d/*.conf"):
            files.extend(sorted((root / folder).glob(pattern)))
    return [f for f in files if f.is_file()][:MOST_FILES]


def _scripts(root: Path) -> list[Path]:
    files = sorted((root / "etc/cron.d").glob("*"))
    for folder in ("usr/local/bin", "usr/local/sbin"):
        files.extend(sorted((root / folder).glob("*")))
    return [f for f in files if f.is_file()][:MOST_FILES]


def _ours(path: Path) -> bool:
    return any(p.startswith("opstend") for p in (path.name, path.parent.name))


def _adjusts(root: Path) -> list[str]:
    found = set()
    for path in [*_unit_files(root), *_scripts(root)]:
        if _ours(path):
            continue
        text = _read(path) or ""
        started = [takeover.file_of(root, p) for p in takeover.programs(text)[:5]]
        if ADJUSTS.search(text) or any(
            ADJUSTS.search(_read(p) or "") for p in started if p and not _ours(p)
        ):
            found.add("/" + str(path.relative_to(root)))
    # A script a found unit starts is told by the unit.
    units = {p for p in found if p.startswith("/etc/systemd/")}
    for unit in units:
        for program in takeover.programs(_read(root / unit.lstrip("/")) or ""):
            found.discard(program)
    return [_name(p) for p in sorted(found)][:MOST_FOUND]


def _slices(root: Path) -> list[dict[str, Any]]:
    limits: dict[str, dict[str, str]] = {}
    for path in _unit_files(root):
        name = path.parent.name.removesuffix(".d") if path.suffix == ".conf" else path.name
        if not name.endswith(".slice") or name.startswith("opstend"):
            continue
        for key, value in re.findall(
            r"^\s*Memory(High|Max)\s*=\s*([\w.%]{1,20})\s*$", _read(path) or "", re.MULTILINE
        ):
            limits.setdefault(name, {})[key.lower()] = value
    return [
        {"name": _name(n), "high": v.get("high"), "max": v.get("max")}
        for n, v in sorted(limits.items())
    ][:MOST_FOUND]


def _own_unit(root: Path) -> tuple[str, str]:
    """A unit or drop-in of earlyoom that somebody made, and the line that sets how it
    runs. It would stand beside OpsTend's drop-in, and could count more."""
    for folder in (*UNITS, "run/systemd/system"):
        drop_ins = sorted((root / folder / "earlyoom.service.d").glob("*.conf"))
        for path in [root / folder / "earlyoom.service", *drop_ins]:
            if path.name == "opstend.conf" or not path.is_file():
                continue
            found = re.search(
                r"^\s*(?:ExecStart|Environment|EnvironmentFile)\s*=.*$", _read(path) or "", re.M
            )
            if found:
                return "/" + str(path.relative_to(root)), found[0]
    return "", ""


def _other_guards(root: Path) -> list[str]:
    """Other programs that end processes for memory, running now."""
    return [
        name
        for name in ("systemd-oomd", "nohang", "nohang-desktop")
        if (root / "sys/fs/cgroup/system.slice" / f"{name}.service").is_dir()
    ]


def _earlyoom(root: Path) -> dict[str, Any]:
    settings = None
    for path in SETTINGS:
        found = re.search(r'^\w*(?:ARGS|OPTS)="?([^"\n]*)', _read(root / path) or "", re.MULTILINE)
        if found:
            settings = _name(found[1])
            break
    installed = any((root / p / "earlyoom").is_file() for p in ("usr/bin", "usr/sbin"))
    own, line = _own_unit(root)
    if own and tuned(line):
        settings = _name(line)
    return {"installed": installed, "settings": settings, **({"own": _name(own)} if own else {})}


def plan(
    total_mb: int, available_mb: int, anon_mb: int, version: tuple[int, ...] | None
) -> dict[str, Any]:
    """The percentages that come closest to the design's levels on this host now.

    From 1.8 on, earlyoom measures against available plus anonymous memory, not against
    all of it: graphics memory and cache are not in there. `version` None: not installed
    yet, taken for a current one."""
    of = total_mb if version and version < (1, 8) else max(available_mb + anon_mb, 1)
    soft = min(max(max(total_mb * 5 / 100, 2048) * 100 / of, 5.0), 10.0)
    hard = min(max(max(total_mb * 2 / 100, 1024) * 100 / of, 2.0), soft / 2)
    soft, hard = round(soft, 1), round(hard, 1)
    return {
        "soft_pct": soft, "hard_pct": hard,
        "soft_mb": int(of * soft / 100), "hard_mb": int(of * hard / 100),
    }  # fmt: skip


def _about(root: Path) -> dict[str, float | int] | None:
    """At about how many GB earlyoom would be told to act here, asked and ending."""
    text = _read(root / "proc/meminfo") or ""
    kib = {k: int(v) for k, v in re.findall(r"^(\w+):\s+(\d+) kB", text, re.MULTILINE)}
    if not {"MemTotal", "MemAvailable", "AnonPages"} <= kib.keys():
        return None
    found = plan(
        kib["MemTotal"] // 1024, kib["MemAvailable"] // 1024, kib["AnonPages"] // 1024, None
    )
    mb = {f"{k}_mb": found[f"{k}_mb"] for k in ("soft", "hard")}
    return {**mb, "soft": round(mb["soft_mb"] / 1024, 1), "hard": round(mb["hard_mb"] / 1024, 1)}


def tuned(settings: str | None) -> bool:
    return bool(TUNED.search(settings or ""))


def inspect(root: Path = Path("/")) -> dict[str, Any]:
    about = _about(root)
    found: dict[str, Any] = {
        **({"about": about} if about else {}),
        "format": 1,
        # OpsTend's own order is switched on here.
        "systemd": (root / "run/systemd/system").is_dir(),
        "ours": (root / "etc/opstend/memory-guard.json").is_file(),
        "earlyoom": _earlyoom(root),
        "other": _other_guards(root),
        # OpsTend's early guard is switched on here.
        "early": (root / "etc/opstend/memory-guard-early.json").is_file(),
        "writers": _adjusts(root),
        "slices": _slices(root),
    }
    if taken := takeover_apply.standing(root):
        found["taken"] = taken
    if found["writers"] and found["systemd"] and not found["ours"]:
        found["takeover"] = takeover.look(root, found["writers"])
    return found


def cli() -> int:
    print(json.dumps(inspect()))
    return 0
