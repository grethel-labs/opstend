"""Stop old copies of applications that were started elsewhere while this host was away.

Without this, a host that comes back would run a second instance: the same address
twice, mail sent twice, data growing apart. Only applications the cluster names as
abandoned here are touched, and their data volumes are kept for a person.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from opstend.adapters.runner import Runner
from opstend.core.store import Store
from opstend.workloads import bootgate
from opstend.workloads.backends import backend_for
from opstend.workloads.models import Workload

log = logging.getLogger("opstend.fence")

Write = Callable[[dict[str, Any]], Awaitable[Any]]
# What the leader says left this computer, None without its word.
Moved = Callable[[], Awaitable[list[str] | None]]

_released: set[str] = set()  # started again since this process started


async def fence(store: Store, write: Write, host_id: str, runner: Runner) -> list[str]:
    done = []
    for doc in store.list("workload"):
        if host_id not in doc.get("abandoned_on", []):
            continue
        w = Workload.model_validate(doc)
        if w.host_id == host_id:
            continue  # it lives here again: nothing here is old
        old = w.model_copy(deep=True)
        old.host_id = host_id
        backend = backend_for(old)
        if await backend.listed(runner, w.id) is None:
            continue  # try again; nothing is crossed off unseen
        await backend.remove(old, runner, purge=False)
        left = await backend.listed(runner, w.id)
        if left is None or left:
            log.warning("the old copy of %s is still here: %s", w.id, "\n".join(left or []))
            continue
        current = dict(store.get("workload", w.id) or doc)
        current["abandoned_on"] = [h for h in current.get("abandoned_on", []) if h != host_id]
        await write({"op": "put", "kind": "workload", "id": w.id, "data": current})
        log.warning(
            "removed the old copy of %s, which now runs elsewhere; its data volumes are kept",
            w.id,
        )
        done.append(w.id)
    return done


async def release(store: Store, host_id: str, runner: Runner, moved: Moved) -> None:
    """Start what was held back at boot (`bootgate`) and belongs here after all: moved
    back meanwhile, or the move was given up. Only on the leader's current word."""
    try:
        held = set(json.loads(bootgate.WITHHELD.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return
    pending = [
        Workload.model_validate(doc)
        for doc in store.list("workload")
        if doc["id"] in held - _released
        and doc.get("host_id") == host_id
        and doc.get("state") == "running"
        and doc.get("runtime", "") in ("", "podman")  # nothing else was held back
    ]
    if not pending:
        return
    away = await moved()
    if away is None:
        return
    for w in pending:
        if w.id in away:
            continue
        backend = backend_for(w)
        try:  # in the order they depend on each other
            await backend.start_all(runner, backend.units(w), w.network_name)
        except Exception as exc:  # asked again in a moment
            log.warning("%s did not start again: %s", w.id, exc)
            continue
        _released.add(w.id)
        log.warning("started %s, which was held back at boot and belongs here", w.id)
