"""Carry out backup jobs on real hosts: choose where, record, keep, test, restore."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import json
import logging
import math
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from opstend import i18n, secrets_carry
from opstend.builder import causes
from opstend.builder import trial as trials
from opstend.core import inflight
from opstend.core.host_names import name_of
from opstend.core.jobs import NOTE, SKIP, Job, Untouched, unfinished
from opstend.core.models import Health, Host, Node, NodeState, Platform, Service, utcnow
from opstend.core.policy import Autonomy, Category, stored
from opstend.core.store import Store
from opstend.disaster import copies
from opstend.i18n import joined, tr, trn
from opstend.secrets import Vault
from opstend.selfmanage import workloads as app_health
from opstend.selfmanage.health import ProbeResult
from opstend.workloads import (
    access_today,
    aside,
    backends,
    backup_room,
    backups,
    clone_address,
    comeback,
    copying,
    first_start,
    guest_reach,
    kept,
    locations,
    manager,
    outside,
    outside_damage,
    requirements,
    set_aside,
    sizing,
    thinning,
    transfer,
    updates,
    upstream,
)
from opstend.workloads.backends import backend_for
from opstend.workloads.backups import KIND, Backup, BackupKind, Format, RestoreTest
from opstend.workloads.catalog import Adapter, load_builtin
from opstend.workloads.locations import Keep, Location
from opstend.workloads.models import Environment, NetworkPolicy, Workload, WorkloadState
from opstend.workloads.move import Policy, Pull, Side, set_policy
from opstend.workloads.plan import LXC_DATA_FEATURE, match_devices, read_only_stopped

log = logging.getLogger("opstend.backups")
# How often every machine is asked what it holds of each application besides its
# recorded backups (`BackupOps.survey`); also once after OpsTend starts.
SURVEY_EVERY = 86400.0
# An application removed with its data whose backups some machines still hold, because
# they were away: {"id": workload, "volumes": [...], "pending": [node ids]}. Each round
# of `survey` tries those again; until then no new backup of the same name goes there.
PURGE = "backup-purge"
CHECK_TIMEOUT = 120.0  # seconds a machine has to test a storage location
# How long a job waits for an operation on an exclusive location to end (a person's test
# or sign-in takes minutes); the web app waits much less (`api.storage.LANE_WAIT`).
LANE_PATIENCE = 3600.0
# The look whether an application runs, before a restore changes anything: a healthy one
# answers in seconds, and one that does not is what a restore is for.
LOOK_SECONDS = 30.0
LOOK_SETTLE = 5.0
LANE_POLL = 2.0  # seconds between tries to take the lease of a location
REACH_EVERY = 60.0  # seconds between asking whether a copy's location answers
# An SSH server that answers is asked less often: connections closed before a sign-in look
# like an attack (fail2ban "aggressive" blocks after about five in ten minutes), and the
# block would cut off the very copy that is running.
REACH_EVERY_SSH = 300.0
# The exclusive locations whose lease this task holds already: an operation inside
# another (a test of every machine, a sign-in and its retry) does not take it twice.
_HELD: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "storage_lanes_held", default=frozenset()
)
# A copy outside is read back and checked after it went there, and again this often.
VERIFY_EVERY = timedelta(days=7)
# The part of the repository's data that is read and hashed each time (in percent); a
# person can ask for all of it. A copy of OpsTend's own state is always read whole.
VERIFY_SAMPLE = 10

Write = Callable[[dict[str, Any]], Awaitable[Any]]


def storage_node(store: Store, w: Workload) -> Node | None:
    """The node that should keep the backups: another host when there is one.

    The same node as last time is preferred, then one at the same site, so that
    backups stay together and do not cross a VPN without need. With storage outside
    the fleet, your own machines come first: only they copy backups out.
    """
    nodes = [Node.model_validate(d) for d in store.list("node")]
    hosts = {d["id"]: d for d in store.list("host")}
    # Still to be emptied of the backups of an earlier application of this name.
    purging = set((store.get(PURGE, w.id) or {}).get("pending") or [])
    usable = [
        n
        for n in nodes
        if n.host_id
        and n.id not in purging
        and n.state == NodeState.HEALTHY
        and hosts.get(n.host_id, {}).get("platform") == Platform.LINUX
    ]
    own = next((n for n in usable if n.host_id == w.host_id), None)
    others = [n for n in usable if n.host_id != w.host_id]
    if not others:
        return own
    earlier = sorted(
        (d for d in store.list(KIND) if d.get("workload_id") == w.id and backups.good_record(d)),
        key=lambda d: d["created_at"],
        reverse=True,
    )
    last = earlier[0]["node_id"] if earlier else None
    site = own.site if own else "default"
    # The locations this application's backups must reach: nodes that reach all come first.
    asked = locations.wanted(locations.ready_targets(store), w.backup.outside)
    copying = bool(asked)
    return sorted(
        others,
        key=lambda n: (
            copying and not outside.may_copy(n),
            not all(locations.reaches(loc, n.id) for loc in asked),
            n.id != last,
            n.labels.get("external") == "yes",
            n.site != site,
            n.name,
        ),
    )[0]


def second_host(store: Store, w: Workload) -> bool:
    """Whether there is a Linux host besides the one `w` runs on, usable now or not."""
    hosts = {d["id"]: d for d in store.list("host")}
    return any(
        d.get("host_id") not in (None, "", w.host_id)
        and hosts.get(d["host_id"], {}).get("platform") == Platform.LINUX
        for d in store.list("node")
    )


def other_host_away(store: Store, w: Workload) -> bool:
    """Backups of `w` stay on its own machine although there is a second host: none of
    the others can take them right now."""
    node = storage_node(store, w)
    return node is not None and node.host_id == w.host_id and second_host(store, w)


def telling_line(logs: dict[str, str]) -> tuple[str, str] | None:
    """The line that most likely says why. Logs come in start order: what others depend
    on is first, so its complaint is the cause and theirs are consequences.
    """
    for trouble_only in (True, False):
        for service, text in logs.items():
            if line := causes.telling_line(text, trouble_only=trouble_only):
                return service, line
    return None


def explain(outcome: trials.Outcome) -> str:
    """Why a sandbox did not work: the cause in plain words (`builder.causes`), or the
    line of the log that most likely says so."""
    if outcome.ok:
        return outcome.error
    cause = causes.classify(outcome)
    if cause is not None and cause.kind == causes.Kind.CRASH:
        return tr(
            "{problem} Log of {service}: {line}",
            problem=outcome.error,
            service=cause.service,
            line=cause.line,
        )
    if cause is not None:
        return tr("{problem} {cause}.", problem=outcome.error, cause=cause.text())
    if found := telling_line(outcome.logs):
        return tr(
            "{problem} Log of {service}: {line}",
            problem=outcome.error,
            service=found[0],
            line=found[1],
        )
    return outcome.error


# Sandboxes that could not be removed yet, and why: said once, tried again every round
# (their host may be lost, as right after a restore, until it is back or replaced).
_LEFT: dict[str, str] = {}


def _stays(sandbox: str, exc: Exception) -> None:
    why = " ".join(str(exc).split())[:200] or type(exc).__name__
    if _LEFT.get(sandbox) != why:
        _LEFT[sandbox] = why
        log.warning("the sandbox %s stays until its host can be reached: %s", sandbox, why)


def _points_at(loc: Location, sids: dict[str, str]) -> bool:
    """Point a location's secrets at these ids; False when they do already."""
    if all(loc.secrets.get(name) == sid for name, sid in sids.items()):
        return False
    loc.secrets.update(sids)
    return True


def _size(size: int) -> Any:
    """`backups.size_text` with the number written the reader's way."""
    if size >= 100_000_000:
        return tr("{number} GB", number=i18n.tenths(size / 1e9))
    return tr("{number} MB", number=i18n.tenths(size / 1e6))


def no_room_text(w: Workload, fit: backup_room.Room, host: str) -> str:
    return tr(
        "{name} was not stopped or backed up: {host} has {free} free for backups and the "
        "copy alone needs {need}. Free at least {missing} there.",
        name=w.name,
        host=host,
        free=_size(fit.free),
        need=_size(fit.least),
        missing=_size(fit.least - fit.free),
    )


def no_room_ahead_text(w: Workload, fit: backup_room.Room, host: str) -> str:
    """The same, before anything has been asked for."""
    return tr(
        "As things are now, this would end without stopping {name}: {host} has {free} free "
        "for backups and the "
        "copy alone needs {need}. Free at least {missing} there first.",
        name=w.name,
        host=host,
        free=_size(fit.free),
        need=_size(fit.least),
        missing=_size(fit.least - fit.free),
    )


def tight_room_text(fit: backup_room.Room, host: str) -> str:
    return tr(
        "Room on {host} may be too short for this backup: it needs about {need}, {free} are free.",
        host=host,
        need=_size(fit.likely),
        free=_size(fit.free),
    )


class _Held(RuntimeError):
    """Nothing old is removed: the repository does not pass its check."""


def doubted(store: Store, w: Workload) -> list[set_aside.Told]:
    """Where a person can say the disk of `w`'s backups was checked: only on the machine
    they still go to. Elsewhere the sentence would stay for good."""
    node = storage_node(store, w)
    return [
        s
        for s in set_aside.suspects(store)
        if node is not None and (s.application, s.node) == (w.id, node.id)
    ]


