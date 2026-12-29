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
FACTS = [OPSTEND, "memory-facts"]
NEW = [*FACTS, "--events"]
MOST = 20  # kept per host, for the pages
FOR = 30 * 86400  # seconds
AGAIN = 6 * 3600  # one message about the same cause on a host in this time
EDGE = 120  # asked for once more, before the newest known one
TOGETHER = 600  # what one message is about: ended this long before the newest
# An older version knows no short question: the whole look is heavy, so seldom.
OLD_EVERY = 3600
# What is made again by whoever made it: it is in the log, and no message.
QUIET = ("test", "throwaway")
_older: dict[str, float] = {}
_answered: dict[str, float] = {}  # when a host last answered: no need to read further back


async def _asked(runner: Any, host_id: str, since: int, now: float) -> list[Any] | None:
    try:
        if now - _older.get(host_id, -OLD_EVERY) >= OLD_EVERY:
            try:
                done = await runner.run(
                    NEW, input_data=json.dumps({"since": since}).encode(), check=False, timeout=45
                )
            except PermissionError:  # its agent does not know the question
                done = None
            if done is not None and done.code != 2:
                _older.pop(host_id, None)
                return json.loads(done.stdout)["events"] if done.code == 0 else None
            _older[host_id] = now
            done = await runner.run(FACTS, check=False, timeout=45)
            return json.loads(done.stdout)["events"] if done.code == 0 else None
    except (PermissionError, RuntimeError, OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _same(known: list[Any], event: dict[str, Any]) -> bool:
    """earlyoom's first line may have passed out of what is read: the time then moves."""
    near = EDGE if event.get("actor") == "earlyoom" else 0
    return any(
        actor == event.get("actor", "kernel") and pid == event.get("pid")
        and abs(at - event["at"]) <= near
        for actor, pid, at in known
    )  # fmt: skip


def _cause(event: dict[str, Any]) -> str:
    """One application at its own limit, or the machine being out of memory."""
    quiet = "quiet:" if event.get("class") in QUIET else ""
    if not event.get("limit"):
        return f"{quiet}full"
    of = event.get("of") or {}
    return f"{quiet}limit:{of.get('app') or of.get('name') or event.get('name')}"


def _told(doc: dict[str, Any], new: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """What is worth saying now; the rest is counted for the next time (`doc` is changed)."""
    causes = {c: v for c, v in (doc.get("causes") or {}).items() if now - v["told"] < FOR}
    said: list[dict[str, Any]] = []
    lines: list[dict[str, Any]] = []
    more = 0
    # What a first look finds from days ago is kept and logged, not announced.
    newest = max((e["at"] for e in new), default=0)
    start = max(now - notify.RECENT.total_seconds(), newest - TOGETHER)
    for cause in sorted({_cause(e) for e in new}):
        found = [e for e in new if _cause(e) == cause]
        before = causes.get(cause)
        if before and now - before["told"] < AGAIN:
            before["held"] += len(found)
            continue
        causes[cause] = {"told": now, "held": 0}
        said += found
        recent = [e for e in found if e["at"] > start]
        if recent and not cause.startswith("quiet:"):
            more += before["held"] if before else 0
            for e in recent:
                line = {"name": str(e.get("name") or ""), "limit": bool(e.get("limit"))}
                line["of"] = str((e.get("of") or {}).get("name") or "")
                if line not in lines:
                    lines.append(line)
    doc["causes"] = causes
    if lines:
        count = more + sum(not _cause(e).startswith("quiet:") and e["at"] > start for e in said)
        notice = {"at": int(now), "count": count, "more": more, "lines": lines[:5]}
        doc["notices"] = [notice, *(doc.get("notices") or [])][:5]
    return said


async def keep(
    store: Any,
    runners: dict[str, Any],
    record: Callable[..., Any],
    write: Callable[[dict[str, Any]], Awaitable[Any]],
    now: float,
) -> None:
    """Asks each host for what is new and writes only when something was ended there."""
    fleet = None
    for host_id, runner in runners.items():
        doc = dict(store.get(KIND, host_id) or {})
        upto = int(doc.get("upto") or 0)
        since = max(now - FOR, upto - EDGE, _answered.get(host_id, 0) - EDGE)
        found = await _asked(runner, host_id, int(since), now)
        if not isinstance(found, list):
            continue
        _answered[host_id] = now
        edge = [tuple(k) for k in doc.get("edge") or []]
        new = [
            e for e in found
            if isinstance(e, dict) and isinstance(e.get("at"), int)
            and e["at"] > max(now - FOR, upto - EDGE) and not _same(edge, e)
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
        said = _told(doc, new, now)
        if said:
            record(
                "opstend", "host.memory_guard.ended", host_id,
                detail={"count": len(said), "names": sorted({str(e.get("name")) for e in said})},
            )  # fmt: skip
        upto = max(upto, *(e["at"] for e in new))
        edge += [(e["actor"], e.get("pid"), e["at"]) for e in new]
        kept = sorted([*new, *(doc.get("events") or [])], key=lambda e: (-e["at"], e["pid"]))
        data = {
            "id": host_id,
            "upto": upto,
            "edge": [list(k) for k in edge if k[2] > upto - 2 * EDGE][-600:],
            "events": [e for e in kept if e["at"] > now - FOR][:MOST],
            "causes": doc.get("causes") or {},
            "notices": doc.get("notices") or [],
        }
        await write({"op": "put", "kind": KIND, "id": host_id, "data": data})


def named(store: Any, host_id: str, found: list[Any] | None) -> list[Any] | None:
    """What the page reads may have lost its name (the ranker forgets): take the kept one."""
    kept = (store.get(KIND, host_id) or {}).get("events") or []
    for event in found or []:
        if event.get("name"):
            continue
        for was in kept:
            if _same([(was.get("actor"), was.get("pid"), was["at"])], event):
                event["name"], event["rss_mb"] = was.get("name") or "", was.get("rss_mb") or 0
                break
    return found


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
    """One message per host for what was ended together (`_told`)."""
    since = now.timestamp() - notify.RECENT.total_seconds()
    out = []
    for doc in store.list(KIND):
        for notice in doc.get("notices") or []:
            if notice["at"] <= since:
                continue
            lines = [
                notify._in(lang, "{name}: at its own memory limit", name=_shown(line, lang))
                if line["limit"]
                else notify._in(
                    lang, "{name}: the machine was out of memory", name=_shown(line, lang)
                )
                for line in notice["lines"]
            ]
            if notice["more"]:
                lines.append(
                    notify._in(
                        lang, "{count} more since the last message about it", count=notice["more"]
                    )
                )
            token = i18n.current.set(lang)
            try:
                title = trn(
                    "{count} process was ended for lack of memory on {host}",
                    "{count} processes were ended for lack of memory on {host}",
                    count=notice["count"],
                    host=name_of(doc["id"]),
                )
            finally:
                i18n.current.reset(token)
            out.append(notify.Item(
                f"memory-ended:{doc['id']}:{notice['at']}",
                title, "; ".join(lines), f"/hosts/{doc['id']}", urgent=False,
            ))  # fmt: skip
    return out


def _shown(line: dict[str, Any], lang: str) -> str:
    name, of = line["name"], line["of"]
    if not name:
        return notify._in(lang, "A process that is not known")
    return f"{name} ({of})" if of and of != name else str(name)
