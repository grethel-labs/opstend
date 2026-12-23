"""What allowing or excluding a node as a controller would mean."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from opstend.cluster import placement, quorum
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime


def view(rt: Runtime, node_id: str, may: bool) -> dict[str, Any]:
    """What stands in the way, what to know before, and how many could decide then."""
    blockers = rt.controller_choice(node_id, may)
    others = [n for n in rt.fleet().nodes() if n.id != node_id and placement.may_vote(n)]
    chosen = [n.id for n in others] + ([node_id] if may and not blockers else [])
    possible = len(chosen)
    warnings = []
    if possible == 2 and quorum.understood_by(rt.store)(chosen):
        warnings.append(
            tr(
                "With two possible controllers, the one that joined later has half a "
                "vote: the other decides alone. If the other fails, nothing can be "
                "changed until it is back, or until you confirm that the later one may "
                "continue without it."
            )
        )
    elif possible < 3:
        warnings.append(
            tr(
                "With fewer than three possible controllers, only one decides: if it "
                "fails, nothing can be changed until it is back."
            )
        )
    return {"blockers": blockers, "warnings": warnings, "possible": possible}
