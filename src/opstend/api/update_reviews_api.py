"""The fleet's update rule for new installations, and the reviews of the rule
`autonomous` (docs/design-autonomous-updates.md, "Endpoints")."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel

from opstend.api import settings_index_api
from opstend.api.asking import in_person
from opstend.core.jobs import JobError, JobState, NeedsAPerson
from opstend.i18n import tr
from opstend.workloads.models import UpdateOptions, UpdatePolicy, Workload
from opstend.workloads.reviews import settings, store
from opstend.workloads.reviews.model import UpdateReview
from opstend.workloads.reviews.runner import (
    BadTime,
    Busy,
    NothingOffered,
    NotInPerson,
    Planning,
    Refused,
)

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class PlanChange(BaseModel):
    action: Literal["now", "move", "hold"]
    at: str | None = None


class UpdateDefault(BaseModel):
    policy: UpdatePolicy
    options: UpdateOptions | None = None


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    operator: Callable[..., Any],
    admin: Callable[..., Any],
) -> None:
    def shown() -> dict[str, Any]:
        policy, options = settings.default(rt.store)
        return {"policy": policy, "options": options.model_dump()}

    @app.get("/api/apps/update-default")
    async def update_default(_: Any = Depends(viewer)) -> dict[str, Any]:
        """The update rule a new installation starts with, and its options."""
        return shown()

    @app.put("/api/apps/update-default")
    async def change_update_default(
        body: UpdateDefault, request: Request, s: Any = Depends(admin)
    ) -> Any:
        """Change the rule for new installations; applications keep their own. Prepares a job
        (`202`). Only a signed-in person switches `marked_fixes` on."""
        options = body.options or settings.default(rt.store)[1]
        doc = {"policy": body.policy.value, "options": options.model_dump(mode="json")}
        return await settings_index_api.replace(rt, request, s, "updates", doc, shown)

    def application(workload_id: str) -> Workload:
        doc = rt.store.get("workload", workload_id)
        if doc is None:
            raise HTTPException(404, tr("No such application."))
        return Workload.model_validate(doc)

    def review_of(workload_id: str, review_id: str) -> UpdateReview:
        application(workload_id)
        found = store.get(rt.store, review_id)
        if found is None or found.workload != workload_id:
            raise HTTPException(404, tr("No such review."))
        return found

    def planning() -> Planning:
        return Planning(rt, rt.reviews)

    def shown_review(r: UpdateReview, *, whole: bool) -> dict[str, Any]:
        return r.model_dump(mode="json", exclude=None if whole else {"probes"})

    async def answer(call: Any) -> Any:
        try:
            return await call
        except NeedsAPerson as exc:
            raise HTTPException(403, str(exc)) from exc
        except (Busy, Refused, store.NotEverywhere, JobError) as exc:
            raise HTTPException(409, str(exc)) from exc
        except NothingOffered as exc:
            raise HTTPException(404, str(exc)) from exc
        except BadTime as exc:
            raise HTTPException(422, str(exc)) from exc
        except NotInPerson as exc:
            raise HTTPException(403, str(exc)) from exc

    def not_a_model(s: Any) -> None:
        if getattr(s, "ai", False):
            raise HTTPException(403, tr("An AI can prepare changes. A person approves them."))

    @app.get("/api/workloads/{workload_id}/reviews")
    async def list_reviews(workload_id: str, _: Any = Depends(viewer)) -> list[dict[str, Any]]:
        """The update reviews of an application, newest first, at most 20, without their
        probes."""
        application(workload_id)
        return [shown_review(r, whole=False) for r in store.of(rt.store, workload_id)]

    @app.get("/api/workloads/{workload_id}/reviews/{review_id}")
    async def get_review(
        workload_id: str, review_id: str, _: Any = Depends(viewer)
    ) -> dict[str, Any]:
        """One update review with everything it found: steps, probes, the adapter change,
        the reasons it waits or failed, and its takeover."""
        return shown_review(review_of(workload_id, review_id), whole=True)

    @app.post("/api/workloads/{workload_id}/reviews")
    async def start_review(
        workload_id: str,
        request: Request,
        review: str | None = None,
        s: Any = Depends(operator),
    ) -> dict[str, Any]:
        """Review the version offered now, also under the rules `ask` and `automatic`: on a
        copy of the data, without changing the application. A version whose review was
        cancelled is reviewed again this way; `review` (its id) picks it when more than
        one version is offered. A review the policy put in the maintenance window starts
        now. Returns the job, and `waits_until`: when it starts, if a person had put it
        later (or an AI asked), else null. 409 when this version is reviewed already,
        404 when nothing (or not this one) is offered."""
        w = application(workload_id)
        # An AI prepares it; a person approves it.
        job = await answer(
            planning().start(
                w,
                s.user,
                approve=not getattr(s, "ai", False),
                review=review,
                in_person=in_person(request, s),
            )
        )
        later = job.state == JobState.SCHEDULED and job.not_before is not None
        waits = job.not_before if later and job.not_before > datetime.now(UTC) else None
        return {"job": job.id, "waits_until": waits.isoformat() if waits else None}

    @app.post("/api/workloads/{workload_id}/reviews/{review_id}/cancel")
    async def cancel_review(
        workload_id: str, review_id: str, s: Any = Depends(operator)
    ) -> dict[str, Any]:
        """Cancel a review, and its takeover if one is scheduled. 409 once taken over."""
        r = review_of(workload_id, review_id)
        await answer(planning().cancel(r, s.user))
        return shown_review(review_of(workload_id, review_id), whole=False)

    @app.post("/api/workloads/{workload_id}/reviews/{review_id}/plan")
    async def plan_review(
        workload_id: str,
        review_id: str,
        body: PlanChange,
        request: Request,
        s: Any = Depends(operator),
    ) -> dict[str, Any]:
        """When a passed review is taken over: `now`, `move` to `at` (a later time; without
        an offset in the maintenance window's time zone), or `hold` (its job is cancelled and
        the review waits). A held review is resumed with `now` or `move`. 409 when there is
        nothing to plan or the review waits for an administrator, 422 for a time in the past."""
        not_a_model(s)
        r = review_of(workload_id, review_id)
        await answer(
            planning().plan(r, body.action, body.at, s.user, in_person=in_person(request, s))
        )
        return shown_review(review_of(workload_id, review_id), whole=False)

    @app.post("/api/workloads/{workload_id}/reviews/{review_id}/approve")
    async def approve_review(
        workload_id: str, review_id: str, request: Request, s: Any = Depends(admin)
    ) -> dict[str, Any]:
        """Schedule the takeover of a review that waits for a person, in the next
        maintenance window. 409 when it does not wait. A review that waits because no trial
        on a copy was possible is approved only by a person signed in to the web app, never
        by an API token, a link or an AI."""
        not_a_model(s)
        r = review_of(workload_id, review_id)
        job = await answer(planning().approve(r, s.user, in_person=in_person(request, s)))
        return {**shown_review(review_of(workload_id, review_id), whole=False), "job": job.id}
