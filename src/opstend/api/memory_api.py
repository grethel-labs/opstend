"""Who holds the memory of a host (docs/design-memory-guard.md, stage 1: show)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException

from opstend.i18n import tr
from opstend.memory_guard import classes, order
from opstend.memory_guard import events as memory_events
from opstend.memory_guard import low as memory_low
from opstend.memory_guard.inspect import tuned as own_setup
from opstend.memory_guard.job import SWITCHED
from opstend.workloads.backups import SANDBOX
from opstend.workloads.plan import OPSTEND

if TYPE_CHECKING:
    from opstend.runtime import Runtime

COMMAND = [OPSTEND, "memory-facts"]
INSPECT = [OPSTEND, "memory-guard-apply", "--inspect"]
KEPT_S = 30.0  # the page does not make the host read itself more often


def unknown(reason: str) -> dict[str, Any]:
    return {"known": False, "reason": reason}


async def facts_of(
    rt: Runtime, host_id: str, command: list[str] = COMMAND
) -> dict[str, Any] | None:
    """What the host's own command says; None when it cannot be asked."""
    from opstend.actions import LiveBackend

    if not isinstance(rt.backend, LiveBackend) or host_id not in rt.backend.linux:
        return None
    try:
        result = await rt.backend.linux[host_id].runner.run(command, check=False, timeout=45)
        found = json.loads(result.stdout) if result.code == 0 else None
    except (RuntimeError, OSError, ValueError):  # PermissionError: an older agent
        return None
    return found if isinstance(found, dict) and found.get("format") == 1 else None


def switchable(found: dict[str, Any] | None) -> dict[str, Any] | None:
    """What is there, and whether OpsTend can switch its order on or off."""
    if found is None:
        return None
    ours = bool(found.get("ours"))
    tuned = (found.get("earlyoom") or {}).get("settings") or ""
    taken = bool(found.get("writers")) or own_setup(tuned)
    early = bool(found.get("early"))
    return {
        **found,
        "ours": ours,
        "can": ours or (bool(found.get("systemd")) and not taken),
        "early": early,
        "can_early": ours
        and (
            early
            or not (
                own_setup(tuned) or found.get("other") or (found.get("earlyoom") or {}).get("own")
            )
        ),
    }


def compared(found: dict[str, Any] | None, fleet: classes.Known) -> dict[str, Any] | None:
    """A hand-made order beside OpsTend's: the class each guest would have, and its value."""
    takeover = (found or {}).get("takeover")
    if not takeover or takeover.get("form") != "ok":
        return found
    guests = []
    for guest in takeover["guests"]:
        kind = classes.class_of(guest, fleet)
        guests.append({**guest, "class": kind, "would": order.ADJ.get(kind)})
    return {**(found or {}), "takeover": {**takeover, "guests": guests}}


def routes(app: FastAPI, rt: Runtime, viewer: Callable[..., Any]) -> None:
    kept: dict[str, tuple[float, Any, dict[str, Any]]] = {}

    @app.get("/api/hosts/{host_id}/memory")
    async def memory(host_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """Who holds the memory of a machine, by class, what the kernel would end first
        today, and what it ended. Nothing on the machine is changed."""
        host_id = rt.fleet().host_id(host_id)
        if not any(h.id == host_id for h in rt.fleet().hosts()):
            raise HTTPException(404, tr("Host not found"))
        before = kept.get(host_id)
        switched = rt.store.get(SWITCHED, host_id)
        fresh = before and time.monotonic() - before[0] < KEPT_S and before[1] == switched
        facts = before[2] if before and fresh else None
        if facts is None:
            if rt.demo:
                from opstend.demo import memory as demo

                facts = demo.facts(host_id)
            else:
                facts = await facts_of(rt, host_id)
            if facts is None:
                return unknown(
                    tr(
                        "Not known: OpsTend reads this on machines its agent runs on, "
                        "with this version of OpsTend or a newer one."
                    )
                )
            found = (
                demo.found(host_id, switched or {})
                if rt.demo
                else await facts_of(rt, host_id, INSPECT)
            )
            facts = {**facts, "found": switchable(found)}
            kept[host_id] = (time.monotonic(), switched, facts)
        fleet = classes.known(
            rt.store.list("workload"), rt.store.list(SANDBOX), rt.store.list("node")
        )
        events = memory_events.named(rt.store, host_id, facts["events"])
        facts = {**facts, "events": events, "found": compared(facts.get("found"), fleet)}
        # None: the order there was set before there was a ceiling.
        return {
            **classes.view(facts, fleet),
            "ceiling_mb": (switched or {}).get("ceiling_mb"),
            # The demo's guests say no minimum: its facts hold one.
            "promised": facts.get("promised")
            or memory_low.promised(g for g in rt.fleet().guests() if g.host_id == host_id),
        }
