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
import subprocess
import time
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
    try:
        part.write_text(text)
        part.chmod(0o644)
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)


def _runs_with(root: Path, run: Run, levels: dict[str, Any]) -> bool:
    """Whether the process that was started has our levels: something else may set them."""
    wanted = ["-m", f"{levels['soft_pct']},{levels['hard_pct']}", "-s", SWAP]
    for _ in range(10):  # just after the start it may not be the program yet
        pid = (run([SYSTEMCTL, "show", "-p", "MainPID", "--value", UNIT]) or "").strip()
        argv = inspect._read(root / f"proc/{pid}/cmdline") or ""
        words = argv.split("\0")
        if any(words[i : i + 4] == wanted for i in range(len(words))):
            return True
        time.sleep(0.3)
    return False


def _levels(
    approved: tuple[int, int] | None, root: Path, version: tuple[int, ...] | None
) -> dict[str, Any] | None:
    """The percentages for the approved levels on the memory in use now: exactly those,
    or None where they no longer fit. Without approved ones, the design's."""
    total, available, anon = _memory(root)
    if approved is None:
        return plan(total, available, anon, version)
    of = total if version and version < (1, 8) else max(available + anon, 1)
    soft, hard = (round(mb * 100 / of, 1) for mb in approved)
    # The design stays within 10 and 5 %; a little over is still what was approved.
    if soft > 11 or hard > 5.5:
        return None
    return {"soft_pct": soft, "hard_pct": hard, "soft_mb": approved[0], "hard_mb": approved[1]}


def _version(program: str, run: Run) -> tuple[int, ...] | None:
    said = run([program, "-v"]) if program else None
    found = re.search(r"v(\d+)\.(\d+)(?:\.(\d+))?", said or "")
    return tuple(int(n or 0) for n in found.groups()) if found else None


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


def on(
    root: Path, run: Run, install: Install, approved: tuple[int, int] | None = None
) -> dict[str, Any]:
    if any(run([SYSTEMCTL, "is-active", unit]) is not None for unit in OTHERS):
        return {"refused": "guard"}
    if inspect.inspect(root)["earlyoom"].get("own"):
        return {"refused": "earlyoom"}
    program = binary(root)
    levels = _levels(approved, root, _version(program, run))
    if levels is None:
        return {"refused": "changed"}
    if not (root / STATE).is_file():
        if inspect.tuned(inspect.inspect(root)["earlyoom"]["settings"]):
            return {"refused": "earlyoom"}
        was = {k: run([SYSTEMCTL, f"is-{k}", UNIT]) is not None for k in ("enabled", "active")}
        _write(root / STATE, json.dumps(was))
    try:
        return _start(root, run, install, approved, program, levels)
    except (OSError, subprocess.SubprocessError):  # a full disk, say: nothing of it stays
        off(root, run)
        return {"refused": "failed"}


def _start(
    root: Path,
    run: Run,
    install: Install,
    approved: tuple[int, int] | None,
    program: str,
    levels: dict[str, Any],
) -> dict[str, Any]:
    # Written before it is installed: the package starts at once, with its own levels.
    _write(root / DROP_IN, _drop_in(program or f"/{BINARIES[0]}", levels))
    if not program:
        try:
            install(["earlyoom"])
        except hostprep.PackagePreparationError as exc:
            off(root, run)
            return {"refused": "busy" if exc.failure == hostprep.PackageFailure.BUSY else "package"}
        program = binary(root)
    version = _version(program, run)
    again = _levels(approved, root, version) if version else None
    if again is None:
        off(root, run)
        return {"refused": "failed" if version is None else "changed"}
    levels = again
    _write(root / DROP_IN, _drop_in(program, levels))
    ok = run([SYSTEMCTL, "daemon-reload"]) is not None
    ok = ok and run([SYSTEMCTL, "enable", UNIT]) is not None
    ok = ok and run([SYSTEMCTL, "restart", UNIT]) is not None
    if not ok or run([SYSTEMCTL, "is-active", UNIT]) is None:
        off(root, run)
        return {"refused": "failed"}
    if not _runs_with(root, run, levels):
        off(root, run)
        return {"refused": "other"}
    return {"refused": "", **levels}
