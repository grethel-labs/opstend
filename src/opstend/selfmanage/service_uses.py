"""Applications that use services of the fleet: connect them again when a service moved,
arrived after them, was replaced, or no longer accepts their key (see
`opstend.workloads.uses`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from opstend.core.jobs import Step
from opstend.core.policy import Category
from opstend.i18n import tr
from opstend.selfmanage.proposal import Proposal


def propose(due: list[dict[str, Any]], name: Callable[[str], str]) -> list[Proposal]:
    return [
        Proposal(
            Category.DEPLOY,
            f"workload/{item['workload']}",
            tr("Connect {name} to the services it uses", name=name(item["workload"])),
            item["reason"],
            [Step(action="workload.rewire", params={"workload": item["workload"]})],
            key=f"rewire:{item['workload']}",
            ask=bool(item.get("ask")),
        )
        for item in due
    ]
