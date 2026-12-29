"""Whether a backup fits on the host that keeps it, asked before anything is stopped.

What a backup writes there is only partly known beforehand: the data it has to copy is
certain, what the repository adds is an estimate. So a backup is refused only when not
even the copy fits, and warned about when the estimate says it will be tight. What cannot
be measured (also on a node of an earlier version) stays unknown and refuses nothing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from opstend.workloads import backups
from opstend.workloads.backends import backend_for
from opstend.workloads.backups import Backup, Side
from opstend.workloads.models import Workload

log = logging.getLogger("opstend.backups")


@dataclass(frozen=True)
class Room:
    least: int  # bytes the copy writes for certain
    likely: int  # with what the repository adds, estimated
    free: int
    # Only there do files take the room their size says: compression and copy on write
    # (ZFS, Btrfs, whatever is unknown) often need far less.
    sure: bool = False


async def measure(
    w: Workload, source: Side, storage: Side, key: str, records: list[Backup]
) -> Room | None:
    """None when the size of the data or the room there cannot be measured."""
    backend = backend_for(w)
    size = 0
    try:
        for name, (_, owner) in backups.data_volumes(w).items():
            ref = backups.volume_ref(backend, w, name, owner)
            found = await backups.room(source.runner, ref, ref)
            if found is None:
                return None
            size += found["bytes"]
        there = await backups.store_call(storage.runner, "space", key, workload=w.id)
        free, mirror = int(there["free"]), int(there["mirror"])
        sure = there.get("fs") in ("ext4", "xfs")
    except Exception as exc:
        log.info("whether a backup of %s fits is not known: %s", w.id, exc)
        return None
    if not mirror:
        # The first copy, and as much again for the repository that is made of it.
        return Room(size, 2 * size, free, sure)
    least = max(0, size - mirror)
    # What the last backup added to the repository; unknown, nothing is assumed.
    added = next((b.added_bytes for b in records if b.good and b.added_bytes is not None), 0)
    return Room(least, least + added, free, sure)
