"""How the disks of a host are divided (issue #430, stage 1: see)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException

from opstend.i18n import tr
from opstend.workloads.locations import LOW_SPACE
from opstend.workloads.plan import OPSTEND

if TYPE_CHECKING:
    from opstend.runtime import Runtime

KEPT_S = 30.0  # the page does not make the host read itself more often


async def facts_of(rt: Runtime, host_id: str) -> dict[str, Any] | None:
    """What the host's own command says; None when it cannot be asked."""
    from opstend.actions import LiveBackend

    if not isinstance(rt.backend, LiveBackend) or host_id not in rt.backend.linux:
        return None
    try:
        runner = rt.backend.linux[host_id].runner
        result = await runner.run([OPSTEND, "storage-facts"], check=False, timeout=60)
        found = json.loads(result.stdout) if result.code == 0 else None
    except (RuntimeError, OSError, ValueError):  # PermissionError: an older agent
        return None
    return found if isinstance(found, dict) and found.get("format") == 1 else None


def level(node: dict[str, Any]) -> str | None:
    """ "low": less than the share free that is worth saying (`LOW_SPACE`). None: not
    known, or a block where being assigned in full is as intended."""
    size, used, free = node.get("size"), node.get("used"), node.get("free")
    if node["kind"] not in ("filesystem", "pool") or not size or used is None:
        return None
    share = (size - used if free is None else free) / size
    metadata = node.get("metadata_percent")
    if metadata is not None:
        share = min(share, 1 - metadata / 100)
    return "low" if share < LOW_SPACE else "ok"


def routes(app: FastAPI, rt: Runtime, viewer: Callable[..., Any]) -> None:
    kept: dict[str, tuple[float, dict[str, Any]]] = {}

    @app.get("/api/hosts/{host_id}/storage")
    async def storage(host_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """How the disks of a machine are divided, as blocks that lie on one another. A
        number that could not be read is null, never 0. Nothing on the machine is changed."""
        host_id = rt.fleet().host_id(host_id)
        if not any(h.id == host_id for h in rt.fleet().hosts()):
            raise HTTPException(404, tr("Host not found"))
        before = kept.get(host_id)
        if before and time.monotonic() - before[0] < KEPT_S:
            return before[1]
        if rt.demo:
            from opstend.demo import storage as demo

            found: dict[str, Any] | None = demo.facts()
        else:
            found = await facts_of(rt, host_id)
        if found is None:
            return {
                "known": False,
                "reason": tr(
                    "Not known: OpsTend reads this on machines its agent runs on, "
                    "with this version of OpsTend or a newer one."
                ),
            }
        nodes = [{**n, "level": level(n)} for n in found["nodes"]]
        answer = {**found, "known": True, "nodes": nodes}
        kept[host_id] = (time.monotonic(), answer)
        return answer
