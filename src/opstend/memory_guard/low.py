"""Two notices before memory runs out (docs/design-memory-guard.md, 6.3 and #568): little
stays available, and guests are given more at least than the host has.

Both are read from what the fleet reports anyway. A host is asked who holds its memory
only when there is something to say. Nothing on it is changed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from typing import Any

from opstend import i18n
from opstend.core.models import Guest, GuestState, Host
from opstend.core.policy import Category
from opstend.i18n import joined, tr
from opstend.state import Fleet

KIND = "memory_low"
AFTER = 300.0  # seconds below the level before it is said: builds and backups peak
ASK_AGAIN = 600.0  # a host whose look said it is not low is not asked every minute
MOST_LEVEL = 8 * 1024  # MiB
LEAST_LEVEL = 4 * 1024

Write = Callable[[dict[str, Any]], Awaitable[Any]]
Ask = Callable[[str], Awaitable[dict[str, Any] | None]]


def levels(total_mb: int) -> tuple[int, int]:
    """Below the first for `AFTER`, or once below the second, a host is short (MiB): a
    tenth, at most 8 GB, at least 4 GB but no more than a fifth of a small host; and 2 %
    or 1 GB."""
    level = min(max(total_mb // 10, LEAST_LEVEL), total_mb // 5, MOST_LEVEL)
    return level, min(max(total_mb // 50, 1024), level // 2)


def _available(host: Host, now: datetime) -> tuple[int, int] | None:
    """(total, available) in MiB as the machine itself last said; None when not known."""
    if host.observed is None or host.observed.source != "linux-agent":
        return None
    used = host.usage.memory_mb
    if host.observed.is_stale(now) or not host.capacity.memory_mb or used is None:
        return None
    return host.capacity.memory_mb, host.capacity.memory_mb - used


def _largest(facts: dict[str, Any]) -> list[dict[str, Any]]:
    found = sorted(facts.get("groups") or [], key=lambda g: -g["rss_mb"])[:3]
    return [{k: g.get(k) for k in ("kind", "id", "name", "rss_mb")} for g in found]


async def watch(store: Any, write: Write, ask: Ask, now: datetime) -> None:
    """One look at every host; writes only when a shortage begins, is said or ends."""
    at = now.timestamp()
    hosts = Fleet(store).hosts()
    for gone in {d["id"] for d in store.list(KIND)} - {h.id for h in hosts}:
        await write({"op": "delete", "kind": KIND, "id": gone})
    for host in hosts:
        if (read := _available(host, now)) is None:
            # A host that says nothing is not shown to stay short.
            if store.get(KIND, host.id):
                await write({"op": "delete", "kind": KIND, "id": host.id})
            continue
        total, available = read
        level, urgent = levels(total)
        doc = store.get(KIND, host.id)
        if available >= level:
            # Said once: it ends only well above the level. Not said yet: any recovery.
            if doc and (not doc.get("told") or available > level * 5 // 4):
                await write({"op": "delete", "kind": KIND, "id": host.id})
            continue
        if doc is None:
            doc = {"id": host.id, "name": host.name, "since": at}
            await write({"op": "put", "kind": KIND, "id": host.id, "data": doc})
        short = at - doc["since"] >= AFTER
        if doc.get("told") or not (short or available <= urgent):
            continue
        if at - doc.get("asked", 0) < ASK_AGAIN and available > urgent:
            continue
        facts = await ask(host.id)
        memory = (facts or {}).get("memory") or {}
        if (there := memory.get("available_mb")) is not None:
            # What ZFS keeps as a cache and gives back on demand is not short.
            available = there + (memory.get("arc_reclaimable_mb") or 0)
        if available >= level or not (short or available <= urgent):
            await write({"op": "put", "kind": KIND, "id": host.id, "data": {**doc, "asked": at}})
            continue
        gtt = memory.get("gtt_used_mb")
        data = {
            **doc,
            "told": True,
            "total_mb": total,
            "available_mb": available,
            "level_mb": level,
            "largest": _largest(facts) if facts else None,
            "gtt_mb": gtt,
            # A graphics device that takes of the system's memory, and nothing was read.
            "gtt_unknown": gtt is None and any(d.gtt_total_mb for d in host.devices),
        }
        await write({"op": "put", "kind": KIND, "id": host.id, "data": data})


def _gb(mb: int) -> Any:
    return i18n.tenths(round(mb / 1024, 1))


def promised(guests: Iterable[Guest]) -> dict[str, int] | None:
    """What the VMs and containers that run, or start with their host, may take at most
    and are held at least. None where no guest says. `guests`: those of one machine, as
    the fleet shows them."""
    counted = [
        g
        for g in guests
        if g.memory_min_mb is not None
        and not g.template
        and (g.state != GuestState.STOPPED or g.onboot)
    ]
    if not counted:
        return None
    return {
        "most_mb": sum(g.capacity.memory_mb for g in counted),
        "least_mb": sum(g.memory_min_mb or 0 for g in counted),
        "guests": len(counted),
    }


def _item(key: str, host_id: str, title: str, reason: Any) -> dict[str, Any]:
    return {
        "target": host_id, "key": key, "title": title, "reason": reason, "ask": True,
        "category": Category.POWER, "steps": [],
        "rule": tr("Only a notice: nothing is ended or changed for it"),
    }  # fmt: skip


def _short(doc: dict[str, Any]) -> dict[str, Any]:
    said = [
        tr(
            "{host} has stayed short of memory: {left} GB of {total} GB were available.",
            host=doc["name"],
            left=_gb(doc["available_mb"]),
            total=_gb(doc["total_mb"]),
        )
    ]
    if doc["largest"] is None:
        said.append(tr("What holds it is not recorded."))
    elif doc["largest"]:
        holders = joined(
            tr(
                "{name} {size} GB",
                name=g["name"] or f"{g['kind']} {g['id']}",
                size=_gb(g["rss_mb"]),
            )
            for g in doc["largest"]
        )
        said.append(tr("When this message began, these held the most: {list}.", list=holders))
    if doc["gtt_mb"]:
        said.append(tr("Graphics memory takes {size} GB of it.", size=_gb(doc["gtt_mb"])))
    elif doc["gtt_unknown"]:
        said.append(tr("How much graphics memory takes of it is not recorded."))
    said.append(
        tr(
            "Stop or shrink what holds the most, or move it to another machine. The host's "
            "page shows all of it."
        )
    )
    return _item(
        f"memory-low:{doc['id']}:{int(doc['since'])}",
        doc["id"],
        tr("Little memory left on {host}", host=doc["name"]),
        joined(said, " "),
    )


def wanted(store: Any) -> list[dict[str, Any]]:
    """The notices that stand right now, for *Needs you*."""
    out = [_short(d) for d in store.list(KIND) if d.get("told")]
    # A Proxmox server with an agent is one machine: its guests are under its one id.
    fleet = Fleet(store)
    on: dict[str, list[Guest]] = {}
    for g in fleet.guests():
        on.setdefault(g.host_id, []).append(g)
    for host in fleet.hosts():
        total = host.capacity.memory_mb
        found = promised(on.get(host.id, [])) if total else None
        if found is None or found["least_mb"] <= total:
            continue
        out.append(_item(
            f"memory-promised:{host.id}",
            host.id,
            tr("The guests on {host} are given more memory than it has", host=host.name),
            tr(
                "The VMs that run or start with {host} are held {least} GB at least, and it "
                "has {total} GB. Under load they cannot all get it. Lower their memory or "
                "their ballooning minimum, or move one to another machine.",
                host=host.name,
                least=_gb(found["least_mb"]),
                total=_gb(total),
            ),
        ))  # fmt: skip
    return out
