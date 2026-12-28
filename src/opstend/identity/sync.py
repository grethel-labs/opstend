"""The sign-in reads the Directory at once after a change OpsTend made there.

The sign-in service reads the people and groups of the Directory only every couple of
hours. Until then a new person cannot sign in, and one who was taken out of a group or
locked still passes its checks. After a panel job that changes people or groups, the
leader therefore runs the identity application's own action `source-sync`, by the way
every panel action runs. It is no job of its own: it only reads, earlier than the
service would anyway, and follows a change a person has approved.

What is wanted and what was done are replicated, so a new leader takes over. However
many changes arrive, one sync starts at most every `SPACING`, and one that follows
covers all of them.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from opstend.workloads import panel_run

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger(__name__)

ACTION = "source-sync"
WANTED = "identity.sync_wanted"
STATE = ("state", "identity_sync")
# Longer than a panel action may take (`panel_run.TIMEOUT`): two never overlap, also not
# when the leader changes while one runs.
SPACING = timedelta(seconds=75)


async def request(rt: Runtime, job_id: str) -> None:
    """Ask the leader for a sync, after the job that changed people or groups."""
    now = datetime.now(UTC).isoformat()
    await rt.write({"op": "meta", "key": WANTED, "value": f"{now} {job_id}"})


def identity_apps(rt: Runtime) -> dict[str, bool]:
    """The applications OpsTend runs as the sign-in (slot `identity`), and whether each
    one is running."""
    from opstend.system_services import Slot, provides
    from opstend.workloads.models import Workload, WorkloadState

    adapters = dict(rt.adapters())
    return {
        w.id: w.state == WorkloadState.RUNNING
        for d in rt.store.list("workload")
        if d.get("state") != WorkloadState.REMOVED
        and d.get("environment", "production") == "production"
        and str(Slot.IDENTITY) in provides(adapters, w := Workload.model_validate(d))
    }


def _worked_on(rt: Runtime, workload_id: str) -> bool:
    """Whether a job or the recovery has the application in hand (backup, update, restart)."""
    from opstend.core.jobs import JobState

    target = f"workload/{workload_id}"
    working = (JobState.RUNNING, JobState.VERIFYING)
    jobs = [j for j in rt.engine.list(open_only=True) if j.state in working]
    return target in rt._busy() or any(target in rt._touches(j) for j in jobs)


async def keep(rt: Runtime, now: datetime | None = None) -> None:
    """The leader's loop: run the sync that is wanted, when it may run."""
    wanted = str(rt.store.meta(WANTED) or "")
    state = rt.store.get(*STATE) or {}
    if rt.demo or not wanted or wanted == state.get("done"):
        return
    now = now or datetime.now(UTC)
    started = state.get("started")
    if started and now - datetime.fromisoformat(started) < SPACING:
        return
    apps = identity_apps(rt)
    if any(_worked_on(rt, wid) for wid in apps):
        return  # stays wanted: runs when the application is free again
    data = {**state, "started": now.isoformat()}
    await rt.write({"op": "put", "kind": STATE[0], "id": STATE[1], "data": data})
    job_id = wanted.partition(" ")[2]
    for wid, running in apps.items():
        if not running:
            continue  # it reads the Directory when it starts
        try:
            action = panel_run.action_of(rt, wid, ACTION)
        except panel_run.NotFound:
            continue  # an identity service without this action reads at its own times
        try:
            await panel_run.run(rt, wid, action, None)
            outcome = "ok"
        except panel_run.PanelError as exc:
            log.warning("the sign-in did not read the Directory: %s", exc.message)
            outcome = "failed"  # not tried again: the service's next sync catches up
        rt.audit.record(
            "opstend", "identity.source_sync", f"workload/{wid}",
            outcome=outcome, job_id=job_id,
        )  # fmt: skip
    await rt.write(
        {"op": "put", "kind": STATE[0], "id": STATE[1], "data": {**data, "done": wanted}}
    )
