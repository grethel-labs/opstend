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
  One that restored the data but could not start the application, because its downloads
  did not fit beside it (`RestoreTest.not_staged`), is no failure: the backup shows it and
  the next backup is tested on time.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from opstend import i18n
from opstend.core.jobs import Step
from opstend.core.policy import Category
from opstend.i18n import tr
from opstend.selfmanage.proposal import Proposal
from opstend.workloads.backups import Backup, BackupKind, RestoreTest, data_volumes, images
from opstend.workloads.models import Environment, Workload, WorkloadState

NIGHT = range(1, 5)  # local hours
RETRY = timedelta(hours=6)  # after a backup that did not work
CHECK_EVERY = timedelta(days=7)  # a copy outside is read back and checked this often


def _night(now: datetime, timezone: str) -> bool:
    return now.astimezone(ZoneInfo(timezone)).hour in NIGHT


def propose(
    workloads: list[dict[str, Any]],
    records: list[dict[str, Any]],
    now: datetime,
    timezone: str,
    name: Callable[[str], str],
    copy_to_outside: tuple[str, set[str]] | None = None,
) -> list[Proposal]:
    """`copy_to_outside`: with storage outside set up, where it is and which nodes may
    copy backups there.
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
        if copy_to_outside is not None:
            out += _outside(w, mine, now, name, *copy_to_outside)
    return out


def insights(
    workloads: list[dict[str, Any]], records: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Applications whose newest restore test restored the data but could not start the
    application (its downloads did not fit beside it). Not an incident: nothing is wrong
    with the backup. Shown under Operations until a newer test starts the application, or
    fails (then it is an incident, see `_tests`).
    """
    newest: dict[str, RestoreTest] = {}
    for doc in records:
        record = Backup.model_validate(doc)
        test = record.restore_test
        if test is not None and (
            record.workload_id not in newest or newest[record.workload_id].at < test.at
        ):
            newest[record.workload_id] = test
    out = []
    for doc in workloads:
        w = Workload.model_validate(doc)
        test = newest.get(w.id)
        if w.state == WorkloadState.REMOVED or test is None or not test.ok or test.started:
            continue
        out.append(
            {
                "id": f"restore-test:{w.id}",
                "target": f"workload/{w.id}",
                "workload": w.id,
                "severity": "low",
                "title": tr("Restore test of {name}: data restored, not started", name=w.name),
                "detail": i18n.stored(test.detail, test.i18n.get("detail")),
                "at": test.at.isoformat(),
            }
        )
    return out


def _outside(
    w: Workload,
    mine: list[Backup],
    now: datetime,
    name: Callable[[str], str],
    where: str,
    nodes: set[str],
) -> list[Proposal]:
    """The newest backup belongs outside the fleet, once per storage."""
    newest = next((b for b in mine if b.state == "complete" and b.node_id in nodes), None)
    if newest is None:
        return []
    last = newest.outside or {}
    if last.get("to") != where:
        last = {}
    if last.get("state") == "copied":
        return _checked(w, newest, last, now, name)
    if last.get("state") == "failed" and now - datetime.fromisoformat(last["at"]) < RETRY:
        return [
            Proposal(
                Category.BACKUP,
                f"workload/{w.id}",
                tr("The backup of {name} is not outside the fleet", name=name(w.id)),
                tr(
                    "Copying it outside the fleet failed. Details: {details}",
                    details=str(last.get("error", ""))[:300] or "-",
                ),
                [],
                key=f"offsite:{w.id}",
            )
        ]
    copy_key = f"offsite:{newest.id}:{hashlib.sha256(where.encode()).hexdigest()[:8]}"
    return [
        Proposal(
            Category.BACKUP,
            f"workload/{w.id}",
            tr("Copy the backup of {name} outside the fleet", name=name(w.id)),
            tr("so that it survives the loss of your machines"),
            [Step(action="workload.offsite_push", params={"workload": w.id, "backup": newest.id})],
            key=copy_key,
            # Its own budget: the pause after another copy must not hold up this one.
            budget=copy_key,
        )
    ]


def _checked(
    w: Workload, newest: Backup, last: dict[str, Any], now: datetime, name: Callable[[str], str]
) -> list[Proposal]:
    """A copy outside counts once it was read back and checked, and is checked again every
    so often: copies rot, and the storage may lose or change an object."""
    failed = (last.get("verify_failed") or {}).get("at")
    passed = (last.get("verified") or {}).get("at")
    open_failure = bool(failed) and (not passed or str(failed) > passed)
    if open_failure and now - datetime.fromisoformat(str(failed)) < RETRY:
        return [
            Proposal(
                Category.BACKUP,
                f"workload/{w.id}",
                tr("The copy of {name} outside the fleet did not pass its check", name=name(w.id)),
                str(last["verify_failed"].get("error", ""))[:300],
                [],
                urgent=True,
                key=f"offsite-check:{w.id}",
            )
        ]
    if not open_failure and passed and now - datetime.fromisoformat(passed) < CHECK_EVERY:
        return []
    key = f"offsite-check:{newest.id}:{(failed or passed or 'never')[:13]}"
    return [
        Proposal(
            Category.BACKUP,
            f"workload/{w.id}",
            tr("Check the copy of {name} outside the fleet", name=name(w.id)),
            tr("A copy only counts once it was read back and checked"),
            [
                Step(
                    action="workload.offsite_verify", params={"workload": w.id, "backup": newest.id}
                )
            ],
            key=key,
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


def _why(test: RestoreTest) -> str:
    """Why a restore test failed, in each reader's language. A message that is not one
    of OpsTend's own texts (a raw error) is shown as details only."""
    detail = test.stored_text("detail")
    if not detail:
        return tr("The restore test failed")
    if isinstance(detail, i18n.I18nStr):
        return detail
    return tr("The restore test failed. Details: {details}", details=detail[:500])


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
                _why(tested[0]),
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
