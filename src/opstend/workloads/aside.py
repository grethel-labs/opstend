"""What a restore without a safety backup overwrites is kept for a week (#1187): the
leader's part. Each copy is a volume on the host the application ran on
(`volume_aside`), and an entry here. Only what has both is ever removed.

The entry is written before the volume is made, so that a copy a cut-off job left half
made is known and goes.
"""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from opstend import i18n
from opstend.adapters.runner import Runner
from opstend.agent_rules import OWN_COMMAND
from opstend.core.host_names import name_of
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.workloads.backups import size_text

log = logging.getLogger("opstend.aside")

META = "backups.aside"  # [{"id", "application", "name", "host", "bytes", "made", "until", ...}]
DAYS = 7
PREFIX = "opstend-aside-"
# A copy of many gigabytes takes its time.
TIMEOUT = 6 * 3600

Write = Callable[[dict[str, Any]], Awaitable[Any]]


def entries(db: Store) -> list[dict[str, Any]]:
    return list(json.loads(db.meta(META) or "[]"))


def entry(db: Store, application: str, ident: str) -> dict[str, Any] | None:
    mine = (e for e in entries(db) if e["application"] == application)
    return next((e for e in mine if e["id"] == ident), None)


def set_of(entry: dict[str, Any]) -> str:
    """The restore a copy is of: the copies of one belong together. Entries from before
    that was written down share the end of their week."""
    return str(entry.get("set") or f"{entry['host']}|{entry['until']}")


def members(db: Store, entry: dict[str, Any]) -> list[dict[str, Any]]:
    """The copies of the same restore that are still listed, `entry` among them."""
    found = [
        e
        for e in entries(db)
        if e["application"] == entry["application"] and set_of(e) == set_of(entry)
    ]
    return sorted(found, key=lambda e: str(e["name"]))


def names(found: list[dict[str, Any]]) -> str:
    return ", ".join(str(e["name"]) for e in found)


async def _keep_entries(write: Write, found: list[dict[str, Any]]) -> None:
    await write({"op": "meta", "key": META, "value": json.dumps(found, sort_keys=True)})


async def _put(write: Write, db: Store, entry: dict[str, Any]) -> None:
    others = [e for e in entries(db) if e["id"] != entry["id"]]
    await _keep_entries(write, [*others, entry])


def explain(stderr: str) -> str:
    """What the host said why it did nothing, as a sentence; what has no word of its own
    (a system's message) as it came."""
    text = stderr.strip()
    try:
        said = json.loads(text.splitlines()[-1])
        match said["reason"]:
            case "full":
                return tr(
                    "Not enough free space: {free} free, {keep} must stay free.",
                    free=size_text(int(said["free"])),
                    keep=size_text(int(said["keep"])),
                )
            case "moving":
                return tr(
                    "Its files are halfway to another user range. Start the application "
                    "once, which finishes that."
                )
            case "copy":
                return tr("The copy could not be made.")
            case "used":
                return tr("The copy is in use by a container and stays.")
    except (IndexError, KeyError, ValueError, TypeError):
        pass
    return text[-300:] or "volume-aside failed"


async def _host(runner: Runner, asked: dict[str, Any], timeout: int = 900) -> dict[str, Any]:
    body = (json.dumps(asked) + "\n").encode()
    result = await runner.run(
        [OWN_COMMAND, "volume-aside"], input_data=body, check=False, timeout=timeout
    )
    if result.code != 0:
        raise RuntimeError(explain(result.stderr or ""))
    lines = (result.stdout or "").strip().splitlines()
    return dict(json.loads(lines[-1])) if lines else {}


async def measure(runner: Runner, sources: list[str]) -> dict[str, Any]:
    """Whether there is room to keep copies of these volumes: {"why": ""}, or why not.
    What could not be measured is not promised."""
    try:
        found = await _host(runner, {"op": "room", "sources": sources})
        sizes = {k: int(found[k]) for k in ("bytes", "free", "keep")}
    except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
        log.info("the room to keep %s was not measured: %s", sources, exc)
        return {"why": "server"}
    if sizes["free"] - sizes["bytes"] >= sizes["keep"]:
        return {"why": ""}
    return {"why": "room", **sizes, "where": str(found.get("where") or "")}


async def keep(
    write: Write,
    db: Store,
    runner: Runner,
    application: str,
    host: str,
    volumes: dict[str, str],
) -> list[dict[str, Any]]:
    """Copy `volumes` (the adapter's name -> the volume) aside, all of them or none.
    Returns their entries."""
    until = (datetime.now(UTC) + timedelta(days=DAYS)).isoformat()
    made: list[dict[str, Any]] = []
    together = secrets.token_hex(6)
    try:
        for name, volume in volumes.items():
            entry: dict[str, Any] = {
                "id": secrets.token_hex(6),
                "application": application,
                "name": name,
                "set": together,
                "names": sorted(volumes),
                "host": host,
                "bytes": 0,
                "made": datetime.now(UTC).isoformat(),
                "until": until,
                "complete": False,
            }
            await _put(write, db, entry)
            made.append(entry)
            done = await _host(
                runner,
                {
                    "op": "copy",
                    "source": volume,
                    "target": PREFIX + entry["id"],
                    "application": application,
                },
                TIMEOUT,
            )
            entry.update(bytes=int(done["bytes"]), complete=True)
            await _put(write, db, entry)
    except Exception as exc:
        for entry in made:
            try:
                await remove(write, db, runner, entry)
            except Exception:  # its entry stays: the next round removes it
                log.warning("could not remove the copy %s yet", entry["id"], exc_info=True)
        raise RuntimeError(
            tr(
                "The data there now could not be kept, so nothing was changed: {error}",
                error=i18n.said(exc, 300),
            )
        ) from exc
    return made


