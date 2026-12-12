"""When applications are backed up and their backups are proven to restore.

* An application with data is due when its newest good backup is older than its
  interval. Daily and rarer backups wait for the night, because the application
  stops for a moment; one that is badly overdue (the machine was off at night) runs
  right away.
* The newest backup of the application as it runs now is restore-tested every few
  days. A test that waited while the application was updated or moved, and finds its
  backup gone or the application on other images, is skipped and says why; it is no
  failure (see `BackupOps.why_not_test`).
* A restore test that failed needs a person: until a test passes again, OpsTend says so.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from opstend.core.jobs import Step
from opstend.core.policy import Category
from opstend.i18n import tr
from opstend.selfmanage.proposal import Proposal
from opstend.workloads import locations
from opstend.workloads.backups import Backup, BackupKind, data_volumes, images
from opstend.workloads.models import Environment, Workload, WorkloadState

NIGHT = range(1, 5)  # local hours
RETRY = timedelta(hours=6)  # after a backup that did not work


def _night(now: datetime, timezone: str) -> bool:
    return now.astimezone(ZoneInfo(timezone)).hour in NIGHT


def propose(
    workloads: list[dict[str, Any]],
    records: list[dict[str, Any]],
    now: datetime,
    timezone: str,
    name: Callable[[str], str],
    backup_targets: list[tuple[str, str, set[str]]] | None = None,
    legacy: tuple[str, str] | None = None,
) -> list[Proposal]:
    """`backup_targets`: the storage locations backups go to, each as (id, name, the nodes
    that may copy there and reach it). `legacy`: the id and description of the location
    the single storage of earlier versions became; its proposals keep their old keys, so
    that a retry pause under way survives the update.
    """
    out: list[Proposal] = []
    backups = [Backup.model_validate(d) for d in records]
    for doc in workloads:
        w = Workload.model_validate(doc)
        if (
            w.environment != Environment.PRODUCTION
            or w.state not in (WorkloadState.RUNNING, WorkloadState.STOPPED)
            or not data_volumes(w)
        ):
            continue
        mine = sorted(
            (b for b in backups if b.workload_id == w.id),
            key=lambda b: b.created_at,
            reverse=True,
        )
        if any(b.state == "running" for b in mine):
            continue
        out += _due(w, mine, now, timezone, name)
        out += _tests(w, mine, now, name)
        for where in backup_targets or []:
            if _asked(w, where[0]):
                out += _outside(w, mine, now, name, where, legacy)
    return out


def _asked(w: Workload, location_id: str) -> bool:
    """Whether the application's policy asks for a copy in this location."""
    return w.backup.outside == "all" or (
        w.backup.outside != "none" and location_id in w.backup.outside
    )


def _outside(
    w: Workload,
    mine: list[Backup],
    now: datetime,
    name: Callable[[str], str],
    where: tuple[str, str, set[str]],
    legacy: tuple[str, str] | None,
) -> list[Proposal]:
    """The newest backup belongs outside the fleet, once per storage location."""
    location_id, place, nodes = where
    old = legacy is not None and legacy[0] == location_id
    newest = next(
        (b for b in mine if b.state == "complete" and (not nodes or b.node_id in nodes)), None
    )
    if newest is None:
        return []
    # A copy in the shape from before storage locations counts for the location it names.
    last = locations.copy_state_of(
        newest.model_dump(mode="json"), location_id, legacy[1] if legacy and old else None
    )
    if last.get("state") == "copied":
        return []
    if not nodes:
        # Nothing can be done until a machine of yours reaches it: a person should know.
        return [
            Proposal(
                Category.BACKUP,
                f"workload/{w.id}",
                tr("The backup of {name} cannot go to {place}", name=name(w.id), place=place),
                tr("None of your machines can reach {place} right now", place=place),
                [],
                key=f"copy:{w.id}:{location_id}",
            )
        ]
    key = f"copy:{w.id}:{location_id}"
    if last.get("state") == "failed" and now - datetime.fromisoformat(last["at"]) < RETRY:
        return [
            Proposal(
                Category.BACKUP,
                f"workload/{w.id}",
                tr("The backup of {name} is not outside the fleet", name=name(w.id)),
                str(last.get("error", ""))[:300],
                [],
                key=f"offsite:{w.id}" if old else key,
            )
        ]
    if old and legacy is not None:  # the key as before storage locations
        key = f"offsite:{newest.id}:{hashlib.sha256(legacy[1].encode()).hexdigest()[:8]}"
    return [
        Proposal(
            Category.BACKUP,
            f"workload/{w.id}",
            tr("Copy the backup of {name} outside the fleet", name=name(w.id)),
            tr("so that it survives the loss of your machines"),
            [
                Step(
                    action="workload.offsite_push",
                    params={"workload": w.id, "backup": newest.id, "location": location_id},
                )
            ],
            key=key,
            # Its own budget: the pause after another copy must not hold up this one.
            budget=key,
        )
    ]


