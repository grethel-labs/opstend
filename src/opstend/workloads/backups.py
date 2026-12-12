"""Back up applications, prove that a backup restores, and bring one back.

A backup is a copy of every data volume that is marked for it, kept on another host
when there is one. It is made in two passes: the first while the application runs,
the second after it stopped, which only takes what changed since. So the copy is
consistent and the interruption short. Files keep the container's own user IDs, so a
backup can be restored on any host.

The keeping host stores backups in a restic repository per application (see
`backup_store`): each backup adds only what changed, and only what changed since the
previous backup crosses the network. Its password is sealed in OpsTend's store. Backups
of version 1.0 are plain folders, one full copy each (`Format.TREE`), and are read as
they are until they are deleted.

A backup only counts once it has been restored: the restore test starts the
application from the backup in a sealed sandbox and runs its checks.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field

from opstend.adapters.runner import Runner
from opstend.builder import trial
from opstend.core.models import Localized, Stored, utcnow
from opstend.i18n import tr, trn
from opstend.secrets import Vault
from opstend.workloads import first_start, manager, transfer
from opstend.workloads.models import NetworkPolicy, Workload, WorkloadState
from opstend.workloads.move import Pull, Side, _idmap, _running, start_all
from opstend.workloads.plan import (
    OPSTEND,
    container_names,
    podman_plan,
    volume_owners,
)

log = logging.getLogger("opstend.backups")

KIND = "backup"
# A sandbox that tries a change of an application without data running right now, so
# that a new leader knows what to remove: {"id", "workload", "sandbox"}. One with data
# is kept in its backup's record (`Backup.sandbox`).
SANDBOX = "sandbox"
# Backups of each kind that are kept; manual ones until a person deletes them.
KEEP = {"before-update": 2, "before-restore": 1}


# The command on the keeping host that runs restic for its backups.
STORE = "backup-store"
STORE_TIMEOUT = 6 * 3600


class Format(StrEnum):
    TREE = "tree"  # a full copy as plain files (1.0, or a copy brought back from outside)
    RESTIC = "restic"  # a snapshot in the application's repository on the keeping host


class BackupKind(StrEnum):
    MANUAL = "manual"
    SCHEDULED = "scheduled"
    BEFORE_UPDATE = "before-update"
    BEFORE_RESTORE = "before-restore"
    # A copy brought back from outside the fleet: a backup of its own, beside the one it
    # was copied from if that is still kept (`Backup.fetched_from`).
    FETCHED = "fetched"
    # Data a keeping host holds without a record (see `BackupOps.tidy`): shown, kept until
    # a person deletes it, never restored, since what it belongs to is not known.
    FOUND = "found"


class RestoreTest(Localized):
    at: datetime = Field(default_factory=utcnow)
    ok: bool = False
    detail: str = ""
    host_id: str = ""


class VolumeCopy(Stored):
    volume: str  # the volume's name on the application's host
    name: str  # the name the adapter gives it
    files: int = 0
    bytes: int = 0  # the size of its data
    sent: int = 0  # what crossed the network for this backup


class Backup(Localized):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    workload_id: str
    name: str  # the application's name
    kind: BackupKind = BackupKind.MANUAL
    state: str = "running"  # running | complete | failed | found (see BackupKind.FOUND)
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
    # The copies outside the fleet by storage location: {location id: {"state": "copied" |
    # "failed", "at", "snapshot", "added_bytes"?, "error"?}}. A record from before storage
    # locations has one flat dict with "to" (`locations.copy_state` reads both).
    outside: dict[str, Any] | None = None
    format: Format = Format.TREE
    repo_snapshot: str = ""  # its snapshot in the repository on the keeping host
    added_bytes: int | None = None  # what it added there; None for a full copy
    fetched_from: str = ""  # the backup a copy from outside was made of

    @property
    def bytes(self) -> int:
        return sum(v.bytes for v in self.volumes)

    def reference(self, volume: str) -> str:
        return f"backup:{self.workload_id}/{self.id}/{volume}"

    def snapshot(self) -> Workload:
        return Workload.model_validate(self.workload)


def key_id(workload_id: str) -> str:
    """The secret that holds the password of an application's backup repositories."""
    return f"backups:{workload_id}"


