"""Reviews as background work of the leader (job `app.update.review`, as `adapter.build`).

`begin` stores a review and runs it; a new leader runs the step that was under way again
(`recover`), and a node that lost the lead stops its own runs (`stop_without_lead`).
`follow` keeps each open review in step with its takeover job: the job the policy made for
a passed review, when it is to run, and how it ended."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from opstend.cluster.consensus import Role
from opstend.core.jobs import Job, JobState, Step, Untouched
from opstend.core.jobs import StepState as JobStepState
from opstend.core.policy import Autonomy, Category
from opstend.i18n import said, tr
from opstend.workloads.models import UpdatePolicy, Workload
from opstend.workloads.redefine import version_keys
from opstend.workloads.reviews import adapt, model_io, steps, store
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
    from opstend.zorec.providers import Provider

log = logging.getLogger("opstend.reviews")
# How often the job of a stopped review looks whether the review goes on (seconds).
RESUME_LOOK = 2.0


class Busy(RuntimeError):
    """This version is reviewed already (or under review)."""


class NothingOffered(RuntimeError):
    """No version is offered to review."""


class _Cancelled(Exception):
    """The review was cancelled while it ran (also by a request another node served), or
    this node no longer leads."""


def takeover_key(rid: str) -> str:
    return f"app-update-review:{rid}"


def category_of(review: UpdateReview) -> Category:
    if review.category:
        return Category(review.category)
    return Category.PATCH if review.kind in ("rebuild", "patch") else Category.UPGRADE


class Reviews:
    def __init__(
        self,
        rt: Runtime,
        tools_for: Callable[[UpdateReview, Workload], steps.Tools] | None = None,
        model_for: Callable[[], Provider | None] | None = None,
    ) -> None:
        self.rt = rt
        self.tools_for = tools_for or self._live_tools
        self.model_for = model_for or (lambda: model_io.provider_for(rt))
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.terms: dict[str, int] = {}  # the term each task was started in
        self.stopped: set[str] = set()  # stopped with the lead, not started again since
        # Reviews dropped for lack of memory, and why: their jobs fail with it. Kept in
        # memory: a new leader that adopts the job asks the server again.
        self.no_room: dict[str, str] = {}
        # One review with a model at a time: reviews run on the leader only, so this lock
        # is the fleet's. The others wait before step 2, with nothing read yet.
        self.model_lock = asyncio.Lock()

    def _live_tools(self, review: UpdateReview, w: Workload) -> steps.Tools:
        from opstend.workloads.reviews.tools import LiveTools

        return LiveTools(self.rt, review, w)

    # -- starting and running ---------------------------------------------------------

    async def begin(
        self, p: dict[str, Any], actor: str, *, run: bool = True, resume: bool = False
    ) -> str:
        """Store a review of the offered version and run it. `resume` (the review job run
        again after a change of leader): a review of it under way goes on."""
        images = dict(p.get("images") or {})
        # An adapter update may change no image (only ports, the way out, checks).
        if not images and not p.get("adapter"):
            raise NothingOffered(tr("No newer version is offered for this application."))
        rid = review_id(p["workload"], images, p.get("adapter") or "")
        known = store.get(self.rt.store, rid)
        if resume and known is not None and known.state == ReviewState.RUNNING:
            self._spawn(rid)
            return rid
        if known is not None and known.state != ReviewState.CANCELLED:
            raise Busy(tr("This version was reviewed already."))
        review = new_review(
            p["workload"], p["kind"], p.get("from") or "", p.get("to") or "", images,
            p.get("adapter") or "", category=p.get("category"),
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
            self.stopped.discard(rid)
            self.no_room.pop(rid, None)
            self.terms[rid] = self.rt.raft.term
            self.tasks[rid] = asyncio.create_task(self.run(rid))

    def _leads(self, rid: str) -> bool:
        """Whether this node still leads in the term the review was started in. Without
        that nothing of it is saved: the write would be forwarded to the new leader, which
        may work on the same review."""
        raft = self.rt.raft
        return raft.role == Role.LEADER and self.terms.get(rid) == raft.term

    async def stop_without_lead(self) -> None:
        """On every node: end the reviews that run here once this node lost the lead, or
        leads without hearing a majority (a network split; the others may have elected a
        new leader). Their copies are discarded; the leader starts the step under way
        again (`recover`)."""
        for rid, task in self.tasks.items():
            if task.done() or rid in self.stopped:
                continue
            if self._leads(rid) and self.rt.raft.has_quorum:
                continue
            log.info("review %s stopped here: this node no longer leads", rid)
            self.stopped.add(rid)
            task.cancel()

    def busy(self, rid: str) -> bool:
        task = self.tasks.get(rid)
        return task is not None and not task.done()

    def touching(self) -> set[str]:
        """The applications whose reviews run here now ("workload/<id>"): their copy and
        the backup it came from are in use, not left over (`Runtime._busy`)."""
        out = set()
        for rid, task in self.tasks.items():
            if not task.done() and (review := store.get(self.rt.store, rid)) is not None:
                out.add(f"workload/{review.workload}")
        return out

    async def finish(self, rid: str) -> None:
        """Wait until the review's run ends: the review job lasts as long as its review, so
        that its application counts as busy and holds its lane like any job on it."""
        while (task := self.tasks.get(rid)) is not None:
            # The run goes on even if the job's coroutine is cancelled (a new leader
            # resumes the job, and with it the review).
            await asyncio.wait({task})
            if rid not in self.stopped and self.tasks.get(rid) in (task, None):
                if why := self.no_room.pop(rid, ""):
                    raise Untouched(why)
                return
            # Stopped with the lead. A new leader adopts the job; the same one, back with
            # its majority, goes on with the review and with this job.
            review = store.get(self.rt.store, rid)
            if not self._leads(rid) or review is None or review.state != ReviewState.RUNNING:
                return
            await asyncio.sleep(RESUME_LOOK)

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
        model = self.model_for()
        ctx = steps.Context(
            review=review, workload=w, options=options, tools=self.tools_for(review, w),
            model=model,
        )  # fmt: skip

        async def saved() -> None:
            if not self._leads(rid):
                raise _Cancelled
            now = store.get(self.rt.store, rid)
            if now is None or now.state == ReviewState.CANCELLED:
                raise _Cancelled
            await store.save(self.rt, review)

        async def go() -> None:
            # Up to the step that tries the copy ("function"), ask before any work.
            if review.step <= 3 and (why := await ctx.tools.no_room()):
                raise steps.NoRoom(why)
            await steps.run_from(ctx, review.step, saved)

        try:
            if model is None:
                await go()
            else:
                async with self.model_lock:
                    await go()
        except asyncio.CancelledError:
            raise
        except (_Cancelled, store.NotEverywhere) as exc:
            # Cancelled: nothing more is saved. Not everywhere: it waits until every node
            # is up to date (`recover` does not start it before).
            log.info("review %s stopped: %s", rid, exc or "cancelled")
            return
        except steps.NotNow as exc:
            log.info("review %s could not take place now: %s", rid, exc)
            if rid in self.stopped or not self._leads(rid):
                return  # its cleanup failed without the lead; the leader goes on with it
            if isinstance(exc, steps.NoRoom):
                self.no_room[rid] = said(exc)
            with contextlib.suppress(store.NotEverywhere):
                await store.drop(self.rt, rid)
            self.rt.audit.record(
                "opstend", "update.review.not_now", f"workload/{review.workload}",
                detail={"review": rid, "error": said(exc)},
            )  # fmt: skip
            return
        except Exception as exc:
            if rid in self.stopped or not self._leads(rid):
                log.info("review %s stopped here: %s", rid, exc)
                return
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
            try:
                await saved()
            except (_Cancelled, store.NotEverywhere):
                return
        self.rt.audit.record(
            "opstend", "update.review.verdict", f"workload/{review.workload}",
            detail={"review": rid, "state": review.state,
                    "reasons": [r.kind for r in review.reasons]},
        )  # fmt: skip
        if review.state == ReviewState.PASSED and review.adapter is not None:
            # Steps 3 and 4 passed with Zorec's draft, within the rights the rules allow:
            # the policy approves it for this application's update.
            self.rt.audit.record(
                "zorec", "adapter.approve", f"adapter/{review.adapter.pending}",
                detail={"review": rid, "version": review.adapter.version,
                        "workload": review.workload, "for": "this update"},
            )  # fmt: skip

    async def recover(self) -> None:
        """On the leader: reviews nobody works on any more go on with their step."""
        from opstend.workloads import reviews

        if reviews.old_nodes(self.rt) or not self.rt.raft.has_quorum:
            return
        for doc in self.rt.store.list("update_review"):
            if doc.get("state") == ReviewState.RUNNING and not self.busy(doc["id"]):
                self._spawn(doc["id"])
        await self.follow()

    async def takeover(self, review: UpdateReview, actor: str) -> Job:
        return await Planning(self.rt, self).takeover(review, actor)

    # -- following the takeover --------------------------------------------------------

    def _job(self, review: UpdateReview) -> Job | None:
        """The newest takeover job of this review. A review made again after a cancel
        keeps its id: the jobs from before it are not its own."""
        since = datetime.fromisoformat(review.created_at)
        found = [
            Job.model_validate(d)
            for d in self.rt.store.list("job")
            if d.get("idempotency_key") == takeover_key(review.id)
        ]
        return max(
            (j for j in found if j.created_at >= since), key=lambda j: j.created_at, default=None
        )

    async def _cancel(self, review: UpdateReview, why: str) -> None:
        job = self._job(review)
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
            if w is None:
                await self._cancel(review, tr("The application no longer updates autonomously."))
                continue
            if w.get("updates") != UpdatePolicy.AUTONOMOUS:
                # The rule was switched away: what the policy scheduled by it does not run.
                # A review a person started (under any rule), or a takeover a person
                # moved, stays theirs.
                job = self._job(review)
                if (
                    job is not None
                    and (job.approved_by is None or job.by_policy)
                    and job.state in (JobState.AWAITING_APPROVAL, JobState.SCHEDULED)
                ):
                    await self._cancel(
                        review, tr("The application no longer updates autonomously.")
                    )
                continue
            if review.state == ReviewState.PASSED:
                await self._follow_takeover(review)

    async def _follow_takeover(self, review: UpdateReview) -> None:
        job = self._job(review)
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
            if (doc := adapt.after_takeover(self.rt.store, review)) is not None:
                # An adapter written in this cluster: the adapted version is its new one.
                await self.rt.write({"op": "put", "kind": "adapter", "id": doc["id"], "data": doc})
        elif job.state == JobState.FAILED and self._not_tried(review, job):
            # Nothing was tried: it is reviewed again, or waits for a person after too many.
            await store.drop(self.rt, review.id)
            return
        elif job.state == JobState.FAILED and any(
            (s.output or {}).get("not_as_tried") for s in job.steps
        ):
            # Nothing changed: a person decides, and may have it built again.
            review.state, changed = ReviewState.WAITS, True
            review.tried, review.basis = {}, ""
            review.job, review.scheduled_for = None, None
            review.reasons.append(Reason(kind="rebuilt", text=_why(job)))
        elif job.state in (JobState.FAILED, JobState.ROLLED_BACK):
            review.state, changed = ReviewState.TAKEN_BACK, True
            review.reasons.append(Reason(kind="other", text=_why(job)))
        elif job.state in (JobState.CANCELLED, JobState.REJECTED):
            review.state, changed = ReviewState.WAITS, True
            review.reasons.append(
                Reason(kind="held", text=tr("The takeover was rejected or cancelled."))
            )
        if changed:
            await store.save(self.rt, review)

    def _not_tried(self, review: UpdateReview, job: Job) -> bool:
        """Whether this takeover ended because another node stayed away meanwhile."""
        from opstend.workloads.updates import AppUpdates

        news = AppUpdates.model_validate(
            self.rt.store.get("app_update", review.workload) or {"id": review.workload}
        )
        adapter = review.to_version if review.kind == "adapter" else ""
        keys = version_keys(review.images, adapter)
        return any(k in news.interrupted and news.interrupted[k].at >= job.created_at for k in keys)


def _why(job: Job) -> str:
    """Why a takeover was taken back: what its failed step said, which names the cause
    (the job's own message only says that a step failed), else the job's message."""
    failed = [s.error for s in job.steps if s.state == JobStepState.FAILED and s.error]
    return failed[-1] if failed else job.message or tr("The takeover did not work.")


class Refused(RuntimeError):
    """What was asked does not fit the review's state (HTTP 409)."""


class BadTime(ValueError):
    """The chosen time cannot be used (HTTP 422)."""


def offers(rt: Runtime, w: Workload) -> list[dict[str, Any]]:
    """What a review of the versions offered now would review, as the job's parameters;
    beside an adapter update, image updates it does not cover are one of their own. The
    same offers self-management reviews."""
    from opstend.selfmanage import autonomous
    from opstend.workloads.updates import AppUpdates

    doc = rt.store.get("app_update", w.id)
    news = AppUpdates.model_validate(doc) if doc else None
    offered, steps_ = rt.adapter_update(w)
    item = {"offer": offered, "steps": steps_} if offered is not None else None
    wanted = autonomous.propose(w, news, item, [], str)
    return [
        dict(p.steps[0].params)
        for p in wanted
        if p.steps and p.steps[0].action == "app.update.review"
    ]


def _when(rt: Runtime, at: str | None) -> datetime:
    from zoneinfo import ZoneInfo

    try:
        when = datetime.fromisoformat((at or "").strip())
    except ValueError as exc:
        raise BadTime(tr("The start time cannot be read.")) from exc
    if when.tzinfo is None:
        when = when.replace(tzinfo=ZoneInfo(rt.governor.policy.window.timezone))
    when = when.astimezone(UTC)
    if when <= datetime.now(UTC):
        raise BadTime(tr("The start time is in the past."))
    return when


class Planning:
    """What a person decides about a review: start one, cancel it, hold, resume or move
    its takeover, approve one that waits."""

    def __init__(self, rt: Runtime, reviews: Reviews) -> None:
        self.rt, self.reviews = rt, reviews

    async def start(
        self,
        w: Workload,
        actor: str,
        *,
        approve: bool = True,
        review: str | None = None,
        in_person: bool = False,
    ) -> Job:
        """`approve` False (an AI asked): the job waits for a person's approval. `review`:
        the offered version with this review id, not the first one. A job the policy put in
        the maintenance window for this review starts now, as the person's own; one whose
        time a person chose stays where it is (its `not_before` says when)."""
        p = next((p for p in offers(self.rt, w) if review in (None, p["review"])), None)
        if p is None:
            raise NothingOffered(tr("No newer version is offered for this application."))
        known = store.get(self.rt.store, p["review"])
        if known is not None and known.state != ReviewState.CANCELLED:
            raise Busy(tr("This version was reviewed already."))
        job = Job(
            title=tr("Review the update of {name} to {version}", name=w.name, version=p["to"]),
            category=str(
                p.get("category")
                or (Category.PATCH if p["kind"] in ("rebuild", "patch") else Category.UPGRADE)
            ),
            target=f"workload/{w.id}",
            reason=tr(
                "A person asked for it. On a copy of its data, without changing the application."
            ),
            steps=[Step(action="app.update.review", params=p)],
            requested_by=actor,
            idempotency_key=f"app-update-review-start:{p['review']}",
            urgent=True,
        )
        made = await self.rt.engine.preview(job)
        if not approve:
            return made
        if made.state == JobState.AWAITING_APPROVAL:
            return await self.rt.engine.approve(made.id, actor, made.fingerprint)
        later = made.not_before is not None and made.not_before > datetime.now(UTC)
        if made.state != JobState.SCHEDULED or not made.by_policy or not later:
            return made
        started = await self.rt.engine.start_at(
            made.id, actor, None, made.fingerprint, in_person=in_person
        )
        await self.rt.dispatch()
        return started

    async def cancel(self, review: UpdateReview, actor: str) -> None:
        if review.state in (ReviewState.TAKEN_OVER, ReviewState.CANCELLED):
            raise Refused(tr("This review cannot be cancelled any more."))
        await self.reviews._cancel(review, tr("Cancelled by {name}.", name=actor))
        self.rt.audit.record(actor, "update.plan.change", f"workload/{review.workload}",
                             detail={"review": review.id, "action": "cancel"})  # fmt: skip

    def _open_job(self, review: UpdateReview) -> Job | None:
        job = self.reviews._job(review)
        if job is None or job.state not in (JobState.AWAITING_APPROVAL, JobState.SCHEDULED):
            return None
        return job

    async def _start_at(self, job: Job, actor: str, when: datetime | None, in_person: bool) -> Job:
        """The person's choice: the rules that put policy jobs in the window leave it."""
        return await self.rt.engine.start_at(job.id, actor, when, in_person=in_person)

    async def plan(
        self,
        review: UpdateReview,
        action: str,
        at: str | None,
        actor: str,
        *,
        in_person: bool = False,
    ) -> None:
        held = (
            review.state == ReviewState.WAITS
            and bool(review.reasons)
            and all(r.kind == "held" for r in review.reasons)
        )
        if action == "hold":
            scheduled = self._open_job(review) if review.state == ReviewState.PASSED else None
            if scheduled is None:
                raise Refused(tr("Only a scheduled takeover can be held."))
            await self.rt.engine.withdraw(scheduled.id, tr("Held by {name}.", name=actor))
            review.state = ReviewState.WAITS
            review.reasons.append(Reason(kind="held", text=tr("Held by {name}.", name=actor)))
            review.job, review.scheduled_for = None, None
            await store.save(self.rt, review)
        elif action in ("now", "move"):
            when = _when(self.rt, at) if action == "move" else None
            if held:
                # The job first: when it cannot be made, the review still waits, held.
                job = await self.takeover(review, actor)
                review.state, review.reasons = ReviewState.PASSED, []
            elif review.state == ReviewState.PASSED:
                job = self._open_job(review) or await self.takeover(review, actor)
            else:
                raise Refused(tr("This review waits for an administrator's approval."))
            job = await self._start_at(job, actor, when, in_person)
            review.job = job.id
            review.scheduled_for = when.isoformat() if when else None
            await store.save(self.rt, review)
        else:
            raise BadTime(tr("Choose now, a later time or hold."))
        self.rt.audit.record(actor, "update.plan.change", f"workload/{review.workload}",
                             detail={"review": review.id, "action": action, "at": at})  # fmt: skip

    async def approve(self, review: UpdateReview, actor: str, *, in_person: bool) -> Job:
        if review.state != ReviewState.WAITS:
            raise Refused(tr("This review does not wait for an approval."))
        untried = any(r.kind == "no_trial" for r in review.reasons)
        if untried and not in_person:
            raise NotInPerson(tr("Only a person signed in to OpsTend can approve this change."))
        # The job first: when it cannot be made, the review still waits with its reasons.
        job = await self.takeover(review, actor, untried=untried, in_person=in_person)
        review.state = ReviewState.PASSED
        review.reasons = []
        review.job = job.id
        review.scheduled_for = job.not_before.isoformat() if job.not_before else None
        await store.save(self.rt, review)
        self.rt.audit.record(actor, "update.plan", f"workload/{review.workload}", job_id=job.id,
                             detail={"review": review.id, "approved": True})  # fmt: skip
        return job

    async def takeover(
        self, review: UpdateReview, actor: str, *, untried: bool = False, in_person: bool = False
    ) -> Job:
        """The takeover job of a passed review, as self-management would make it; approved
        by `actor` (a person, or "policy"), in the next maintenance window."""
        from opstend.api.workloads import untried as without_trial
        from opstend.selfmanage import autonomous
        from opstend.workloads.updates import AppUpdates

        w = Workload.model_validate(self.rt.store.get("workload", review.workload))
        doc = self.rt.store.get("app_update", w.id)
        news = AppUpdates.model_validate(doc) if doc else None
        offered, steps_ = self.rt.adapter_update(w)
        item = {"offer": offered, "steps": steps_} if offered is not None else None
        passed = review.model_copy(update={"state": ReviewState.PASSED})
        wanted = autonomous.propose(w, news, item, [passed.model_dump(mode="json")], str)
        p = next((x for x in wanted if x.key == takeover_key(review.id)), None)
        if p is None:
            raise Refused(tr("The offer changed since the review; look for new versions again."))
        job_steps = [without_trial(s) if untried else s for s in p.steps]
        job = Job(
            title=tr("Take over the reviewed update of {name}", name=w.name),
            category=str(p.category), target=p.target, reason=p.reason, steps=job_steps,
            requested_by="system" if actor == "policy" else actor,
            idempotency_key=takeover_key(review.id),
            not_before=self.rt.governor.policy.window.next_open()[0],
        )  # fmt: skip
        made = await self.rt.engine.preview(job, auto_approve=actor == "policy")
        if made.state == JobState.AWAITING_APPROVAL and actor != "policy":
            made = await self.rt.engine.approve(
                made.id, actor, made.fingerprint, in_person=in_person
            )
        return made


class NotInPerson(RuntimeError):
    """Only a person signed in to the web app may approve this (HTTP 403)."""