def _due(
    w: Workload,
    mine: list[Backup],
    now: datetime,
    timezone: str,
    name: Callable[[str], str],
) -> list[Proposal]:
    if not w.backup.enabled:
        return []
    interval = timedelta(hours=w.backup.every_hours)
    good = next((b for b in mine if b.state == "complete"), None)
    # Half an hour of slack, or a daily backup would drift later every night.
    if good and now - good.created_at < interval - timedelta(minutes=30):
        return []
    if mine and mine[0].state == "failed" and now - mine[0].created_at < RETRY:
        return []
    overdue = good is not None and now - good.created_at > interval * 2
    if w.backup.every_hours >= 24 and not overdue and not _night(now, timezone):
        return []
    return [
        Proposal(
            Category.BACKUP,
            f"workload/{w.id}",
            tr("Back up {name}", name=name(w.id)),
            tr("no backup yet")
            if good is None
            else tr("last backup {last:%Y-%m-%d %H:%M}", last=good.created_at),
            [Step(action="workload.backup", params={"workload": w.id, "kind": "scheduled"})],
            key=f"backup:{w.id}",
        )
    ]


def _tests(
    w: Workload, mine: list[Backup], now: datetime, name: Callable[[str], str]
) -> list[Proposal]:
    complete = [b for b in mine if b.state == "complete"]
    tested = sorted(
        (b.restore_test for b in mine if b.restore_test), key=lambda t: t.at, reverse=True
    )
    if tested and not tested[0].ok:
        # Nothing to run: a person has to look before the backups can be trusted again.
        return [
            Proposal(
                Category.BACKUP,
                f"workload/{w.id}",
                tr("The backup of {name} could not be restored", name=name(w.id)),
                tested[0].detail or tr("The restore test failed"),
                [],
                urgent=True,
                key=f"restore-test:{w.id}",
            )
        ]
    if not w.backup.enabled or not w.backup.test_every_days:
        return []
    # The newest backup of the application as it runs now. Not one an update made: the
    # first is tried with the new version during the update and then removed, the last
    # is the way back to the old version. Not one of other images: after an update it
    # would prove the old version, not today's application; its next backup is tested.
    running = images(w.model_dump(mode="json"))
    newest = next(
        (
            b
            for b in complete
            if b.kind != BackupKind.BEFORE_UPDATE and images(b.workload) in ({}, running)
        ),
        None,
    )
    if newest is None or newest.restore_test is not None:
        return []
    if tested and now - tested[0].at < timedelta(days=w.backup.test_every_days):
        return []
    return [
        Proposal(
            Category.BACKUP,
            f"workload/{w.id}",
            tr("Test restoring the backup of {name}", name=name(w.id)),
            tr("A backup only counts once it has been restored"),
            [
                Step(
                    action="workload.verify_backup",
                    # Scheduled: skipped, not failed, if the application changed meanwhile.
                    params={"workload": w.id, "backup": newest.id, "scheduled": True},
                )
            ],
            key=f"restore-test:{w.id}",
            # Its own pause: the backup that just ran must not hold up its own test.
            budget=f"restore-test:{w.id}",
        )
    ]