def new_key() -> str:
    return secrets.token_urlsafe(32)


async def store_call(runner: Runner, op: str, key: str, **fields: Any) -> dict[str, Any]:
    """One operation of `backup_store` on the keeping host. The password goes on
    standard input, never on a command line.
    """
    body = json.dumps({"op": op, "password": key, **fields}) + "\n"
    result = await runner.run(
        [OPSTEND, STORE], input_data=body.encode(), check=False, timeout=STORE_TIMEOUT
    )
    lines = (result.stdout or "").strip().splitlines()
    if result.code != 0 or not lines:
        raise RuntimeError(
            tr(
                "The backups on the keeping host could not be used: {reason}",
                reason=((result.stderr or result.stdout).strip()[-500:] or "–"),
            )
        )
    return dict(json.loads(lines[-1]))


@contextlib.asynccontextmanager
async def opened(record: Backup, storage: Side, key: str) -> AsyncIterator[None]:
    """While inside, the backup can be read as plain files on its keeping host. A backup
    in the repository that is not the newest is unpacked for that time.
    """
    if record.format != Format.RESTIC:
        yield
        return
    await store_call(storage.runner, "open", key, workload=record.workload_id, backup=record.id)
    try:
        yield
    finally:
        try:
            await store_call(
                storage.runner, "close", key, workload=record.workload_id, backup=record.id
            )
        except Exception as exc:  # removed by the next backup of the application
            log.warning("the unpacked backup %s stays for now: %s", record.id, exc)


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


async def _start(runner: Runner, w: Workload, check: bool = True) -> None:
    await start_all(runner, container_names(w), w.network_name, check)


async def _begin(record: Backup, storage: Side, key: str) -> str:
    """Open the working copy on the keeping host for this backup; returns the backup it
    holds complete, so that only what changed since is sent. Without a key, or when the
    keeping host cannot (an older version, no restic to be had), the backup is a full
    copy as plain files, as in version 1.0: backing up never depends on restic.
    """
    if not key:
        return ""
    try:
        begun = await store_call(
            storage.runner, "begin", key, workload=record.workload_id, backup=record.id
        )
    except Exception as exc:
        log.warning("backup %s is a full copy: %s", record.id, exc)
        return ""
    record.format = Format.RESTIC
    return str(begun.get("base") or "")


async def create(
    w: Workload,
    record: Backup,
    source: Side,
    storage: Side,
    pull: Pull,
    leave_stopped: bool = False,
    key: str = "",
    known: list[str] | None = None,
    found: list[dict[str, Any]] | None = None,
) -> Backup:
    """Copy the application's data to `storage`. The application keeps its state, unless
    `leave_stopped`: then nothing can change after a successful copy (for updates).
    With `key`, the password of the application's repository, the backup goes into the
    repository and adds only what changed. `known` names the backups of the application
    recorded on `storage`; what the keeping host holds besides them is added to `found`.
    """
    volumes = data_volumes(w)
    if not volumes:
        raise RuntimeError(tr("This application has no data to back up."))
    names = container_names(w)
    was_running = w.state != WorkloadState.STOPPED
    maps = {v: await _idmap(source.runner, owner) for v, (_, owner) in volumes.items()}
    passes: dict[str, dict[str, Any]] = {}
    copies = {v: VolumeCopy(volume=v, name=name) for v, (name, _) in volumes.items()}
    base = await _begin(record, storage, key)
    mirror = record.format == Format.RESTIC

    async def copy(volume: str, previous: dict[str, Any] | None) -> None:
        options: dict[str, Any] = {"idmap": maps[volume]}
        if previous is not None:
            options["previous"] = previous
            if mirror:  # the last pass: the source keeps what it sent, for the next one
                options["keep_as"] = record.id
        elif base:
            options["base"] = base
        # No mapping on the way in: the backup keeps the container's own user IDs.
        into: dict[str, Any] = {"into": record.reference(volume), "idmap": []}
        if mirror:
            into["mirror"] = True
        result = await pull(storage.node_id, volume, source.node_id, options, into)
        passes[volume] = result["manifest"]
        copies[volume].sent += int(result["bytes"])
        copies[volume].bytes = transfer.data_size(result["manifest"])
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
                await _start(source.runner, w, check=False)
                record.downtime_s = round(time.monotonic() - stopped_at, 1)
        if was_running and not leave_stopped:
            await asyncio.sleep(3)
            down = await _running(source.runner, names)
            if down:
                raise RuntimeError(
                    tr("Not running after the backup: {names}", names=", ".join(down))
                )
        if mirror:
            # The application runs again (or waits for its update): storing the snapshot
            # takes no time from it.
            # Without `known` the keeping host is not asked what else it holds.
            listed = {} if known is None else {"known": sorted({*known, record.id})}
            done = await store_call(
                storage.runner, "commit", key, workload=w.id, backup=record.id,
                volumes=sorted(volumes), **listed,
            )  # fmt: skip
            record.repo_snapshot = str(done["snapshot"])
            record.added_bytes = int(done.get("added_bytes", 0))
            if found is not None:
                found += [dict(o) for o in done.get("orphans") or [] if isinstance(o, dict)]
    except BaseException:
        try:
            await delete(record, storage.runner, key if mirror else "")
        except Exception as exc:  # the cause of the failure matters more
            log.warning("the half backup %s stays for now: %s", record.id, exc)
        raise
    record.volumes = list(copies.values())
    record.state = "complete"
    return record


