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
import re
import secrets
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Any

import httpx
from pydantic import Field

from opstend import i18n
from opstend.adapters.runner import Result, Runner
from opstend.builder import trial
from opstend.core import inflight
from opstend.core.jobs import only_node
from opstend.core.models import Localized, Stored, utcnow
from opstend.core.store import Store
from opstend.i18n import tr, trn
from opstend.memory_guard import throwaway
from opstend.proxmox import lxc_seal
from opstend.secrets import Vault
from opstend.workloads import copying, first_start, manager, offsite, transfer
from opstend.workloads.backends import RUNTIMES, Can, Unknown, backend_for, lacks, publishes_on_host
from opstend.workloads.models import Egress, NetworkPolicy, Workload, WorkloadState
from opstend.workloads.move import Pull, Side, _running
from opstend.workloads.plan import (
    OPSTEND,
    Command,
    read_only_stopped,
    volume_owners,
    volume_ref,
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
# Measures a volume and the room beside another, as root (`transfer.cli_room`).
ROOM = "volume-room"
ROOM_TIMEOUT = 900
ROOM_AGAIN_S = 5  # before room that looks too small is measured again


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
    # Volumes with downloads (left out of backups) that could not be staged for the test,
    # by the adapter's names. The application was not started then: `ok` says only that
    # the backup's data came back complete, and `detail` says what was left out and why.
    not_staged: list[str] = Field(default_factory=list)

    @property
    def started(self) -> bool:
        return not self.not_staged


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
    # Taken of data a cut-off job had left half written: never counted as a good one.
    partial: bool = False
    # It did not fit where it was to be kept: nothing was stopped or copied.
    no_room: bool = Field(default=False, exclude_if=lambda value: not value)
    # The room there looked tight when it was made.
    room_note: str = Field(default="", exclude_if=lambda value: not value)

    @property
    def good(self) -> bool:
        """Whether OpsTend may choose it, or count it as the data being saved."""
        return self.state == "complete" and not self.partial

    @property
    def bytes(self) -> int:
        return sum(v.bytes for v in self.volumes)

    def reference(self, volume: str) -> str:
        return f"backup:{self.workload_id}/{self.id}/{volume}"

    def snapshot(self) -> Workload:
        return Workload.model_validate(self.workload)


def data_size(manifest: dict[str, Any]) -> int:
    """How many bytes the files of a copied volume hold, from the manifest of its copy."""
    return transfer.data_size(manifest)


# The backups of the Directory OpsTend runs: records like an application's, with no
# application behind them (`opstend.directory_backup`).
DIRECTORY_DATA, DIRECTORY_FULL = "directory-realm", "directory-realm-full"


def key_id(workload_id: str) -> str:
    """The secret that holds the password of an application's backup repositories."""
    return f"backups:{workload_id}"


def new_key() -> str:
    return secrets.token_urlsafe(32)


# What the keeping host says when it cannot start a fresh repository (backup_store).
_NO_FRESH_START = re.compile(r"damaged-(again|no-room)\b")


_ASIDE_GONE = re.compile(r"data-gone-aside: ")


_SAID_AGAIN = "the repository of these backups is damaged again"  # backup_store._set_aside


class DiskSuspect(RuntimeError):
    """The keeping host refused a fresh repository: the last damage was so recent."""


async def store_call(
    runner: Runner, op: str, key: str, *, waits: bool = False, **fields: Any
) -> dict[str, Any]:
    """One operation of `backup_store` on the keeping host. The password goes on
    standard input, never on a command line. With `waits`, a host that is away for a
    moment is asked again (`copying`), but only while nothing was sent: an operation that
    may have begun is not run twice.
    """
    body = json.dumps({"op": op, "password": key, **fields}) + "\n"

    async def once() -> Result:
        try:
            return await runner.run(
                [OPSTEND, STORE], input_data=body.encode(), check=False, timeout=STORE_TIMEOUT
            )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise copying.BrokenOff(str(exc) or type(exc).__name__) from exc
        except httpx.TransportError as exc:
            log.warning("lost the keeping host during %s: %s", op, exc)
            raise copying.Interrupted(
                tr("The connection to the host that keeps the backups broke off.")
            ) from exc

    result = await (copying.persist(once, _keeper_away) if waits else once())
    lines = (result.stdout or "").strip().splitlines()
    if result.code != 0 or not lines:
        reason = (result.stderr or result.stdout).strip()[-500:] or "–"
        if refused := _NO_FRESH_START.search(result.stderr or ""):
            found = (result.stderr or "")[refused.end() :].strip(": \n")[-400:]
            if refused[1] == "again":
                why = tr(
                    "The backup failed: the repository of these backups on the keeping host is "
                    "damaged again, so soon after the last time that the disk of that machine is "
                    "probably failing. Nothing was moved or removed. Check that disk; once you "
                    "have, say so with the application's backups, and a fresh repository is "
                    "started. Or remove the machine from the backups (add another one, or a "
                    "storage location outside the fleet, which is not affected)."
                )
                # The store's own refusal only says what the sentence above says.
                if found and not found.startswith(_SAID_AGAIN):
                    why = i18n.joined([why, tr("What was found: {reason}", reason=found)], " ")
                raise DiskSuspect(why)
            raise RuntimeError(
                tr(
                    "The backup failed: the repository of these backups on the keeping host is "
                    "damaged, and there is not enough room to start a fresh one beside it. Nothing "
                    "was moved or removed. Make room on that machine and run the backup again. "
                    "What was found: {reason}",
                    reason=found,
                )
            )
        said = result.stderr or ""
        # The keeping host says so itself; one of an earlier version only shows restic's words.
        if op == "open" and (aside := _ASIDE_GONE.search(said)):
            raise RuntimeError(
                tr(
                    "This backup is in a damaged repository that was kept aside on the keeping host, and it cannot be read back whole. Restore another backup, or bring one back from storage outside the fleet. restic said: {reason}",
                    reason=said[aside.end() :].strip()[:600],
                )
            )
        if op == "open" and ("data-gone: " in said or offsite.DATA_GONE.search(said)):
            reason = said.split("data-gone: ", 1)[-1].strip()[-500:]
            raise RuntimeError(
                tr(
                    "The backup repository on the keeping host is damaged: this backup cannot "
                    "be read back whole. Restore another backup, or bring one back from "
                    "storage outside the fleet. restic said: {reason}",
                    reason=reason,
                )
            )
        raise RuntimeError(
            tr("The backups on the keeping host could not be used: {reason}", reason=reason)
        )
    return dict(json.loads(lines[-1]))


def kept_by(request: bytes | None) -> str:
    """Which backup a request of `store_call` is about, as `copying.UnderWay` names it:
    "backup:<application>/<backup>/", or "" when it is about none."""
    try:
        found = json.loads(request or b"{}")
        workload, backup = str(found["workload"]), str(found["backup"])
        transfer.backup_directory(workload, backup)
    except (ValueError, KeyError, TypeError):
        return ""
    return f"backup:{workload}/{backup}/"


def _keeper_away(minutes: int) -> str:
    return trn(
        "The host that keeps the backups did not answer for {minutes} minute.",
        "The host that keeps the backups did not answer for {minutes} minutes.",
        minutes=minutes,
        by="minutes",
    )


@contextlib.asynccontextmanager
async def opened(record: Backup, storage: Side, key: str) -> AsyncIterator[None]:
    """While inside, the backup can be read as plain files on its keeping host. A backup
    in the repository that is not the newest is unpacked for that time.
    """
    if record.format != Format.RESTIC:
        yield
        return
    await store_call(
        storage.runner, "open", key, waits=True, workload=record.workload_id, backup=record.id
    )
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
    volumes = volumes if volumes is not None else (w.kept_volumes or None)
    named = {f"opstend-{w.id}-{v.name}": v.name for s in w.services for v in s.volumes}
    gone = []
    for full in volumes if volumes is not None else sorted(named):
        if not await backend_for(w).volume_exists(runner, full):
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


async def _stop(runner: Runner, w: Workload, names: list[str], grace: int = 30) -> None:
    # Entry points first, so nothing new arrives while the services stop.
    order = list(reversed(names))
    backend: Any = backend_for(w)
    down: set[str] | None = None
    if together := getattr(backend, "stop_together", None):
        down = await together(runner, order, grace=grace, timeout=(grace + 60) * len(order))
    else:
        for name in order:
            await backend.stop(runner, [name], grace=grace, timeout=grace + 60)
    if down is not None:
        running = not set(names) <= down  # what is not known to be off counts as running
    else:
        running = await _still_running(runner, w, names)
    if running:
        raise RuntimeError(tr("The application did not stop."))


async def _still_running(runner: Runner, w: Workload, names: list[str]) -> bool:
    """Whether any of them still runs. Unknown counts as running: copying volumes an
    application still writes would give a broken backup."""
    try:
        running = await _running(runner, names, strict=True, backend=backend_for(w))
        return len(running) < len(names)
    except Unknown:
        return True


async def _start(runner: Runner, w: Workload, check: bool = True) -> None:
    backend = backend_for(w)
    await backend.start_all(runner, backend.units(w), w.network_name, check)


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
            storage.runner, "begin", key, waits=True, workload=record.workload_id, backup=record.id
        )
    except copying.Interrupted:
        raise  # a full copy would not reach it either
    except Exception as exc:
        log.warning("backup %s is a full copy: %s", record.id, exc)
        return ""
    record.format = Format.RESTIC
    return str(begun.get("base") or "")


