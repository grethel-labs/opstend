"""Recovery drills: what was restored, from where, and the recovery point and time it
achieved.

A drill is a rehearsal on spare machines (or a real recovery): the data of the site is
taken as lost at `failure_at`, a copy is restored, and the service or the whole fleet
works again at `recovered_at`. What the copy held is as old as `recovery_point`. From
those three moments follow the two figures a plan promises, both as they were reached:

* recovery point (RPO): how much was lost, `failure_at - recovery_point`;
* recovery time (RTO): how long it took, `recovered_at - failure_at`.

A person records the result; OpsTend keeps the last `KEEP` drills and shows the newest in
the recovery inventory, where a drill from outside storage is told apart from one from a
local copy (`opstend.disaster.inventory`).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

LATEST = "disaster.drill"  # meta: the newest drill (what the inventory reads)
HISTORY = "disaster.drills"  # meta: [drill, ...] newest first
KEEP = 50
FLEET = "fleet"  # the whole drill: controller access first, then the services
CONTROLLER = "controller"  # OpsTend's own state


def history(rt: Runtime) -> list[dict[str, Any]]:
    return list(json.loads(rt.store.meta(HISTORY) or "[]"))


def latest_for(rt: Runtime, *scopes: str) -> dict[str, Any] | None:
    """The newest drill of one of these scopes."""
    return next((d for d in history(rt) if d.get("scope") in scopes), None)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def figures(
    failure_at: datetime, recovery_point: datetime, recovered_at: datetime
) -> tuple[int, int]:
    """RPO and RTO in seconds. The moments must follow each other; anything else is a
    mistake in what was typed, and silently turning it into a number would mislead."""
    failure_at, recovery_point, recovered_at = (
        _aware(failure_at),
        _aware(recovery_point),
        _aware(recovered_at),
    )
    if recovery_point > failure_at:
        raise ValueError(tr("The recovery point cannot be later than the failure."))
    if recovered_at < failure_at:
        raise ValueError(tr("The recovery cannot end before the failure."))
    if recovered_at > datetime.now(UTC) + timedelta(minutes=5):
        raise ValueError(tr("The recovery cannot end in the future."))
    return (
        int((failure_at - recovery_point).total_seconds()),
        int((recovered_at - failure_at).total_seconds()),
    )


async def record(
    rt: Runtime,
    *,
    scope: str,
    what: str,
    ok: bool,
    from_offsite: bool,
    failure_at: datetime,
    recovery_point: datetime,
    recovered_at: datetime,
    snapshot: str = "",
    note: str = "",
    by: str = "",
) -> dict[str, Any]:
    rpo, rto = figures(failure_at, recovery_point, recovered_at)
    entry = {
        "scope": scope,
        "what": what[:200],
        "ok": ok,
        "from": "offsite" if from_offsite else "local",
        "snapshot": snapshot[:64],
        "at": _aware(recovered_at).isoformat(),
        "failure_at": _aware(failure_at).isoformat(),
        "recovery_point": _aware(recovery_point).isoformat(),
        "rpo_s": rpo,
        "rto_s": rto,
        "note": note[:500],
        "by": by,
        "recorded_at": datetime.now(UTC).isoformat(),
    }
    kept = [entry, *history(rt)][:KEEP]
    await rt.write({"op": "meta", "key": HISTORY, "value": json.dumps(kept)})
    await rt.write({"op": "meta", "key": LATEST, "value": json.dumps(entry)})
    return entry
