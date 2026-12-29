"""What was ended for lack of memory on the hosts: kept a month, bounded, known to every
node, and told about once (docs/design-memory-guard.md, 8).

Names are chosen by others; `collect` cuts them to one short line and reads no command line.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from opstend import i18n, notify
from opstend.i18n import trn
from opstend.memory_guard import classes
from opstend.workloads.backups import SANDBOX
from opstend.workloads.plan import OPSTEND

KIND = "memory_events"
COMMAND = [OPSTEND, "memory-facts"]
MOST = 20  # per host
FOR = 30 * 86400  # seconds
# What is made again by whoever made it: it is in the log, and no message.
QUIET = ("test", "throwaway")


def _key(event: dict[str, Any]) -> tuple[Any, ...]:
    return event.get("at"), event.get("pid"), event.get("actor")


async def keep(
    store: Any,
    runners: dict[str, Any],
    record: Callable[..., Any],
    write: Callable[[dict[str, Any]], Awaitable[Any]],
    now: float,
) -> None:
    """Asks each host and writes only when something new was ended there."""
    fleet = None
    for host_id, runner in runners.items():
        try:
            done = await runner.run(COMMAND, check=False, timeout=45)
            found = json.loads(done.stdout)["events"] if done.code == 0 else None
        except (PermissionError, RuntimeError, OSError, ValueError, KeyError, TypeError):
            continue
        if not isinstance(found, list):
            continue
        before = (store.get(KIND, host_id) or {}).get("events") or []
        known = {_key(e) for e in before}
        new = [
            e for e in found[:MOST]
            if isinstance(e, dict) and isinstance(e.get("at"), int)
            and e["at"] > now - FOR and _key(e) not in known
        ]  # fmt: skip
        if not new:
            continue
        fleet = fleet or classes.known(
            store.list("workload"), store.list(SANDBOX), store.list("node")
        )
        for event in new:
            group = event.pop("group", None)
            event.setdefault("actor", "kernel")  # an older agent names none
            event["class"] = classes.class_of(group, fleet) if group else None
            if group:
                event["of"] = {k: group.get(k) for k in ("kind", "id", "name")}
                marks = [t for t in group.get("tags") or [] if str(t).startswith("wl-")]
                if marks:
                    event["of"]["app"] = str(marks[0])[3:]
        kept = sorted([*new, *before], key=lambda e: -e["at"])
        kept = [e for e in kept if e["at"] > now - FOR][:MOST]
        record(
            "opstend", "host.memory_guard.ended", host_id,
            detail={"count": len(new), "names": sorted({str(e.get("name")) for e in new})},
        )  # fmt: skip
        data = {"id": host_id, "events": kept}
        await write({"op": "put", "kind": KIND, "id": host_id, "data": data})


def of_workload(store: Any, doc: dict[str, Any], now: float) -> dict[str, Any] | None:
    """The last time something of this application was ended, in the past week."""
    names = {f"{doc['id']}-{s['name']}" for s in doc.get("services") or []}
    found = [
        {"at": e["at"], "host": host["id"], "limit": bool(e.get("limit"))}
        for host in store.list(KIND)
        for e in host.get("events", [])
        if e.get("at", 0) > now - 7 * 86400 and (of := e.get("of"))
        and (of.get("app") == doc["id"] or (of.get("kind") == "container" and of["name"] in names))
    ]  # fmt: skip
    return max(found, key=lambda f: f["at"], default=None)


def messages(
    store: Any, name_of: Callable[[str], str], lang: str, now: datetime
) -> list[notify.Item]:
    """One message per host, however many were ended."""
    out = []
    for doc in store.list(KIND):
        since = now.timestamp() - notify.RECENT.total_seconds()
        told = [
            e for e in doc.get("events", [])
            if e.get("class") not in QUIET and e.get("at", 0) > since
        ]  # fmt: skip
        if not told:
            continue
        # What happened together: ten minutes before the newest, not all of the days before.
        newest = max(e["at"] for e in told)
        told = [e for e in told if e["at"] > newest - 600]
        lines = [
            notify._in(lang, "{name}: at its own memory limit", name=_shown(e))
            if e.get("limit")
            else notify._in(lang, "{name}: the machine was out of memory", name=_shown(e))
            for e in told[:5]
        ]
        token = i18n.current.set(lang)
        try:
            title = trn(
                "{count} process was ended for lack of memory on {host}",
                "{count} processes were ended for lack of memory on {host}",
                count=len(told),
                host=name_of(doc["id"]),
            )
        finally:
            i18n.current.reset(token)
        out.append(notify.Item(
            f"memory-ended:{doc['id']}:{newest}",
            title, "; ".join(lines), f"/hosts/{doc['id']}", urgent=False,
        ))  # fmt: skip
    return out


def _shown(event: dict[str, Any]) -> str:
    of = (event.get("of") or {}).get("name")
    return (
        f"{event.get('name')} ({of})" if of and of != event.get("name") else str(event.get("name"))
    )
