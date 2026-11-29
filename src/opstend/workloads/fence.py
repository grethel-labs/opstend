"""Stop old copies of applications that were started elsewhere while this host was away.

Without this, a host that comes back would run a second instance: the same address
twice, mail sent twice, data growing apart. Only applications the cluster names as
abandoned here are touched, and their data volumes are kept for a person.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from opstend.adapters.runner import Runner
from opstend.core.store import Store
from opstend.workloads import manager
from opstend.workloads.models import Workload

log = logging.getLogger("opstend.fence")

Write = Callable[[dict[str, Any]], Awaitable[Any]]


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
        listed = await runner.run(
            [
                "podman",
                "ps",
                "--all",
                "--format",
                "{{.Names}}",
                "--filter",
                f"label=opstend.workload={w.id}",
            ],
            check=False,
            timeout=60,
        )
        if listed.code != 0:
            continue  # try again; nothing is crossed off unseen
        await manager.remove(old, runner, purge=False)
        left = await runner.run(
            [
                "podman",
                "ps",
                "--all",
                "--format",
                "{{.Names}}",
                "--filter",
                f"label=opstend.workload={w.id}",
            ],
            check=False,
            timeout=60,
        )
        if left.code != 0 or left.stdout.strip():
            log.warning("the old copy of %s is still here: %s", w.id, left.stdout.strip())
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
