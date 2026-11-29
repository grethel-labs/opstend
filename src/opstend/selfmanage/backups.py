"""When applications are backed up and their backups are proven to restore.

* An application with data is due when its newest good backup is older than its
  interval. Daily and rarer backups wait for the night, because the application
  stops for a moment; one that is badly overdue (the machine was off at night) runs
  right away.
* The newest backup is restore-tested every few days.
* A restore test that failed needs a person: until a test passes again, OpsTend says so.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from opstend.core.jobs import Step
from opstend.core.policy import Category
from opstend.i18n import tr
from opstend.selfmanage.proposal import Proposal
from opstend.workloads.backups import Backup, data_volumes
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
) -> list[Proposal]:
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
    return out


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
    if not w.backup.enabled or not w.backup.test_every_days or not complete:
        return []
    if complete[0].restore_test is not None:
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
                    params={"workload": w.id, "backup": complete[0].id},
                )
            ],
            key=f"restore-test:{w.id}",
            # Its own pause: the backup that just ran must not hold up its own test.
            budget=f"restore-test:{w.id}",
        )
    ]