class BackupOps:
    def __init__(
        self,
        *,
        store: Store,
        write: Write,
        vault: Vault,
        pull: Pull,
        side: Callable[[str], tuple[Side, Host]],
        restore_checks: Callable[[Workload], None],
        adapters: Callable[[], dict[str, Adapter]] | None = None,
        say: first_start.Say | None = None,
        secret_access: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.store = store
        self.write = write
        self.vault = vault
        self.pull = pull
        self.side = side
        self.restore_checks = restore_checks
        self.adapters = adapters or load_builtin
        # Images built from source (opstend.builder.built.Images), set by the backend.
        self.built: Any = None
        # What makes and reaches the guests of VM runtimes, set by the backend.
        self.guests: Any = None
        # The audit log (core.audit.AuditLog.record), set by the backend.
        self.audit: Any = None
        # What these operations set aside, in words for the job that ran them.
        self.aside_said: list[str] = []
        # Sets the restart policy of an application's containers, set by the backend.
        self.policy: Policy = set_policy
        # Tells the job how far a long step is (a first start in a sandbox).
        self.say = say
        # Brings the access of nodes to secrets in OpenBao up to date at once: a sandbox's
        # host may read the application's secrets while the sandbox is recorded, and no
        # longer afterwards (`secretstore.starting`).
        self.secret_access = secret_access
        self.lane_patience = LANE_PATIENCE
        self.reach_every = REACH_EVERY
        self.reach_every_ssh = REACH_EVERY_SSH

    async def follow_secrets(self) -> None:
        if self.secret_access is not None:
            await self.secret_access()

    def watch_start(self, w: Workload) -> first_start.Watch | None:
        """How a first start of `w` that takes long is followed, or None."""
        return first_start.watch(w, self.adapters().get(w.adapter or ""))

    # -- records ----------------------------------------------------------

    def records(self, workload_id: str) -> list[Backup]:
        found = [
            Backup.model_validate(d)
            for d in self.store.list(KIND)
            if d.get("workload_id") == workload_id
        ]
        return sorted(found, key=lambda b: b.created_at, reverse=True)

    def record(self, backup_id: str) -> Backup:
        doc = self.store.get(KIND, backup_id)
        if doc is None:
            raise RuntimeError(tr("This backup no longer exists."))
        return Backup.model_validate(doc)

    async def save(self, record: Backup) -> None:
        record.remember_texts("error")
        await self.write(
            {"op": "put", "kind": KIND, "id": record.id, "data": record.model_dump(mode="json")}
        )

    def workload(self, workload_id: str) -> Workload:
        doc = self.store.get("workload", workload_id)
        if doc is None:
            raise RuntimeError(tr("The application no longer exists."))
        w = Workload.model_validate(doc)
        self.restore_checks(w)
        return w

    async def _pass_on(self, w: Workload, *, later: bool = False) -> None:
        """For an application in a guest whose host passes its ports on: those of `w`, as
        a deployment does it (#951). The caller stores `w`."""
        if self.guests is None or not guest_reach.server_passes_on(w):
            return
        passed = await self.guests(
            "forward",
            {"workload": w.id, "definition": w.model_dump(mode="json"), "later": later},
        )
        w.guest = passed["guest"]

    async def _state(self, workload_id: str, state: str, message: str = "") -> None:
        doc = dict(self.store.get("workload", workload_id) or {})
        if not doc:
            return
        w = Workload.model_validate(doc)
        w.state = WorkloadState(state)
        w.message = message
        w.i18n.pop("message", None)
        w.remember_texts("message")
        await self.write(
            {"op": "put", "kind": "workload", "id": w.id, "data": w.model_dump(mode="json")}
        )

    async def key(self, workload_id: str, create: bool = False) -> str:
        """The password of the application's backup repositories, made with its first
        backup. It is sealed with the data key and stays in OpsTend's own store, also when
        OpenBao keeps the application's secrets: restoring must not depend on an
        application. Keeping hosts get it only for an operation, never to keep.
        """
        sid = backups.key_id(workload_id)
        if self.store.get("secret", sid) is None:
            if not create:
                return ""
            value = backups.new_key()
            doc = self.vault.inside(
                sid, value, label=f"backups of {workload_id}: repository password",
                owner="backups",
            )  # fmt: skip
            await self.write({"op": "put", "kind": "secret", "id": sid, "data": doc})
            return value
        return await asyncio.to_thread(self.vault.reveal, sid)

    def storage(self, record: Backup) -> Side:
        """The node keeping a backup; it must be reachable to read or delete it."""
        node = self.store.get("node", record.node_id)
        if node is None or node.get("state") != NodeState.HEALTHY:
            name = (node or {}).get("name", record.node_id)
            raise RuntimeError(tr("{node}, which keeps this backup, is not reachable.", node=name))
        return self.side(record.stored_on)[0]

    # -- jobs -------------------------------------------------------------

    async def backup(
        self,
        workload_id: str,
        kind: str = BackupKind.MANUAL,
        leave_stopped: bool = False,
        then: WorkloadState | None = None,
        disk_looked_at: bool = False,
    ) -> Backup:
        """`then`: the state it has after a backup that worked, instead of the one before.
        With `disk_looked_at` a person just checked the disk of the keeping machine."""
        w = self.workload(workload_id)
        # Half written data is copied whatever the application says of itself: the restore
        # that is asked for saves it first, and must not be shut out by that.
        if w.state not in (
            WorkloadState.RUNNING,
            WorkloadState.STOPPED,
            WorkloadState.FAILED,
        ) and not comeback.half_written(self.store, w.id):
            raise RuntimeError(tr("{name} cannot be backed up right now.", name=w.name))
        source = self.side(w.host_id or "")[0]
        if read_only_stopped(backend_for(w)):
            held = self.store.get("node", source.node_id) or {}
            if LXC_DATA_FEATURE not in (held.get("features") or []):
                raise RuntimeError(
                    tr(
                        "Update OpsTend on this node first: {name}. An earlier version cannot "
                        "copy the data of a Proxmox container.",
                        name=held.get("name") or source.node_id,
                    )
                )
        node = storage_node(self.store, w)
        if node is None or not node.host_id:
            raise RuntimeError(tr("No healthy node can keep the backup."))
        storage = self.side(node.host_id)[0]
        record = Backup(
            workload_id=w.id,
            name=w.name,
            kind=BackupKind(kind),
            host_id=source.host_id,
            stored_on=storage.host_id,
            node_id=storage.node_id,
            workload=w.model_dump(mode="json"),
            partial=comeback.half_written(self.store, w.id) is not None,
        )
        key = await self.key(w.id, create=True)
        fit = await backup_room.measure(w, source, storage, key, self.records(w.id))
        if fit is not None and fit.sure and fit.least > fit.free:
            refusal = no_room_text(w, fit, name_of(self.store, storage.host_id))
            record.state, record.no_room = "failed", True
            record.error = refusal
            await self.save(record)
            raise Untouched(refusal)
        if fit is not None and fit.likely > fit.free:
            record.room_note = tight_room_text(fit, name_of(self.store, storage.host_id))
        await self.save(record)
        before = WorkloadState(w.state)
        copied = w
        if record.partial:
            backend = backend_for(w)
            found_there = await backend.states(source.runner, backend.units(w), strict=True)
            if not any(c.running for c in found_there.values()):
                # Half written data is not started for the sake of a copy of it.
                copied = w.model_copy(update={"state": WorkloadState.STOPPED})
        # While it is stopped for the copy, the health watch must not "repair" it.
        await self._state(w.id, WorkloadState.BACKING_UP, w.message)
        # The backups recorded on that machine; it says what it holds besides them.
        known = [b.id for b in self.records(w.id) if b.node_id == storage.node_id]
        found: list[dict[str, Any]] = []
        after = before
        not_up: backups.NotUp | None = None
        try:
            await backups.create(
                copied, record, source, storage, self.pull, leave_stopped, key, known, found
            )
            after = then or before
        except backups.NotUp as exc:
            not_up = exc
            if record.state != "complete":
                record.state, record.error = "failed", _reason(exc)
        except BaseException as exc:
            # The service stops: what was stopped may still be down. The state says a
            # copy was under way, so that whoever leads next starts it again.
            if not isinstance(exc, Exception) and not inflight.ended():
                after = WorkloadState.BACKING_UP
            if record.state != "complete":  # else only the look at the start broke off
                record.state, record.error = "failed", _reason(exc)
            await self.save(record)
            if isinstance(exc, backups.DiskSuspect):
                await set_aside.suspect(self.write, self.store, w.id, storage.node_id)
            raise
        finally:
            await self._state(w.id, after, w.message)
        await self.save(record)
        if not_up is not None:
            await self._say_down(w, not_up)
        if record.state == "complete":
            # The repository took it, whether or not the application came up again.
            await set_aside.suspect(self.write, self.store, w.id, storage.node_id, still=False)
            await self.tidy(w, storage, key, found, disk_looked_at)
            await self.prune(w)
        if not_up is not None:
            raise not_up
        return record

    async def _say_down(self, w: Workload, why: Exception) -> None:
        """Into the application's health at once, not only at the next round, which
        counts on from what it saw itself: neither its checks nor its restarts change."""
        doc = self.store.get("workload", w.id)
        if doc is None or doc.get("state") not in app_health.WATCHED:
            return
        previous = self.store.get("service", app_health.service_id(w.id))
        if previous:
            entry = Service.model_validate(previous)
        else:
            entry = app_health.record(w, app_health.Check(ProbeResult.UNKNOWN), None)
            entry.checks = []
        if entry.health != Health.CRITICAL:
            entry.health = Health.WARNING
        entry.detail = i18n.said(why)
        entry.remember_texts("detail")
        data = entry.model_dump(mode="json")
        await self.write({"op": "put", "kind": "service", "id": entry.id, "data": data})

    async def room_preview(self, workload_id: str) -> str:
        """What the preview of a backup says about room where it would be kept; "" when
        there is nothing to say or it cannot be told."""
        w = self.workload(workload_id)
        node = storage_node(self.store, w)
        if node is None or not node.host_id or not w.host_id:
            return ""
        try:
            source, storage = self.side(w.host_id)[0], self.side(node.host_id)[0]
            key = await self.key(w.id, create=False)
            fit = await backup_room.measure(w, source, storage, key, self.records(w.id))
        except Exception as exc:  # a preview never fails for it
            log.info("the room for a backup of %s is not known: %s", w.id, exc)
            return ""
        if fit is None or fit.likely <= fit.free:
            return ""
        host = name_of(self.store, node.host_id)
        if fit.sure and fit.least > fit.free:
            return no_room_ahead_text(w, fit, host)
        return tight_room_text(fit, host)

    async def still_no_room(self, workload_id: str) -> str:
        """Why a nightly backup is left out without telling it again: the newest one did
        not fit, and nothing has changed. "" when it is to be tried."""
        w = self.workload(workload_id)
        mine = self.records(w.id)
        if not mine or not mine[0].no_room:
            return ""
        node = storage_node(self.store, w)
        if node is None or node.id != mine[0].node_id or not node.host_id:
            return ""
        source, storage = self.side(w.host_id or "")[0], self.side(node.host_id)[0]
        key = await self.key(w.id, create=True)
        fit = await backup_room.measure(w, source, storage, key, mine)
        if fit is None or not fit.sure or fit.least <= fit.free:
            return ""
        return no_room_text(w, fit, name_of(self.store, node.host_id))

    def kept_here(self, record: Backup | None) -> dict[str, Any]:
        """For the result of a job that made `record`: when it stayed on the machine of
        the application, say so and why. {} otherwise."""
        if record is None or record.stored_on != record.host_id:
            return {}
        host = name_of(self.store, record.host_id)
        if places := self._copy_follows(record):
            note = tr(
                "The backup of {name} stayed on {host}, the machine it runs on. A copy to {places} follows by itself; the backups of the application show whether it arrived.",
                name=record.name,
                host=host,
                places=", ".join(places),
            )  # fmt: skip
        elif failed := self._copy_follows(record, failed=True):
            note = tr(
                "The backup of {name} stayed on {host}, the machine it runs on. The last copy to {places} failed, and OpsTend tries again. Until one arrives, it does not survive the loss of that machine.",
                name=record.name,
                host=host,
                places=", ".join(failed),
            )  # fmt: skip
        elif second_host(self.store, self.workload(record.workload_id)):
            note = tr(
                "The backup of {name} stayed on {host}, the machine it runs on, because no other host can take it right now. It does not survive the loss of that machine.",
                name=record.name,
                host=host,
            )  # fmt: skip
        else:
            note = tr(
                "The backup of {name} stayed on {host}, the machine it runs on, because there is no second host. It does not survive the loss of that machine.",
                name=record.name,
                host=host,
            )  # fmt: skip
        return {NOTE: note}

    def _copy_follows(self, record: Backup, *, failed: bool = False) -> list[str]:
        """The storage locations outside that OpsTend copies this backup to by itself
        (`selfmanage.backups`): none when no copy starts without a person. `failed`: those
        whose last copy of this application failed (it is tried again), else the others."""
        policy = stored(self.store.meta("policy"), None)
        level = Autonomy(policy.autonomy.get(Category.BACKUP, Autonomy.PROPOSE))
        if policy.kill_switch or level is not Autonomy.AUTO:
            return []
        w = self.workload(record.workload_id)
        node = self.store.get("node", record.node_id)
        if w.environment != Environment.PRODUCTION or not node:
            return []
        if not outside.may_copy(Node.model_validate(node)):
            return []
        mine = [b.model_dump(mode="json") for b in self.records(w.id)]
        places = []
        for loc in locations.wanted(locations.ready_targets(self.store), w.backup.outside):
            tried = [state for b in mine if (state := locations.copy_state(b, loc))]
            last = max(tried, key=lambda state: str(state.get("at") or ""), default={})
            if locations.reaches(loc, record.node_id) and (last.get("state") == "failed") is failed:
                places.append(locations.shown_name(self.store, loc))
        return places

    async def tidy(
        self,
        w: Workload,
        storage: Side,
        key: str,
        found: list[dict[str, Any]],
        disk_looked_at: bool = False,
    ) -> None:
        """Deal with backups a keeping host holds without a record there. One whose record
        lives on another machine is a leftover (a copy brought back from outside once took
        over the record) and is removed. One without any record is shown as found and kept
        until a person deletes it: it may be data nobody else has, for example after
        OpsTend's own state was restored from an older copy.
        """
        for item in found:
            if aside := item.get("set_aside"):
                await self._set_aside(w.id, storage.node_id, [dict(aside)])
                said = tr(
                    "The repository of the backups of {name} on {machine} was damaged: it is kept aside as it is, and a fresh one holds this backup whole. The application's page says which older backups are only in the damaged one.",
                    name=w.name,
                    machine=name_of(self.store, storage.host_id),
                )
                if not disk_looked_at:
                    said = joined([said, tr("Check the disk of that machine.")], " ")
                self.aside_said.append(said)
                continue
            backup_id = str(item.get("backup", ""))
            elsewhere = self.store.get(KIND, backup_id)
            if elsewhere is not None:
                if elsewhere.get("node_id") == storage.node_id:
                    continue  # recorded here after all: nothing to do
                leftover = Backup(
                    id=backup_id,
                    workload_id=w.id,
                    name=w.name,
                    host_id="",
                    stored_on=storage.host_id,
                    node_id=storage.node_id,
                    format=Format.RESTIC if item.get("snapshot") else Format.TREE,
                )
                try:
                    # Without a password yet (only backups of 1.0) it is a folder only.
                    await backups.delete(leftover, storage.runner, key)
                    log.info("removed leftover backup %s on %s", backup_id, storage.node_id)
                except Exception as exc:  # tried again in the next round
                    log.warning("leftover backup %s stays for now: %s", backup_id, exc)
                continue
            # restic gives nanoseconds; Python reads at most microseconds.
            stamp = re.sub(r"(\.\d{6})\d+", r"\1", str(item.get("time", "")))
            try:
                when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            except ValueError:
                when = utcnow()
            stray = Backup(
                id=backup_id,
                workload_id=w.id,
                name=w.name,
                kind=BackupKind.FOUND,
                state="found",
                created_at=when,
                host_id="",
                stored_on=storage.host_id,
                node_id=storage.node_id,
                format=Format.RESTIC if item.get("snapshot") else Format.TREE,
                error=tr(
                    "Found on this machine without a record, for example after OpsTend was "
                    "restored from an older copy. It is kept until you delete it."
                ),
            )
            await self.save(stray)

    async def _set_aside(
        self, workload_id: str, node_id: str, found: list[dict[str, Any]], complete: bool = False
    ) -> None:
        """Keep what a keeping host says it set aside; OpsTend did that by itself, so it
        is recorded."""
        new = await set_aside.note(
            self.write, self.store, workload_id, node_id, found, complete=complete
        )
        for entry in new:
            log.warning("the damaged backups of %s on %s are kept aside", workload_id, node_id)
            if self.audit is not None:
                self.audit(
                    "opstend",
                    "backup.repository_set_aside",
                    f"workload/{workload_id}",
                    detail={"node": node_id, "repository": entry["name"]},
                )

    async def _outdated(self, workload_id: str) -> None:
        """Say on the page at once where the keeping host of an application is too old to
        check its backups, and take it back once it is updated."""
        old = any(set_aside.outdated(self.store, b.node_id) for b in self.records(workload_id))
        said = thinning.entries(self.store).get(f"|{workload_id}") or {}
        if old:
            why = {"kind": "outdated", "reason": ""}
            await thinning.note(self.write, self.store, "", workload_id, why)
        elif said.get("kind") == "outdated":
            await thinning.note(self.write, self.store, "", workload_id, None)

    async def disk_checked(self, workload_id: str, node_id: str) -> dict[str, Any]:
        """A person checked the disk of a keeping host that refused a fresh repository:
        it may start one again, and the application is backed up into it at once."""
        if all(s.node != node_id for s in doubted(self.store, self.workload(workload_id))):
            raise RuntimeError(tr("There is nothing to say here: no fresh repository was refused."))
        doc = self.store.get("node", node_id) or {}
        if set_aside.ALLOWS not in (doc.get("features") or []):
            raise RuntimeError(
                tr(
                    "{node} runs an older version of OpsTend. Update it first.",
                    node=doc.get("name") or node_id,
                )
            )
        node = Node.model_validate(doc)
        if node.state != NodeState.HEALTHY or not node.host_id:
            raise RuntimeError(
                tr("{node}, which keeps this backup, is not reachable.", node=doc.get("name"))
            )
        key = await self.key(workload_id, create=True)
        runner = self.side(node.host_id)[0].runner
        await backups.store_call(runner, "disk_checked", key, workload=workload_id)
        await set_aside.suspect(self.write, self.store, workload_id, node_id, still=False)
        record = await self.backup(workload_id, disk_looked_at=True)
        return {"backup": record.id}

    async def delete_set_aside(self, workload_id: str, node_id: str, name: str) -> dict[str, Any]:
        """A person removes a damaged repository that was kept aside, and with it the
        backups that are only there."""
        entry = set_aside.entry(self.store, workload_id, node_id, name)
        node = self.store.get("node", node_id)
        if entry is None or node is None:
            raise RuntimeError(tr("These damaged backups no longer exist."))
        if node.get("state") != NodeState.HEALTHY:
            raise RuntimeError(
                tr("{node}, which keeps this backup, is not reachable.", node=node.get("name"))
            )
        only = [
            b
            for b in self.records(workload_id)
            if b.node_id == node_id and b.id in set(entry.get("backups") or [])
        ]
        for record in only:
            if job := self._reader(record.id):
                raise RuntimeError(
                    tr(
                        "This backup is still needed: the job “{job}” reads from it. It can be deleted once that job has ended.",
                        job=job.stored_text("title"),
                    )
                )
        runner = self.side(node["host_id"])[0].runner
        await backups.store_call(runner, "drop_aside", "", workload=workload_id, name=name)
        for record in only:
            await self.write({"op": "delete", "kind": KIND, "id": record.id})
        await set_aside.forget(self.write, self.store, workload_id, node_id, name)
        return {"backups_deleted": len(only)}

    async def survey(self, busy: set[str], last: dict[tuple[str, str], float], now: float) -> None:
        """Ask every machine what it holds of each application besides the backups
        recorded there, and decide as after a backup (`tidy`). A backup is only checked
        this way where it is made; an application that moved, or whose backups are kept
        elsewhere now, would leave a leftover on its old machine unseen.

        `last` says when each (application, node) was last asked; each is asked once per
        `SURVEY_EVERY`, and at once after OpsTend started (`last` is empty then). A machine
        that cannot answer (away, or an older version) is asked again in the next round.
        Applications a job works on wait (`busy`).
        """
        await self.finish_purges(busy=busy)
        nodes = [
            n
            for n in self.store.list("node")
            if n.get("state") == NodeState.HEALTHY and n.get("host_id")
        ]
        for doc in self.store.list("workload"):
            workload_id = str(doc.get("id", ""))
            if f"workload/{workload_id}" in busy:
                continue
            key = await self.key(workload_id)
            if not key and not self.records(workload_id):
                continue  # never backed up
            w = Workload.model_validate(doc)
            await self._outdated(workload_id)
            for node in nodes:
                asked = last.get((workload_id, node["id"]))
                if asked is not None and now - asked < SURVEY_EVERY:
                    continue
                try:
                    storage = self.side(node["host_id"])[0]
                except RuntimeError as exc:  # not a host that runs OpsTend itself
                    log.debug("%s keeps no backups: %s", node["id"], exc)
                    continue
                known = sorted(
                    b.id for b in self.records(workload_id) if b.node_id == storage.node_id
                )
                try:
                    answer = await backups.store_call(
                        storage.runner, "survey", key, workload=workload_id, known=known
                    )
                except Exception as exc:
                    log.info("%s could not say what it keeps of %s: %s",
                             node["id"], workload_id, exc)  # fmt: skip
                    continue
                if answer.get("cleared"):
                    log.info("removed the unused working copy of %s on %s",
                             workload_id, node["id"])  # fmt: skip
                if "aside" in answer:  # an older version says nothing of it
                    listed = list(answer["aside"])
                    await self._set_aside(workload_id, storage.node_id, listed, complete=True)
                await self.tidy(w, storage, key, list(answer.get("orphans") or []))
                last[(workload_id, node["id"])] = now

    async def purge(self, w: Workload) -> dict[str, Any]:
        """Delete what is left of an application removed with its data: its backups on
        every machine that can hold one (also where it only ran: what it remembers of sent
        copies), their records and their password; then, in the next round of `survey`,
        its own secrets wherever they are held and its records (`finish_purges`). A
        machine that is away is emptied when it is back. Copies outside the fleet stay.
        """
        hosts = {d["id"]: d for d in self.store.list("host")}
        mine = self.records(w.id)
        # The switched-off machine of kept data is waited for only when it holds a copy:
        # a record names it, or the application ran there.
        holding = {b.node_id for b in mine}
        ran = {w.host_id, *(b.host_id for b in mine)}
        empty = {
            str(n["id"])
            for n in kept.off(self.store)
            if n["id"] not in holding and n.get("host_id") not in ran
        }
        pending = sorted(
            str(n["id"])
            for n in self.store.list("node")
            if n.get("host_id")
            and hosts.get(n["host_id"], {}).get("platform") == Platform.LINUX
            and str(n["id"]) not in empty
        )
        volumes = set(backups.data_volumes(w))
        volumes.update(v.volume for b in mine for v in b.volumes)
        volumes.update(f"opstend-{w.id}-{v.name}" for s in w.services for v in s.volumes)
        own = f"opstend-{w.id}-"
        volumes = {v for v in volumes if v.startswith(own) and transfer.VOLUME.fullmatch(v)}
        # Snapshot IDs so a reinstalled application's keys stay. Promotion can carry
        # a secret whose OpenBao path still belongs to the original sandbox.
        sandbox_owner = f"workload/{w.id[:30]}-sbx"
        used = set(w.secrets.values())
        secrets = sorted(
            str(d["id"])
            for d in self.store.list("secret")
            if d.get("owner") == f"workload/{w.id}"
            or (d.get("owner") == sandbox_owner and d["id"] in used)
        )
        # First what is still to be done, so that a new leader finishes it. A leader of an
        # older version reads `pending` and `volumes` only and finishes the backups.
        doc = {
            "id": w.id,
            "volumes": sorted(volumes),
            "pending": pending,
            "secrets": secrets,
            "forget": True,
        }
        await self.write({"op": "put", "kind": PURGE, "id": w.id, "data": doc})
        for record in mine:
            await self.write({"op": "delete", "kind": KIND, "id": record.id})
        if self.store.get("secret", backups.key_id(w.id)) is not None:
            await self.write({"op": "delete", "kind": "secret", "id": backups.key_id(w.id)})
        await set_aside.forget(self.write, self.store, w.id)
        await self.finish_purges(w.id)
        left = (self.store.get(PURGE, w.id) or {}).get("pending") or []
        return {"backups_deleted": len(mine), "machines_later": left}

    async def finish_purges(
        self, only: str = "", *, busy: set[str] | frozenset[str] = frozenset(), name: str = ""
    ) -> None:
        """Finish what applications removed with their data left: the machines that still
        hold backups (one that is away, or cannot answer yet, is tried again in the next
        round), then their own secrets, then their records. With `only` (inside the job
        that removes it) just the machines: what the job's later work may still read -
        secrets, the application's record - goes in the next round. With `name` all of
        that one removal, at once (its name is wanted again).
        """
        for doc in self.store.list(PURGE):
            if (only or name) not in ("", doc["id"]) or f"workload/{doc['id']}" in busy:
                continue
            left = []
            for node_id in doc.get("pending") or []:
                node = self.store.get("node", node_id)
                if node is None or node.get("state") == NodeState.LEFT:
                    continue  # this node no longer belongs to the fleet
                if node.get("state") != NodeState.HEALTHY or not node.get("host_id"):
                    left.append(node_id)
                    continue
                try:
                    runner = self.side(node["host_id"])[0].runner
                    await backups.store_call(
                        runner, "purge", "", workload=doc["id"], volumes=doc.get("volumes") or []
                    )
                except Exception as exc:
                    log.info("%s keeps the backups of %s for now: %s", node_id, doc["id"], exc)
                    left.append(node_id)
                    continue
                log.info("deleted the backups of %s on %s", doc["id"], node_id)
            secrets = [str(x) for x in doc.get("secrets") or []]
            if not only:
                secrets = await self._discard_secrets(str(doc["id"]), secrets)
            forget = bool(doc.get("forget"))
            if left or secrets or (forget and only):
                if left != doc.get("pending") or secrets != (doc.get("secrets") or []):
                    data = {**doc, "pending": left, "secrets": secrets}
                    await self.write({"op": "put", "kind": PURGE, "id": doc["id"], "data": data})
                continue
            if forget:
                await self._forget(str(doc["id"]))
            await self.write({"op": "delete", "kind": PURGE, "id": doc["id"]})

    async def _discard_secrets(self, workload_id: str, secret_ids: list[str]) -> list[str]:
        """Delete these secrets of a removed application where they are held (OpenBao or
        sealed here) and their documents. Returns those that could not go yet. A secret
        of anybody else is never touched.
        """
        left = []
        failure = ""
        owners = {f"workload/{workload_id}", f"workload/{workload_id[:30]}-sbx"}
        in_use = {
            secret_id
            for other in self.store.list("workload")
            if other["id"] != workload_id and not self.store.get(PURGE, other["id"])
            for secret_id in (other.get("secrets") or {}).values()
        }
        for secret_id in secret_ids:
            doc = self.store.get("secret", secret_id)
            if doc is None or doc.get("owner") not in owners or secret_id in in_use:
                continue
            try:
                await asyncio.to_thread(self.vault.discard, secret_id)
            except Exception as exc:  # OpenBao away: the next round tries again
                failure = type(exc).__name__
                left.append(secret_id)
                continue
            await self.write({"op": "delete", "kind": "secret", "id": secret_id})
        if left:
            # Neither names nor messages of secrets go into the log; how many and why.
            log.info("%d secrets of %s stay for now (%s)", len(left), workload_id, failure)
        return left

    async def _forget(self, workload_id: str) -> None:
        """Forget an application removed with its data: nothing of it is left to restore.
        One installed again under the same name meanwhile stays, of course.
        """
        doc = self.store.get("workload", workload_id)
        if doc is None or doc.get("state") != WorkloadState.REMOVED:
            return
        for kind in ("workload", updates.KIND, upstream.KIND):
            if self.store.get(kind, workload_id) is not None:
                await self.write({"op": "delete", "kind": kind, "id": workload_id})
        log.info("forgot %s, which was removed with its data", workload_id)

    async def adopt_purges(self, busy: set[str]) -> list[str]:
        """Applications removed with their data before removing also deleted their
        backups, secrets and records: the last removal of each, in the jobs, says so.
        They get the same treatment now (`purge`). One removed keeping its data stays.
        """
        candidates = [
            doc
            for doc in self.store.list("workload")
            if doc.get("state") == WorkloadState.REMOVED
            and f"workload/{doc['id']}" not in busy
            and self.store.get(PURGE, doc["id"]) is None
            and self.store.get(kept.BACKUPS, doc["id"]) is None  # a person kept them
        ]
        if not candidates:
            return []
        removals: dict[str, tuple[str, bool]] = {}
        for job in self.store.list("job"):
            for step in job.get("steps") or []:
                params = step.get("params") or {}
                if step.get("action") != "workload.remove" or step.get("state") != "done":
                    continue
                workload_id = str(params.get("workload", ""))
                # Stored as UTC ISO times: as text they sort like the times they are.
                when = str(step.get("finished_at") or job.get("updated_at") or "")
                if workload_id not in removals or removals[workload_id][0] <= when:
                    # Without its backups (`backups` False) nothing is left to finish.
                    purged = bool(params.get("purge")) and params.get("backups", True)
                    removals[workload_id] = (when, purged)
        adopted = []
        for doc in candidates:
            workload_id = str(doc["id"])
            if not removals.get(workload_id, ("", False))[1]:
                continue
            try:
                await self.purge(Workload.model_validate(doc))
            except Exception as exc:  # one odd record does not stop the others
                log.warning("could not finish removing %s: %s", workload_id, exc)
                continue
            adopted.append(workload_id)
        return adopted

    async def prune(self, w: Workload) -> None:
        held = kept.held_backups(self.store, w.id)  # a person's, not the rule's to take
        records = [b for b in self.records(w.id) if b.id not in held]
        for old in backups.expired(records, w.backup.keep):
            if await self.discard(old.id):
                break  # a damaged repository: one look at it is enough

    async def discard(self, backup_id: str) -> bool:
        """Clear a backup away by itself: one that a job reads, or whose node is away,
        stays for now and goes with a later clearing. Whether it stays because its
        repository does not pass the check."""
        try:
            await self.delete(backup_id, by_rule=True)
        except RuntimeError as exc:
            log.info("backup %s stays for now: %s", backup_id, exc)
            return isinstance(exc, _Held)
        return False

    def _reader(self, backup_id: str) -> Job | None:
        """A job not yet ended that reads from this backup. The jobs are part of the
        replicated state, so this holds across a restart and ends with the job."""
        for doc in unfinished(self.store):
            if any(
                step.get("action") != "workload.delete_backup"
                and (step.get("params") or {}).get("backup") == backup_id
                for step in doc.get("steps") or []
            ):
                return Job.model_validate(doc)
        return None

    async def delete(self, backup_id: str, *, by_rule: bool = False) -> None:
        """The one way a recorded backup is removed (its application's removal with
        data aside): never while a job reads from it."""
        record = self.record(backup_id)
        if job := self._reader(backup_id):
            raise RuntimeError(
                tr(
                    "This backup is still needed: the job “{job}” reads from it. It can be deleted once that job has ended.",
                    job=job.stored_text("title"),
                )
            )
        if record.state != "failed":
            if by_rule and set_aside.outdated(self.store, record.node_id):
                why = {"kind": "outdated", "reason": ""}
                await thinning.note(self.write, self.store, "", record.workload_id, why)
                raise RuntimeError(
                    tr("Its keeping host runs an older version, so nothing old is removed.")
                )
            key = await self.key(record.workload_id)
            done = await backups.delete(record, self.storage(record).runner, key, rule=by_rule)
            if done.get("aside"):  # only in a repository set aside: a person decides
                return
            if "held" in done:
                why = done["held"]
                await thinning.note(self.write, self.store, "", record.workload_id, why)
                if why:
                    raise _Held(
                        tr("Its repository does not pass the check, so nothing old is removed.")
                    )
        await self.write({"op": "delete", "kind": KIND, "id": record.id})

    async def rehearse(
        self,
        record: Backup,
        snapshot: Workload,
        way_out: NetworkPolicy | None = None,
        partial: bool = False,
        inspect: trials.Inspect | None = None,
    ) -> trials.Outcome:
        """Run `snapshot` on the backup's data in a sealed sandbox on the application's host.
        It reaches what the application in operation may reach (or `way_out`, the network
        policy of a new definition), nothing more, and gets a copy of its caches; a first
        start that takes long is waited for. `partial`: see `backups.try_out`.
        """
        production = self.workload(record.workload_id)
        side = self.side(production.host_id or "")[0]
        storage = self.storage(record)
        way_out = way_out or production.network
        # Recorded before anything runs, so that a new leader knows what to remove.
        sandbox = backups.rehearsal(record, snapshot, side.host_id, way_out)
        record.sandbox = sandbox.model_dump(mode="json")
        await self.save(record)
        await self.follow_secrets()
        outcome = await backups.rehearse(
            record, snapshot, side, storage, self.pull, self.vault, production=production,
            seen_by=self.watch_start(snapshot), say=self.say, way_out=way_out,
            key=await self.key(record.workload_id), partial=partial, inspect=inspect,
        )  # fmt: skip
        record.sandbox = None
        await self.save(record)
        await self.follow_secrets()
        if not outcome.ok:
            log.warning(
                "sandbox from backup %s failed: %s\n%s",
                record.id,
                outcome.error,
                "\n".join(f"--- {n}\n{text}" for n, text in outcome.logs.items()),
            )
        return outcome

    def why_not_test(self, workload_id: str, backup_id: str, scheduled: bool) -> str | None:
        """Why a restore test does not run now, or None. Then it is skipped, not failed:
        nothing is wrong with the backup.

        Jobs on one application never run at the same time (`Runtime.dispatch`), so a
        restore test that was due while the application was updated or moved waits for
        that job. When it runs afterwards, what it was meant to prove may be gone: the
        backup was removed (an update removes its own copy of before), or the application
        runs other images now, so the backup no longer shows whether today's application
        comes back. A test that finds the application in the middle of a change (a job of
        an earlier leader may still be at work) does not run either.
        """
        doc = self.store.get("workload", workload_id) or {}
        state = doc.get("state")
        if state == WorkloadState.UPDATING:
            return tr("Skipped: the application was being updated.")
        if state == WorkloadState.MOVING:
            return tr("Skipped: the application was being moved.")
        if state in (WorkloadState.BACKING_UP, WorkloadState.RESTORING, WorkloadState.DEPLOYING):
            return tr("Skipped: the application was being changed.")
        found = self.store.get(KIND, backup_id)
        if found is None:
            return tr("Skipped: this backup was removed in the meantime.") if scheduled else None
        kept = backups.images(found.get("workload") or {})
        if scheduled and doc and kept and kept != backups.images(doc):
            return tr(
                "Skipped: the application was updated after this backup was made; its next "
                "backup is tested."
            )
        return None

    async def restore_test(
        self, workload_id: str, backup_id: str, scheduled: bool = False
    ) -> dict[str, Any]:
        """The job step: test restoring a backup, or say why not now (see `why_not_test`)."""
        if reason := self.why_not_test(workload_id, backup_id, scheduled):
            log.info("restore test of %s skipped: %s", backup_id, reason)
            return {"backup": backup_id, SKIP: reason}
        if self.record(backup_id).workload_id != workload_id:
            raise RuntimeError(tr("This backup belongs to another application."))
        test, outcome = await self._verify(backup_id)
        # Exactly what was verified and what was left out, for the job.
        result: dict[str, Any] = {
            "backup": backup_id,
            "started": test.started,
            "restored": outcome.restored,
            "staged": outcome.staged,
            "not_staged": outcome.not_staged,
        }
        result[NOTE] = test.detail  # what the test showed, and what was not as in operation
        return result

    async def verify(self, backup_id: str) -> RestoreTest:
        return (await self._verify(backup_id))[0]

    async def _verify(self, backup_id: str) -> tuple[RestoreTest, trials.Outcome]:
        """The restore test: the backup in a sealed sandbox. Downloads of the application
        that cannot be staged beside it leave the application unstarted; the test then
        verifies the data only and says so (`backups.partly`)."""
        record = self.record(backup_id)
        if record.state != "complete":
            raise RuntimeError(tr("This backup is not complete."))
        w = self.workload(record.workload_id)
        snapshot = record.snapshot()
        if gap := backups.no_sandbox(snapshot):
            raise RuntimeError(gap)
        self.restore_checks(snapshot)
        outcome = await self.rehearse(record, snapshot, partial=True)
        if outcome.impossible:  # neither passed nor failed: nothing is noted
            raise Untouched(outcome.impossible)
        side = self.side(w.host_id or "")[0]
        detail = backups.partly(outcome) if outcome.not_staged else explain(outcome)
        if outcome.emptied and outcome.ok:
            detail = tr(
                "The application started on the data of the backup and passed its checks. "
                "Volumes for downloads started empty: {volumes}.",
                volumes=", ".join(outcome.emptied),
            )
        elif outcome.ok and not outcome.not_staged:
            detail = tr("The application started on the data of the backup and passed its checks.")
        elif outcome.emptied:
            detail = tr(
                "{result} Volumes for downloads started empty: {volumes}.",
                result=detail,
                volumes=", ".join(outcome.emptied),
            )
        test = RestoreTest(
            ok=outcome.ok,
            detail=detail,
            host_id=side.host_id,
            not_staged=[str(v["volume"]) for v in outcome.not_staged],
        )
        record.restore_test = test
        test.remember_texts("detail")
        await self.save(record)
        if not outcome.ok:  # a test changes nothing in the application
            raise Untouched(tr("The backup could not be restored: {reason}", reason=detail or "–"))
        if outcome.not_staged:
            log.info("restore test of %s: data only: %s", record.id, detail)
        return test, outcome

    # -- outside the fleet --------------------------------------------------

    def location(self, location_id: str) -> Location:
        loc = locations.get(self.store, location_id)
        if loc is None:
            raise RuntimeError(tr("This storage location no longer exists."))
        return loc

    def _keep(self, loc: Location) -> Keep:
        """How many copies the location keeps, as its backup target says."""
        return next(
            (keep for found, keep in locations.targets(self.store) if found.id == loc.id), Keep()
        )

    def _copies(self, record: Backup) -> dict[str, Any]:
        """The copies of a backup by location. The shape before locations (`{"to": …}`)
        belongs to the location it describes."""
        found = dict(record.outside or {})
        if "to" not in found and "state" not in found:
            return found
        place = locations.by_description(self.store, found.get("to"))
        return {place: found} if place else {}

    @contextlib.asynccontextmanager
    async def one_at_a_time(self, loc: Location, *, always: bool = False) -> AsyncIterator[None]:
        """Hold the fleet-wide lease of an exclusive location (Internxt rotates its token
        with every call) while the block runs: across controllers, and against jobs on
        the leader. Waits `lane_patience` seconds for the operation running there, then
        raises `locations.Busy`. Other kinds pass, unless `always` (an operation that may
        create the repository); so does a lease this task holds already.
        """
        held = _HELD.get()
        if not (always or locations.exclusive(loc)) or loc.id in held:
            yield
            return
        holder = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        until = loop.time() + self.lane_patience
        while not await locations.take_lane(self.store, self.write, loc.id, holder):
            if loop.time() >= until:
                raise locations.Busy(
                    tr(
                        "Another operation on {name} is running. Try again when it is done.",
                        name=locations.shown_name(self.store, loc),
                    )
                )
            await asyncio.sleep(LANE_POLL)
        token = _HELD.set(held | {loc.id})
        renewing = asyncio.create_task(self._renew_lane(loc.id, holder))
        try:
            yield
        finally:
            renewing.cancel()
            # The renewal ends before the lease is given back. Its cancellation is not
            # raised here; one of this task is, once the lease is given back.
            stopped: asyncio.CancelledError | None = None
            try:
                await asyncio.wait({renewing})
            except asyncio.CancelledError as exc:
                stopped = exc
            _HELD.reset(token)
            lost = renewing.done() and not renewing.cancelled() and not renewing.exception()
            if lost and renewing.result():
                log.warning("an operation on %s ran on after another took its lease", loc.id)
            try:
                # A renewal written meanwhile refuses the first try; the second reads it.
                for _ in range(2):
                    if await locations.give_back_lane(self.store, self.write, loc.id, holder):
                        break
            except Exception as exc:  # it runs out by itself
                log.warning("the lease of %s runs out by itself: %s", loc.id, exc)
            if stopped is not None:
                raise stopped

    async def _renew_lane(self, location_id: str, holder: str) -> bool:
        """Renew the lease while the operation runs. A refused write is no loss as long
        as the store still names this holder (a write that went through, whose answer
        was lost). True when another holder has it now: the operation runs on without
        it, and says so when it ends (`one_at_a_time`)."""
        while True:
            await asyncio.sleep(locations.LANE_TTL.total_seconds() / 3)
            try:
                renewed = await locations.take_lane(
                    self.store, self.write, location_id, holder, renew=True
                )
            except Exception as exc:  # tried again at the next turn
                log.warning("the lease of %s was not renewed: %s", location_id, exc)
                continue
            if renewed or locations.holds_lane(self.store, location_id, holder):
                continue
            if self.store.get(locations.LANE, location_id) is None:
                return False  # the location was removed: nothing to hold any more
            log.warning("another operation took the lease of %s while one ran", location_id)
            return True

    async def storage_call(
        self, runner: Any, loc: Location, op: str, *, timeout: float = outside.TIMEOUT, **more: Any
    ) -> dict[str, Any]:
        """One operation on a location, from the machine `runner` reaches; the only way
        backup jobs reach storage. `timeout` is how long the machine has. On an exclusive
        location it holds the location's lease (`one_at_a_time`). A remote that rclone
        changed (a rotated token) is sealed again, also when the operation failed, and
        never returned. An Internxt sign-in that is lost is renewed once with the sealed
        email and password; when Internxt wants a two-factor code or the password does
        not work, a person is asked (`locations.SIGN_IN`) and until then the location is
        not signed in to again.
        """
        async with self.one_at_a_time(loc):
            try:
                answer = await self._storage_once(runner, loc, op, timeout, **more)
            except outside.Refused as exc:
                if exc.kind == "unreachable":
                    raise self._silent(loc) from exc
                if exc.kind in ("corrupt", "damaged") and _DAMAGE.search(str(exc)):
                    found = _Damaged(self._damaged_text(loc), "damaged")
                    found.damage = exc.damage
                    raise found from exc
                if exc.kind == "code":
                    raise await self._needs_sign_in(loc) from exc
                if exc.kind != "signin" or loc.kind != "internxt":
                    raise
                if self.store.get(locations.SIGN_IN, loc.id) is not None:
                    raise self._waits(loc) from exc
                await self._sign_in(runner, loc)
                try:
                    answer = await self._storage_once(runner, loc, op, timeout, **more)
                except outside.Refused as again:  # signed in, and still not usable
                    if again.kind in ("code", "signin"):
                        raise await self._needs_sign_in(loc) from again
                    raise
            if self.store.get(locations.SIGN_IN, loc.id) is not None:  # signed in since
                await self.write({"op": "delete", "kind": locations.SIGN_IN, "id": loc.id})
            return answer

    def _silent(self, loc: Location) -> outside.Refused:
        place = locations.shown_name(self.store, loc)
        said = outside.Refused(tr("{place} does not answer.", place=place), "unreachable")
        said.silent = True  # as one that was cut off: tried again soon (`_pause`)
        return said

    def _secrets_seen(self, loc: Location) -> tuple[dict[str, str], int | None]:
        """The values for an operation, and the version of the remote they hold (None
        without a remote): a rotated remote goes back only over that same version."""
        sid = loc.secrets.get("remote")
        for _ in range(3):
            seen = self.store.version("secret", sid) if sid else None
            values = locations.secrets_for(self.vault, self.store, loc)
            if seen is None or self.store.version("secret", sid or "") == seen:
                break
        return values, seen

    async def _storage_once(
        self, runner: Any, loc: Location, op: str, timeout: float, **more: Any
    ) -> dict[str, Any]:
        # Read every time: the operation before may have sealed a newer remote.
        values, seen = await asyncio.to_thread(self._secrets_seen, loc)
        body = outside.request(op, locations.node_target(loc), values, **more)
        try:
            answer = await outside.call(runner, body, timeout, op in ("push", "state", "audit"))
        except outside.Failed as exc:
            if exc.remote:
                # Also while the job is being ended: a renewed token is never lost.
                await asyncio.shield(self._keep_remote(loc, exc.remote, seen))
            if exc.stopped:
                raise asyncio.CancelledError from None
            raise
        if remote := answer.pop("remote", None):
            await self._keep_remote(loc, str(remote), seen)
        return answer

    async def _keep_remote(self, loc: Location, remote: str, seen: int | None = None) -> None:
        """Seal a remote again over the location's old one. With `seen`, only over the
        version the operation started from: a sign-in that sealed a newer remote
        meanwhile wins, and the older rotated token is dropped."""
        sid = loc.secrets.get("remote") or locations.secret_id(loc.id, "remote")
        newer = "a newer remote of %s is kept; the one this operation rotated is dropped"
        if seen is not None and self.store.version("secret", sid) != seen:
            log.info(newer, loc.id)
            return
        doc = self.vault.seal(sid, remote, label=f"storage {loc.name}: remote", owner=outside.META)
        command: dict[str, Any] = {"op": "put", "kind": "secret", "id": sid, "data": doc}
        if seen is not None:
            command["expect_version"] = seen
        if await self.write(command) == 0:  # refused: written meanwhile
            log.info(newer, loc.id)
            return
        loc.secrets["remote"] = sid
        await self._update_location(loc.id, lambda current: _points_at(current, {"remote": sid}))

    async def _update_location(self, location_id: str, change: Callable[[Location], bool]) -> None:
        """Change the stored location as it is now: read it, `change` it (False: nothing
        to write) and write it only over the version read, else read it again. What
        others wrote meanwhile (a test result, a sign-in) stays."""
        for _ in range(10):
            version = self.store.version(locations.KIND, location_id)
            current = locations.get(self.store, location_id)
            if current is None or not change(current):
                return
            data = current.model_dump(mode="json")
            command = {"op": "put", "kind": locations.KIND, "id": location_id, "data": data}
            if await self.write(command | {"expect_version": version}) != 0:
                return
        raise RuntimeError(tr("The storage location changed too often. Try again."))

    async def signed_in(self, location_id: str, login: str, remote: str) -> None:
        """Keep a new Internxt sign-in: the password and the remote are sealed over the
        old ones, and the request to sign in again goes. Nothing else of the location
        changes; it is read again, so a test result written meanwhile stays."""
        current = locations.get(self.store, location_id)
        if current is None:
            raise locations.Conflict(tr("This storage location no longer exists."))
        sids: dict[str, str] = {}
        for name, value in (("login", login), ("remote", remote)):
            sid = current.secrets.get(name) or locations.secret_id(location_id, name)
            doc = self.vault.seal(sid, value, label=f"storage: {name}", owner=outside.META)
            await self.write({"op": "put", "kind": "secret", "id": sid, "data": doc})
            sids[name] = sid
        await self._update_location(location_id, lambda loc: _points_at(loc, sids))
        await self.write({"op": "delete", "kind": locations.SIGN_IN, "id": location_id})

    async def _sign_in(self, runner: Any, loc: Location) -> None:
        """Sign in to Internxt again without a person: only without two-factor sign-in."""
        values = await asyncio.to_thread(locations.secrets_for, self.vault, self.store, loc)
        try:
            if not values.get("login"):
                raise RuntimeError("no Internxt password is kept")
            body = outside.request(
                "sign-in", locations.node_target(loc), {"login": values["login"]}
            )
            remote = str((await outside.call(runner, body)).get("remote") or "")
            if not remote:
                raise RuntimeError("rclone kept no sign-in")
        except RuntimeError as exc:  # a code is needed, or the password does not work
            if isinstance(exc, outside.Failed) and exc.remote:
                await self._keep_remote(loc, exc.remote)
            raise await self._needs_sign_in(loc) from exc
        await self._keep_remote(loc, remote)

    async def _needs_sign_in(self, loc: Location) -> RuntimeError:
        """Ask a person to sign in again (shown as an incident, `Runtime._storage_incidents`)."""
        log.warning("a person must sign in to the Internxt location %s again", loc.id)
        data = {"id": loc.id, "at": utcnow().isoformat()}
        await self.write({"op": "put", "kind": locations.SIGN_IN, "id": loc.id, "data": data})
        return self._waits(loc)

    def _waits(self, loc: Location) -> RuntimeError:
        return RuntimeError(
            tr(
                "Copies to {name} wait until someone signs in to Internxt again.",
                name=locations.shown_name(self.store, loc),
            )
        )

    async def check_location(self, location_id: str, nodes: dict[str, Any]) -> dict[str, Any]:
        """Test a location from every machine in `nodes` (node id -> its runner, or None
        when the machine cannot be reached at all), and keep what each saw in the
        location's `checked`: the machines that reach it, what the others said, and for
        storage reached through rclone how much room is left. Only the first machine that
        reaches the storage may create the repository; the others are asked after it and
        only open it, side by side, except for an exclusive location (Internxt rotates
        its token with every call), where they go one after the other. Every call goes
        through `storage_call`.
        """
        loc = self.location(location_id)
        # A check may create the repository: two at once (saving, and the job that tests
        # the storage) would each create one in the same place. One after the other.
        async with self.one_at_a_time(loc, always=True):
            return await self._check_location(loc, nodes)

    async def _check_location(self, loc: Location, nodes: dict[str, Any]) -> dict[str, Any]:
        names = list(nodes)

        answers: dict[str, dict[str, Any]] = {}
        refused: dict[str, str] = {}  # node id -> why the storage said no (`Refused.kind`)

        async def one(node_id: str, create: bool) -> str:
            runner = nodes[node_id]
            if runner is None:
                return tr("This machine cannot be reached right now.")
            try:
                # The machine's own limit, not a cancel here: its answer may hold a
                # rotated token, which must be sealed (the node ends a check earlier).
                answers[node_id] = await self.storage_call(
                    runner, loc, "check", timeout=CHECK_TIMEOUT, create=create
                )
            except TimeoutError:
                return tr("This machine did not answer in time.")
            except Exception as exc:  # this machine does not reach it; the others may
                if isinstance(exc, outside.Refused) and exc.kind:
                    refused[node_id] = exc.kind
                return _reason(exc)
            return ""

        # Exactly one machine may create the repository, and the others come after it
        # and only open it: two that create one in the same place at once leave keys of
        # two master keys behind, which no machine can open afterwards. Machines are
        # asked one after the other until one has reached the storage.
        said: list[str] = []
        for node_id in names:
            said.append(await one(node_id, create=True))
            if not said[-1]:
                break
        rest = names[len(said) :]
        if locations.exclusive(loc):  # Internxt rotates its token: one after the other
            said += [await one(n, create=False) for n in rest]
        else:
            said += await asyncio.gather(*(one(n, create=False) for n in rest))
        errors = {n: text for n, text in zip(names, said, strict=True) if text}
        reached = [n for n, text in zip(names, said, strict=True) if not text]
        checked: dict[str, Any] = {
            "ok": bool(reached),
            "at": utcnow().isoformat(),
            "reachable_from": reached,
            "errors": errors,
            "refused": refused,
        }
        at = str(checked["at"])
        checked["first_at"] = loc.checked.get("first_at") or at
        if reached:
            checked["ok_at"] = at
        elif loc.checked.get("ok_at"):
            checked["ok_at"] = loc.checked["ok_at"]
        if reached and loc.kind in locations.RCLONE_KINDS:
            try:
                space = await self.storage_call(
                    nodes[reached[0]], loc, "about", timeout=CHECK_TIMEOUT
                )
                checked |= {
                    "free_bytes": int(space["free_bytes"]),
                    "total_bytes": int(space["total_bytes"]),
                }
            except Exception as exc:  # not every server can tell; that is no failure
                log.info("%s does not tell its free space: %s", loc.id, exc)

        def record(current: Location) -> bool:
            current.checked = checked
            return True

        # Read again: the calls above may have sealed a rotated remote into the location.
        await self._update_location(loc.id, record)
        # What the first machine that reached it saw of the repository: not kept, only told.
        first = answers.get(reached[0], {}) if reached else {}
        return checked | {
            "created": bool(first.get("created")),
            "copies": int(first.get("copies", 0)),
        }

    @contextlib.asynccontextmanager
    async def telling_silence(
        self, runner: Any, loc: Location, said: Callable[[str], Awaitable[None]] | None
    ) -> AsyncIterator[None]:
        """While a long operation runs: `said` hears when the location stops answering,
        for how long already, and when it answers again."""
        if said is None:
            yield
            return
        watching = asyncio.create_task(self._watch_location(runner, loc, said))
        try:
            yield
        finally:
            watching.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watching

    async def _watch_location(
        self, runner: Any, loc: Location, said: Callable[[str], Awaitable[None]]
    ) -> None:
        loop = asyncio.get_running_loop()
        silent_since: float | None = None
        body = outside.request("reach", locations.node_target(loc), {})
        while True:
            calm = self.reach_every_ssh if loc.kind == "sftp" else self.reach_every
            await asyncio.sleep(calm if silent_since is None else self.reach_every)
            try:
                reached = (await outside.call(runner, body, 60)).get("reached")
                name = locations.shown_name(self.store, loc)
                if reached is False:
                    silent_since = silent_since or loop.time()
                    minutes = max(1, int((loop.time() - silent_since) / 60))
                    await said(
                        trn(
                            "{name} has not answered for about {count} minute. The copy waits.",
                            "{name} has not answered for about {count} minutes. The copy waits.",
                            count=minutes,
                            name=name,
                        )
                    )
                elif reached and silent_since is not None:
                    silent_since = None
                    await said(tr("{name} answers again. The copy goes on.", name=name))
            except Exception as exc:  # telling is never what ends a copy
                log.debug("could not ask whether %s answers: %s", loc.id, exc)

    async def push_outside(
        self,
        backup_id: str,
        location_id: str,
        *,
        state_only: bool = False,
        said: Callable[[str], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """Copy a backup to one storage location, from the node keeping it."""
        record = self.record(backup_id)
        if record.state != "complete":
            raise RuntimeError(tr("This backup is not complete."))
        loc = self.location(location_id)
        if self.store.get(locations.SUPERSEDED, loc.id):
            raise RuntimeError(tr("This storage is already replaced and for reading only."))
        if state_only:
            # OpsTend's own copy is on every node: the machine keeping this backup goes
            # first, and another one sends it when that one is lost or has not got it yet.
            await self.send_state(
                loc.id, sorted(self.reaching(loc), key=lambda n: n != record.node_id)
            )
            return {"snapshot": self._copies(record).get(loc.id, {}).get("snapshot", ""),
                    "added_bytes": 0}  # fmt: skip
        node = self.store.get("node", record.node_id)
        if not outside.may_copy(Node.model_validate(node) if node else None):
            raise RuntimeError(
                tr(
                    "This backup is kept on a managed machine, which is not given the "
                    "storage's credentials."
                )
            )
        runner = self.storage(record).runner
        copies_now = self._copies(record)
        try:
            # A backup in the repository that is not the newest is unpacked meanwhile.
            key = await self.key(record.workload_id)
            async with (
                backups.opened(record, self.storage(record), key),
                self.telling_silence(runner, loc, said),
            ):
                done = await self.storage_call(
                    runner,
                    loc,
                    "push",
                    create=False,  # only a check creates a repository (`check_location`)
                    workload=record.workload_id,
                    backup=record.id,
                    record=record.model_dump(mode="json", exclude={"sandbox", "outside"}),
                )
        except asyncio.CancelledError:
            # Said on the backup: what a person finds at this storage and what not.
            ended = tr("Ended before the copy was finished. Copies made before stay.")
            record.outside = {
                **copies_now,
                loc.id: {"state": "failed", "at": utcnow().isoformat(), "error": ended},
            }
            try:
                await asyncio.shield(self.save(record))
            except Exception as exc:  # the job was ended: that is what goes on
                log.warning("the ended copy of %s was not noted: %s", backup_id, exc)
            raise
        except Exception as exc:
            failed = {"state": "failed", "at": utcnow().isoformat(), "error": _reason(exc)}
            if getattr(exc, "silent", False):  # cut off: tried again soon (`_pause`)
                failed["tries"] = copies_now.get(loc.id, {}).get("tries", 0) + 1
            record.outside = {**copies_now, loc.id: failed}
            await self.save(record)
            raise
        copied = {
            "state": "copied",
            "at": utcnow().isoformat(),
            "snapshot": done["snapshot"],
            "added_bytes": done.get("added_bytes", 0),
            # What a later check holds the copy against (see `verify_outside`).
            "record_sha256": done.get("record_sha256", ""),
            "tree": done.get("tree", ""),
            "bytes": record.bytes,
        }
        record = self.record(backup_id)  # other copies may have been judged meanwhile
        record.outside = {**self._copies(record), loc.id: copied}
        await self.save(record)
        said_damage = await self._clear_or_check(runner, loc, record.workload_id, record.node_id)
        await self.state_outside(runner, loc, record.node_id)
        # A node that names no copies (an older one) says nothing of this one.
        if said_damage and "affected" in said_damage:
            kept = self._copies(self.record(backup_id)).get(loc.id, {}).get("damage")
            place = locations.shown_name(self.store, loc)
            if kept == "affected":
                raise RuntimeError(
                    tr(
                        "The copy in {place} lacks data: the storage there is damaged, and "
                        "this backup cannot be restored whole from it.",
                        place=place,
                    )
                )
            if kept == "unknown":
                raise RuntimeError(
                    tr(
                        "The storage {place} is damaged, and it cannot be told which copies "
                        "there it touches, this one among them.",
                        place=place,
                    )
                )
        return {"snapshot": done["snapshot"], "added_bytes": done.get("added_bytes", 0)}

    async def _clear_or_check(
        self, runner: Any, loc: Location, workload_id: str, node_id: str
    ) -> dict[str, Any] | None:
        """After a copy: thin out, or where nothing is removed only check the repository.
        Marks the copies there by what the check found, and returns that."""
        done = None
        if not loc.append_only:  # the server of an append-only location keeps what it wants
            done = await self._thin_outside(runner, loc, workload_id, node_id)
        if done is None:
            node = self.store.get("node", node_id) or {}
            if outside_damage.FEATURE not in (node.get("features") or []):
                return None
            try:
                done = await self.storage_call(runner, loc, "sound")
            except RuntimeError as exc:  # the next copy asks again
                log.warning("%s could not be checked: %s", loc.id, exc)
                return None
            why = done.get("held")
            if why is None or why["kind"] == "damaged":  # nothing is cleared to be late with
                await thinning.note(self.write, self.store, loc.id, workload_id, why)
        if "held" not in done:
            return None
        await self._mark_damage(loc, done["held"])
        return done["held"]

    async def _mark_damage(self, loc: Location, held: dict[str, Any] | None) -> None:
        """Say of every copy at a location what the check of its repository means for it."""
        for ident in [str(d["id"]) for d in self.store.list("backup")]:
            record = self.record(ident)  # read as it is now: saving takes its time
            copy = self._copies(record).get(loc.id, {})
            if copy.get("state") != "copied":
                continue
            if (marked := outside_damage.mark(copy, held)) != copy:
                record.outside = {**self._copies(record), loc.id: marked}
                await self.save(record)
        state = copies.outside_copies(self.store)
        before = state.get(loc.id, {})
        if before.get("state") == "copied":
            if (marked := outside_damage.mark(before, held)) != before:
                value = json.dumps({**state, loc.id: marked})
                await self.write({"op": "meta", "key": copies.OUTSIDE, "value": value})

    async def _thin_outside(
        self, runner: Any, loc: Location, workload_id: str, node_id: str
    ) -> dict[str, Any] | None:
        """Clear older copies of an application at a location away, unless a copy there
        was read back and is not what was stored, its check fails there, or the node that
        would clear is too old to check. Returns what the node answered, if it was asked."""
        if set_aside.outdated(self.store, node_id):
            return None
        for record in self.records(workload_id):
            failed = self._copies(record).get(loc.id, {}).get("verify_failed") or {}
            if failed.get("damaged"):
                why = {"kind": "copy", "reason": str(failed.get("error", ""))}
                await thinning.note(self.write, self.store, loc.id, workload_id, why)
                return None
        try:
            done = await self.storage_call(
                runner,
                loc,
                "forget",
                workload=workload_id,
                keep=self._keep(loc).model_dump(),
                held=True,  # every copy is checked once, also with nothing due
            )
        except RuntimeError as exc:  # the copy is there; thinning out can wait
            log.warning("old copies of %s stay for now: %s", workload_id, exc)
            return None
        if "held" in done:
            await thinning.note(self.write, self.store, loc.id, workload_id, done["held"])
        return done

    async def state_outside(self, runner: Any, loc: Location, node_id: str = "") -> None:
        """OpsTend's own newest copy goes along to the location, from the same machine
        (every node keeps it): when the whole site is lost, OpsTend can be restored from
        outside too. It is encrypted for the recovery code already. Never fails the
        application's copy. The secrets are read for the operation itself, so that a
        remote sealed again by the copy before is the one used."""
        async with self.one_at_a_time(loc, always=True):
            newest = json.loads(self.store.meta(copies.LATEST) or "{}").get("name")
            if not newest:
                return
            before = copies.outside_copies(self.store).get(loc.id) or {}
            if before.get("name") == newest and before.get("state") == "copied":
                return
            try:
                done = await self.storage_call(
                    runner,
                    loc,
                    "state",
                    name=newest,
                    thin=not loc.append_only and not set_aside.outdated(self.store, node_id),
                    create=False,
                    held=thinning.held(self.store, loc.id),
                )
                if "held" in done:
                    await thinning.note(self.write, self.store, loc.id, "", done["held"])
                result = {
                    "state": "copied",
                    "name": newest,
                    "snapshot": done["snapshot"],
                    "sha256": done.get("sha256", ""),
                    "bytes": done.get("bytes", 0),
                }
            except outside.Refused as exc:
                if exc.kind == "absent":
                    # Made on another machine, not fetched here yet: the next copy brings it.
                    return
                log.warning("OpsTend's own copy did not go to %s: %s", loc.id, exc)
                result = {"state": "failed", "name": newest, "error": _reason(exc)}
            except Exception as exc:  # reported; the application's copy stands
                log.warning("OpsTend's own copy did not go to %s: %s", loc.id, exc)
                result = {"state": "failed", "name": newest, "error": _reason(exc)}
            if result["state"] == "failed":  # the pause before the next try grows with these
                tried = before.get("tries", 1) if before.get("state") == "failed" else 0
                result["tries"] = tried + 1
            result |= {"at": utcnow().isoformat(), "to": locations.describe(loc)}
            value = {**copies.outside_copies(self.store), loc.id: result}
            await self.write({"op": "meta", "key": copies.OUTSIDE, "value": json.dumps(value)})

    def reaching(self, loc: Location) -> list[str]:
        """The nodes that reach a location, by id."""
        return [n["id"] for n in self.store.list("node") if locations.reaches(loc, n["id"])]

    async def send_state(self, location_id: str, node_ids: list[str]) -> dict[str, Any]:
        """Send OpsTend's own newest copy to the location by itself and read it back, from the
        first of the machines that already holds it."""
        loc = self.location(location_id)
        newest = json.loads(self.store.meta(copies.LATEST) or "{}").get("name")
        for node_id in node_ids:
            doc = self.store.get("node", node_id)
            node = Node.model_validate(doc) if doc else None
            if node is None or not node.host_id or not outside.may_copy(node):
                continue
            if node.state != NodeState.HEALTHY:
                continue
            runner = self.side(node.host_id)[0].runner
            before = copies.outside_copies(self.store).get(loc.id) or {}
            await self.state_outside(runner, loc, node_id)
            held = copies.outside_copies(self.store).get(loc.id) or {}
            if held.get("name") != newest:
                continue  # not fetched to this machine yet
            if held.get("state") == "copied":
                await self.verify_state_outside(runner, loc)
                return {"name": newest}
            if held.get("at") != before.get("at"):
                raise RuntimeError(
                    tr(
                        "OpsTend's own copy did not reach {place}: {error}",
                        place=locations.shown_name(self.store, loc),
                        error=held.get("error", "-"),
                    )
                )
        raise RuntimeError(tr("None of your machines holds OpsTend's newest copy yet."))

    async def verify_outside(
        self, backup_id: str, location_id: str, *, thorough: bool = False, state_only: bool = False
    ) -> dict[str, Any]:
        """Verify the backup and state copy at this location, keeping their results there."""
        record = self.record(backup_id)
        loc = self.location(location_id)
        sent = dict(self._copies(record).get(loc.id, {}))
        node = self.store.get("node", record.node_id)
        if not outside.may_copy(Node.model_validate(node) if node else None):
            raise RuntimeError(tr("Choose one of your own machines to bring the copy to."))
        if sent.get("state") != "copied":
            raise RuntimeError(tr("This backup is not outside the fleet yet."))
        runner = self.storage(record).runner
        done: dict[str, Any] = {}
        problems: list[str] = []
        if not state_only:
            try:
                done = await self.storage_call(
                    runner,
                    loc,
                    "verify",
                    what="app",
                    snapshot=sent["snapshot"],
                    workload=record.workload_id,
                    backup=_stored_as(record, sent),
                    expect={
                        "record_sha256": sent.get("record_sha256", ""),
                        "bytes": sent.get("bytes", record.bytes),
                        "tree": sent.get("tree", ""),
                    },
                    sample=100 if thorough else VERIFY_SAMPLE,
                    protect=not loc.append_only,
                )
            except Exception as exc:
                sent["verify_failed"] = _failed_check(exc, locations.shown_name(self.store, loc))
                problems.append(sent["verify_failed"]["error"])
                damage = getattr(exc, "damage", None)
                if getattr(exc, "kind", "") == "lacking":
                    sent["damage"] = "affected"
            else:
                damage = done.get("store_damaged")
                self._mark_verified(sent, done)
            await self._keep_check(backup_id, loc.id, sent)
            if damage is not None:
                await self._mark_damage(loc, {"kind": "damaged", **damage})
        try:
            state = await self.verify_state_outside(runner, loc, force=thorough)
        except Exception as exc:
            problems.append(_check_reason(exc, locations.shown_name(self.store, loc)))
            state = {}
        if problems:
            raise RuntimeError(
                tr("The copy outside the fleet did not pass: {reason}", reason="; ".join(problems))
            )
        verified = state if state_only else done
        said = {"snapshot": verified.get("snapshot"), "checked": verified.get("checked", [])}
        if done.get("store_damaged") is not None:  # read whole although the storage is not
            said["damaged_place"] = locations.shown_name(self.store, loc)
        return said

    async def _keep_check(self, backup_id: str, location_id: str, sent: dict[str, Any]) -> None:
        """What a check found holds for every record of the same copy: one fetched back
        from a location and the one it was made of name one snapshot there."""
        checked = self.record(backup_id)
        before = self._copies(checked)[location_id]["snapshot"]
        for record in self.records(checked.workload_id):
            copy = self._copies(record).get(location_id, {})
            if record.id != backup_id and copy.get("snapshot") != before:
                continue
            found = {**copy, **{k: sent[k] for k in ("snapshot", "verified") if k in sent}}
            found.pop("verify_failed", None)
            found.pop("damage", None)
            for name in ("verify_failed", "damage"):
                if name in sent:
                    found[name] = sent[name]
            record.outside = {**self._copies(record), location_id: found}
            await self.save(record)

    @staticmethod
    def _mark_verified(sent: dict[str, Any], done: dict[str, Any]) -> None:
        sent["snapshot"] = done["snapshot"]
        sent["verified"] = {
            "at": utcnow().isoformat(),
            "snapshot": done["snapshot"],
            "checked": done.get("checked", []),
        }
        sent.pop("verify_failed", None)
        sent.pop("damage", None)
        if done.get("store_damaged") is not None:  # this copy was read whole all the same
            sent["damage"] = "read"

    async def verify_state_outside(
        self, runner: Any, loc: Location, *, force: bool = False
    ) -> dict[str, Any]:
        """Read the recorded state copy at the named location back to check it."""
        async with self.one_at_a_time(loc, always=True):
            sent = dict(copies.outside_copies(self.store).get(loc.id, {}))
            if sent.get("state") != "copied":
                return {}
            passed = (sent.get("verified") or {}).get("at")
            if not force and passed and not sent.get("verify_failed"):
                if utcnow() - datetime.fromisoformat(passed) < VERIFY_EVERY:
                    return {}
            snapshot = sent["snapshot"]
            try:
                done = await self.storage_call(
                    runner,
                    loc,
                    "verify",
                    what="state",
                    snapshot=snapshot,
                    expect={
                        "name": sent["name"],
                        "sha256": sent.get("sha256", ""),
                        "bytes": sent.get("bytes", 0),
                    },
                    protect=not loc.append_only,
                )
            except Exception as exc:
                sent["verify_failed"] = _failed_check(exc, locations.shown_name(self.store, loc))
                raise
            else:
                self._mark_verified(sent, done)
                return done
            finally:
                found = copies.outside_copies(self.store)
                if found.get(loc.id, {}).get("snapshot") == snapshot:
                    found[loc.id] = sent
                    await self.write(
                        {"op": "meta", "key": copies.OUTSIDE, "value": json.dumps(found)}
                    )

    def _damaged_copy(self, workload_id: str, loc: Location) -> str:
        """Why a copy could not be brought back, and where else the application has some."""
        places = {
            place
            for record in self.records(workload_id)
            for place, copy in self._copies(record).items()
            if place != loc.id and copy.get("state") == "copied"
        }
        names = sorted(
            locations.shown_name(self.store, other)
            for other in locations.list_locations(self.store)
            if other.id in places
        )
        said = tr(
            "The copy in {place} is damaged and cannot be brought back. Nothing that runs "
            "was changed. The steps are in the documentation under Backups, “A damaged copy”.",
            place=locations.shown_name(self.store, loc),
        )
        if not names:
            alone = tr("This application has no copy in another storage location.")
            return joined([said, alone], " ")
        other = tr("This application also has copies in: {places}.", places=", ".join(names))
        return joined([said, other], " ")

    def _damaged_text(self, loc: Location) -> str:
        place = locations.shown_name(self.store, loc)
        if (
            loc.kind != "internxt"
            and not self.store.get(locations.SUPERSEDED, loc.id)
            and any(t.location == loc.id for t in locations.rules(self.store).backup_targets)
        ):  # where the page offers it (`superseded.refused`)
            return tr(
                "The copy in {place} is damaged and cannot be read back whole. Other backups "
                "kept there may be damaged too; other storage locations are not affected. "
                "“Start a new folder” on that location, under Settings → Storage, starts anew "
                "there. By hand it works too: add an empty folder or bucket as a new storage "
                "location, or repair this repository with restic, then check again. The steps "
                "are in the documentation under Backups, “A damaged copy”.",
                place=place,
            )
        return tr(
            "The copy in {place} is damaged and cannot be read back whole. Other backups "
            "kept there may be damaged too; other storage locations are not affected. Add an "
            "empty folder or bucket as a new storage location, or repair this repository with "
            "restic, then check again. The steps are in the documentation under Backups, "
            "“A damaged copy”.",
            place=place,
        )

    async def fetch_outside(
        self, workload_id: str, snapshot: str, node_id: str, location_id: str
    ) -> dict[str, Any]:
        """Bring a copy from a storage location back to a node, so that it can be restored."""
        loc = self.location(location_id)
        doc = self.store.get("node", node_id)
        node = Node.model_validate(doc) if doc else None
        if node is None or not node.host_id or not outside.may_copy(node):
            raise RuntimeError(tr("Choose one of your own machines to bring the copy to."))
        side = self.side(node.host_id)[0]
        # The copy becomes a backup of its own: the one it was made of, if still kept,
        # stays as it is, with its files where they are.
        new_id = uuid.uuid4().hex[:12]
        expect: dict[str, Any] = {"workload": workload_id}
        for backup in self.records(workload_id):
            sent = self._copies(backup).get(loc.id, {})
            if snapshot in (sent.get("snapshot"), (sent.get("verified") or {}).get("snapshot")):
                stored = _stored_as(backup, sent)
                expect |= {"backup": stored, "record_sha256": sent.get("record_sha256", "")}
                break
        named: dict[str, Any] = {"as": new_id}
        try:
            found = await self.storage_call(
                side.runner, loc, "fetch", snapshot=snapshot, expect=expect, **named
            )
        except _Damaged as exc:
            raise RuntimeError(self._damaged_copy(workload_id, loc)) from exc
        except outside.Refused as exc:
            place = locations.shown_name(self.store, loc)
            if exc.kind == "incomplete":
                said = tr(
                    "This copy in {place} is incomplete and is not brought back. Choose "
                    "another copy.",
                    place=place,
                )
            elif exc.kind == "gone":
                said = tr("There is no such copy in {place}.", place=place)
            else:
                raise
            raise RuntimeError(said) from exc
        if found.get("workload") != workload_id:
            raise RuntimeError(tr("This copy belongs to another application."))
        original = str(found.get("backup"))
        known = self.store.get(KIND, original)
        # What the cluster remembers wins over what travelled with the files.
        record = Backup.model_validate(known or found.get("record") or {})
        if record.id != original or record.workload_id != workload_id:
            raise RuntimeError(tr("The record that came with this copy does not match it."))
        stored_as = str(found.get("stored_as") or original)
        if stored_as != new_id and known is not None:
            # A machine of an older version put it under the original's id; its next
            # backup there removes that folder (see `tidy`).
            raise RuntimeError(tr("This backup is still kept in the fleet. Restore it from there."))
        record = record.model_copy(
            update={
                "id": stored_as,
                "kind": BackupKind.FETCHED,
                "fetched_from": original,
                "state": "complete",
                "node_id": node.id,
                "stored_on": node.host_id,
                "sandbox": None,
                "restore_test": None,
                # It is plain files on that machine.
                "format": Format.TREE,
                "repo_snapshot": "",
                "added_bytes": None,
                "error": "",
            }
        )
        record.i18n.pop("error", None)
        record.outside = {
            loc.id: {"state": "copied", "at": utcnow().isoformat(), "snapshot": found["snapshot"]}
        }
        await self.save(record)
        return {"backup": record.id}

    async def gone_from_its_machine(self, record: Backup) -> bool:
        """Whether the backup is shown not to be on the machine that kept it, asked there
        (a replaced machine keeps its name and has nothing of it). Not known is not gone."""
        node = self.store.get("node", record.node_id)
        if node is None:
            return True
        if node.get("state") != NodeState.HEALTHY:
            return False
        try:
            answer = await backups.store_call(
                self.side(record.stored_on)[0].runner,
                "has",
                await self.key(record.workload_id),
                workload=record.workload_id,
                backup=record.id,
            )
        except Exception as exc:  # an older version, or a repository that cannot be read
            log.info("%s could not say whether it has %s: %s", record.node_id, record.id, exc)
            return False
        return answer.get("held") is False

    def _brought_back(self, backup_id: str) -> list[Backup]:
        found = self.records(self.record(backup_id).workload_id)
        return [b for b in found if b.fetched_from == backup_id and b.state == "complete"]

    def fetched_of(self, backup_id: str) -> str:
        """The newest copy of this backup that was brought back from outside."""
        if found := self._brought_back(backup_id):
            return found[0].id
        raise RuntimeError(tr("This backup no longer exists."))

    async def way_back(self, record: Backup, location_id: str = "") -> dict[str, Any] | None:
        """How to restore a backup that is gone from its machine; None where it is still
        there. `{"fetched": True}`: it was brought back before and is restored from that.
        Otherwise what `fetch_outside` needs: from a copy that is whole, of those the one
        that passed a check, else the newest, in a location that answers; one that damage
        there may touch (`unsure`) only for want of a better one, an affected one never.
        `location_id`: only from there."""
        if not await self.gone_from_its_machine(record):
            return None
        for other in self._brought_back(record.id):
            if not await self.gone_from_its_machine(other):
                return {"fetched": True}
        host_id = self.workload(record.workload_id).host_id
        nodes = [Node.model_validate(d) for d in self.store.list("node")]
        usable = sorted(
            (
                n
                for n in nodes
                if n.state == NodeState.HEALTHY and n.host_id and outside.may_copy(n)
            ),
            key=lambda n: n.host_id != host_id,
        )
        copied = [
            (loc, copy)
            for place, copy in self._copies(record).items()
            if copy.get("state") == "copied"
            and (not location_id or place == location_id)
            and (loc := locations.get(self.store, place)) is not None
        ]
        # Read back broken, or in a repository whose damage touches it.
        affected = [
            loc
            for loc, copy in copied
            if not outside_damage.whole(copy) and copy.get("damage") != "unknown"
        ]
        copied = [(loc, copy) for loc, copy in copied if loc not in affected]
        if affected and location_id:
            raise RuntimeError(
                tr(
                    "The copy in {place} lacks data: the storage there is damaged. Choose "
                    "another place, or repair this one; the steps are in the documentation "
                    "under Backups, “A damaged copy”.",
                    place=locations.shown_name(self.store, affected[0]),
                )
            )
        copied.sort(
            key=lambda found: (
                outside_damage.whole(found[1]),
                bool(found[1].get("verified")),
                str((found[1].get("verified") or found[1]).get("at") or ""),
            ),
            reverse=True,
        )
        for loc, copy in copied if usable else []:
            try:
                runner = self.side(usable[0].host_id or "")[0].runner
                listed = await self.storage_call(runner, loc, "list")
            except (RuntimeError, OSError) as exc:
                log.info("%s cannot be reached: %s", loc.id, exc)
                continue
            snapshot = copy.get("snapshot")
            if any(c.get("snapshot") == snapshot for c in listed.get("copies", [])):
                unsure = {} if outside_damage.whole(copy) else {"unsure": True}
                return {"snapshot": snapshot, "location": loc.id, "node": usable[0].id, **unsure}
        if affected and not copied:
            raise RuntimeError(
                tr(
                    "This backup is no longer on its machine, and every copy of it outside "
                    "the fleet is affected by damage in its storage. Choose another backup; "
                    "the steps to repair a storage are in the documentation under Backups, "
                    "“A damaged copy”."
                )
            )
        raise RuntimeError(
            tr(
                "This backup is no longer on its machine, and no copy of it outside the fleet "
                "can be reached. Choose another backup, or check the storage location under "
                "Settings → Storage and try again."
            )
        )

    async def data_gone(self, workload_id: str) -> bool:
        """Whether nothing of the application's data is on its host (any more)."""
        w = self.workload(workload_id)
        kept = list(backups.data_volumes(w))
        side = self.side(w.host_id or "")[0]
        return bool(kept) and len(await backups.missing_data(w, side.runner, kept)) == len(kept)

    async def restore(
        self,
        backup_id: str,
        replacing: Callable[[], Awaitable[None]] | None = None,
        *,
        unsaved: bool = False,
        keep_old: bool = False,
        said: Callable[[str], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """Put the application back to the backup: its data, and the version it had then.
        `replacing` is told before the data there now is touched. `unsaved`: a person
        asked to restore without saving what is there now, `keep_old`: and was told that
        it is kept for a while all the same (`aside`). `said` hears what is waited for,
        for the job to show."""
        record = self.record(backup_id)
        if record.state != "complete":
            raise RuntimeError(tr("This backup is not complete."))
        current = self.workload(record.workload_id)
        if current.state == WorkloadState.REMOVED:
            raise RuntimeError(tr("The application no longer exists."))
        if held := comeback.held(self.store, current.id):
            raise RuntimeError(held)
        storage = self.storage(record)
        # What is there now is saved first: restoring must not be a one-way street. If
        # all of it is gone (a replaced disk, a rebuilt host), there is nothing to save.
        side = self.side(current.host_id or "")[0]
        nothing_left = await self.data_gone(current.id)
        half = comeback.half_written(self.store, current.id)
        if not nothing_left and half is not None:
            await self._make_again(current)
        target = restored(current, record)
        save = not nothing_left and not unsaved
        keep_old = keep_old and unsaved and not nothing_left
        # The application may be why the restore is asked for: only one that came up
        # before has to come up again where the restore is taken back.
        was_well = current.state not in (WorkloadState.STOPPED, WorkloadState.FAILED)
        if save and half is None and was_well:
            if said:
                await said(tr("Looking whether it runs now, before anything is changed."))
            was_well = await _runs_well(current, side)
        # The data there now is not started again between its copy and the restore, so
        # what the restore needs is downloaded while it still runs.
        if save and half is None:
            if self.built is not None:
                await self.built.ensure_workload(target, side.host_id)
            await self._prepared(target, missing=False, start=False)
            await comeback.keep_left(self.write, self.store, current.id)
            await comeback.put(
                self.write, self._restore_mark(current, target, None, was_well=was_well)
            )
        begun = False

        def begins() -> None:
            nonlocal begun
            begun = True

        try:
            safety = await self._saved_first(current.id) if save else None
            # Readable before anything of the application is touched.
            async with backups.opened(record, storage, await self.key(record.workload_id)):
                if replacing is not None:
                    await replacing()
                return await self._restore_to(
                    current, target, record, storage, safety, side,
                    was_well=was_well, unsaved=unsaved and not nothing_left, begins=begins, said=said,
                    keep_old=keep_old,
                )  # fmt: skip
        except BaseException as exc:
            # Not when the service stops: the mark says what is to be done then.
            stopped = save or keep_old  # for its copy
            if stopped and not begun and (isinstance(exc, Exception) or inflight.ended()):
                await inflight.to_the_end(self._untouched(current, side, marked=half is None))
            raise

    async def _saved_first(self, workload_id: str) -> Backup:
        """The copy of what is there now. The application stays stopped after it: what
        is about to be replaced is not started once more."""
        try:
            return await self.backup(
                workload_id,
                BackupKind.BEFORE_RESTORE,
                leave_stopped=True,
                then=WorkloadState.RESTORING,
            )
        except copying.Interrupted:
            raise
        except Exception as exc:
            said = tr(
                "What is there now could not be saved first, so nothing was changed: {error} "
                "To restore all the same, choose “Restore without saving first” on the "
                "application's page under Backups. That makes no backup of what is there now; "
                "the job says whether a copy of it is kept.",
                error=i18n.said(exc, 300),
            )
            raise (Untouched if isinstance(exc, Untouched) else RuntimeError)(said) from exc

    async def _untouched(self, current: Workload, side: Side, *, marked: bool) -> None:
        """Nothing was replaced: what was stopped for the copy runs again."""
        if current.state != WorkloadState.STOPPED and marked:
            backend = backend_for(current)
            units = backend.units(current)
            try:
                await backend.start_all(side.runner, units, current.network_name, check=False)
            except Exception:  # the mark stays: the next round starts it
                log.warning("could not start %s again", current.id, exc_info=True)
                return
        await self._state(current.id, current.state, current.message)
        if marked:
            await comeback.clear(self.write, current.id)

    def _restore_mark(
        self,
        current: Workload,
        target: Workload,
        safety: Backup | None,
        *,
        was_well: bool,
    ) -> comeback.Mark:
        return comeback.Mark(
            id=current.id,
            key=inflight.key(),
            host_id=target.host_id or "",
            before=current.model_dump(mode="json"),
            after=target.model_dump(mode="json"),
            was_running=current.state != WorkloadState.STOPPED,
            was_well=was_well,
            backup=safety.id if safety else None,
        )

    async def _make_again(self, w: Workload) -> None:
        """The containers of half written data were taken down: made again, not started,
        since the copy of what is there now asks them whose the files are."""
        backend = backend_for(w)
        side = self.side(w.host_id or "")[0]
        units = backend.units(w)
        if set(await backend.states(side.runner, units, strict=True)) >= set(units):
            return
        try:
            backend, plan, side = await self._prepared(w, missing=True, start=False, restart="no")
            await backend.execute(plan, side.runner, self.vault)
        except Exception as exc:
            raise RuntimeError(
                tr(
                    "The data there now is saved before it is overwritten. That needs the "
                    "application's containers, and they could not be made, for example "
                    "because its image could not be downloaded: {error} Nothing was "
                    "changed. Restore again once that is solved.",
                    error=i18n.said(exc, 300),
                )
            ) from exc

    async def _restore_to(
        self,
        current: Workload,
        target: Workload,
        record: Backup,
        storage: Side,
        safety: Backup | None,
        side: Side,
        *,
        was_well: bool,
        unsaved: bool,
        begins: Callable[[], None],
        keep_old: bool,
        said: Callable[[str], Awaitable[None]] | None,
    ) -> dict[str, Any]:
        # A cut-off job left the data half written: what was saved just now is that data,
        # and nothing may go back to it.
        half = comeback.half_written(self.store, current.id)
        # While it still runs: what cannot be downloaded changes nothing.
        if self.built is not None:
            await self.built.ensure_workload(target, side.host_id)
        await self._prepared(target, missing=False, start=False)
        kept_old: list[dict[str, Any]] = []
        if keep_old and half is not None:  # its mark stays as it is until the copy is made
            kept_old = await self._kept_aside(current, record, side, said)
        if half is not None:  # the state from before that job stays the one to go back to
            await comeback.put(
                self.write,
                half.model_copy(update={"key": inflight.key(), "asks": False, "job": ""}),
            )
        elif safety is not None or unsaved:  # else there is no state to come back to
            await comeback.put(
                self.write, self._restore_mark(current, target, safety, was_well=was_well)
            )
        if keep_old and half is None:  # marked: cut off here, it is started again
            kept_old = await self._kept_aside(current, record, side, said)
        begins()
        await self._state(current.id, WorkloadState.RESTORING)
        try:
            await self._replace(current, target, record, storage, missing=True, said=said)
        except BaseException as exc:
            if not isinstance(exc, Exception) and not inflight.ended():
                raise  # the service stops: `recover` finds it
            if half is None and not unsaved:
                undo = self._undo_restore(current, target, safety, side, exc, was_well, said)
            else:
                undo = self._leave_half_written(current, exc)
            message = await inflight.to_the_end(undo)
            if isinstance(exc, asyncio.CancelledError):
                raise  # the job was ended: it says so
            raise RuntimeError(message) from exc
        await comeback.clear(self.write, current.id)
        done = tr("Restored to the backup of {when:%Y-%m-%d %H:%M}.", when=record.created_at)
        target.state = WorkloadState.RUNNING
        if _stopped(current):  # it ran to be checked; a person wants it stopped
            await self._rest(target, side)
            target.state = WorkloadState.STOPPED
            done = tr("{done} It was stopped and stays stopped.", done=done)
        if kept_old:
            done = i18n.joined(
                [
                    done,
                    tr(
                        "What was there before is kept until {when} on the server it ran on.",
                        when=str(kept_old[0]["until"])[:10],
                    ),
                ],
                " ",
            )
        target.has_data = True
        target.never_held_data = False
        target.kept_volumes = []
        target.message = done
        target.remember_texts("message")
        await self.write(
            {
                "op": "put",
                "kind": "workload",
                "id": target.id,
                "data": target.model_dump(mode="json"),
            }
        )
        out = {"safety_backup": safety.id if safety else "", **self.kept_here(safety)}
        if kept_old:
            texts = [aside.how_to_get_back(self.store, kept_old)] if kept_old else []
            out[NOTE] = i18n.joined(texts, " ")
        return out

    async def keeps_old(self, backup_id: str) -> dict[str, Any]:
        """Whether a restore of this backup can keep what it overwrites, as measured now:
        {"why": ""}, or why not (`aside.measure`, "guest": not for this runtime)."""
        record = self.record(backup_id)
        current = self.workload(record.workload_id)
        if not backends.traits_of(current.runtime).volumes_on_host:
            return {"why": "guest"}
        side = self.side(current.host_id or "")[0]
        volumes = await self._overwritten(current, record, side)
        if not volumes:
            return {"why": "none"}
        return await aside.measure(side.runner, list(volumes.values()))

    def copies_to_put_back(self, current: Workload, ident: str) -> list[dict[str, Any]]:
        """The kept copies of the restore `ident` is one of, if all of them can be put back
        where the application is now."""
        found = aside.entry(self.store, current.id, ident)
        gone = tr("This copy no longer exists.")
        if found is None:
            raise RuntimeError(gone)
        together = aside.members(self.store, found)
        whole = [
            e for e in together if e["complete"] and datetime.fromisoformat(e["until"]) > utcnow()
        ]
        if not whole:
            raise RuntimeError(gone)
        there = {str(e["name"]) for e in whole}
        wanted = {str(n) for e in together for n in e.get("names", [e["name"]])}
        if missing := sorted(wanted - there):
            raise RuntimeError(
                tr(
                    "Of the copies of that restore, “{names}” is no longer there, so nothing was "
                    "changed. The others can be put back by hand, as the operations guide says.",
                    names=", ".join(missing),
                )
            )
        if found["host"] != current.host_id:
            raise RuntimeError(
                tr(
                    "This copy is on {machine}, and the application no longer runs there.",
                    machine=name_of(self.store, str(found["host"])),
                )
            )
        if not backends.traits_of(current.runtime).volumes_on_host:
            raise RuntimeError(tr("A copy cannot be put back into this kind of application."))
        return whole

    async def keeps_before_put_back(self, workload_id: str, ident: str) -> dict[str, Any]:
        """Whether what the copies would overwrite can be kept, as `keeps_old` says it.
        Raises when they cannot be put back at all."""
        current = self.workload(workload_id)
        found = self.copies_to_put_back(current, ident)
        side = self.side(current.host_id or "")[0]
        machine = name_of(self.store, current.host_id or "")
        half = comeback.half_written(self.store, current.id) is not None
        looked = await aside.look_back(side.runner, current.id, found, not half, machine)
        return {"why": "half"} if half else looked

    async def put_back(
        self,
        workload_id: str,
        ident: str,
        *,
        keep_old: bool = False,
        said: Callable[[str], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """Put the copies of one restore back (#1265): the application is stopped, what it
        holds now is kept like before a restore (`keep_old`: and the person was told so),
        the copies go into their places, and it is started again if it ran."""
        current = self.workload(workload_id)
        try:
            found = self.copies_to_put_back(current, ident)
        except RuntimeError as exc:
            raise self._as_it_was(current, exc) from exc
        if held := comeback.held(self.store, current.id):
            raise Untouched(held)
        side = self.side(current.host_id or "")[0]
        machine = name_of(self.store, current.host_id or "")
        backend = backend_for(current)
        there = {str(e["name"]): f"opstend-{current.id}-{e['name']}" for e in found}
        for name, volume in there.items():
            if not await backend.volume_exists(side.runner, volume):
                gone = tr("The application has no data of the name “{name}” any more.", name=name)
                raise self._as_it_was(current, gone)
        # Asked before anything is stopped: what the host will not do leaves it running.
        try:
            looked = await aside.look_back(side.runner, current.id, found, keep_old, machine)
        except RuntimeError as exc:
            raise self._as_it_was(current, exc) from exc
        if keep_old and looked.get("why"):
            full = tr("there is no room to keep what is there now any more")
            raise self._as_it_was(current, full)
        half = comeback.half_written(self.store, current.id)
        if half is not None:
            # A half written state is no state to keep, and the person is told so.
            if keep_old:
                changed = tr("what is there is half written by now; ask for this again")
                raise self._as_it_was(current, changed)
            await self._make_again(current)
        ran = (
            half.was_running
            if half is not None
            else current.state not in (WorkloadState.STOPPED, WorkloadState.FAILED)
        )
        runs = ran and not current.keep_stopped
        if half is None:  # cut off before anything is written: it is started again
            mark = self._restore_mark(current, current, None, was_well=runs)
            await comeback.put(self.write, mark.model_copy(update={"was_running": runs}))
        else:
            now = {"key": inflight.key(), "asks": False, "job": ""}
            await comeback.put(self.write, half.model_copy(update=now))
        kept: list[dict[str, Any]] = []
        try:
            if said:
                await said(tr("Stopping the application and putting the copy back."))
            await self._state(current.id, WorkloadState.RESTORING)
            units = backend.units(current)
            ask = getattr(backend, "stop_time", None)
            grace = await ask(side.runner, units) if ask else 30
            await backups._stop(side.runner, current, units, grace)
            if keep_old:
                kept = await aside.keep(
                    self.write, self.store, side.runner, current.id, current.host_id or "", there
                )
        except BaseException as exc:
            if isinstance(exc, Exception) or inflight.ended():
                await inflight.to_the_end(self._untouched(current, side, marked=half is None))
            if isinstance(exc, Exception) and self._is_back(current):
                raise Untouched(exc.args[0]) from exc
            raise
        await comeback.advance(self.write, self.store, current.id, comeback.Phase.WRITING)
        try:
            await aside.put_back(side.runner, current.id, found, machine)
        except aside.Untouched as exc:
            await inflight.to_the_end(self._untouched(current, side, marked=half is None))
            if not self._is_back(current):
                raise
            raise self._as_it_was(current, exc) from exc
        except BaseException as exc:
            if not isinstance(exc, Exception) and not inflight.ended():
                raise  # the service stops: `recover` finds it
            message = await inflight.to_the_end(self._half_put_back(current, found, kept, exc))
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise RuntimeError(message) from exc
        await comeback.clear(self.write, current.id)
        texts = [aside.how_to_get_back(self.store, kept)] if kept else []
        until = str(found[0]["until"])[:10]
        done = tr(
            "The data from before the restore is back in “{name}”. The copy of it is kept "
            "until {when}.",
            name=aside.names(found),
            when=until,
        )
        if runs:
            try:
                await backups._start(side.runner, current)
                outcome = await trials.observe(current, side.runner, [], trials.SETTLE_SECONDS)
                if not outcome.ok:
                    raise RuntimeError(outcome.error)
            except Exception as exc:
                failed = tr(
                    "The copy was put back, but the application does not start with it "
                    "({error}). The one just put back ({put}) stays until {when}.",
                    error=i18n.said(exc, 300).rstrip("."),
                    put=", ".join(aside.PREFIX + e["id"] for e in found),
                    when=until,
                )
                message = i18n.joined([failed, *texts], " ")
                await self._state(current.id, WorkloadState.FAILED, message)
                raise RuntimeError(message) from exc
            await self._state(current.id, WorkloadState.RUNNING, done)
        else:
            state = (
                WorkloadState.STOPPED if current.state != WorkloadState.FAILED else current.state
            )
            await self._state(current.id, state, done)
        return {NOTE: i18n.joined([done, *texts], " ")}  # what happened comes first

    def _is_back(self, current: Workload) -> bool:
        """Whether nothing of the job is left: what was stopped for it runs again."""
        return self.store.get(comeback.KIND, current.id) is None

    def _as_it_was(self, current: Workload, why: Any) -> Untouched:
        """Putting back changed nothing, said so that nobody goes looking for harm."""
        error = i18n.said(why, 300) if isinstance(why, BaseException) else why
        if current.keep_stopped or current.state in (WorkloadState.STOPPED, WorkloadState.FAILED):
            return Untouched(tr("Nothing was changed: {error}", error=error))
        return Untouched(
            tr("Nothing was changed and {name} is running: {error}", name=current.name, error=error)
        )

    async def _half_put_back(
        self,
        current: Workload,
        found: list[dict[str, Any]],
        kept: list[dict[str, Any]],
        exc: BaseException,
    ) -> str:
        await comeback.left_to_a_person(self.write, self.store, current.id)
        message = tr(
            "Putting the copy back did not finish ({error}). The application stays stopped and "
            "the copy is kept until {when}. Put it back again.",
            error=(
                tr("The job was ended.").rstrip(".")
                if isinstance(exc, asyncio.CancelledError)
                else i18n.said(exc, 300).rstrip(".")
            ),
            when=str(found[0]["until"])[:10],
        )
        if kept:  # what was there before this job is still there, too
            message = i18n.joined([message, aside.how_to_get_back(self.store, kept)], " ")
        await self._state(current.id, WorkloadState.FAILED, message)
        return message

    async def delete_aside(self, workload_id: str, ident: str) -> dict[str, Any]:
        """Remove the kept copies of one restore before their week is over."""
        found = aside.entry(self.store, workload_id, ident)
        if found is None:
            raise RuntimeError(tr("This copy no longer exists."))
        # Due from now on: what does not go through here, the next round does.
        due = [
            await aside.expire(self.write, self.store, e) for e in aside.members(self.store, found)
        ]
        try:
            for e in due:
                await aside.remove(self.write, self.store, self.side(e["host"])[0].runner, e)
        except Exception as exc:
            raise RuntimeError(
                tr(
                    "The copy could not be deleted now; OpsTend tries again: {error}",
                    error=i18n.said(exc, 300),
                )
            ) from exc
        return {}

    async def _kept_aside(
        self,
        current: Workload,
        record: Backup,
        side: Side,
        said: Callable[[str], Awaitable[None]] | None,
    ) -> list[dict[str, Any]]:
        """Stop the application and copy aside what the restore is about to overwrite."""
        backend = backend_for(current)
        if said:
            await said(tr("Keeping a copy of the data there now before it is overwritten."))
        await self._state(current.id, WorkloadState.RESTORING)
        units = backend.units(current)
        ask = getattr(backend, "stop_time", None)  # a database may take minutes to close
        grace = await ask(side.runner, units) if ask else 30
        await backups._stop(side.runner, current, units, grace)
        return await aside.keep(
            self.write,
            self.store,
            side.runner,
            current.id,
            current.host_id or "",
            await self._overwritten(current, record, side),
        )

    async def _overwritten(self, current: Workload, record: Backup, side: Side) -> dict[str, str]:
        """The volumes on the host that a restore of `record` would write over."""
        backend = backend_for(current)
        if not backends.traits_of(current.runtime).volumes_on_host:
            return {}
        found = {c.name: f"opstend-{current.id}-{c.name}" for c in record.volumes}
        return {
            name: volume
            for name, volume in found.items()
            if await backend.volume_exists(side.runner, volume)
        }

    async def _rest(self, w: Workload, side: Side) -> None:
        """Stop it again after it was started to be checked."""
        backend = backend_for(w)
        units = backend.units(w)
        await self.policy(w, side.runner, units, "no")
        await backend.stop(side.runner, units, grace=30, check=True)

    async def _leave_half_written(self, current: Workload, exc: BaseException) -> str:
        """A restore onto half written data failed: there is nothing good to undo it to."""
        await comeback.left_to_a_person(self.write, self.store, current.id)
        message = tr("Restoring failed: {error}", error=i18n.said(exc, 300))
        await self._state(current.id, WorkloadState.FAILED, message)
        return message

    async def _undo_restore(
        self,
        current: Workload,
        target: Workload,
        safety: Backup | None,
        side: Side,
        exc: BaseException,
        was_well: bool,
        said: Callable[[str], Awaitable[None]] | None,
    ) -> str:
        """Take back a restore that did not finish; returns what to say of it."""
        why = (
            tr("The job was ended.")
            if isinstance(exc, asyncio.CancelledError)
            else i18n.said(exc, 300)
        )
        if safety is None:
            # Nothing was there before. Half-filled volumes must not stay: they would
            # pass for the application's data (see backups.data_is_gone).
            await backend_for(target).remove(target, side.runner, purge=True)
            message = tr("Restoring failed: {error}", error=why)
            await self._state(current.id, WorkloadState.FAILED, message)
            return message
        log.warning("restore of %s failed, going back: %s", current.id, why)
        try:
            await self._replace(
                target, current, safety, self.storage(safety),
                back=True, check=was_well, said=said,
            )  # fmt: skip
            if _stopped(current):
                await self._rest(current, side)
        except Exception as again:
            log.warning("going back after the restore of %s failed: %s", current.id, again)
            message = tr(
                "Restoring failed, and so did going back. The data before the attempt is in the backup of {when:%Y-%m-%d %H:%M}. Restoring: {why} Going back: {again}",
                when=safety.created_at,
                why=why,
                again=i18n.said(again, 300),
            )
            await self._state(current.id, WorkloadState.FAILED, message)
            await comeback.left_to_a_person(self.write, self.store, current.id)
            raise RuntimeError(message) from again
        await comeback.clear(self.write, current.id)
        await self._state(current.id, current.state)
        if not was_well and not _stopped(current):
            return tr(
                "Restoring failed; the data and the version from before are back: {error}",
                error=why,
            )
        return tr("Restoring failed; the application runs as before: {error}", error=why)

    async def recover(self, busy: set[str]) -> None:
        """End what no job works on any more. `busy` names what running jobs touch."""
        await aside.sweep(self.write, self.store, lambda h: self.side(h)[0].runner, busy)
        for doc in self.store.list(backups.SANDBOX):
            if f"workload/{doc.get('workload')}" in busy:
                continue
            try:
                sandbox = Workload.model_validate(doc["sandbox"])
                runner = self.side(sandbox.host_id or "")[0].runner
                await backend_for(sandbox).remove(sandbox, runner, purge=True)
            except Exception as exc:
                _stays(str(doc.get("id")), exc)
                continue
            _LEFT.pop(str(doc.get("id")), None)
            await self.write({"op": "delete", "kind": backups.SANDBOX, "id": doc["id"]})
        for doc in self.store.list(KIND):
            if doc.get("sandbox") and f"workload/{doc['workload_id']}" not in busy:
                record = Backup.model_validate(doc)
                sandbox = Workload.model_validate(record.sandbox)
                try:
                    runner = self.side(sandbox.host_id or "")[0].runner
                    await backend_for(sandbox).remove(sandbox, runner, purge=True)
                except Exception as exc:
                    _stays(f"of backup {record.id}", exc)
                    continue
                _LEFT.pop(f"of backup {record.id}", None)
                record.sandbox = None
                await self.save(record)
        for doc in self.store.list(KIND):
            if doc["state"] != "running" or f"workload/{doc['workload_id']}" in busy:
                continue
            record = Backup.model_validate(doc)
            record.state = "failed"
            record.error = tr("The backup was interrupted.")
            try:
                key = await self.key(record.workload_id)
                await backups.delete(record, self.storage(record).runner, key)
            except Exception:
                log.warning("could not remove the partial backup %s", record.id, exc_info=True)
            await self.save(record)
        for doc in self.store.list("workload"):
            if f"workload/{doc['id']}" in busy:
                continue
            if doc.get("state") == WorkloadState.BACKING_UP and doc.get("keep_stopped"):
                # It was stopped before the backup, which leaves it so.
                await self._state(doc["id"], WorkloadState.STOPPED)
            elif doc.get("state") == WorkloadState.BACKING_UP:
                # The copy may have left it stopped.
                try:
                    w = self.workload(doc["id"])
                    runner = self.side(w.host_id or "")[0].runner
                    backend = backend_for(w)
                    for name in backend.units(w):
                        await backend.start_all(runner, [name], check=False)
                except Exception:  # its host is out of reach: the next round tries again
                    log.warning("could not start %s again", doc["id"], exc_info=True)
                    continue
                await self._state(w.id, WorkloadState.RUNNING)
            elif doc.get("state") == WorkloadState.RESTORING:
                await self._state(
                    doc["id"],
                    WorkloadState.FAILED,
                    tr("Restoring was interrupted. Restore a backup again."),
                )

    async def say_what_was_not_written_back(self) -> tuple[str, str] | None:
        """OpsTend stopped between a restore of OpenBao and the writing back of the
        younger entries: its values were in memory only. The application says their names
        and where they are; returns the job and the same words for it."""
        kept = json.loads(self.store.meta(secrets_carry.CARRY) or "null")
        if not kept or secrets_carry.pending(self.store):
            return None
        workload = str(kept.get("workload"))
        job = self.store.get("job", str(kept.get("job"))) or {}
        since = datetime.fromisoformat(str(job.get("created_at") or utcnow().isoformat()))
        # The backup this job took.
        before = [
            b
            for b in self.records(workload)
            if b.kind == BackupKind.BEFORE_RESTORE and b.good and b.created_at >= since
        ]
        doc = self.store.get("workload", workload)
        said = None
        message = ""
        if doc and not kept.get("replacing"):
            message = tr(
                "The restore of OpenBao was cut off before anything was put back: OpenBao is as it was. Unseal it if it is sealed."
            )
        elif doc and before and kept.get("paths"):
            names = secrets_carry.listed(self.store, list(kept.get("paths") or []))
            message = secrets_carry.cut_off(names, before[0].created_at)
        if doc and message:
            await self._state(workload, WorkloadState(doc["state"]), message)
            said = (str(kept.get("job")), message)
        await self.write({"op": "meta", "key": secrets_carry.CARRY, "value": "null"})
        return said

    async def recover_elsewhere(
        self, workload_id: str, backup_id: str, host_id: str
    ) -> dict[str, Any]:
        """Start the application on `host_id` because its host is gone: from a backup, or
        simply anew when it keeps no data.
        """
        record = self.record(backup_id) if backup_id else None
        if record and record.state != "complete":
            raise RuntimeError(tr("This backup is not complete."))
        current = self.workload(record.workload_id if record else workload_id)
        if record is None and backups.data_volumes(current):
            raise RuntimeError(tr("This application keeps data; choose a backup."))
        if host_id == current.host_id:
            raise RuntimeError(tr("Choose another host."))
        if any(
            n.get("host_id") == current.host_id and n.get("state") != NodeState.DOWN
            for n in self.store.list("node")
        ):
            # Starting it twice would let the returning copy's fence remove the original.
            raise RuntimeError(tr("Its host answers. Move the application instead."))
        storage = self.storage(record) if record else None
        side, host = self.side(host_id)
        target = restored(current, record) if record else current.model_copy(deep=True)
        target.host_id = host_id
        target.keep_stopped = False  # it is started there: that is what was asked for
        devices, missing = match_devices(target.devices, host.devices, target.id)
        if missing:
            raise RuntimeError("; ".join(missing))
        peers = {x["id"]: Workload.model_validate(x) for x in self.store.list("workload")}
        others = [x for x in peers.values() if x.id != target.id]
        target.host_ports = await manager.place_ports(target, host, side.runner, others)
        if stood := self.store.get("host", current.host_id or ""):
            before = clone_address.told(current, str(stood.get("address") or ""))
            clone_address.follow(target, host.address, before)
        await self._state(current.id, WorkloadState.RESTORING)
        begun = False  # whether anything of the application may have been made on this host
        try:
            await requirements.verify(target, host, side.runner)
            if target.address:
                from opstend.workloads.move import _address

                # Refused if anything still answers there: then the old copy is alive.
                await _address(side.runner, "check", target.address)
            backend = backend_for(target)
            plan = backend.create_plan(
                target,
                target.bind(host.address),
                devices,
                peers,
                start=record is None,
                restart="always" if record is None else "no",
                dns=side.dns,
            )
            begun = True
            await backend.execute(plan, side.runner, self.vault)
            if record is not None and storage is not None:
                if target.address:
                    await _address(side.runner, "add", target.address)
                key = await self.key(record.workload_id)
                always = functools.partial(
                    self.policy, target, side.runner, backend.units(target), "always"
                )
                await backups.restore(
                    record, target, side, storage, self.pull, key=key, before_start=always
                )
            else:
                outcome = await trials.observe(
                    target, side.runner, [], bind=target.address or side.address
                )
                if not outcome.ok:
                    raise RuntimeError(explain(outcome))
        except Exception as exc:
            # Before that, what bears these names here was not made now: it stays.
            if begun:
                await backend_for(target).remove(target, side.runner, purge=True)
            # Its old host is gone: it is not running, whatever it said before.
            message = tr(
                "Its host is gone, and starting it on {host} did not work: {error}",
                host=host.name,
                error=i18n.said(exc, 300),
            )
            await self._state(current.id, WorkloadState.FAILED, message)
            failed = self.workload(current.id)
            failed.recovery_failed = {**failed.recovery_failed, host_id: str(exc)[:200]}
            await self.write(
                {
                    "op": "put",
                    "kind": "workload",
                    "id": failed.id,
                    "data": failed.model_dump(mode="json"),
                }
            )
            raise RuntimeError(message) from exc
        done = (
            tr(
                "Started on {host} from the backup of {when:%Y-%m-%d %H:%M}.",
                host=host.name,
                when=record.created_at,
            )
            if record
            else tr("Started on {host}.", host=host.name)
        )
        target.state = WorkloadState.RUNNING
        target.message = done
        target.remember_texts("message")
        old = current.host_id or ""
        target.abandoned_on = sorted({*current.abandoned_on, old} - {host_id, ""})
        target.recovery_failed = {}
        await self.write(
            {
                "op": "put",
                "kind": "workload",
                "id": target.id,
                "data": target.model_dump(mode="json"),
            }
        )
        return {"from": old, "to": host_id}

    async def _prepared(
        self, target: Workload, *, missing: bool, **how: Any
    ) -> tuple[Any, list[Any], Side]:
        """Plan the containers of `target` and download their images, before anything is
        taken down (`comeback.fetch`): the backend, the rest of the plan, the host."""
        side, host = self.side(target.host_id or "")
        devices, missing_devices = match_devices(target.devices, host.devices, target.id)
        if missing_devices:
            raise RuntimeError("; ".join(missing_devices))
        peers = {x["id"]: Workload.model_validate(x) for x in self.store.list("workload")}
        backend = backend_for(target)
        plan = backend.create_plan(
            target, target.bind(host.address), devices, peers, dns=side.dns, **how
        )
        run = functools.partial(backend.execute, runner=side.runner, vault=self.vault)
        rest = await comeback.fetch(plan, side.runner, run, missing=missing)
        return backend, rest, side

    async def _replace(
        self,
        current: Workload,
        target: Workload,
        record: Backup,
        storage: Side,
        *,
        back: bool = False,
        missing: bool = False,
        check: bool = True,
        said: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        """Swap the containers for those of `target` and fill their volumes from `record`.
        `back`: the way back, to the state from before the job: it needs no newer image than
        the one that is there. `missing`: the images were downloaded for this change."""
        if self.built is not None:  # images built from source come along first
            await self.built.ensure_workload(target, self.side(target.host_id or "")[0].host_id)
        # Without `always` until the data is there: a restart of the computer must not
        # start it on half written data.
        backend, plan, side = await self._prepared(
            target, missing=missing or back, start=False, restart="no"
        )
        await backend_for(current).remove(current, side.runner, purge=False)
        await backend.execute(plan, side.runner, self.vault)
        if target.address:
            from opstend.workloads.move import _address

            await _address(side.runner, "add", target.address)
        key = await self.key(record.workload_id)
        await comeback.advance(self.write, self.store, target.id, comeback.Phase.WRITING)
        always = functools.partial(
            self.policy, target, side.runner, backend.units(target), "always"
        )

        async def start() -> None:  # the data is there: what follows is the waiting
            await always()
            if said:
                await said(_waiting(back, check))

        await backups.restore(
            record, target, side, storage, self.pull, key=key, before_start=start, check=check
        )
        await self._pass_on(target)
        # What was written back is the old data again, or ran as what is new.
        after = comeback.Phase.DOWN if back else comeback.Phase.STARTED
        await comeback.advance(self.write, self.store, target.id, after)


def _waiting(back: bool, check: bool) -> str:
    """What a restore says while the application comes up."""
    minutes = math.ceil((manager.ATTEMPTS + manager.STARTING_ATTEMPTS) * manager.PAUSE / 60)
    if not back:
        return trn(
            "Starting with the restored data; waiting up to {count} minute for it to answer.",
            "Starting with the restored data; waiting up to {count} minutes for it to answer.",
            count=minutes,
        )
    if not check:
        return tr("Putting back what was there before.")
    return trn(
        "Putting back what was there before; waiting up to {count} minute for it to answer.",
        "Putting back what was there before; waiting up to {count} minutes for it to answer.",
        count=minutes,
    )


async def _runs_well(w: Workload, side: Side) -> bool:
    """A short look; in doubt it does not run well, which only makes the way back milder."""
    try:
        look = trials.observe(w, side.runner, [], LOOK_SETTLE)
        return (await asyncio.wait_for(look, LOOK_SECONDS)).ok
    except TimeoutError:
        return False


def _stopped(w: Workload) -> bool:
    return w.keep_stopped or w.state == WorkloadState.STOPPED


def restored(current: Workload, record: Backup) -> Workload:
    """The application as it was in the backup, in its present place and with the access
    it has today."""
    then = record.snapshot()
    data = sizing.carried(access_today.keep(then, current), current).model_dump()
    for key in (
        "host_id",
        "address",
        "devices",
        "backup",
        "updates",
        "recovery",
        "abandoned_on",
        "created_at",
        "has_data",
        "host_ports",
        "listen_all",
    ):
        data[key] = current.model_dump()[key]
    data["chosen_ports"] = dict(current.chosen_ports)  # not in the dump while empty
    # Where it runs now belongs to its place too, not to the backup.
    data.update(runtime=current.runtime, guest=current.guest)
    data.update(state=WorkloadState.RUNNING, message="", i18n=current.i18n, tests=then.tests)
    return Workload.model_validate(data)


# What restic says when the repository or what it gave back is broken, not merely out of reach.
_DAMAGE = re.compile(
    r"[Dd]amaged pack|repository contains errors|ciphertext verification failed|hash mismatch"
    r"|invalid data returned|may be damaged"
)


def _stored_as(record: Backup, sent: dict[str, Any]) -> str:
    """The id a copy carries in its location. Where a record was fetched from, that is
    still the backup it was made of; a copy sent from here has its own, and names the
    checksum of the record that went with it."""
    if "record_sha256" in sent:
        return record.id
    return record.fetched_from or record.id


class _Damaged(outside.Refused):
    """A location that gave back something else than what was stored there."""


def _failed_check(exc: BaseException, place: str) -> dict[str, Any]:
    """What is kept of a check that did not pass."""
    return {
        "at": utcnow().isoformat(),
        "error": _check_reason(exc, place),
        "damaged": isinstance(exc, _Damaged),
    }


def _check_reason(exc: BaseException, place: str) -> str:
    """Why a check did not pass, in words a person can act on."""
    kind = getattr(exc, "kind", "")
    if kind == "mismatch":
        return tr(
            "The copy in {place} is not the one OpsTend saved there. Do not restore from "
            "it; check who can write to this storage, and add an empty folder or bucket as "
            "a new storage location.",
            place=place,
        )
    if kind == "lacking":
        return tr(
            "The copy in {place} lacks data it was saved with: the repository there was "
            "repaired and what was lost is gone from it. Do not rely on this copy.",
            place=place,
        )
    if kind == "gone":
        return tr(
            "The copy is no longer in {place}. Check what deletes files there; the next "
            "backup is sent there as usual.",
            place=place,
        )
    return _reason(exc)


def _reason(exc: BaseException) -> str:
    if isinstance(exc, asyncio.CancelledError):  # says nothing of itself: the job was ended
        return tr("The backup was interrupted.")
    first = exc.args[0] if exc.args else None
    return first if isinstance(first, str) else str(exc)[:300]
