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
from opstend.secretstore import ADAPTER as SECRETS_ADAPTER
from opstend.selfmanage.proposal import Proposal
from opstend.workloads import locations
from opstend.workloads.backends import Can, lacks
from opstend.workloads.backups import (
    DIRECTORY_DATA,
    DIRECTORY_FULL,
    Backup,
    BackupKind,
    RestoreTest,
    data_volumes,
    images,
)
from opstend.workloads.models import Egress, Environment, Workload, WorkloadState

NIGHT = range(1, 5)  # local hours
RETRY = timedelta(hours=6)  # after a backup that did not work
CUT_OFF_PAUSE, CUT_OFF_LONGEST = timedelta(minutes=10), timedelta(hours=2)
CHECK_EVERY = timedelta(days=7)  # a copy outside is read back and checked this often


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
    data_changed: dict[str, datetime] | None = None,
    state_to_outside: dict[str, str] | None = None,
    state_to_verify: dict[str, dict[str, Any]] | None = None,
) -> list[Proposal]:
    """`backup_targets`: the storage locations backups go to, each as (id, name, the nodes
    that may copy there and reach it). `legacy`: the id and description of the location
    the single storage of earlier versions became; its proposals keep their old keys, so
    that a retry pause under way survives the update. `data_changed`: applications whose
    newest data was made after their last backup need one at once (see `_due`).
    `state_to_outside`: the newest unsent state copy by storage location.
    """
    out: list[Proposal] = []
    backups = [Backup.model_validate(d) for d in records]
    pending = state_to_outside or {}
    state_sent: set[str] = set()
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
        due = _due(w, mine, now, timezone, name, (data_changed or {}).get(w.id))
        out += _left_without(w, mine, now, name)
        out += due or _first_of_secrets(w, mine, now, name, backup_targets)
        out += _tests(w, mine, now, name)
        for where in backup_targets or []:
            location_id = where[0]
            if not _asked(w, location_id):
                continue
            found = _outside(w, mine, now, name, where, legacy)
            if location_id not in state_sent and (state := pending.get(location_id)):
                send = _state_outside(w, mine, where, state, legacy)
                if send:
                    out += send
                    state_sent.add(location_id)
            if not found and location_id not in state_sent:
                verified = (state_to_verify or {}).get(location_id)
                if verified:
                    found = _state_outside(
                        w, mine, where, verified["name"], legacy, verify=(now, verified)
                    )
                    if found:
                        state_sent.add(location_id)
            out += found
    for ident in (DIRECTORY_DATA, DIRECTORY_FULL):
        # Backups without an application: only their copies outside are OpsTend's to
        # propose here; the Directory's own job makes and thins them.
        mine = sorted(
            (b for b in backups if b.workload_id == ident),
            key=lambda b: b.created_at,
            reverse=True,
        )
        if not mine:
            continue
        kept = Workload(id=ident, name=tr("the Directory"))
        for where in backup_targets or []:
            out += _outside(kept, mine, now, _named(kept), where, legacy)
    out += _state_alone(backup_targets or [], pending, state_to_verify or {}, state_sent)
    return _once(out)


def _named(kept: Workload) -> Callable[[str], str]:
    return lambda _id: kept.name


def _once(proposals: list[Proposal]) -> list[Proposal]:
    """A damaged place is named once, however many copies there were found damaged."""
    seen: set[str] = set()
    out = []
    for p in proposals:
        if p.key and p.key.startswith("offsite-damaged:"):
            if p.key in seen:
                continue
            seen.add(p.key)
        out.append(p)
    return out


def _state_alone(
    targets: list[tuple[str, str, set[str]]],
    pending: dict[str, str],
    held: dict[str, dict[str, Any]],
    carried: set[str],
) -> list[Proposal]:
    """OpsTend's own state does not wait for an application: where no copy of one carries
    it, it is sent by itself. A place that did not take it is named once while it waits."""
    out = []
    for location_id, place, nodes in targets:
        if location_id in carried or not nodes:
            continue
        if state := pending.get(location_id):
            key = f"offsite-state:{state}:{location_id}"
            out.append(
                Proposal(
                    Category.BACKUP,
                    f"storage/{location_id}",
                    tr("Copy OpsTend's own state outside the fleet"),
                    tr("so that a recovery after losing every machine finds what was decided last"),
                    [Step(action="storage.send_state", params={"location": location_id})],
                    key=key,
                    budget=key,
                )
            )
        elif (status := held.get(location_id, {})).get("state") == "failed":
            out.append(
                Proposal(
                    Category.BACKUP,
                    f"storage/{location_id}",
                    tr("OpsTend's own state is not in {place}", place=place),
                    tr(
                        "Copying it outside the fleet failed. Details: {details}",
                        details=str(status.get("error", ""))[:300] or "-",
                    ),
                    [],
                    key=f"offsite-state-failed:{location_id}",
                )
            )
    return out