async def delete(record: Backup, runner: Runner, key: str = "") -> None:
    """Remove a backup from the host that keeps it: its files, and any snapshot of it in
    the repository there (also of one that was cut off, or brought back from outside).
    """
    if key:
        try:
            await store_call(runner, "delete", key, workload=record.workload_id, backup=record.id)
            return
        except Exception:
            if record.format == Format.RESTIC:
                raise
            # Plain files only; the keeping host may not offer more (an older version).
            log.info("backup %s is removed as plain files", record.id)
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
    key: str = "",
) -> None:
    """Make the volumes of `target` (containers created or stopped) equal to the backup."""
    owners = volume_owners(target)
    for copy in record.volumes:
        volume = f"opstend-{target.id}-{copy.name}"
        if volume not in owners:
            raise RuntimeError(
                tr("The application no longer has the data volume {name}.", name=copy.name)
            )
    async with opened(record, storage, key):
        for copy in record.volumes:
            volume = f"opstend-{target.id}-{copy.name}"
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
    key: str = "",
) -> None:
    """Put the backup's data back into a deployed application and start it."""
    names = container_names(w)
    await _stop(side.runner, names)
    await _fill(record, w, side, storage, pull, key)
    await _start(side.runner, w)
    outcome = await trial.observe(w, side.runner, [], settle)
    if not outcome.ok:
        raise RuntimeError(
            outcome.error or trn("{count} check failed", "{count} checks failed", count=1)
        )


def rehearsal(
    record: Backup, snapshot: Workload, host_id: str, way_out: NetworkPolicy | None = None
) -> Workload:
    """The sealed sandbox in which `snapshot` runs on the backup's data. `way_out` is the
    network policy of the application in operation (see `trial.seal`).
    """
    copy = snapshot.model_copy(deep=True)
    copy.id = f"vfy-{record.id}"
    copy.name = f"{snapshot.name} (restore test)"
    copy.state = WorkloadState.DRAFT
    copy.host_id = host_id
    return trial.seal(copy, way_out)


def caches(w: Workload) -> list[str]:
    """The adapter's names of the volumes backups leave out: downloads and other content
    the software can make again.
    """
    return [v.name for s in w.services for v in s.volumes if not v.backup]


