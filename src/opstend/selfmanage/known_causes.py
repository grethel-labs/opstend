"""Do not try the same thing again while the reason it failed has not changed.

A change of an application is tried on a copy first. When the copy does not work, the
job keeps the cause (`builder.causes`) with what it depends on (`inputs`): OpsTend's
version, the host, the images, the memory limits, the hosts the application may reach
and the free disk of its host. Self-management asks `unchanged` before it starts a job
for the same thing again: as long as the cause stays, the incident names it and the
next step instead of spending the retry budget on attempts that fail the same way.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from opstend import __version__
from opstend.builder.causes import Cause, Kind

if TYPE_CHECKING:
    from opstend.core.jobs import Job
    from opstend.core.store import Store
    from opstend.workloads.models import Workload

# More free disk than this, in GB, counts as a change for a full disk.
FREED_GB = 1
# A crash may come from the host (its kernel, its security profile), which OpsTend does
# not see change: after this long it is tried once more.
CRASH_HOLDS = timedelta(days=1)


def _free_gb(store: Store, host_id: str | None) -> int | None:
    host = store.get("host", host_id or "") or {}
    size = (host.get("capacity") or {}).get("disk_gb")
    used = (host.get("usage") or {}).get("disk_gb")
    if not isinstance(size, int) or not isinstance(used, int):
        return None
    return size - used


def inputs(store: Store, w: Workload) -> dict[str, Any]:
    """What a cause of `w` depends on, as it is now."""
    return {
        "version": __version__,
        "workload": w.id,
        "host": w.host_id,
        "images": {s.name: s.image for s in w.services},
        "memory_mb": {s.name: s.memory_mb for s in w.services},
        "egress_hosts": sorted(w.network.egress_hosts),
        "free_gb": _free_gb(store, w.host_id),
    }


def unchanged(
    cause: Cause, store: Store, failed_at: datetime | None = None, now: datetime | None = None
) -> bool:
    """Whether what the cause depends on is still as it was when the copy failed (at
    `failed_at`)."""
    then = cause.inputs
    doc = store.get("workload", str(then.get("workload") or ""))
    if not then or doc is None or then.get("version") != __version__:
        return False
    if doc.get("host_id") != then.get("host"):
        return False
    services = {s.get("name"): s for s in doc.get("services") or []}
    if cause.kind == Kind.OUT_OF_MEMORY:
        limit = (services.get(cause.service) or {}).get("memory_mb")
        return limit == (then.get("memory_mb") or {}).get(cause.service)
    if cause.kind == Kind.DISK_FULL:
        before, free = then.get("free_gb"), _free_gb(store, doc.get("host_id"))
        return before is None or free is None or free < before + FREED_GB
    if cause.kind == Kind.HOST_REFUSED:
        allowed = set((doc.get("network") or {}).get("egress_hosts") or [])
        return not allowed & set(cause.hosts)
    if failed_at is not None and now is not None and now - failed_at >= CRASH_HOLDS:
        return False
    images = {name: s.get("image") for name, s in services.items()}
    return images == then.get("images")


def last_cause(job: Job) -> Cause | None:
    """The cause a failed job kept, if one of its steps tried a copy that did not work."""
    for step in job.steps:
        found = (step.output or {}).get("trial") if step.error else None
        if isinstance(found, dict) and isinstance(found.get("cause"), dict):
            return Cause.from_dict(found["cause"])
    return None