class NotUp(RuntimeError):
    """The application did not come up again after it was stopped for a backup."""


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
    backend = backend_for(w)
    at_once = read_only_stopped(backend)
    refs = {v: volume_ref(backend, w, v, owner) for v, (_, owner) in volumes.items()}
    names = backend.units(w)
    was_running = w.state != WorkloadState.STOPPED
    maps = {v: await backend.id_map(source.runner, owner) for v, (_, owner) in volumes.items()}
    passes: dict[str, dict[str, Any]] = {}
    copies = {v: VolumeCopy(volume=v, name=name) for v, (name, _) in volumes.items()}
    with copying.patiently():  # nothing is stopped yet
        base = await _begin(record, storage, key)
    mirror = record.format == Format.RESTIC

    async def copy(volume: str, previous: dict[str, Any] | None) -> None:
        options: dict[str, Any] = {"idmap": maps[volume]}
        if at_once:
            options["sent_as"] = volume
        if previous is not None:
            options["previous"] = previous
        elif base:
            options["base"] = base
        if mirror and (previous is not None or at_once):
            options["keep_as"] = record.id  # the last pass: kept for the next backup
        # No mapping on the way in: the backup keeps the container's own user IDs.
        into: dict[str, Any] = {"into": record.reference(volume), "idmap": []}
        if mirror:
            into["mirror"] = True
        result = await pull(storage.node_id, refs[volume], source.node_id, options, into)
        passes[volume] = result["manifest"]
        copies[volume].sent += int(result["bytes"])
        copies[volume].bytes = transfer.data_size(result["manifest"])
        copies[volume].files = len(result["manifest"].get("files", {}))

    copied = False  # all of it, with the application stopped
    try:
        with copying.patiently():
            for volume in [] if at_once else volumes:
                await copy(volume, None)
        stopped_at = time.monotonic()
        try:
            if was_running:
                await _stop(source.runner, w, names)
            with copying.stopped():
                for volume in volumes:
                    await copy(volume, passes.get(volume))
            copied = True
        finally:
            if was_running and not (copied and leave_stopped):
                await inflight.to_the_end(_start(source.runner, w, check=False))
                record.downtime_s = round(time.monotonic() - stopped_at, 1)
        if mirror:
            # The application runs again (or waits for its update): storing the snapshot
            # takes no time from it.
            # Without `known` the keeping host is not asked what else it holds.
            listed = {} if known is None else {"known": sorted({*known, record.id})}
            done = await store_call(
                storage.runner, "commit", key, waits=True, workload=w.id, backup=record.id,
                volumes=sorted(volumes), **listed,
            )  # fmt: skip
            record.repo_snapshot = str(done["snapshot"])
            record.added_bytes = int(done.get("added_bytes", 0))
            if found is not None:
                found += [dict(o) for o in done.get("orphans") or [] if isinstance(o, dict)]
                if done.get("set_aside"):
                    found.append({"set_aside": dict(done["set_aside"])})
    except BaseException as failed:
        if was_running and leave_stopped and copied:
            # It waited for a change that will not happen now.
            await inflight.to_the_end(_start(source.runner, w, check=False))
        try:
            await inflight.to_the_end(delete(record, storage.runner, key if mirror else ""))
        except Exception as exc:  # the cause of the failure matters more
            log.warning("the half backup %s stays for now: %s", record.id, exc)
        down_before = w.state == WorkloadState.FAILED
        waits = leave_stopped and copied  # it was not to run yet
        if was_running and not waits and not down_before and isinstance(failed, Exception):
            try:  # the start above says nothing: look whether it runs
                down = await _running(source.runner, names, backend=backend)
            except Exception as exc:  # the failure of the copy says what is wrong
                down = []
                log.warning("whether %s runs again is not known: %s", w.id, exc)
            if down:
                raise NotUp(
                    tr(
                        "The backup failed and {name} is not running now ({names}). Start it "
                        "on its page; its log says why if it does not come up. The backup "
                        "failed because: {reason}",
                        name=w.name,
                        names=", ".join(down),
                        reason=i18n.said(failed, 600),
                    )
                ) from failed
        raise
    record.volumes = list(copies.values())
    record.state = "complete"
    # The backup is stored whatever comes of the start. One that had failed before is
    # not asked to run for its copy.
    if was_running and not leave_stopped and w.state != WorkloadState.FAILED:
        if down := await _not_up(source.runner, names, backend):
            raise NotUp(
                tr(
                    "The backup is complete and can be restored, but {name} did not come up "
                    "again afterwards ({names}). OpsTend keeps watching it; its log says "
                    "why if it stays down.",
                    name=w.name,
                    names=", ".join(down),
                )
            )
    return record


