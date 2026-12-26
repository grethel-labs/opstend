"""OpsTend's own system services: installed and kept usable by self-management.

A slot whose service OpsTend runs needs it: OpsTend has no lookup of its own for
vulnerability data. What each slot needs now comes from its module (`vulndata.wanted`)
as plain data; this turns it into proposals of the policy category `system`, which
runs by itself under the presets "balanced" and "full" and waits for a person under
"careful" (and in policies stored before the category existed). A proposal marked
`ask` always waits for a person: the switch a fleet with the former built-in lookup
is offered, and a setup that failed three times in a row; `rule` then says why.
"""

from __future__ import annotations

from typing import Any

from opstend.core.policy import Category
from opstend.i18n import tr
from opstend.selfmanage.proposal import Proposal


def _why(item: dict[str, Any]) -> str:
    """The reason, and in plain words which rule lets it run or makes it wait."""
    rule = item.get("rule") or (
        tr(
            "This changes how this installation works, so it waits for your approval once, "
            "whatever the automation settings say"
        )
        if item.get("ask")
        else tr(
            "Settings, Automation, “Set up and repair system services” decides whether "
            "OpsTend does this by itself or waits for your approval"
        )
    )
    return tr("{what}. {then}", what=item["reason"], then=rule)  # both() ends it


def propose(wanted: list[dict[str, Any]]) -> list[Proposal]:
    return [
        Proposal(
            Category(item.get("category") or Category.SYSTEM),
            item["target"],
            item["title"],
            _why(item),
            item["steps"],
            key=item["key"],
            ask=bool(item.get("ask")),
        )
        for item in wanted
    ]
