"""`opstend memory-guard-apply`: switches the order of the memory guard on or off.

Root, JSON on stdin: {"on": true, "config": {...}}, {"on": false}, or, to keep the list of
classes current where it is on, {"on": true, "config": null, "classes": {...}}. An earlier
version refuses that last form and changes nothing. It writes only files
of its own (`FILES`): the settings, a copy of the ranker that needs nothing of OpsTend, a
timer for it and the order of OpsTend's own services. A host with a guard of its own is
left alone. Switching off removes the files and gives back the values that were there.

By hand, without OpsTend:

    systemctl disable --now opstend-memory-rank.timer
    /usr/bin/python3 /usr/local/lib/opstend-memory-guard/rank.py restore
    rm -r /usr/local/lib/opstend-memory-guard /etc/opstend/memory-guard.json \\
      /etc/systemd/system/opstend-memory-rank.{service,timer} \\
      /etc/systemd/system/opstend{,-agent}.service.d/50-memory-guard.conf \\
      /etc/systemd/system/opstend-throwaway.slice
    systemctl daemon-reload
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from opstend.memory_guard import early, inspect, order, rank, takeover_apply, throwaway
from opstend.workloads import hostprep

CONFIG = "etc/opstend/memory-guard.json"
RANKER = "usr/local/lib/opstend-memory-guard/rank.py"
UNITS = "etc/systemd/system"
TIMER = "opstend-memory-rank.timer"
SLICE = f"{UNITS}/{throwaway.SLICE}"
SERVICES = ("opstend.service", "opstend-agent.service")
DROP_IN = "50-memory-guard.conf"
FILES = {
    f"{UNITS}/opstend-memory-rank.service": f"""[Unit]
Description=OpsTend memory guard: what the kernel ends first

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I /{RANKER} rank
TimeoutStartSec=20
Nice=5
MemoryMax=64M
OOMScoreAdjust=-900
""",
    f"{UNITS}/{TIMER}": """[Unit]
Description=OpsTend memory guard, every 30 seconds

[Timer]
OnBootSec=30
OnUnitActiveSec=30
AccuracySec=5

