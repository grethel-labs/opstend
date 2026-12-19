"""Reviews as background work of the leader (job `app.update.review`, as `adapter.build`).

`begin` stores a review and runs it; a new leader runs the step that was under way again
(`recover`). `follow` keeps each open review in step with its takeover job: the job the
policy made for a passed review, when it is to run, and how it ended."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from opstend.core.jobs import Job, JobState
from opstend.core.policy import Autonomy, Category
from opstend.i18n import said, tr
from opstend.workloads.models import UpdatePolicy, Workload
from opstend.workloads.reviews import steps, store
from opstend.workloads.reviews.model import (
    OPEN,
    Reason,
    ReviewState,
    StepState,
    UpdateReview,
    new_review,
    review_id,
)

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.reviews")


class Busy(RuntimeError):
    """This version is reviewed already (or under review)."""


class NothingOffered(RuntimeError):
    """No version is offered to review."""


def takeover_key(rid: str) -> str:
    return f"app-update-review:{rid}"


def category_of(review: UpdateReview) -> Category:
    return Category.PATCH if review.kind in ("rebuild", "patch") else Category.UPGRADE


class Reviews:
    def __init__(
        self, rt: Runtime, tools_for: Callable[[UpdateReview, Workload], steps.Tools] | None = None
    ) -> None:
        self.rt = rt
        self.tools_for = tools_for or self._live_tools
        self.tasks: dict[str, asyncio.Task[None]] = {}

    def _live_tools(self, review: UpdateReview, w: Workload) -> steps.Tools:
        from opstend.workloads.reviews.tools import LiveTools

        return LiveTools(self.rt, review, w)

    # -- starting and running ---------------------------------------------------------

    async def begin(self, p: dict[str, Any], actor: str, *, run: bool = True) -> str:
        images = dict(p.get("images") or {})
        if not images:
            raise NothingOffered(tr("No newer version is offered for this application."))
        rid = review_id(p["workload"], images, p.get("adapter") or "")
        known = store.get(self.rt.store, rid)
        if known is not None and known.state != ReviewState.CANCELLED:
            raise Busy(tr("This version was reviewed already."))
        review = new_review(
            p["workload"], p["kind"], p.get("from") or "", p.get("to") or "", images,
            p.get("adapter") or "",
        )  # fmt: skip
        await store.save(self.rt, review)
        self.rt.audit.record(
            actor, "update.review.start", f"workload/{review.workload}",
            detail={"review": rid, "to": review.to_version, "kind": review.kind},
        )  # fmt: skip
        if run:
            self._spawn(rid)
        return rid

    def _spawn(self, rid: str) -> None:
        task = self.tasks.get(rid)
        if task is None or task.done():
            self.tasks[rid] = asyncio.create_task(self.run(rid))

    def busy(self, rid: str) -> bool:
        task = self.tasks.get(rid)
        return task is not None and not task.done()

    async def run(self, rid: str) -> None:
        review = store.get(self.rt.store, rid)
        doc = self.rt.store.get("workload", review.workload) if review else None
        if review is None or review.state != ReviewState.RUNNING:
            return
        if doc is None:
            review.state = ReviewState.CANCELLED
            await store.save(self.rt, review)
            return
        w = Workload.model_validate(doc)
        options = w.update_options
        ctx = steps.Context(
            review=review, workload=w, options=options, tools=self.tools_for(review, w)
        )

        async def saved() -> None:
            await store.save(self.rt, review)

        try:
            await steps.run_from(ctx, review.step, saved)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("review %s failed: %s", rid, exc, exc_info=True)
            step = review.at(steps.ORDER[review.step - 1][0]) if review.step <= 5 else None
            if step is not None:
                step.state = StepState.FAILED
            review.reasons.append(
                Reason(
                    kind="other", text=tr("The review could not go on: {error}", error=said(exc))
                )
            )
            review.state = ReviewState.FAILED
            await saved()
        self.rt.audit.record(
            "opstend", "update.review.verdict", f"workload/{review.workload}",
            detail={"review": rid, "state": review.state,
                    "reasons": [r.kind for r in review.reasons]},
        )  # fmt: skip

    async def recover(self) -> None:
        """On the leader: reviews nobody works on any more go on with their step."""
        for doc in self.rt.store.list("update_review"):
            if doc.get("state") == ReviewState.RUNNING and not self.busy(doc["id"]):
                self._spawn(doc["id"])
        await self.follow()

    # -- following the takeover --------------------------------------------------------

    def _job(self, rid: str) -> Job | None:
        found = [
            Job.model_validate(d)
            for d in self.rt.store.list("job")
            if d.get("idempotency_key") == takeover_key(rid)
        ]
        return max(found, key=lambda j: j.created_at, default=None)

    async def _cancel(self, review: UpdateReview, why: str) -> None:
        job = self._job(review.id)
        if job is not None and job.state in (JobState.AWAITING_APPROVAL, JobState.SCHEDULED):
            await self.rt.engine.withdraw(job.id, why)
        task = self.tasks.pop(review.id, None)
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        review.state = ReviewState.CANCELLED
        await store.save(self.rt, review)

    async def follow(self) -> None:
        for doc in self.rt.store.list("update_review"):
            review = UpdateReview.model_validate(doc)
            if review.state not in OPEN:
                continue
            w = self.rt.store.get("workload", review.workload)
            if w is None or w.get("updates") != UpdatePolicy.AUTONOMOUS:
                await self._cancel(review, tr("The application no longer updates autonomously."))
                continue
            if review.state == ReviewState.PASSED:
                await self._follow_takeover(review)

    async def _follow_takeover(self, review: UpdateReview) -> None:
        job = self._job(review.id)
        if job is None:
            level = Autonomy(
                self.rt.governor.policy.autonomy.get(category_of(review), Autonomy.PROPOSE)
            )
            if level is Autonomy.OBSERVE:
                review.state = ReviewState.WAITS
                review.reasons.append(Reason(kind="observe", text=tr(
                    "The policy only reports this kind of update; nothing is taken over by itself."
                )))  # fmt: skip
                await store.save(self.rt, review)
            return
        when = job.not_before.isoformat() if job.not_before else None
        changed = False
        if review.job != job.id:
            review.job, review.scheduled_for, changed = job.id, when, True
            self.rt.audit.record(
                job.approved_by or "policy", "update.plan", f"workload/{review.workload}",
                job_id=job.id, detail={"review": review.id, "start": when or "now"},
            )  # fmt: skip
        elif review.scheduled_for != when and job.state == JobState.SCHEDULED:
            review.scheduled_for, changed = when, True
        if job.state == JobState.SUCCEEDED:
            review.state, changed = ReviewState.TAKEN_OVER, True
        elif job.state in (JobState.FAILED, JobState.ROLLED_BACK):
            review.state, changed = ReviewState.TAKEN_BACK, True
            review.reasons.append(
                Reason(kind="other", text=job.message or tr("The takeover did not work."))
            )
        elif job.state in (JobState.CANCELLED, JobState.REJECTED):
            review.state, changed = ReviewState.WAITS, True
            review.reasons.append(
                Reason(kind="held", text=tr("The takeover was rejected or cancelled."))
            )
        if changed:
            await store.save(self.rt, review)