async def copy_caches(copy: Workload, production: Workload, side: Side, pull: Pull) -> list[str]:
    """Give a sandbox on the application's host a copy of the application's caches, so
    that it does not download again what the application has (models of many gigabytes).
    A cache the application does not have (any more) stays empty. Returns the names copied.

    The copy is the sandbox's own: what it writes there never reaches the application,
    and it is removed with the sandbox. It needs the cache's size once more on the host
    while the sandbox runs; the copy stops before the file system gets fuller than
    `transfer.KEEP_FREE_BYTES` or `KEEP_FREE_SHARE` allow, so the applications on the
    host keep their room.
    """
    theirs, ours = volume_owners(production), volume_owners(copy)
    done = []
    for name in caches(copy):
        source, target = f"opstend-{production.id}-{name}", f"opstend-{copy.id}-{name}"
        if source not in theirs or target not in ours:
            continue
        if (await side.runner.run(["podman", "volume", "exists", source], check=False)).code:
            continue
        try:
            source_map = await _idmap(side.runner, theirs[source])
        except Exception as exc:  # its container is gone: then the sandbox downloads
            log.info("cache %s is not copied: %s", source, exc)
            continue
        try:
            await pull(
                side.node_id,
                source,
                side.node_id,
                {"idmap": source_map},
                {"into": target, "idmap": await _idmap(side.runner, ours[target]),
                 "keep_free": True},
            )  # fmt: skip
        except Exception as exc:
            raise RuntimeError(
                tr(
                    "The volume {name}, which holds downloads, could not be copied for the "
                    "test: {error}",
                    name=name,
                    error=str(exc)[:300],
                )
            ) from exc
        done.append(name)
    return done


async def try_out(
    copy: Workload,
    side: Side,
    vault: Vault,
    pull: Pull,
    *,
    record: Backup | None = None,
    storage: Side | None = None,
    production: Workload | None = None,
    seen_by: first_start.Watch | None = None,
    say: first_start.Say | None = None,
    settle: float = trial.SETTLE_SECONDS,
    key: str = "",
) -> trial.Outcome:
    """Start the sealed sandbox `copy` on the application's host and run its checks;
    removes everything of it afterwards (containers, outbound proxy, networks, secrets,
    volumes), also when cancelled.

    Its data comes from `record`, a backup, if given. Its caches are copied from
    `production`, the application as it runs (`copy_caches`). A first start that takes
    long is waited for first (`seen_by`, see `first_start.follow`); `say` tells how far.
    """
    # In a thread: a secret may be in OpenBao, across the network.
    hidden = [await asyncio.to_thread(vault.reveal, s) for s in set(copy.secrets.values())]
    try:
        try:
            plan = podman_plan(copy, "127.0.0.1", [], start=False)
            await manager.execute(plan, side.runner, vault)
            if record is not None and storage is not None:
                await _fill(record, copy, side, storage, pull, key)
            if production is not None:
                await copy_caches(copy, production, side, pull)
            await _start(side.runner, copy)
            if seen_by is not None:
                await first_start.follow(copy, side.runner, seen_by, say)
        except Exception as exc:
            return await trial.failed(copy, side.runner, hidden, str(exc))
        return await trial.observe(copy, side.runner, hidden, settle)
    finally:
        await trial.discard(copy, side.runner)


async def rehearse(
    record: Backup,
    snapshot: Workload,
    side: Side,
    storage: Side,
    pull: Pull,
    vault: Vault,
    settle: float = trial.SETTLE_SECONDS,
    *,
    production: Workload | None = None,
    seen_by: first_start.Watch | None = None,
    say: first_start.Say | None = None,
    way_out: NetworkPolicy | None = None,
    key: str = "",
) -> trial.Outcome:
    """Start `snapshot` from the backup in a sealed sandbox and run its checks.

    With the snapshot from the backup this is the restore test. With newer images it
    shows whether an update works with the real data, without touching the application.
    The sandbox reaches no network, or with `production` (the application in operation)
    exactly what that application may reach, never the local network; it gets a copy of
    the application's caches. `way_out` replaces the application's network policy for
    the copy: an adapter update tries the new definition with the way out it describes.
    """
    if way_out is None and production is not None:
        way_out = production.network
    copy = rehearsal(record, snapshot, side.host_id, way_out)
    return await try_out(
        copy, side, vault, pull, record=record, storage=storage, production=production,
        seen_by=seen_by, say=say, settle=settle, key=key,
    )  # fmt: skip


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
