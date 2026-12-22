"""When the entry a subscription takes its values from changes (docs/design-subscriptions.md).

A changed source - an entry set or removed on the page, or one the password manager
holds that changed - reaches an application only through an ordinary
`workload.configure` job, made by `configure.follow_source`: it compares what the
lookup finds now with what the application holds, and makes a job only when they
differ. An entry that is gone makes no job; the application keeps its value. This
module only picks the applications a change can reach; it never sees a value.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from opstend.i18n import joined, tr
from opstend.subscriptions import store, vault
from opstend.subscriptions.vault import job as vault_job

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.subscriptions")

SYSTEM = "system"  # who asks for the jobs of the regular read (as Job.requested_by)


def reached(rt: Runtime, holder: str, service: str) -> list[str]:
    """The applications a change of `holder`'s entry for `service` can reach: those bound
    to that holder, and for the household also those bound to a person (the lookup goes
    on to the household where the person has no entry)."""
    store.person_of(holder)  # a holder that is none is refused here
    out = []
    for w in rt.store.list("workload"):
        if w.get("state") == "removed":
            continue
        bound = (w.get("subscriptions") or {}).get(service)
        if bound == holder or (
            holder == store.HOUSEHOLD and isinstance(bound, str) and bound.startswith("person:")
        ):
            out.append(str(w["id"]))
    return sorted(out)


async def source_changed(rt: Runtime, holder: str, service: str, by: str, reason: str) -> list[str]:
    """One job per application the change reaches whose values now differ (see
    `configure.follow_source`). Answers the ids of the jobs made."""
    return await _follow(rt, dict.fromkeys(reached(rt, holder, service), reason), by)


async def _follow(rt: Runtime, reasons: dict[str, str], by: str) -> list[str]:
    """One job per application of `reasons` (its id and why) whose values now differ."""
    from opstend.workloads import configure

    jobs = []
    for workload_id, reason in reasons.items():
        try:
            made = await configure.follow_source(rt, workload_id, by, reason)
        except Exception as exc:  # one application must not keep the others from following
            log.warning(
                "changed subscription not followed for %s: %s", workload_id, type(exc).__name__
            )
            continue
        if made is not None:
            jobs.append(made)
    return jobs


async def followed(
    rt: Runtime, changed: Iterable[tuple[str, str]], by: str, reason: Callable[[str], str]
) -> list[str]:
    """Follow every (holder, service) a read of the password manager named; `reason` words
    it for a service. An application several of them reach follows once, for all of them:
    a second job would only replace the first."""
    services: dict[str, dict[str, None]] = {}  # per application, in order, each once
    for holder, service in sorted(changed):
        for workload_id in reached(rt, holder, service):
            services.setdefault(workload_id, {})[service] = None
    return await _follow(
        rt, {w: joined(map(reason, names), " ") for w, names in services.items()}, by
    )


async def synced(rt: Runtime, by: str) -> tuple[vault.SyncResult, list[str]]:
    """Read the password manager now, and follow every entry that changed. Answers the
    read and the ids of the jobs made."""
    found = await vault.sync(rt)
    return found, await followed(rt, found.changed, by, lambda service: tr(
        "The entry for {service} in the password manager changed.", service=service
    ))  # fmt: skip


async def tick(rt: Runtime) -> None:
    """Every 15 minutes on the leader: what the job of the password manager keeps tidy,
    then a read of it, when connected, with the jobs for what changed (they wait in the
    list of jobs; nobody is answered here)."""
    await vault_job.tick(rt)
    if vault.vault_source(rt) is not None:
        await synced(rt, SYSTEM)
