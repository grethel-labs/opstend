"""`opstend memory-guard-apply --inspect`: what already guards this host's memory.

It only reads fixed places and writes nothing. It answers names of files and units, the
limits of slices and earlyoom's settings, never the content of a script or a unit.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from opstend.memory_guard.collect import _name, _read

MOST_FILES = 500
# What makes earlyoom somebody's own setup: levels and choices, not the package's defaults.
TUNED = re.compile(r"(^|\s)(-[msMS]\b|-[msMS]\d|--prefer|--avoid|--ignore)")
MOST_FOUND = 40
SETTINGS = ("etc/default/earlyoom", "etc/sysconfig/earlyoom", "etc/conf.d/earlyoom")
UNITS = ("etc/systemd/system", "etc/systemd/system.control")
ADJUSTS = re.compile(r"oom_score_adj|^\s*OOMScoreAdjust\s*=", re.MULTILINE)
STARTS = re.compile(r"^\s*Exec\w+\s*=\s*[-@+!:]*(/[\w./-]+)", re.MULTILINE)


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
        started = [root / p.lstrip("/") for p in STARTS.findall(text)[:5]]
        if ADJUSTS.search(text) or any(
            ADJUSTS.search(_read(p) or "") for p in started if p.is_file() and not _ours(p)
        ):
            found.add("/" + str(path.relative_to(root)))
    # A script a found unit starts is told by the unit.
    units = {p for p in found if p.startswith("/etc/systemd/")}
    for unit in units:
        for program in STARTS.findall(_read(root / unit.lstrip("/")) or ""):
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


def _earlyoom(root: Path) -> dict[str, Any]:
    settings = None
    for path in SETTINGS:
        found = re.search(r'^\w*(?:ARGS|OPTS)="?([^"\n]*)', _read(root / path) or "", re.MULTILINE)
        if found:
            settings = _name(found[1])
            break
    installed = any((root / p / "earlyoom").is_file() for p in ("usr/bin", "usr/sbin"))
    return {"installed": installed, "settings": settings}


def tuned(settings: str | None) -> bool:
    return bool(TUNED.search(settings or ""))


def inspect(root: Path = Path("/")) -> dict[str, Any]:
    return {
        "format": 1,
        # OpsTend's own order is switched on here.
        "systemd": (root / "run/systemd/system").is_dir(),
        "ours": (root / "etc/opstend/memory-guard.json").is_file(),
        "earlyoom": _earlyoom(root),
        # OpsTend's early guard is switched on here.
        "early": (root / "etc/opstend/memory-guard-early.json").is_file(),
        "writers": _adjusts(root),
        "slices": _slices(root),
    }


def cli() -> int:
    print(json.dumps(inspect()))
    return 0