async def _not_up(runner: Runner, names: list[str], backend: Any) -> list[str]:
    """Waits until the containers stay up: seen running three times in a row, in the
    same run of each. Returns those that did not within 30 seconds, else none."""
    before: list[tuple[int, str]] = []
    in_a_row, failing = 0, list(names)
    for _ in range(10):
        await asyncio.sleep(3)
        found = await backend.states(runner, names, timeout=120)
        down = [n for n in names if not (n in found and found[n].running)]
        now = [] if down else [(found[n].restarts, found[n].started) for n in names]
        moved = [n for n, a, b in zip(names, before, now, strict=False) if a != b]
        before = now
        in_a_row = 0 if down else 1 if moved else in_a_row + 1
        failing = down or moved or failing
        if in_a_row == 3:
            return []
    return failing


def stood_said(record: Backup) -> str:
    """How long the application stood for its backup, "" where it was not stopped for it."""
    if not record.downtime_s:
        return ""
    return trn(
        "It stood for {count} second for the backup.",
        "It stood for {count} seconds for the backup.",
        count=max(1, round(record.downtime_s)),
    )


async def delete(
    record: Backup, runner: Runner, key: str = "", *, rule: bool = False
) -> dict[str, Any]:
    """Remove a backup from the host that keeps it: its files, and any snapshot of it in
    the repository there (also of one that was cut off, or brought back from outside).
    With `rule` (no person asked) a damaged repository keeps it: the answer says `held`.
    """
    if key:
        try:
            return await store_call(
                runner,
                "delete",
                key,
                workload=record.workload_id,
                backup=record.id,
                **({"rule": True} if rule else {}),
            )
        except Exception:
            if record.format == Format.RESTIC:
                raise
            # Plain files only; the keeping host may not offer more (an older version).
            log.info("backup %s is removed as plain files", record.id)
    request = json.dumps({"workload": record.workload_id, "backup": record.id})
    await runner.run(
        [OPSTEND, "backup-delete"], input_data=(request + "\n").encode(), check=False, timeout=900
    )
    return {}


