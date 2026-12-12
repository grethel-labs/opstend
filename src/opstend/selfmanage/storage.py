"""Storage locations are tested from every machine that may copy, and a location that is
nearly full is said so.

* A location is tested once a day and when a machine joined since the last test (the
  test is a job, `storage.check`; see `BackupOps.check_location`).
* A location with less than a tenth of its space free is an insight, not a job: only a
  person can make room or choose another place.
"""

from __future__ import annotations

from datetime import datetime

from opstend.core.jobs import Step
from opstend.core.policy import Category
from opstend.i18n import tr
from opstend.selfmanage.proposal import Proposal
from opstend.workloads import locations
from opstend.workloads.locations import Location


def propose(places: list[Location], copy_nodes: set[str], now: datetime) -> list[Proposal]:
    """`copy_nodes`: the machines that may copy to storage outside the fleet."""
    out: list[Proposal] = []
    for loc in places:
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
