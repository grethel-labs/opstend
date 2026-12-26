"""File the secrets of a sandbox taken into operation under the application (#878).

A secret belongs to an owner, and in OpenBao the owner is part of its path: a node may
read below ``apps/<id>/`` of the applications on its machine only. A secret that stayed
under ``apps/<id>-sbx/`` can no longer be read by the node once the sandbox is gone.

The leader moves it, after the take-over succeeded: until then the sandbox holds the
secret too, so a failed or rejected take-over needs no way back. The value and the id of
the secret stay, the application's record is not touched, nothing restarts. The new place
is written and read back before the record switches; the old place goes only in a later
round, and the record keeps naming it, so an OpenBao restored from a backup made before
the move is healed.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from opstend import secretstore
from opstend.core.jobs import JobState
from opstend.secrets import HELD_OUTSIDE, outside_path
from opstend.workloads import holdback
from opstend.workloads.backup_ops import PURGE
from opstend.workloads.backups import KIND as BACKUPS
from opstend.workloads.models import WorkloadState

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.workloads")

FEATURE = "workload-refiled-secrets"
# How long every node has to learn the new place before the old one goes.
SETTLE = timedelta(minutes=5)
# How often the places of moved secrets are looked at again.
LOOK_AGAIN = timedelta(minutes=10)
UNDER_WAY = (JobState.SCHEDULED, JobState.RUNNING, JobState.VERIFYING)


def _sandbox_id(workload_id: str) -> str:
    return f"{workload_id[:30]}-sbx"  # as `models.sandbox_from` names it


def _busy(rt: Runtime, workload_id: str) -> bool:
    """A job of the application or its sandbox is about to run or runs, or secrets are
    being moved into OpenBao."""
    if secretstore.setting_up(rt) is not None:
        return True
    names = {workload_id, _sandbox_id(workload_id)}
    return any(
        job.state in UNDER_WAY
        and (
            job.target in {f"workload/{n}" for n in names}
            or any(step.params.get("workload") in names for step in job.steps)
        )
        for job in rt.engine.list(open_only=True)
    )


def _held_elsewhere(rt: Runtime, doc: dict[str, Any], secret_id: str) -> bool:
    """Another application or sandbox holds it, so it may not be the application's yet. A
    copy of a running application in a sandbox reads the application's secrets anyway."""
    running = doc.get("state") in (WorkloadState.RUNNING, WorkloadState.STOPPED)
    return any(
        other["id"] != doc["id"]
        and other.get("state") != WorkloadState.REMOVED
        and secret_id in (other.get("secrets") or {}).values()
        and not (running and other.get("sandbox_of") == doc["id"])
        for other in rt.store.list("workload")
    )


def _candidates(rt: Runtime) -> dict[str, list[str]]:
    """Secrets filed under a sandbox that may be an application's, by that sandbox's owner.
    Not those a live sandbox holds alone: they are its own. Cheap, and asked in every
    round of the leader: the backups are only read when there is one."""
    filed: dict[str, list[str]] = {}
    for found in rt.store.list("secret"):
        owner = str(found.get("owner", ""))
        if owner.startswith("workload/") and owner.endswith("-sbx"):
            filed.setdefault(owner, []).append(str(found["id"]))
    if not filed:
        return {}
    holders: dict[str, set[str]] = {}
    for doc in rt.store.list("workload"):
        if doc.get("state") != WorkloadState.REMOVED:
            for secret_id in (doc.get("secrets") or {}).values():
                holders.setdefault(str(secret_id), set()).add(f"workload/{doc['id']}")
                # One held again is looked at like any other: a new value is stored before
                # the record that names it is written.
                rt.refile_unnamed.discard(str(secret_id))
    out = {
        owner: [s for s in ids if holders.get(s) != {owner} and s not in rt.refile_unnamed]
        for owner, ids in filed.items()
    }
    return {owner: ids for owner, ids in out.items() if ids}