def _first_of_secrets(
    w: Workload,
    mine: list[Backup],
    now: datetime,
    name: Callable[[str], str],
    targets: list[tuple[str, str, set[str]]] | None,
) -> list[Proposal]:
    """The secrets service holds OpsTend's passwords and keys: its first backup is not left
    for the night. It stops the service for a moment, so a person says when."""
    if w.adapter != SECRETS_ADAPTER or not w.backup.enabled or not targets:
        return []
    if any(b.good for b in mine):
        return []
    if mine and mine[0].state == "failed" and now - mine[0].created_at < RETRY:
        return []
    return [
        Proposal(
            Category.BACKUP,
            f"workload/{w.id}",
            tr("Back up {name}", name=name(w.id)),
            tr(
                "It holds OpsTend's passwords and keys and has no backup yet. The backup stops "
                "it for a moment."
            ),
            [Step(action="workload.backup", params={"workload": w.id, "kind": "scheduled"})],
            ask=True,
            key=f"first-backup:{w.id}",
        )
    ]


def _asked(w: Workload, location_id: str) -> bool:
    """Whether the application's policy asks for a copy in this location."""
    return w.backup.outside == "all" or (
        w.backup.outside != "none" and location_id in w.backup.outside
    )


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


def _state_outside(
    w: Workload,
    mine: list[Backup],
    where: tuple[str, str, set[str]],
    state: str,
    legacy: tuple[str, str] | None = None,
    *,
    verify: tuple[datetime, dict[str, Any]] | None = None,
) -> list[Proposal]:
    """OpsTend's own newest state copy belongs outside the fleet as well, within minutes
    of being made. It travels with the push of one backup that is outside already
    (`state_only`: that backup is not sent again), from a node that may copy there.
    """
    location_id, _, nodes = where
    newest = next((b for b in mine if b.good and b.node_id in nodes), None)
    if newest is None:
        return []
    legacy_description = legacy[1] if legacy and legacy[0] == location_id else None
    if (
        locations.copy_state_of(
            newest.model_dump(mode="json"), location_id, legacy_description
        ).get("state")
        != "copied"
    ):
        return []
    if verify is not None:
        now, status = verify
        at = (location_id, where[1])
        return _checked(w, newest, status, now, lambda _id: w.name, at, state_only=True)
    key = f"offsite-state:{state}:{location_id}"
    return [
        Proposal(
            Category.BACKUP,
            f"workload/{w.id}",
            tr("Copy OpsTend's own state outside the fleet"),
            tr("so that a recovery after losing every machine finds what was decided last"),
            [
                Step(
                    action="workload.offsite_push",
                    params={
                        "workload": w.id,
                        "backup": newest.id,
                        "location": location_id,
                        "state_only": True,
                    },
                )
            ],
            key=key,
            budget=key,
        )
    ]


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
    newest = next((b for b in mine if b.good and (not nodes or b.node_id in nodes)), None)
    if newest is None:
        return []
    # A copy in the shape from before storage locations counts for the location it names.
    last = locations.copy_state_of(
        newest.model_dump(mode="json"), location_id, legacy[1] if legacy and old else None
    )
    if last.get("state") == "copied":
        return _checked(w, newest, last, now, name, (location_id, place)) if nodes else []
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
    if last.get("state") == "failed" and now - datetime.fromisoformat(last["at"]) < _pause(last):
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


def _pause(last: dict[str, Any]) -> timedelta:
    """How long a copy that did not work is left alone. One that was cut off (it counts
    its `tries`) is tried again soon; what the storage or the machine refused, later."""
    if not (tries := last.get("tries")):
        return RETRY
    return min(CUT_OFF_PAUSE * 2 ** min(tries - 1, 10), CUT_OFF_LONGEST)


