"""The exact image of Proxmox containers, as the registry knows it.

An earlier version remembered, for an image the registry serves in Docker's format, the
digest of the copy it converted. The registry does not know that digest, so the container
could not be made again from it. The host proves which image of the registry it is
(`proxmox.lxc_guest.heal`); what the application remembers is corrected here."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from opstend.adapters.runner import Runner
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.workloads.backends import proxmox_lxc
from opstend.workloads.models import Workload
from opstend.workloads.updates import reference

# meta key: applications whose running image could not be found at its registry
UNPROVEN = "guest-images-unproven"


def _unproven(store: Store) -> list[str]:
    try:
        return [str(x) for x in json.loads(store.meta(UNPROVEN) or "[]")]
    except (ValueError, TypeError):
        return []


def notes(store: Store, workload_id: str) -> list[str]:
    """What a person should know about the images of an application's containers."""
    if workload_id not in _unproven(store):
        return []
    return [
        tr(
            "OpsTend cannot find the image this application runs in the registry again. "
            "Before its containers can be made anew, update the application to a newer image."
        )
    ]


async def heal(
    store: Store,
    write: Callable[[dict[str, Any]], Awaitable[Any]],
    runner: Runner,
    workload_id: str,
) -> bool:
    """False where the host left something for later."""
    doc = store.get("workload", workload_id)
    if not doc:
        return True
    w = Workload.model_validate(doc)
    if w.runtime != "proxmox-lxc":
        return True
    try:
        found = await proxmox_lxc.backend({}).call(
            runner, {"action": "heal", "workload": w.id}, timeout=1800
        )
    except proxmox_lxc.LxcError as exc:
        if "invalid request" in str(exc):
            return True  # an older release on the server: asked again when OpsTend starts again
        raise
    pins = dict(doc.get("pins") or {})
    for service in w.services:
        said = (found.get("pins") or {}).get(service.name)
        if not said or not service.image:
            continue
        repository = reference(service.image)[0]
        if pins.get(service.name) == f"{repository}@{said['old']}":
            pins[service.name] = f"{repository}@{said['new']}"
    now = store.get("workload", w.id)
    if now and pins != (now.get("pins") or {}) and now.get("pins") == doc.get("pins"):
        await write({"op": "put", "kind": "workload", "id": w.id, "data": {**now, "pins": pins}})
    before = _unproven(store)
    lost = [x for x in before if x != w.id and store.get("workload", x)]
    if found.get("lost"):
        lost.append(w.id)
    if lost != before:
        await write({"op": "meta", "key": UNPROVEN, "value": json.dumps(lost)})
    return not found.get("later")