async def _fill(
    record: Backup,
    target: Workload,
    side: Side,
    storage: Side,
    pull: Pull,
    key: str = "",
) -> list[dict[str, Any]]:
    """Make the volumes of `target` (containers created or stopped) equal to the backup.
    Returns what each volume received: {"volume" (the adapter's name), "files", "bytes"}.
    """
    owners = volume_owners(target)
    for copy in record.volumes:
        volume = f"opstend-{target.id}-{copy.name}"
        if volume not in owners:
            raise RuntimeError(
                tr("The application no longer has the data volume {name}.", name=copy.name)
            )
    restored = []
    async with opened(record, storage, key):
        for copy in record.volumes:
            volume = f"opstend-{target.id}-{copy.name}"
            backend = backend_for(target)
            done = await pull(
                side.node_id,
                record.reference(copy.volume),
                storage.node_id,
                {"idmap": []},
                {
                    "into": volume_ref(backend, target, volume, owners[volume]),
                    "idmap": await backend.id_map(side.runner, owners[volume]),
                },
            )
            restored.append(
                {
                    "volume": copy.name,
                    "files": int(done.get("files") or 0),
                    "bytes": int(done.get("bytes") or 0),
                }
            )
    return restored


async def restore(
    record: Backup,
    w: Workload,
    side: Side,
    storage: Side,
    pull: Pull,
    settle: float = trial.SETTLE_SECONDS,
    key: str = "",
    before_start: Callable[[], Awaitable[None]] | None = None,
    check: bool = True,
) -> None:
    """Put the backup's data back into a deployed application and start it.
    `before_start`: what is to be done once the data is there. Without `check` it is not
    asked to run: the way back to a state in which it did not."""
    names = backend_for(w).units(w)
    await _stop(side.runner, w, names)
    await _fill(record, w, side, storage, pull, key)
    if before_start is not None:
        await before_start()
    await _start(side.runner, w, check=check)
    if not publishes_on_host(w):  # removing the old guest took its forwarders along
        await manager.forward_ports(w, side.runner, w.bind(side.address))
    if not check:
        return
    outcome = await trial.observe(w, side.runner, [], settle)
    if not outcome.ok:
        raise RuntimeError(
            outcome.error or trn("{count} check failed", "{count} checks failed", count=1)
        )


