"""Who may choose which update rule, and what the rule says about itself."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request

from opstend.ai_tools import bridge
from opstend.api.auth import Role
from opstend.i18n import tr
from opstend.workloads import reviews
from opstend.workloads.models import UpdateOptions, UpdatePolicy, Workload
from opstend.workloads.reviews import settings
from opstend.workloads.reviews.model import ReviewState

if TYPE_CHECKING:
    from opstend.runtime import Runtime


def _not_everywhere(rt: Runtime) -> list[str]:
    return reviews.old_nodes(rt)


def allowed(
    rt: Runtime,
    s: Any,
    policy: UpdatePolicy,
    options: UpdateOptions,
    before: UpdateOptions,
    *,
    in_person: bool,
) -> None:
    """Refuse what this person may not choose: switching on the takeover of versions that
    may do more is an administrator's decision, and never a model's. Letting marked fixes
    through loosens what watches over an AI's own updates: a signed-in person does it, not
    an AI or a token (`in_person`); making it stricter again is open to all of them. The rule
    `autonomous` needs every node to know reviews (an older one could not read it)."""
    if (
        options.wider_rights
        and not before.wider_rights
        and (getattr(s, "ai", False) or Role(s.role) != Role.ADMIN)
    ):
        raise HTTPException(
            403,
            tr(
                "Only an administrator may let updates that may do more be taken over by themselves."
            ),
        )
    if options.marked_fixes and not before.marked_fixes and not in_person:
        raise HTTPException(
            403,
            tr(
                "A signed-in person has to switch this on, on the application's page: fixes "
                "with a marked line in their notes would no longer wait. An AI or a token can "
                "only switch it off."
            ),
        )
    if policy == UpdatePolicy.AUTONOMOUS and (old := _not_everywhere(rt)):
        raise HTTPException(
            409,
            tr("Autonomous updates need every node to be up to date first: {nodes}.",
               nodes=", ".join(old)),
        )  # fmt: skip


def in_person(request: Request, s: Any) -> bool:
    """Whether a person signed in to the web app asks, not a token, Zorec or another AI."""
    return (
        not request.headers.get("authorization", "").lower().startswith("bearer ")
        and bridge.SESSION not in request.scope
        and not getattr(s, "ai", False)
    )


def install_default(rt: Runtime, w: Workload) -> None:
    """A new installation starts with the fleet's rule; `autonomous` only once every node
    can read it, `automatic` until then."""
    settings.apply_default(rt.store, w)
    if w.updates == UpdatePolicy.AUTONOMOUS and _not_everywhere(rt):
        w.updates = UpdatePolicy.AUTOMATIC


def shown(rt: Runtime, w: Workload) -> dict[str, Any]:
    """What `GET /api/workloads/{id}/updates` says about reviews: the open one, the
    offered versions whose review was cancelled (nothing reviews them again by itself),
    and that the rule waits for nodes that are behind."""
    from opstend.workloads.reviews import runner, store

    open_ = store.open_review(rt.store, w.id)
    out: dict[str, Any] = {"review": open_.id if open_ else None}
    out["cancelled"] = [
        {"review": p["review"], "version": p["to"]}
        for p in runner.offers(rt, w)
        if (found := store.get(rt.store, p["review"])) and found.state == ReviewState.CANCELLED
    ]
    if open_ and open_.note:
        out["review_note"] = open_.note
    if w.updates == UpdatePolicy.AUTONOMOUS and (old := _not_everywhere(rt)):
        out["review_note"] = tr(
            "Autonomous updates take effect once every node is up to date ({nodes}); until "
            "then updates are handled as with the automatic rule.",
            nodes=", ".join(old),
        )
    return out
