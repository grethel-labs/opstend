"""Storage locations are tested from every machine that may copy, and a location that is
nearly full is said so.

* A location is tested once a day and when a machine joined since the last test (the
  test is a job, `storage.check`; see `BackupOps.check_location`).
* A location with less than a tenth of its space free is an insight, not a job: only a
  person can make room or choose another place.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from opstend.core.jobs import Step
from opstend.core.policy import Category
from opstend.i18n import tr
from opstend.selfmanage.proposal import Proposal
from opstend.workloads import locations
from opstend.workloads.locations import Location

FAILING = timedelta(days=1)


def _when(text: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def failing_error(
    loc: Location, records: list[dict[str, Any]], now: datetime, legacy: tuple[str, str] | None
) -> str | None:
    """The newest error when copies to a backup target have not worked for a day, else
    None. Either the tests of the location failed since a day (it last worked, or was
    first tested, longer ago), or an application's copies there keep failing and no copy
    to it succeeded in the last day."""
    described = legacy[1] if legacy and legacy[0] == loc.id else None
    newest: tuple[datetime, str] | None = None
    recent_success, stuck = False, False
    per_app: dict[str, list[tuple[datetime, dict[str, Any]]]] = {}
    for record in records:
        state = locations.copy_state_of(record, loc.id, described)
        if (at := _when(state.get("at"))) and state.get("state") in ("copied", "failed"):
            per_app.setdefault(str(record.get("workload_id")), []).append((at, state))
    for attempts in per_app.values():
        attempts.sort(key=lambda a: a[0])
        recent_success |= any(s["state"] == "copied" and now - at < FAILING for at, s in attempts)
        last_good = max((at for at, s in attempts if s["state"] == "copied"), default=None)
        failures = [
            (at, s)
            for at, s in attempts
            if s["state"] == "failed" and (not last_good or at > last_good)
        ]
        if attempts[-1][1]["state"] == "failed" and failures and now - failures[0][0] >= FAILING:
            stuck = True
            if newest is None or attempts[-1][0] > newest[0]:
                newest = (attempts[-1][0], str(attempts[-1][1].get("error") or ""))
    if stuck and not recent_success and newest:
        return newest[1]
    checked = loc.checked
    since = _when(checked.get("ok_at")) or _when(checked.get("first_at"))
    if checked.get("ok") is False and since and now - since >= FAILING:
        errors = [str(e) for e in (checked.get("errors") or {}).values()]
        return errors[0] if errors else ""
    return None


def propose(
    places: list[Location],
    copy_nodes: set[str],
    now: datetime,
    targets: set[str],
    records: list[dict[str, Any]],
    legacy: tuple[str, str] | None,
) -> list[Proposal]:
    """`copy_nodes`: the machines that may copy to storage outside the fleet. `targets`:
    the ids of the locations backups go to, `records` the backups, `legacy` as in
    `selfmanage.backups.propose`."""
    out: list[Proposal] = []
    for loc in places:
        if loc.id in targets and (found := failing_error(loc, records, now, legacy)) is not None:
            out.append(
                Proposal(
                    Category.BACKUP,
                    f"storage/{loc.id}",
                    tr("Copies to {place} have not worked for a day", place=loc.name),
                    tr("The newest error: {error}", error=found[:200] or tr("none was reported")),
                    [],
                    key=f"storage-failing:{loc.id}",
                )
            )
        if copy_nodes and locations.check_due(loc, copy_nodes, now):
            out.append(
                Proposal(
                    Category.BACKUP,
                    f"storage/{loc.id}",
                    tr("Test the storage {name}", name=loc.name),
                    tr("to know which of your machines reach it, and how much room is left"),
                    [Step(action="storage.check", params={"location": loc.id})],
                    key=f"storage-check:{loc.id}",
                )
            )
        share = locations.free_share(loc)
        if share is not None and share < locations.LOW_SPACE:
            out.append(
                Proposal(
                    Category.BACKUP,
                    f"storage/{loc.id}",
                    tr("The storage {name} is almost full", name=loc.name),
                    tr(
                        "Only {percent} % of it is free. Make room there, or add another "
                        "storage location, before new copies fail.",
                        percent=int(share * 100),
                    ),
                    [],
                    key=f"storage-space:{loc.id}",
                )
            )
    return out
