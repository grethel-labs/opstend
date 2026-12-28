"""The early guard of the memory guard: earlyoom, acting before the kernel has to
(docs/design-memory-guard.md, 6).

It is the package's own service, so it goes on when OpsTend is slow, gone or removed.
OpsTend writes one drop-in; the settings in /etc/default stay as they are. By hand,
without OpsTend:

    rm /etc/systemd/system/earlyoom.service.d/opstend.conf /etc/opstend/memory-guard-early.json
    systemctl daemon-reload && systemctl restart earlyoom   # or: disable --now earlyoom

`inspect.plan` decides the levels.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from opstend.memory_guard import inspect
from opstend.memory_guard.inspect import plan
from opstend.workloads import hostprep

DROP_IN = "etc/systemd/system/earlyoom.service.d/opstend.conf"
STATE = "etc/opstend/memory-guard-early.json"
UNIT = "earlyoom.service"
BINARIES = ("usr/bin/earlyoom", "usr/sbin/earlyoom")
# Two guards on one host would end twice.
OTHERS = ("systemd-oomd.service", "nohang.service", "nohang-desktop.service")
# Below this much free swap it may act: with swap free it would otherwise never, and with
# untouched swap it would end things that could still be moved there.
SWAP = "90,80"
SYSTEMCTL = "/usr/bin/systemctl"

Run = Callable[[list[str]], str | None]
Install = Callable[[list[str]], str]


def binary(root: Path) -> str:
    return next((f"/{p}" for p in BINARIES if (root / p).is_file()), "")


def _memory(root: Path) -> tuple[int, int, int]:
    text = (root / "proc/meminfo").read_text()
    kib = dict(re.findall(r"^(\w+):\s+(\d+) kB", text, re.MULTILINE))
    total, available, anon = (
        int(kib[k]) // 1024 for k in ("MemTotal", "MemAvailable", "AnonPages")
    )
    return total, available, anon


def _drop_in(program: str, levels: dict[str, Any]) -> str:
    return f"""# Written by OpsTend's memory guard; see memory_guard/early.py for the way back.
[Service]
ExecStart=
ExecStart={program} -r 3600 -m {levels["soft_pct"]},{levels["hard_pct"]} -s {SWAP}
OOMScoreAdjust=-900
"""


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    part = path.with_name(path.name + ".new")
    part.write_text(text)
    part.chmod(0o644)
    part.replace(path)


def off(root: Path, run: Run) -> None:
    """Our settings go; the package stays, its service runs or not as it did before."""
    try:
        before = json.loads((root / STATE).read_text())
    except (OSError, ValueError):
        return
    (root / DROP_IN).unlink(missing_ok=True)
    run([SYSTEMCTL, "daemon-reload"])
    if not before.get("enabled"):
        run([SYSTEMCTL, "disable", UNIT])
    run([SYSTEMCTL, "restart" if before.get("active") else "stop", UNIT])
    (root / STATE).unlink(missing_ok=True)


def on(root: Path, run: Run, install: Install) -> dict[str, Any]:
    if any(run([SYSTEMCTL, "is-active", unit]) is not None for unit in OTHERS):
        return {"refused": "guard"}
    program = binary(root)
    if not (root / STATE).is_file():
        if inspect.tuned(inspect.inspect(root)["earlyoom"]["settings"]):
            return {"refused": "earlyoom"}
        was = {k: run([SYSTEMCTL, f"is-{k}", UNIT]) is not None for k in ("enabled", "active")}
        _write(root / STATE, json.dumps(was))
    total, available, anon = _memory(root)
    # Written before it is installed: the package starts at once, with its own levels.
    levels = plan(total, available, anon, None)
    _write(root / DROP_IN, _drop_in(program or f"/{BINARIES[0]}", levels))
    if not program:
        try:
            install(["earlyoom"])
        except hostprep.PackagePreparationError as exc:
            off(root, run)
            return {"refused": "busy" if exc.failure == hostprep.PackageFailure.BUSY else "package"}
        program = binary(root)
    found = re.search(r"v(\d+)\.(\d+)(?:\.(\d+))?", run([program, "-v"]) or "") if program else None
    if found is None:
        off(root, run)
        return {"refused": "failed"}
    levels = plan(total, available, anon, tuple(int(n or 0) for n in found.groups()))
    _write(root / DROP_IN, _drop_in(program, levels))
    ok = run([SYSTEMCTL, "daemon-reload"]) is not None
    ok = ok and run([SYSTEMCTL, "enable", UNIT]) is not None
    ok = ok and run([SYSTEMCTL, "restart", UNIT]) is not None
    if not ok or run([SYSTEMCTL, "is-active", UNIT]) is None:
        off(root, run)
        return {"refused": "failed"}
    return {"refused": "", **levels}
