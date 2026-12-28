"""Restarts that change nothing become rarer, and never stop.

An application that fails its checks is restarted (the policy's budget and cooldown still
apply). After three restarts that did not help, the next one waits: an hour, three, six,
then every twelve. They never end, because some causes go away by themselves. The count
is on the application's service entry, which every controller holds, and grows with the
restart jobs; so a new leader carries on where the old one stopped.

It starts over once the application was healthy for a while, or after somebody or
something changed it. A service it uses that comes back gives one try at once, at most
once an hour: a service that comes and goes must not become restarts without end.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from opstend.core.jobs import Job, JobState
from opstend.core.models import Health, Service
from opstend.i18n import trn

FREE = 3  # restarts before they become rarer
WAITS = tuple(timedelta(hours=h) for h in (1, 3, 6, 12))
STEADY = timedelta(minutes=30)  # healthy for this long: it is over
FREED_EVERY = timedelta(hours=1)
FIRST_LOOK = timedelta(hours=1)
_RAN = (JobState.SUCCEEDED, JobState.FAILED, JobState.ROLLED_BACK)
# Steps on an application that leave it as it was.
_LOOKS = ("backup", "verify", "test", "forwarders")


def wait_for(restarts: int) -> timedelta:
    """How long after the last restart the next one waits."""
    if restarts < FREE:
        return timedelta(0)
    return WAITS[min(restarts - FREE, len(WAITS) - 1)]


def next_try(svc: Service) -> datetime | None:
    return svc.restarted_at + wait_for(svc.restarts) if svc.restarted_at else None


def held(svc: Service, now: datetime) -> bool:
    """Whether a restart has to wait."""
    due = next_try(svc)
    if due is None or svc.restarts < FREE:
        return False
    out_of_turn = svc.freed_at is not None and svc.freed_at > (svc.restarted_at or svc.freed_at)
    return not out_of_turn and now < due


def told(svc: Service) -> str:
    """What a person should know once restarts became rarer: how often, when next, and
    what the checks said."""
    cause = svc.stored_text("detail")
    return trn(
        "Restarted {count} time since {since:%Y-%m-%d %H:%M} without effect; the "
        "next try is not before {due:%Y-%m-%d %H:%M}. See its log. {cause}",
        "Restarted {count} times since {since:%Y-%m-%d %H:%M} without effect; the "
        "next try is not before {due:%Y-%m-%d %H:%M}. See its log. {cause}",
        count=svc.restarts,
        since=svc.restarting_since,
        due=next_try(svc),
        cause=cause,
    )


def _changes(job: Job, workload: str) -> bool:
    return any(
        s.params.get("workload") == workload
        and s.action.startswith("workload.")
        and not any(word in s.action for word in _LOOKS)
        for s in job.steps
    )


def follow(
    svc: Service,
    previous: dict[str, Any] | None,
    jobs: Iterable[Job],
    came_back: list[datetime],
    now: datetime,
) -> Service:
    """`svc` (this round's entry) with what the restarts and checks so far say.
    `came_back`: since when each service the application uses has been healthy."""
    old = Service.model_validate(previous) if previous else svc.model_copy()
    jobs = list(jobs)
    key = f"restart:{svc.id}"
    healthy_since = (old.healthy_since or now) if svc.health == Health.OK else None
    reset = old.restarts_reset_at
    if old.restarts:
        for job in jobs:
            if (
                job.state == JobState.SUCCEEDED
                and job.idempotency_key != key
                and _changes(job, svc.workload_id or "")
                and job.updated_at > (old.restarted_at or job.updated_at)
                and (reset is None or job.updated_at > reset)
            ):
                reset = job.updated_at
        if healthy_since and now - healthy_since >= STEADY:
            reset = now
    over = reset != old.restarts_reset_at
    # Where counting begins (a new application, an update of OpsTend), restarts of long
    # ago say nothing: they may well have helped.
    since_when = reset
    if old.restarted_at is None:
        changed = [
            j.updated_at
            for j in jobs
            if j.state == JobState.SUCCEEDED
            and j.idempotency_key != key
            and _changes(j, svc.workload_id or "")
        ]
        since_when = max([reset or now - FIRST_LOOK, *changed])
    count, since, last = (0, None, None) if over else (
        old.restarts, old.restarting_since, old.restarted_at)  # fmt: skip
    ran = sorted(
        j.updated_at
        for j in jobs
        if j.idempotency_key == key
        and j.state in _RAN
        and (since_when is None or j.updated_at > since_when)
        and (last is None or j.updated_at > last)
    )
    if ran:
        count, since, last = count + len(ran), since or ran[0], ran[-1]
    freed = None if over else old.freed_at
    if (
        count >= FREE
        and last is not None
        and any(t > last for t in came_back)
        and (freed is None or now - freed >= FREED_EVERY)
    ):
        freed = now
    return svc.model_copy(
        update={
            "restarts": count,
            "restarting_since": since,
            "restarted_at": last,
            "restarts_reset_at": reset,
            "freed_at": freed,
            "healthy_since": healthy_since,
        }
    )