def _waiting(rt: Runtime) -> list[tuple[dict[str, Any], str]]:
    """(application, secret) for every secret an application holds - or one of its
    backups names - that is filed under its sandbox."""
    filed = _candidates(rt)
    if not filed:
        return []
    apps = [
        doc
        for doc in rt.store.list("workload")
        if doc.get("state") != WorkloadState.DRAFT
        and f"workload/{_sandbox_id(str(doc['id']))}" in filed
        and rt.store.get(PURGE, str(doc["id"])) is None
    ]
    if not apps:
        return []
    backed: dict[str, set[str]] = {}
    for record in rt.store.list(BACKUPS):
        held = (record.get("workload") or {}).get("secrets") or {}
        backed.setdefault(str(record.get("workload_id")), set()).update(held.values())
    out = []
    for doc in apps:
        wid = str(doc["id"])
        named = set((doc.get("secrets") or {}).values()) | backed.get(wid, set())
        for secret_id in filed[f"workload/{_sandbox_id(wid)}"]:
            if secret_id in named:
                out.append((doc, secret_id))
            else:
                # Neither the application nor a backup names it: the backups are not read
                # for it again, until a record holds it.
                rt.refile_unnamed.add(secret_id)
    return out


def _say(rt: Runtime, secret_id: str, why: str) -> None:
    """Why a secret could not be moved or tidied, once: names and values stay out."""
    if rt.refile_problems.get(secret_id) != why:
        rt.refile_problems[secret_id] = why
        log.warning("a secret taken over from a sandbox waits: %s", why)


async def _move(rt: Runtime, app: dict[str, Any], secret_id: str, now: datetime) -> None:
    wid = str(app["id"])
    held = rt.store.get("secret", secret_id)
    if held is None or _busy(rt, wid) or _held_elsewhere(rt, app, secret_id):
        return
    version = rt.store.version("secret", secret_id)
    label = str(held.get("label", "")).replace(" (Sandbox):", ":")
    new = {**held, "owner": f"workload/{wid}", "label": label}
    client = None
    if held.get("held") == HELD_OUTSIDE:
        client = secretstore.client(rt)
        if client is None:
            return
        old, path = str(held["path"]), outside_path(secret_id, new["owner"])
        value = await asyncio.to_thread(client.read, old)
        await asyncio.to_thread(client.write, path, value)
        if await asyncio.to_thread(client.read, path) != value:
            raise RuntimeError("OpenBao gave back another value than was written")
        if await asyncio.to_thread(client.read, old) != value:
            return  # written meanwhile: the next round copies what is there then
        new |= {"path": path, "was": old, "moved_at": now.isoformat()}
    # Looked at once more, with nothing awaited before the write.
    fresh = rt.store.get("workload", wid)
    if (
        rt.store.version("secret", secret_id) != version
        or fresh is None
        or _busy(rt, wid)
        or _held_elsewhere(rt, fresh, secret_id)
    ):
        return
    await rt.write({"op": "put", "kind": "secret", "id": secret_id, "data": new})


async def _tidy(rt: Runtime, doc: dict[str, Any], now: datetime) -> None:
    """A secret that was moved: bring it back to its new place if only the old one has it
    (OpenBao restored from before the move), and delete the old one once it is safe."""
    client = secretstore.client(rt)
    if client is None or now - datetime.fromisoformat(str(doc["moved_at"])) < SETTLE:
        return
    path, was = str(doc["path"]), str(doc["was"])
    if not await asyncio.to_thread(client.exists, was):
        return
    if not await asyncio.to_thread(client.exists, path):
        value = await asyncio.to_thread(client.read, was)
        await asyncio.to_thread(client.write, path, value)
        return  # the old place goes with a later look
    await asyncio.to_thread(client.read, path)
    await asyncio.to_thread(client.delete, was)


async def refile(rt: Runtime, now: datetime | None = None) -> None:
    """One round on the leader. Left for a later one while a node does not know this,
    while OpenBao cannot be reached, and while a job is under way."""
    if holdback.old_nodes(rt, FEATURE):
        return
    now = now or datetime.now(UTC)
    for app, secret_id in _waiting(rt):
        try:
            await _move(rt, app, secret_id, now)
        except Exception as exc:  # tried again with the next round
            _say(rt, secret_id, type(exc).__name__)
        else:
            rt.refile_problems.pop(secret_id, None)  # a later failure is said again
    if rt.refile_looked is not None and now - rt.refile_looked < LOOK_AGAIN:
        return
    moved = [d for d in rt.store.list("secret") if d.get("was")]
    if not moved:
        return
    rt.refile_looked = now
    for doc in moved:
        try:
            await _tidy(rt, doc, now)
        except Exception as exc:
            _say(rt, str(doc["id"]), type(exc).__name__)
        else:
            rt.refile_problems.pop(str(doc["id"]), None)
