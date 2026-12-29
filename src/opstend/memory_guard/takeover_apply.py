"""Taking a hand-made order over, and giving the machine back to it (root).

Their files are never changed or moved, only their timers switched off. `rank.cycle` sees to
it that exactly one of the two writes, whatever interrupts this. earlyoom is not touched.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from opstend.memory_guard import inspect, rank, takeover

FOLDER = "etc/opstend/memory-guard"
STATE = f"{FOLDER}/takeover.json"
THEIRS = f"{FOLDER}/theirs"  # their timers, for the rescue script
RESCUED = f"{FOLDER}/rescued"
BACKUP = f"{FOLDER}/replaced"
BEFORE = "run/opstend-memory-guard/before.json"
RESCUE = "usr/local/lib/opstend-memory-guard/rescue.sh"
SERVICE = "etc/systemd/system/opstend-memory-rank.service"
# A ranker that keeps crashing must not leave the machine without either.
ON_FAILURE = "etc/systemd/system/opstend-memory-rank.service.d/takeover.conf"
RESCUE_UNIT = "etc/systemd/system/opstend-memory-rescue.service"
SCRIPT = f"""#!/bin/sh
# Three failed runs of OpsTend's ranker in a row: the order set up by hand acts again.
grep -q '"phase": "ours"' /{STATE} || exit 0
count=/run/opstend-memory-guard/failed
n=$(( $(cat "$count" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$count"
[ "$n" -ge 3 ] || exit 0
while read -r timer; do systemctl enable --now "$timer"; done < /{THEIRS}
: > /{RESCUED}
"""
UNITS = {
    ON_FAILURE: "[Unit]\nOnFailure=opstend-memory-rescue.service\n",
    RESCUE_UNIT: f"""[Unit]
Description=OpsTend memory guard: bring the order set up by hand back

[Service]
Type=oneshot
ExecStart=/bin/sh /{RESCUE}
""",
}
SYSTEMCTL = rank.SYSTEMCTL

Run = Callable[[list[str]], str | None]
Write = Callable[[Path, str], None]


def standing(root: Path) -> dict[str, Any] | None:
    """Where a takeover stands, for the page; None where there is none."""
    try:
        state = rank.taking(root / STATE)
    except rank.Unknown:
        return {"phase": "unreadable"}
    if state is None:
        return None
    return {
        "gone": any(not (root / f["path"].lstrip("/")).is_file() for f in state.get("files", [])),
        "phase": state["phase"],
        "returned": bool(state.get("returned")),
        "failed": bool(state.get("failed")) or (root / RESCUED).is_file(),
    }


def on(
    root: Path,
    run: Run,
    request: dict[str, Any],
    config: str,
    files: dict[str, str],
    write: Write,
    remove: Callable[[], None],
) -> dict[str, Any]:
    """`files`: the order's own, by path; `remove` takes them away again."""
    try:
        before = rank.taking(root / STATE)
    except rank.Unknown:
        return {"refused": "state"}
    if before is not None:
        if before["phase"] == "ours":
            return {"refused": "taken"}
        answer = off(root, run, False, remove)  # an earlier try is cleared first
        if answer["refused"]:
            return answer
    found = takeover.look(root, inspect._adjusts(root))
    if found["form"] != "ok":
        return {"refused": "form"}
    if found["sum"] != request.get("sum"):
        return {"refused": "changed"}
    if found["extra"] and request.get("extra") is not True:
        return {"refused": "more"}
    timers = []
    for name in found["units"]:
        if name.endswith(".timer"):
            timers.append({
                "name": name,
                "service": name.removesuffix(".timer") + ".service",
                "enabled": run([SYSTEMCTL, "is-enabled", name]) is not None,
                "active": run([SYSTEMCTL, "is-active", name]) is not None,
            })  # fmt: skip
    for entry in found["files"]:
        kept = root / BACKUP / entry["path"].lstrip("/")
        kept.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copy2(root / entry["path"].lstrip("/"), kept)
    state = {
        "phase": "preparing",
        "since": int(rank.time.time()),
        "timers": timers,
        "files": found["files"],
    }
    rank.save(root / STATE, state)
    write(root / THEIRS, "".join(f"{t['name']}\n" for t in timers))
    write(root / RESCUE, SCRIPT)
    for name, text in {**files, **UNITS, "etc/opstend/memory-guard.json": config}.items():
        write(root / name, text)
    ranker = ["/usr/bin/python3", "-I", str(root / files_ranker(files))]
    ok = run([SYSTEMCTL, "daemon-reload"]) is not None
    # Before anything is switched: the ranker runs here and understands what it was given.
    ok = ok and run([*ranker, "check"]) is not None
    ok = ok and run([SYSTEMCTL, "enable", "--now", rank.OWN_TIMER]) is not None
    if ok:
        rank.save(root / STATE, {**state, "phase": "ours"})  # the switch itself
        ok = run([*ranker, "rank"]) is not None
        ok = ok and bool((rank.taking(root / STATE) or {}).get("taken"))
    if not ok:
        return {"refused": off(root, run, False, remove)["refused"] or "failed"}
    return {"refused": ""}


def files_ranker(files: dict[str, str]) -> str:
    return next(name for name in files if name.endswith("rank.py"))


def _ours_again(root: Path, run: Run, state: dict[str, Any]) -> bool:
    """Theirs did not run: back to ours, where ours was at work. In "restoring" our ranker
    writes nothing, so new processes would get a value from nobody."""
    if state["phase"] != "ours" or not state.get("taken") or (root / RESCUED).is_file():
        return False  # ours is the reason or was never there: the ranker keeps trying theirs
    with rank._alone(root / BEFORE):
        # Their timers off again, unless somebody else had switched them on: a running
        # timer of theirs would make ours stand aside.
        if not state.get("returned") and not rank._theirs_off(state, run):
            return False
        rank.save(root / STATE, state)
    return True


def off(root: Path, run: Run, even_without: bool, remove: Callable[[], None]) -> dict[str, Any]:
    """Theirs first, ours after: there is no moment with neither."""
    try:
        state = rank.taking(root / STATE)
    except rank.Unknown:
        return {"refused": "state"}
    if state is None:
        return {"refused": ""}
    gone = [
        f["path"] for f in state.get("files", []) if not (root / f["path"].lstrip("/")).is_file()
    ]
    if gone and not even_without:
        return {"refused": "gone"}
    # Not while a run of the ranker is under way: it would write the state back as it was.
    with rank._alone(root / BEFORE):
        rank.save(root / STATE, {**state, "phase": "restoring"})
    before = None
    if not gone:
        before = rank.values(root)
        ran = rank.theirs_back(state["timers"], run)
        for timer in state["timers"]:
            ran = run([SYSTEMCTL, "start", timer["service"]]) is not None and ran
        if not ran:
            return {"refused": "theirs" if _ours_again(root, run, state) else "neither"}
    rank.restore(root / BEFORE, root, unchanged_from=before)
    # Their service runs twice on purpose. Before: so that theirs acts while ours is still
    # there. After: where it wants the very value that stood there, the line above could not
    # tell it from ours and took it back (seen live), so it says it again.
    if not gone:
        for timer in state["timers"]:
            run([SYSTEMCTL, "start", timer["service"]])
    run([SYSTEMCTL, "disable", "--now", rank.OWN_TIMER])
    remove()
    for name in [*UNITS, RESCUE, THEIRS, RESCUED]:
        (root / name).unlink(missing_ok=True)
    run([SYSTEMCTL, "daemon-reload"])
    (root / STATE).unlink(missing_ok=True)  # last: until here a restart finishes the way back
    return {"refused": "", **({"gone": sorted(gone)} if gone else {})}
