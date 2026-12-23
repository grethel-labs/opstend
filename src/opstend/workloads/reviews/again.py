"""A signed-in person switches on one of the rules of *autonomous* while a review waits:
when that rule lifts every reason it waits for, the rules decide it again, without a new
trial. Otherwise it keeps waiting, and says why. Switching a rule off decides nothing."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from opstend.i18n import tr
from opstend.workloads.models import UpdateOptions, UpdatePolicy, Workload
from opstend.workloads.reviews import runner, store
from opstend.workloads.reviews.model import Reason, ReviewState

if TYPE_CHECKING:
    from opstend.runtime import Runtime


def _lifts(reason: Reason, switched: list[str]) -> bool:
    return (
        (reason.kind == "wider_rights" and "wider_rights" in switched)
        or (reason.kind == "major" and "majors" in switched)
        # Only a line the keyword rules marked in a fix; a step the model named stays.
        or (reason.marked and "marked_fixes" in switched)
    )


# The switch a lifted reason of this kind rests on (`UpdateReview.relied_on`).
_RESTS_ON: dict[str, Literal["majors", "wider_rights"]] = {
    "major": "majors",
    "wider_rights": "wider_rights",
}


def _names(switched: list[str]) -> str:
    names = {
        "majors": tr("Also new major versions"),
        "wider_rights": tr("Also when it may do more"),
        "marked_fixes": tr("Also fixes with a marked line in their notes"),
    }
    said = [tr("“{rule}”", rule=names[key]) for key in switched]
    # Put together as texts, not joined: each stays translatable where it is read.
    out = said[0]
    for more in said[1:]:
        out = tr("{first}, {second}", first=out, second=more)
    return out


async def switched_on(rt: Runtime, w: Workload, before: UpdateOptions, actor: str) -> None:
    """Call only for a change a signed-in person made in person."""
    switched = [
        key
        for key in ("majors", "wider_rights", "marked_fixes")
        if getattr(w.update_options, key) and not getattr(before, key)
    ]
    if not switched or w.updates != UpdatePolicy.AUTONOMOUS:
        return
    offered = {p["review"] for p in runner.offers(rt, w)}
    for review in store.of(rt.store, w.id):
        if review.state != ReviewState.WAITS or review.id not in offered:
            continue
        lifted = [r for r in review.reasons if _lifts(r, switched)]
        if not lifted:
            continue
        left = [r for r in review.reasons if r not in lifted]
        # The takeover runs by itself only while what let it pass is still on.
        review.despite_marks = review.despite_marks or any(r.marked for r in lifted)
        for reason in lifted:
            key = _RESTS_ON.get(reason.kind)
            if key and key not in review.relied_on:
                review.relied_on.append(key)
        review.reasons = left
        if left:
            review.note = tr(
                "{name} switched on {rules}. The review still waits for another reason; "
                "you can install this version with “Update”.",
                name=actor, rules=_names(switched),
            )  # fmt: skip
        else:
            review.state, review.job, review.scheduled_for = ReviewState.PASSED, None, None
            review.note = tr(
                "{name} switched on {rules}, so the review was decided again, without a "
                "new trial.",
                name=actor, rules=_names(switched),
            )  # fmt: skip
        review.remember_texts("note")
        try:
            await store.save(rt, review)
        except store.NotEverywhere:
            return
        rt.audit.record(
            actor, "update.review.decided_again" if not left else "update.review.still_waits",
            f"workload/{w.id}",
            detail={"review": review.id, "switched": switched, "text": review.note},
        )  # fmt: skip