def no_sandbox(w: Workload) -> str:
    """Why `w` cannot be tried on a copy of its data, "" where it can. With a runtime this
    version does not have nothing counts as tried or tested."""
    if (not w.runtime or w.runtime in RUNTIMES) and not lacks(w.runtime, Can.TRY_ON_COPY):
        return ""
    return tr("A trial on a copy is not possible for this kind of application yet.")


def sealed_copy(w: Workload) -> bool:
    """Whether a copy of `w` is one without a network card and without any way out."""
    return lacks(w.runtime, Can.TRY_ONLINE)


def unproven_goes_on(w: Workload) -> str:
    """What a person has to know before saying yes, "" where it does not apply: the copy
    of `w` has no way out, so for an application that uses one a failure there is no
    verdict (`_no_verdict`) and the change goes on."""
    if not sealed_copy(w) or w.network.egress == Egress.NONE:
        return ""
    return tr("An application that uses the internet is also changed if it does not pass there")


def yes_needed(w: Workload) -> str:
    """Why a change of `w` waits for a person although it is tried on a copy first, ""
    where it does not. The sealed sandbox of Proxmox containers has no way out and is not
    possible everywhere (an older release on the server, too little room): a change of
    them goes on without a trial then, so a person says yes to that when it is asked for."""
    if not sealed_copy(w):
        return ""
    return tr(
        "Applications in Proxmox containers are tried on a copy that cannot reach the "
        "internet. Where that is not possible, they are changed without a trial."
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


def size_text(size: int) -> str:
    """A size as people read it, in decimal units like the rest of OpsTend."""
    if size >= 100_000_000:
        return f"{size / 1e9:.1f} GB"
    return f"{size / 1e6:.1f} MB"


async def room(runner: Runner, source: str, target: str) -> dict[str, Any] | None:
    """How much the volume `source` holds and how much room the volume `target` has
    (`transfer.room`, as root), or None when that could not be measured: then the copy
    still keeps the reserve, file by file."""
    body = json.dumps({"source": source, "target": target}) + "\n"
    result = await runner.run(
        [OPSTEND, ROOM], input_data=body.encode(), check=False, timeout=ROOM_TIMEOUT
    )
    lines = (result.stdout or "").strip().splitlines()
    try:
        found = json.loads(lines[-1]) if result.code == 0 and lines else None
        if not found:
            return None
        sizes = {k: int(found[k]) for k in ("bytes", "free", "keep")}
        # Where it was measured, and what the file system says is free at all.
        return sizes | {k: found[k] for k in ("mount", "unused", "total") if k in found}
    except (ValueError, KeyError, TypeError):
        pass
    log.info("the room for %s was not measured: %s", target, (result.stderr or "")[-200:])
    return None


def _short(found: dict[str, Any]) -> bool:
    """Whether the measured copy would leave less free than must stay free."""
    return bool(found["free"] - found["bytes"] < found["keep"])


@dataclass
class Staging:
    """What a sandbox got of the application's downloads (`copy_caches`)."""

    copied: list[str] = field(default_factory=list)  # the adapter's names
    left: list[dict[str, Any]] = field(default_factory=list)  # {"volume", "bytes", "reason"}


async def copy_caches(copy: Workload, production: Workload, side: Side, pull: Pull) -> Staging:
    """Give a sandbox on the application's host a copy of the application's caches, so
    that it does not download again what the application has (models of many gigabytes).
    A cache the application does not have (any more) stays empty.

    The copy is the sandbox's own: what it writes there never reaches the application,
    and it is removed with the sandbox. It needs the cache's size once more on the host
    while the sandbox runs. A cache is measured first: one that would leave less free
    than `transfer.KEEP_FREE_BYTES` or `KEEP_FREE_SHARE` allow is not copied at all, so
    the applications on the host keep their room; the copy itself stops before that too.
    A cache that is not copied, and why, is in `Staging.left`; the caller decides
    whether the sandbox may start without it (it would download it again).
    """
    theirs, ours = volume_owners(production), volume_owners(copy)
    backend = backend_for(copy)
    staging = Staging()
    # A cache the software's trial mode does not need stays empty (`VolumeSpec.trial`).
    empty = {v.name for s in copy.services for v in s.volumes if v.trial == "empty"}
    for name in caches(copy):
        if name in empty:
            continue
        source, target = f"opstend-{production.id}-{name}", f"opstend-{copy.id}-{name}"
        if source not in theirs or target not in ours:
            continue
        if not await backend.volume_exists(side.runner, source):
            continue
        if read_only_stopped(backend):  # not readable while the application runs
            staging.left.append(
                {
                    "volume": name,
                    "bytes": None,
                    "reason": tr("What a Proxmox container holds cannot be copied while it runs."),
                }
            )
            continue
        try:
            source_map = await backend.id_map(side.runner, theirs[source])
        except Exception as exc:  # its container is gone: then the sandbox downloads
            log.info("cache %s is not copied: %s", source, exc)
            continue
        found = await room(side.runner, source, target)
        if found is not None and _short(found):
            # A disk can be full for a moment only: a program that sets aside more
            # than there is takes all of it until it gives up. So ask a second time.
            first = found
            log.info("little room for cache %s, measured again: %s", source, first)
            await asyncio.sleep(ROOM_AGAIN_S)
            found = await room(side.runner, source, target) or first
        if found is not None and _short(found):
            staging.left.append(
                {
                    "volume": name,
                    "bytes": found["bytes"],
                    "reason": i18n.joined(
                        [
                            tr(
                                "A copy needs {size}; the host has {free} free and keeps {keep} "
                                "of that for its applications.",
                                size=size_text(found["bytes"]),
                                free=size_text(found["free"]),
                                keep=size_text(found["keep"]),
                            ),
                            tr(
                                "Measured at {time} UTC on {where}; a few seconds before, "
                                "{free} were free.",
                                time=time.strftime("%H:%M:%S", time.gmtime()),
                                where=str(found.get("mount") or target),
                                free=size_text(first["free"]),
                            ),
                        ],
                        " ",
                    ),
                }
            )
            log.info(
                "cache %s is not copied: first %s, then %s",
                source,
                first,
                found,
            )
            continue
        try:
            await pull(
                side.node_id,
                source,
                side.node_id,
                {"idmap": source_map},
                {"into": target, "idmap": await backend.id_map(side.runner, ours[target]),
                 "keep_free": True},
            )  # fmt: skip
        except Exception as exc:
            staging.left.append(
                {
                    "volume": name,
                    "bytes": found["bytes"] if found else None,
                    "reason": tr("The copy failed: {error}", error=i18n.said(exc, 300)),
                }
            )
            log.info("cache %s is not copied: %s", source, exc)
            continue
        staging.copied.append(name)
    return staging


def not_staged(left: list[dict[str, Any]]) -> str:
    """Why a sandbox cannot be tried without the downloads it did not get (`Staging.left`)."""
    first = left[0]
    return tr(
        "The volume {name}, which holds downloads, could not be copied for the test: {error}",
        name=first["volume"],
        error=first["reason"],
    )


def partly(outcome: trial.Outcome) -> str:
    """What a restore test verified and what it left out, when it could not start the
    application because its downloads could not be staged."""
    left = outcome.not_staged
    return tr(
        "The data came back complete: {restored}. The application was not started, because "
        "its downloads could not be staged for the test: {volumes}. {reason}",
        restored=", ".join(
            f"{v['volume']} ({size_text(v['bytes'])})" for v in outcome.restored
        ) or "–",
        volumes=", ".join(
            f"{v['volume']} ({size_text(v['bytes'])})" if v.get("bytes") is not None
            else str(v["volume"])
            for v in left
        ),
        reason=left[0]["reason"],
    )  # fmt: skip


_LOST_SECRET = re.compile(r'no secret with name or id "opstend[\w.-]*"')


def secrets_were_lost(error: str) -> bool:
    """Whether Podman says that a secret OpsTend stored is gone; the words alone, in
    something the application wrote, do not count."""
    return _LOST_SECRET.search(error) is not None


class SecretsLost(RuntimeError):
    """A trial copy's secrets are gone and could not be stored again."""


def secrets_lost(store: Store) -> str:
    if only_node(store):
        return tr(
            "The trial copy's secrets were gone before it started. "
            "Nothing was changed; try the whole job again."
        )
    return tr(
        "The trial copy's secrets were lost when another node took over the job. "
        "Nothing was changed; try the whole job again."
    )


async def keep_secrets(plan: list[Command], runner: Runner, vault: Vault) -> None:
    """Before the copy starts: every secret its plan stored is still on the host. Podman
    reads them at each start, and a copy a new leader tidied away (after a change of
    leader, see `Jobs.adopt`) has none. A missing one is stored again from the vault;
    when that cannot be done the try fails with a sentence that says what happened.
    """
    backend = backend_for()
    gone = []
    for cmd in plan:
        if cmd.creates and not await backend.secret_exists(runner, cmd.creates):
            gone.append(cmd)
    if not gone:
        return
    log.warning("secrets of a trial copy were gone; storing them again")
    try:
        await backend.execute(gone, runner, vault)
    except Exception as exc:
        raise SecretsLost("the trial copy's secrets are gone") from exc


async def throwaway_side(
    copy: Workload, side: Side, say: first_start.Say | None
) -> tuple[Side, str]:
    """`side` with the containers of the copy inside OpsTend's shared ceiling. A copy that
    needs more than half of it runs outside, as it always did; then what to say where the
    machine has too little free for it, else ""."""
    need = sum(s.memory_mb for s in copy.services)
    ceiling = throwaway.ceiling_of(side.runner)
    if not ceiling or need <= ceiling // 2:
        return replace(side, runner=throwaway.grouped(side.runner, need)), ""
    from opstend.memory_guard import restart  # it knows the backups

    free, _ = await restart.measure(side.runner)
    if free is None or free >= need:
        return side, ""
    note = tr(
        "The copy may use up to {need} GB of memory and {free} GB are free on this machine.",
        need=i18n.tenths(round(need / 1024, 1)),
        free=i18n.tenths(round(free / 1024, 1)),
    )
    if say is not None:
        await say(note, None)
    return side, note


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
    partial: bool = False,
    inspect: trial.Inspect | None = None,
) -> trial.Outcome:
    """Start the sealed sandbox `copy` on the application's host and run its checks;
    removes everything of it afterwards (containers, outbound proxy, networks, secrets,
    volumes), also when cancelled.

    Its data comes from `record`, a backup, if given. Its caches are copied from
    `production`, the application as it runs (`copy_caches`). A first start that takes
    long is waited for first (`seen_by`, see `first_start.follow`); `say` tells how far.

    A cache that could not be copied fails the try, since the sandbox would download it
    again onto the host. With `partial` the data is restored all the same and the
    application not started: the outcome is ok, says what was restored and lists what was
    left out (`Outcome.not_staged`); the caller decides what that means (a restore test
    of the data only; an update refused, or approved by a person without its trial). The application in operation is
    never given to the sandbox, not even to read.
    """
    # Proxmox containers: no network card and no way out (`proxmox.lxc_seal`), so what
    # fails there may only have failed for that, or for a server that cannot hold a copy.
    sealed = sealed_copy(copy)
    stage = "make"  # then "start" and "run": what a failure says depends on it
    if gap := no_sandbox(copy):
        raise RuntimeError(gap)
    # In a thread: a secret may be in OpenBao, across the network.
    hidden = [await asyncio.to_thread(vault.reveal, s) for s in set(copy.secrets.values())]
    side, short = await throwaway_side(copy, side, say)
    try:
        restored: list[dict[str, Any]] = []
        staging = Staging()
        emptied: list[str] = []
        try:
            backend = backend_for(copy)
            if sealed:
                plan = backend.sealed_plan(  # type: ignore[attr-defined]
                    copy, production.id if production else "", record.bytes if record else 0
                )
            else:
                plan = backend.create_plan(copy, "127.0.0.1", [], start=False, dns=side.dns)
            try:
                await backend.execute(plan, side.runner, vault)
            except RuntimeError as exc:
                if not secrets_were_lost(str(exc)):
                    raise
                log.warning("a secret of a trial copy was gone while it was made")
                await backend.execute(plan, side.runner, vault)
            await keep_secrets(plan, side.runner, vault)
            if record is not None and storage is not None:
                with copying.patiently():  # the application runs on meanwhile
                    restored = await _fill(record, copy, side, storage, pull, key)
            if production is not None:
                staging = await copy_caches(copy, production, side, pull)
            if sealed and staging.left:
                # They cannot be read while the application runs, and a copy without a way
                # out downloads nothing into them: they start empty.
                emptied, staging.left = [str(v["volume"]) for v in staging.left], []
            if staging.left and not partial:
                raise RuntimeError(not_staged(staging.left))
            if staging.left:
                return trial.Outcome(
                    ok=True, restored=restored, staged=staging.copied, not_staged=staging.left
                )
            await keep_secrets(plan, side.runner, vault)  # the copy may have waited long
            stage = "start"
            await _start(side.runner, copy)
            stage = "run"
            if seen_by is not None:
                await first_start.follow(copy, side.runner, seen_by, say)
        except Exception as exc:
            lost = isinstance(exc, SecretsLost) or secrets_were_lost(str(exc))
            said = secrets_lost(vault.store) if lost else i18n.said(exc)
            outcome = await trial.failed(copy, side.runner, hidden, said)
            outcome.interrupted = isinstance(exc, copying.Interrupted)
            if sealed and (stage == "make" or lxc_seal.NOT_SHOWN in str(exc)):
                outcome.impossible = tr("No sealed copy could be made: {error}", error=said)
                outcome.unmade = True
            elif sealed and stage == "run":
                # A container that does not start at all is not short of the internet.
                _no_verdict(copy, outcome, emptied)
            return outcome
        outcome = await trial.observe(copy, side.runner, hidden, settle)
        outcome.restored, outcome.staged = restored, staging.copied
        outcome.emptied = emptied
        if sealed and not outcome.ok:
            _no_verdict(copy, outcome, emptied)
        if short and not outcome.ok:
            outcome.error = f"{outcome.error} {short}".strip() if outcome.error else short
        if inspect is not None and outcome.ok:
            # While it still runs, before everything of it is removed (probes of a review).
            outcome.inspected = await inspect(copy, side.runner)
        return outcome
    finally:
        await trial.discard(copy, side.runner)