class Untouched(RuntimeError):
    """The host put nothing back and removed nothing."""


def _back(application: str, found: list[dict[str, Any]], keep_old: bool, check: bool) -> Any:
    pairs = [
        {"copy": PREFIX + e["id"], "volume": f"opstend-{application}-{e['name']}"} for e in found
    ]
    return {
        "op": "back",
        "application": application,
        "pairs": pairs,
        "keep": keep_old,
        "check": check,
    }


def _why_not(stderr: str, machine: str) -> str:
    if "unknown operation" in stderr:
        return tr(
            "The OpsTend on {machine} is older and cannot put a copy back. Update it first.",
            machine=machine,
        )
    try:
        said = json.loads(stderr.strip().splitlines()[-1])
        if said["reason"] == "untouched":
            return str(said["error"])
    except (IndexError, KeyError, ValueError, TypeError):
        pass
    return explain(stderr)


async def look_back(
    runner: Runner, application: str, found: list[dict[str, Any]], keep_old: bool, machine: str
) -> dict[str, Any]:
    """Whether the copies can go back: {"why": ""}, or "room" when what is there now cannot
    be kept as well. Changes nothing; raises when they cannot."""
    body = (json.dumps(_back(application, found, keep_old, True)) + "\n").encode()
    result = await runner.run(
        [OWN_COMMAND, "volume-aside"], input_data=body, check=False, timeout=900
    )
    if result.code != 0:
        raise RuntimeError(_why_not(result.stderr or "", machine))
    lines = (result.stdout or "").strip().splitlines()
    return dict(json.loads(lines[-1])) if lines else {"why": ""}


async def put_back(
    runner: Runner, application: str, found: list[dict[str, Any]], machine: str
) -> None:
    """Replace what the volumes hold with the copies, all of them in one go."""
    body = (json.dumps(_back(application, found, False, False)) + "\n").encode()
    result = await runner.run(
        [OWN_COMMAND, "volume-aside"], input_data=body, check=False, timeout=TIMEOUT
    )
    if result.code == 0:
        return
    stderr = result.stderr or ""
    nothing = "unknown operation" in stderr or '"reason": "untouched"' in stderr
    raise (Untouched if nothing else RuntimeError)(_why_not(stderr, machine))


def how_to_get_back(db: Store, found: list[dict[str, Any]]) -> str:
    """What the finished job says of the copies of one restore."""
    commands = " && ".join(
        f"sudo opstend volume-aside-back {PREFIX}{e['id']} "
        f"opstend-{e['application']}-{e['name']} --replace"
        for e in found
    )
    return tr(
        "Kept: the data ({name}, {size}) from before, on {host} until {until}. To put it "
        "back or delete it earlier: “Put back” and “Delete now” on the Backups page. By "
        "hand: Stop the application, run on that server “{command}”, start it again.",
        name=names(found),
        size=size_text(sum(int(e["bytes"]) for e in found)),
        host=name_of(db, str(found[0]["host"])),
        until=str(found[0]["until"])[:10],
        command=commands,
    )


async def expire(write: Write, db: Store, entry: dict[str, Any]) -> dict[str, Any]:
    """Its week is over now."""
    entry = entry | {"set": set_of(entry), "until": datetime.now(UTC).isoformat()}
    await _put(write, db, entry)
    return entry


async def remove(write: Write, db: Store, runner: Runner, entry: dict[str, Any]) -> None:
    await _host(runner, {"op": "remove", "target": PREFIX + entry["id"]})
    await _keep_entries(write, [e for e in entries(db) if e["id"] != entry["id"]])


def due(db: Store, entry: dict[str, Any], busy: set[str]) -> bool:
    """Whether a copy has to go: its week is over, it was left half made, or the data of
    its application was deleted."""
    if f"workload/{entry['application']}" in busy:
        return False
    doc = db.get("workload", entry["application"])
    if doc is None or (doc.get("state") == "removed" and not doc.get("has_data")):
        return True
    return not entry["complete"] or datetime.fromisoformat(entry["until"]) <= datetime.now(UTC)


async def sweep(write: Write, db: Store, runner: Callable[[str], Runner], busy: set[str]) -> None:
    for entry in entries(db):
        if not due(db, entry, busy):
            continue
        try:
            await remove(write, db, runner(entry["host"]), entry)
        except Exception:  # its host is out of reach: the next round tries again
            log.warning("could not remove the copy %s yet", entry["id"], exc_info=True)
