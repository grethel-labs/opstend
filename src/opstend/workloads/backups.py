"""Back up applications, prove that a backup restores, and bring one back.

A backup is a copy of every data volume that is marked for it, kept on another host
when there is one. It is made in two passes: the first while the application runs,
the second after it stopped, which only takes what changed since. So the copy is
consistent and the interruption short. On disk a backup is a plain directory tree
with the container's own user IDs, so it can be restored on any host.

A backup only counts once it has been restored: the restore test starts the
application from the backup in a sealed sandbox and runs its checks.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field

from opstend.adapters.runner import Runner
from opstend.builder import trial
from opstend.core.models import Localized, Stored, utcnow
from opstend.i18n import tr
from opstend.secrets import Vault
from opstend.workloads import manager
from opstend.workloads.models import Workload, WorkloadState
from opstend.workloads.move import Pull, Side, _idmap, _running
from opstend.workloads.plan import (
    OPSTEND,
    container_names,
    podman_plan,
    volume_owners,
)

log = logging.getLogger("opstend.backups")

KIND = "backup"
# Backups of each kind that are kept; manual ones until a person deletes them.
KEEP = {"before-update": 2, "before-restore": 1}


class BackupKind(StrEnum):
    MANUAL = "manual"
    SCHEDULED = "scheduled"
    BEFORE_UPDATE = "before-update"
    BEFORE_RESTORE = "before-restore"


class RestoreTest(Localized):
    at: datetime = Field(default_factory=utcnow)
    ok: bool = False
    detail: str = ""
    host_id: str = ""


class VolumeCopy(Stored):
    volume: str  # the volume's name on the application's host
    name: str  # the name the adapter gives it
    files: int = 0
    bytes: int = 0


class Backup(Localized):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    workload_id: str
    name: str  # the application's name
    kind: BackupKind = BackupKind.MANUAL
    state: str = "running"  # running | complete | failed
    created_at: datetime = Field(default_factory=utcnow)
    host_id: str  # where the application ran
    stored_on: str  # host id that keeps the copy
    node_id: str  # the OpsTend node on that host
    volumes: list[VolumeCopy] = Field(default_factory=list)
    # The application as it was: images, settings and which secrets it uses.
    workload: dict[str, Any] = Field(default_factory=dict)
    downtime_s: float = 0.0
    error: str = ""
    restore_test: RestoreTest | None = None
    sandbox: dict[str, Any] | None = None  # a restore test running on a host right now
    # The copy outside the fleet: {"state": "copied"|"failed", "snapshot", "at", "error"}
    outside: dict[str, Any] | None = None

    @property
    def bytes(self) -> int:
        return sum(v.bytes for v in self.volumes)

    def reference(self, volume: str) -> str:
        return f"backup:{self.workload_id}/{self.id}/{volume}"

    def snapshot(self) -> Workload:
        return Workload.model_validate(self.workload)


def images(doc: dict[str, Any]) -> dict[str, str]:
    """The image of each service of an application as stored (or as a backup keeps it).
    A backup that kept no application (from an early version) says nothing: {}.
    """
    return {
        str(s.get("name")): str(s.get("image"))
        for s in doc.get("services") or []
        if isinstance(s, dict)
    }


def data_volumes(w: Workload) -> dict[str, tuple[str, str]]:
    """Volumes worth keeping: full name -> (the adapter's name, container that owns it)."""
    owners = volume_owners(w)
    out = {}
    for service in w.services:
        for v in service.volumes:
            full = f"opstend-{w.id}-{v.name}"
            if v.backup and full in owners:
                out[full] = (v.name, owners[full])
    return out


async def missing_data(w: Workload, runner: Runner, volumes: list[str] | None = None) -> list[str]:
    """Which of the application's volumes are not on this host (any more), by the
    adapter's names. `volumes` limits the question to these full names.
    """
    named = {f"opstend-{w.id}-{v.name}": v.name for s in w.services for v in s.volumes}
    gone = []
    for full in volumes if volumes is not None else sorted(named):
        found = await runner.run(["podman", "volume", "exists", full], check=False)
        if found.code != 0:
            gone.append(named.get(full, full))
    return gone


def data_is_gone(names: list[str]) -> str:
    """Why nothing is started when volumes are missing: creating them again would give
    the application empty data, which would look healthy and be backed up over the good.
    """
    return tr(
        "The data of this application is not on its host any more ({names}). Nothing is "
        "started with empty data. Restore it from a backup.",
        names=", ".join(names),
    )


async def _stop(runner: Runner, names: list[str]) -> None:
    # Entry points first, so nothing new arrives while the services stop.
    for name in reversed(names):
        await runner.run(["podman", "stop", "--time", "30", name], check=False, timeout=90)
    if await _still_running(runner, names):
        raise RuntimeError(tr("The application did not stop."))


async def _still_running(runner: Runner, names: list[str]) -> bool:
    return len(await _running(runner, names)) < len(names)


async def _start(runner: Runner, names: list[str], check: bool = True) -> None:
    for name in names:
        await runner.run(["podman", "start", name], check=check, timeout=300)


async def create(
    w: Workload,
    record: Backup,
    source: Side,
    storage: Side,
    pull: Pull,
    leave_stopped: bool = False,
) -> Backup:
    """Copy the application's data to `storage`. The application keeps its state, unless
    `leave_stopped`: then nothing can change after a successful copy (for updates).
    """
    volumes = data_volumes(w)
    if not volumes:
        raise RuntimeError(tr("This application has no data to back up."))
    names = container_names(w)
    was_running = w.state != WorkloadState.STOPPED
    maps = {v: await _idmap(source.runner, owner) for v, (_, owner) in volumes.items()}
    passes: dict[str, dict[str, Any]] = {}
    copies = {v: VolumeCopy(volume=v, name=name) for v, (name, _) in volumes.items()}

    async def copy(volume: str, previous: dict[str, Any] | None) -> None:
        options: dict[str, Any] = {"idmap": maps[volume]}
        if previous is not None:
            options["previous"] = previous
        # No mapping on the way in: the backup keeps the container's own user IDs.
        result = await pull(
            storage.node_id,
            volume,
            source.node_id,
            options,
            {"into": record.reference(volume), "idmap": []},
        )
        passes[volume] = result["manifest"]
        copies[volume].bytes += int(result["bytes"])
        copies[volume].files = len(result["manifest"].get("files", {}))

    try:
        for volume in volumes:
            await copy(volume, None)
        stopped_at = time.monotonic()
        copied = False
        try:
            if was_running:
                await _stop(source.runner, names)
            for volume in volumes:
                await copy(volume, passes[volume])
            copied = True
        finally:
            if was_running and not (copied and leave_stopped):
                await _start(source.runner, names, check=False)
                record.downtime_s = round(time.monotonic() - stopped_at, 1)
        if was_running and not leave_stopped:
            await asyncio.sleep(3)
            down = await _running(source.runner, names)
            if down:
                raise RuntimeError(
                    tr("Not running after the backup: {names}", names=", ".join(down))
                )
    except BaseException:
        await delete(record, storage.runner)
        raise
    record.volumes = list(copies.values())
    record.state = "complete"
    return record


async def delete(record: Backup, runner: Runner) -> None:
    """Remove the files of a backup from the host that keeps them."""
    request = json.dumps({"workload": record.workload_id, "backup": record.id})
    await runner.run(
        [OPSTEND, "backup-delete"], input_data=(request + "\n").encode(), check=False, timeout=900
    )


async def _fill(
    record: Backup,
    target: Workload,
    side: Side,
    storage: Side,
    pull: Pull,
) -> None:
    """Make the volumes of `target` (containers created or stopped) equal to the backup."""
    owners = volume_owners(target)
    for copy in record.volumes:
        volume = f"opstend-{target.id}-{copy.name}"
        if volume not in owners:
            raise RuntimeError(
                tr("The application no longer has the data volume {name}.", name=copy.name)
            )
        await pull(
            side.node_id,
            record.reference(copy.volume),
            storage.node_id,
            {"idmap": []},
            {"into": volume, "idmap": await _idmap(side.runner, owners[volume])},
        )


async def restore(
    record: Backup,
    w: Workload,
    side: Side,
    storage: Side,
    pull: Pull,
    settle: float = trial.SETTLE_SECONDS,
) -> None:
    """Put the backup's data back into a deployed application and start it."""
    names = container_names(w)
    await _stop(side.runner, names)
    await _fill(record, w, side, storage, pull)
    await _start(side.runner, names)
    outcome = await trial.observe(w, side.runner, [], settle)
    if not outcome.ok:
        raise RuntimeError(outcome.error or tr("{count} check(s) failed", count=1))


def rehearsal(record: Backup, snapshot: Workload, host_id: str) -> Workload:
    """The sealed sandbox in which `snapshot` runs on the backup's data."""
    copy = snapshot.model_copy(deep=True)
    copy.id = f"vfy-{record.id}"
    copy.name = f"{snapshot.name} (restore test)"
    copy.state = WorkloadState.DRAFT
    copy.host_id = host_id
    return trial.seal(copy)


async def rehearse(
    record: Backup,
    snapshot: Workload,
    side: Side,
    storage: Side,
    pull: Pull,
    vault: Vault,
    settle: float = trial.SETTLE_SECONDS,
) -> trial.Outcome:
    """Start `snapshot` from the backup in a sealed sandbox and run its checks.

    With the snapshot from the backup this is the restore test. With newer images it
    shows whether an update works with the real data, without touching the application.
    The sandbox cannot reach any network, so it cannot send mail or sync anything.
    """
    copy = rehearsal(record, snapshot, side.host_id)
    hidden = [vault.reveal(secret) for secret in set(copy.secrets.values())]
    try:
        try:
            plan = podman_plan(copy, "127.0.0.1", [], start=False)
            await manager.execute(plan, side.runner, vault)
            await _fill(record, copy, side, storage, pull)
            await _start(side.runner, container_names(copy))
        except Exception as exc:
            return await trial.failed(copy, side.runner, hidden, str(exc))
        return await trial.observe(copy, side.runner, hidden, settle)
    finally:
        await trial.discard(copy, side.runner)


def expired(records: list[Backup], keep_scheduled: int) -> list[Backup]:
    """Backups beyond what is kept. Failed ones go once a newer complete one exists."""
    out: list[Backup] = []
    newest = sorted(records, key=lambda b: b.created_at, reverse=True)
    for kind in BackupKind:
        limit = keep_scheduled if kind == BackupKind.SCHEDULED else KEEP.get(kind)
        complete = [b for b in newest if b.kind == kind and b.state == "complete"]
        if limit is not None:
            out += complete[limit:]
    good = next((b for b in newest if b.state == "complete"), None)
    if good:
        out += [b for b in newest if b.state == "failed" and b.created_at < good.created_at]
    # The newest backup that passed its restore test stays, whatever its age.
    proven = next((b for b in newest if b.restore_test and b.restore_test.ok), None)
    return [b for b in out if proven is None or b.id != proven.id]