[Install]
WantedBy=timers.target
""",
    **{f"{UNITS}/{s}.d/{DROP_IN}": "[Service]\nOOMScoreAdjust={rank.OPSTEND}\n" for s in SERVICES},
}
WORD = re.compile(r"[A-Za-z0-9_.-]{1,100}")
GUEST = re.compile(r"(vm|lxc)/\d{1,9}")
# A whole path on the host; "*" stands for the changing part of a session's or a run's name.
PATH = re.compile(r"(/[A-Za-z0-9_.@:*\\-]{1,200}){1,12}")

Run = Callable[[list[str]], str | None]


def _run(argv: list[str]) -> str | None:
    try:
        done = subprocess.run(argv, capture_output=True, timeout=60, env={}, check=False)
    except (OSError, subprocess.SubprocessError):  # not installed (Podman), or hangs
        return None
    # `earlyoom -v` answers on stderr.
    return (done.stdout or done.stderr).decode(errors="replace") if done.returncode == 0 else None


def _number(value: object) -> bool:
    return type(value) is int and -999 <= value <= 900


def _word(value: object) -> bool:
    return isinstance(value, str) and WORD.fullmatch(value) is not None


def checked(config: object) -> dict[str, Any]:
    """The settings, or ValueError: they decide what root writes."""
    needed = {"format", "tags", "names", "prefixes", "services"}
    if not isinstance(config, dict) or not needed <= set(config) <= needed | {"guests", "kept"}:
        raise ValueError("settings: unknown or missing keys")
    _checked_kept(config.get("guests", {}), config.get("kept", []))
    pairs = [config["tags"], config["prefixes"], config["services"]]
    if config["format"] != 1 or not all(isinstance(p, list) and len(p) <= 5000 for p in pairs):
        raise ValueError("settings: wrong format")
    for entry in [e for p in pairs for e in p]:
        if not (isinstance(entry, list) and len(entry) == 2 and _word(entry[0])):
            raise ValueError("settings: not a name and a number")
        if not _number(entry[1]):
            raise ValueError("settings: number out of range")
    names = config["names"]
    if not isinstance(names, dict) or len(names) > 5000:
        raise ValueError("settings: wrong format")
    if not all(_word(k) and _number(v) for k, v in names.items()):
        raise ValueError("settings: not a name and a number")
    return config


def _checked_kept(guests: object, kept: object) -> None:
    """What a takeover keeps: values per guest, and per path with exceptions by name."""
    if not isinstance(guests, dict) or not isinstance(kept, list) or len(guests) + len(kept) > 500:
        raise ValueError("settings: wrong format")
    if not all(GUEST.fullmatch(str(k)) and _number(v) for k, v in guests.items()):
        raise ValueError("settings: not a guest and a number")
    for entry in kept:
        if not (
            isinstance(entry, dict)
            and set(entry) == {"path", "adj", "except"}
            and isinstance(entry["path"], str)
            and len(entry["path"]) <= 400
            and PATH.fullmatch(entry["path"])
            and _number(entry["adj"])
            and isinstance(entry["except"], dict)
            and len(entry["except"]) <= 50
            and all(isinstance(k, str) and len(k) <= 64 and _number(v)
                    for k, v in entry["except"].items())
        ):  # fmt: skip
            raise ValueError("settings: not a path and its numbers")


def _write(path: Path, text: str) -> None:
    """Whole or not at all."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    part = path.with_name(path.name + ".new")
    with part.open("w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    part.chmod(0o644)
    os.replace(part, path)


def _refused(root: Path) -> str:
    if not (root / "run/systemd/system").is_dir():
        return "systemd"
    found = inspect.inspect(root)
    if found["writers"]:
        return "order"
    if inspect.tuned(found["earlyoom"]["settings"]):
        return "earlyoom"
    return ""


def _remove(root: Path) -> None:
    """The order's own files; what gives the values back has run before."""
    (root / CONFIG).unlink(missing_ok=True)
    for name in [RANKER, SLICE, *FILES]:
        (root / name).unlink(missing_ok=True)
    for folder in [RANKER.rpartition("/")[0], *(f"{UNITS}/{s}.d" for s in SERVICES)]:
        with contextlib.suppress(OSError):  # not empty, or not there
            (root / folder).rmdir()


def _off(root: Path, run: Run) -> None:
    early.off(root, run)
    run(["/usr/bin/systemctl", "disable", "--now", TIMER])
    # The settings go first: a run still waiting for its turn then writes nothing.
    (root / CONFIG).unlink(missing_ok=True)
    if (root / RANKER).is_file():
        run(["/usr/bin/python3", "-I", str(root / RANKER), "restore"])
    for name in [CONFIG, RANKER, SLICE, *FILES]:
        (root / name).unlink(missing_ok=True)
    for folder in [RANKER.rpartition("/")[0], *(f"{UNITS}/{s}.d" for s in SERVICES)]:
        with contextlib.suppress(OSError):  # not empty, or not there
            (root / folder).rmdir()
    run(["/usr/bin/systemctl", "daemon-reload"])


def _wanted_ceiling(value: object) -> int | None:
    """What a person chose, in MB; 0 is no ceiling, None the one OpsTend sets itself."""
    if value is None or (type(value) is int and 0 <= value <= throwaway.MOST_MB):
        return value
    raise ValueError("ceiling: not an amount of memory")


def _ceiling(root: Path, run: Run, chosen: int | None) -> int:
    """Write the slice of the throwaway work its ceiling. Returns it in MB, 0 where there
    is none: none wanted, or Podman here does not leave the groups to systemd."""
    total = 0
    for line in (inspect._read(root / "proc/meminfo") or "").splitlines():
        if line.startswith("MemTotal:"):
            total = int(line.split()[1]) // 1024
    mb = throwaway.default_mb(total) if chosen is None else chosen
    manager = run(["/usr/bin/podman", "info", "--format", "{{.Host.CgroupManager}}"])
    if not mb or (manager or "").strip() != "systemd":
        mb = 0
        (root / SLICE).unlink(missing_ok=True)
    else:
        _write(
            root / SLICE,
            "[Unit]\nDescription=What OpsTend starts and throws away again\n\n"
            f"[Slice]\nMemoryMax={mb}M\nMemorySwapMax=0\n",
        )
    return mb


def _follow(root: Path, mb: int) -> None:
    """The group of a slice that runs takes the limit at once: not every systemd (257) does
    that on a reload. Called after the reload, so nothing sets the older value again."""
    group = root / f"sys/fs/cgroup{throwaway.CGROUP}"
    if not group.is_dir():
        return
    for name, value in (("memory.max", mb * 2**20), ("memory.swap.max", 0)):
        with contextlib.suppress(OSError):  # gone meanwhile
            (group / name).write_text(str(value) if mb else "max")


def _change_ceiling(root: Path, run: Run, value: object) -> dict[str, Any]:
    """Another ceiling where the order is on. Only the slice changes; where that does not
    work, the one that was there is written back."""
    chosen = _wanted_ceiling(value)
    if not (root / CONFIG).is_file():
        return {"refused": "off"}
    if chosen != 0:
        manager = run(["/usr/bin/podman", "info", "--format", "{{.Host.CgroupManager}}"])
        if manager is None:
            return {"refused": "ceiling"}
        if manager.strip() != "systemd":
            return {"refused": "manager"}
    path = root / SLICE
    before = path.read_text() if path.is_file() else None
    try:
        mb = _ceiling(root, run, chosen)
        ok = run(["/usr/bin/systemctl", "daemon-reload"]) is not None
    except OSError:
        ok = False
    if not ok:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            _write(path, before)
        run(["/usr/bin/systemctl", "daemon-reload"])
        return {"refused": "ceiling"}
    _follow(root, mb)
    return {"refused": "", "ceiling_mb": mb}


def _classes(config: object, root: Path) -> dict[str, Any]:
    """Which of OpsTend's own things has which class, on a host where a person switched the
    order on. Nothing else of what was agreed then can change this way."""
    try:
        now = json.loads((root / CONFIG).read_text())
    except FileNotFoundError:
        return {"refused": "off"}
    new = checked(config)
    # What was kept of a hand-made order stays: the classes never say anything about it.
    new.update({k: now[k] for k in ("guests", "kept") if k in now})
    values = [v for key in ("tags", "prefixes") for _, v in new[key]] + [*new["names"].values()]
    if new["services"] != now["services"] or not set(values) <= set(order.ADJ.values()):
        raise ValueError("settings: more than classes would change")
    _write(root / CONFIG, json.dumps(new))
    # The ranker on the host is OpsTend's own copy: it follows the installed version.
    _write(root / RANKER, Path(rank.__file__).read_text())
    return {"refused": "", "ranker": rank.own_sum()}


def _approved(levels: object) -> tuple[int, int] | None:
    """The levels a person approved, in MiB; None where none are named."""
    if levels is None:
        return None
    if not (isinstance(levels, list) and len(levels) == 2 and all(type(n) is int for n in levels)):
        raise ValueError("levels: not two numbers")
    soft, hard = levels
    if not 0 < hard < soft <= 2**31:
        raise ValueError("levels: out of order")
    return soft, hard


def apply(
    request: dict[str, Any],
    root: Path = Path("/"),
    run: Run = _run,
    install: early.Install = hostprep.install,
) -> dict[str, Any]:
    if "takeover" in request:
        config = checked(request.get("config"))
        if not (root / "run/systemd/system").is_dir():
            return {"refused": "systemd"}
        chosen = _wanted_ceiling(request.get("ceiling_mb"))
        done = takeover_apply.on(
            root, run, request["takeover"], json.dumps(config),
            {RANKER: Path(rank.__file__).read_text(), **FILES}, _write, lambda: _remove(root),
        )  # fmt: skip
        if not done["refused"]:
            done = {**done, "ceiling_mb": _ceiling(root, run, chosen)}
            run(["/usr/bin/systemctl", "daemon-reload"])
            _follow(root, done["ceiling_mb"])
        return done
    if "early" in request:  # "config" is null: an earlier version refuses the request
        if not (root / CONFIG).is_file():
            return {"refused": "off"}
        if request["early"] is True:
            return early.on(root, run, install, _approved(request.get("levels")))
        early.off(root, run)
        return {"refused": ""}
    if "ceiling" in request:  # "config" is null: an earlier version refuses the request
        return _change_ceiling(root, run, request["ceiling"])
    if "classes" in request:
        return _classes(request["classes"], root)
    # Only a clear no switches it off: a request this version does not know changes nothing.
    if request.get("on") is False:
        if (root / takeover_apply.STATE).is_file():  # the way back is theirs first
            gone = request.get("even_without") is True
            done = takeover_apply.off(root, run, gone, lambda: _remove(root))
            if not done["refused"]:
                _follow(root, 0)
            return done
        _off(root, run)
        _follow(root, 0)
        return {"refused": ""}
    if request.get("on") is not True:
        raise ValueError("neither on nor off")
    config = checked(request.get("config"))
    chosen = _wanted_ceiling(request.get("ceiling_mb"))
    if reason := _refused(root):
        return {"refused": reason}
    # The timer comes last: until then nothing changes what is ended first, and switching
    # on again finishes what a stop in between left.
    _write(root / CONFIG, json.dumps(config))
    _write(root / RANKER, Path(rank.__file__).read_text())
    for name, text in FILES.items():
        _write(root / name, text)
    ceiling = _ceiling(root, run, chosen)
    ok = run(["/usr/bin/systemctl", "daemon-reload"]) is not None
    ok = ok and run(["/usr/bin/systemctl", "enable", "--now", TIMER]) is not None
    ok = ok and run(["/usr/bin/python3", "-I", str(root / RANKER), "rank"]) is not None
    if not ok:
        _off(root, run)
        return {"refused": "failed"}
    _follow(root, ceiling)
    return {"refused": "", "ceiling_mb": ceiling}


def cli() -> int:
    try:
        request = json.loads(sys.stdin.buffer.read(1 << 20))
        print(json.dumps(apply(request)))
    except (ValueError, AttributeError) as exc:
        print(f"invalid request: {exc}", file=sys.stderr)
        return 2
    return 0