def _checked(
    w: Workload,
    newest: Backup,
    last: dict[str, Any],
    now: datetime,
    name: Callable[[str], str],
    where: tuple[str, str],
    *,
    state_only: bool = False,
) -> list[Proposal]:
    """A copy outside counts once it was read back and checked, and is checked again every
    so often: copies rot, and the storage may lose or change an object."""
    if last.get("state") != "copied":
        return []
    location_id, place = where
    scope = f"state:{last.get('name')}" if state_only else newest.id
    failed = (last.get("verify_failed") or {}).get("at")
    passed = (last.get("verified") or {}).get("at")
    open_failure = bool(failed) and (not passed or str(failed) > passed)
    if open_failure and now - datetime.fromisoformat(str(failed)) < RETRY:
        if last["verify_failed"].get("damaged"):
            # The check reads the whole repository: one matter of the place, not of each
            # application that keeps copies there (see `_once`).
            return [
                Proposal(
                    Category.BACKUP,
                    f"storage/{location_id}",
                    tr("A copy in {place} is damaged", place=place),
                    str(last["verify_failed"].get("error", "")),
                    [],
                    urgent=True,
                    key=f"offsite-damaged:{location_id}",
                )
            ]
        return [
            Proposal(
                Category.BACKUP,
                f"workload/{w.id}",
                tr("The copy of {name} outside the fleet did not pass its check", name=name(w.id)),
                str(last["verify_failed"].get("error", ""))[:300],
                [],
                urgent=True,
                key=f"offsite-check:{scope}:{location_id}",
            )
        ]
    if not open_failure and passed and now - datetime.fromisoformat(passed) < CHECK_EVERY:
        return []
    key = f"offsite-check:{scope}:{location_id}:{(failed or passed or 'never')[:13]}"
    return [
        Proposal(
            Category.BACKUP,
            f"workload/{w.id}",
            tr(
                "Check the copy of {name} outside the fleet",
                name="OpsTend" if state_only else name(w.id),
            ),
            tr("A copy only counts once it was read back and checked"),
            [
                Step(
                    action="workload.offsite_verify",
                    params={
                        "workload": w.id,
                        "backup": newest.id,
                        "location": location_id,
                        "state_only": state_only,
                    },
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
    changed: datetime | None = None,
) -> list[Proposal]:
    if not w.backup.enabled:
        return []
    interval = timedelta(hours=w.backup.every_hours)
    good = next((b for b in mine if b.good), None)
    # Half an hour of slack, or a daily backup would drift later every night.
    # Data that is hard to make again (a certificate just obtained) is not left for the night.
    stale = changed is not None and (good is None or good.created_at < changed)
    if good and not stale and now - good.created_at < interval - timedelta(minutes=30):
        return []
    if mine and mine[0].state == "failed" and now - mine[0].created_at < RETRY:
        return []
    overdue = stale or (good is not None and now - good.created_at > interval * 2)
    # A Proxmox container stands for the whole of its first copy: that waits for the night.
    first_stands = lacks(w.runtime, Can.READ_WHILE_RUNNING) and good is None
    if (first_stands or (w.backup.every_hours >= 24 and not overdue)) and not _night(now, timezone):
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


def _left_without(
    w: Workload, mine: list[Backup], now: datetime, name: Callable[[str], str]
) -> list[Proposal]:
    """A nightly backup that does not fit is told once by its job; that there is no current
    backup stays an open point until there is one again."""
    last = next((b for b in mine if b.good or b.no_room), None)
    if not w.backup.enabled or last is None or not last.no_room:
        return []
    good = next((b for b in mine if b.good), None)
    if good and now - good.created_at <= timedelta(hours=w.backup.every_hours):
        return []
    return [
        Proposal(
            Category.BACKUP,
            f"workload/{w.id}",
            tr("{name} has no current backup: there is no room for it", name=name(w.id)),
            last.stored_text("error"),
            [],
            key=f"backup-room:{w.id}",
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
    complete = [b for b in mine if b.good]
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
    # The sealed sandbox of a Proxmox container has no way to the internet: a test of an
    # application that needs it would fail again and again. A person still can run one.
    # What counts is where it ran when it was backed up: the test runs there too.
    then = str(newest.workload.get("runtime") or "")
    if lacks(then, Can.TRY_ONLINE) and w.network.egress != Egress.NONE:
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
