"""The last look at an update before it starts: do the rules of its computer or application
still want it? The automation makes such a job under the rules of that moment, and it may
wait long for its turn (another job works on the same thing). `_withdraw_outdated` leaves
a due job alone, so it is asked here, with no wait between the answer and the start.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from opstend.core.jobs import Job
from opstend.core.models import Platform
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.state import Fleet
from opstend.updates import host_mode
from opstend.workloads.models import UpdatePolicy, Workload
from opstend.workloads.reviews import store as review_store

HOST = "patch:"
# An image or adapter version installed as it is found.
APP = ("app-update:", "adapter-update:")
# What the rule `autonomous` makes: the review of an offer and the takeover of a passed one.
REVIEWED = (review_store.REVIEW_START, review_store.TAKEOVER)


@dataclass(frozen=True)
class Verdict:
    reason: str
    # True: a person may still say yes. False: the job is taken back.
    ask: bool = False


def unreadable() -> str:
    """What a job says while its rule cannot be read."""
    return tr("Waits: the rule for updates cannot be read right now.")


def check(store: Store, job: Job, reviews_ok: Callable[[], bool]) -> Verdict | None:
    """None: it may start. Only for what the rules started and nobody has touched: not what
    a person prepared, approved or moved, and not what has begun already. Raises when a
    rule cannot be read. `reviews_ok` answers as in `app_updates.propose`; it is only asked
    for an application's update, so that nothing else can hold up any other job."""
    if job.requested_by != "system" or not job.by_policy or job.term:
        return None
    key = job.idempotency_key or ""
    if key.startswith(HOST):
        return _host(store, job)
    if key.startswith(APP) or key.startswith(REVIEWED):
        return _application(store, job, key, reviews_ok)
    return None


def _host(store: Store, job: Job) -> Verdict | None:
    host = next((h for h in Fleet(store).hosts() if h.id == job.target), None)
    if host is None or host.platform != Platform.LINUX:
        return None  # only Linux computers have this rule; one that is gone has none
    mode = host_mode.effective(store, host)
    if mode == host_mode.Mode.ALL:
        return None
    if mode == host_mode.Mode.MANUAL:
        return Verdict(tr("This computer no longer installs updates by itself."))
    if all(s.params.get("security_only") for s in job.steps if s.action == "host.patch"):
        return None
    return Verdict(tr("This computer now installs only security updates by itself."))


def _application(
    store: Store, job: Job, key: str, reviews_ok: Callable[[], bool]
) -> Verdict | None:
    doc = store.get("workload", job.target.removeprefix("workload/"))
    if doc is None:
        return None
    rule = Workload.model_validate(doc).updates
    if rule == UpdatePolicy.OFF:
        return Verdict(tr("Updates are switched off for this application."))
    changed = Verdict(tr("The automation rules changed: this needs your approval now."), ask=True)
    if rule == UpdatePolicy.ASK:
        return changed
    if key.startswith(REVIEWED):
        return None if review_store.vouches(store, job) else changed
    if rule == UpdatePolicy.AUTONOMOUS and reviews_ok():
        return Verdict(tr("This application now tries every update on a copy first."))
    return None