def _no_verdict(copy: Workload, outcome: trial.Outcome, emptied: list[str]) -> None:
    """A sealed copy that did not pass without what the application has, the way out or
    its downloads: that says nothing about the application."""
    reason = outcome.error or tr("the copy did not start")
    if copy.network.egress != Egress.NONE:
        outcome.offline = reason
        outcome.impossible = tr(
            "It was tried without a way to the internet and did not pass: {reason}. With "
            "the internet it may well work.",
            reason=reason,
        )
    elif emptied:
        outcome.impossible = tr(
            "It was tried with empty volumes for downloads ({volumes}) and did not pass: "
            "{reason}. With them it may well work.",
            volumes=", ".join(emptied),
            reason=reason,
        )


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
    partial: bool = False,
    inspect: trial.Inspect | None = None,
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
        seen_by=seen_by, say=say, settle=settle, key=key, partial=partial, inspect=inspect,
    )  # fmt: skip


def good_record(doc: dict[str, Any]) -> bool:
    """`Backup.good` of a record as the store holds it."""
    return doc.get("state") == "complete" and not doc.get("partial")


def expired(records: list[Backup], keep_scheduled: int) -> list[Backup]:
    """Backups beyond what is kept. Failed ones go once a newer complete one exists."""
    out: list[Backup] = []
    newest = sorted(records, key=lambda b: b.created_at, reverse=True)
    # Copies of half written data push no good one out; only the newest of them stays.
    out += [b for b in newest if b.partial and b.state == "complete"][1:]
    newest = [b for b in newest if not (b.partial and b.state == "complete")]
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
