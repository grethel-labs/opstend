"""Reading and writing reviews. Only the leader writes, and only once every node can
read them (node feature `update-reviews`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from opstend.i18n import tr
from opstend.workloads import reviews
from opstend.workloads.reviews.model import OPEN, STEP_NAMES, ReviewState, UpdateReview

if TYPE_CHECKING:
    from opstend.runtime import Runtime

LISTED = 20


class NotEverywhere(RuntimeError):
    """A node of the fleet cannot read reviews yet."""


def get(store: Any, review_id: str) -> UpdateReview | None:
    doc = store.get(reviews.KIND, review_id)
    return UpdateReview.model_validate(doc) if doc else None


def of(store: Any, workload_id: str, limit: int = LISTED) -> list[UpdateReview]:
    """The reviews of an application, newest first."""
    found = [
        UpdateReview.model_validate(d)
        for d in store.list(reviews.KIND)
        if d.get("workload") == workload_id
    ]
    return sorted(found, key=lambda r: r.created_at, reverse=True)[:limit]


def open_review(store: Any, workload_id: str) -> UpdateReview | None:
    """The review under way, passed (to be taken over) or waiting for a person."""
    return next((r for r in of(store, workload_id) if r.state in OPEN), None)


async def drop(rt: Runtime, review_id: str) -> None:
    """Forget a review that could not take place, so that it is made again later."""
    _everywhere(rt)
    await rt.write({"op": "delete", "kind": reviews.KIND, "id": review_id})


def _everywhere(rt: Runtime) -> None:
    if old := reviews.old_nodes(rt):
        raise NotEverywhere(
            tr("Autonomous updates need every node to be up to date first: {nodes}.",
               nodes=", ".join(old))
        )  # fmt: skip


async def save(rt: Runtime, review: UpdateReview) -> None:
    _everywhere(rt)
    review.touch()
    await rt.write(
        {"op": "put", "kind": reviews.KIND, "id": review.id, "data": review.model_dump(mode="json")}
    )
    rt.publish(
        {
            "type": "update_review",
            "id": review.id,
            "workload": review.workload,
            "state": review.state,
        }
    )


_SHOWN = (ReviewState.RUNNING, ReviewState.PASSED, ReviewState.WAITS, ReviewState.FAILED,
          ReviewState.TAKEN_BACK)  # fmt: skip


def update_state(store: Any, workload_id: str) -> dict[str, Any] | None:
    """What the applications page shows of the newest review: `Update` of
    `GET /api/apps/overview` (docs/design-app-shop.md), with `state` "reviewing",
    "scheduled", "running", "taken_back", "waits" or "failed". `step` and `steps` only
    while it is reviewed; the steps with their findings are in the review itself. None
    when there is nothing to show."""
    newest = next(iter(of(store, workload_id, 1)), None)
    if newest is None or newest.state not in _SHOWN:
        return None
    first = newest.reasons[0].text if newest.reasons else ""
    out: dict[str, Any] = {
        "version": newest.to_version,
        "kind": newest.kind,
        "step": None,
        "steps": None,
        "scheduled_for": None,
        "job": None,
        "review": newest.id,
    }
    if newest.state == ReviewState.RUNNING:
        return {**out, "state": "reviewing", "step": newest.step, "steps": len(STEP_NAMES),
                "text": tr("Being reviewed: step {step} of {steps}.", step=newest.step,
                           steps=len(STEP_NAMES))}  # fmt: skip
    if newest.state == ReviewState.PASSED:
        job = store.get("job", newest.job) if newest.job else None
        if (job or {}).get("state") in ("running", "verifying"):
            return {**out, "state": "running", "job": newest.job,
                    "text": tr("The reviewed update is being taken over.")}  # fmt: skip
        return {**out, "state": "scheduled", "job": newest.job,
                "scheduled_for": newest.scheduled_for or (job or {}).get("not_before"),
                "text": tr("The review passed; the takeover is scheduled.")}  # fmt: skip
    texts = {
        ReviewState.TAKEN_BACK: tr("The update did not work and was taken back."),
        ReviewState.WAITS: first or tr("The update waits for your approval."),
        ReviewState.FAILED: first or tr("The review failed."),
    }
    return {**out, "state": str(newest.state), "job": newest.job, "text": texts[newest.state]}


REVIEW_START = "app-update-review-start:"
TAKEOVER = "app-update-review:"


def vouches(store: Any, job: Any) -> bool:
    """Whether a job is what the rule for reviewed jobs approves, now: the application
    still updates by the rule `autonomous`, and the job is either the review of an offer
    (it changes nothing but makes a backup) or the takeover of a review stored as passed,
    with exactly the images and adapter version that review tried, the job of its
    takeover (not one a person rejected), in its category, and with every switch the pass
    rested on still on. Anything else, also a job with such a key, is not.

    The managed vulnerability data service that is reached without TLS is taken over by
    other steps (`vulndata.adapter_update_steps`); its switch to HTTPS installs the version
    and is held to the same rules."""
    from opstend import vulndata
    from opstend.workloads.models import UpdatePolicy, Workload
    from opstend.workloads.reviews import adapt
    from opstend.workloads.reviews.model import review_id

    key = str(job.idempotency_key or "")
    start = key.startswith(REVIEW_START)
    if (not start and not key.startswith(TAKEOVER)) or not job.steps:
        return False
    rid = key.removeprefix(REVIEW_START if start else TAKEOVER)
    action = "app.update.review" if start else "workload.update"
    # `source` only with `tried`: a takeover that builds again installs other bytes than
    # were tried, one that names the tried images never builds.
    allowed = {"workload", "images", "review", "adapter", "source", "tried", "basis"}
    switch = None if start else vulndata.switch_in(store, job.steps)
    if switch is None and any(step.action != action for step in job.steps):
        return False
    if switch is not None and not (switch.get("adapter") and "images" in switch):
        return False  # without them it installs whatever the catalog has by then
    # What installs something, or reviews it.
    judged = [switch] if switch is not None else [step.params for step in job.steps]
    for p in judged:
        images = dict(p.get("images") or {})
        if p.get("review") != rid:
            return False
        if not start and set(p) - allowed:
            return False  # e.g. `untried`: a takeover always tries a copy again
        adapter = str(p.get("adapter") or "")
        # A version Zorec adapted (`+zorec.<n>`) is not part of the review's id; whether
        # it is the one the review passed with is checked below.
        if "+zorec." not in adapter and review_id(str(p.get("workload") or ""), images,
                                                  adapter) != rid:  # fmt: skip
            return False
        if job.target != f"workload/{p.get('workload')}":
            return False
    doc = store.get("workload", job.target.removeprefix("workload/"))
    if doc is None:
        return False
    w = Workload.model_validate(doc)
    if w.updates != UpdatePolicy.AUTONOMOUS:
        return False
    if start:
        return True
    found = get(store, rid)
    if found is None or found.state != ReviewState.PASSED or found.job not in (None, job.id):
        return False
    category = found.category or ("patch" if found.kind in ("rebuild", "patch") else "upgrade")
    on = {"majors": w.update_options.majors, "wider_rights": w.update_options.wider_rights}
    return (
        str(job.category) == category
        and all(on[name] for name in found.relied_on)
        and (w.update_options.marked_fixes or not found.despite_marks)
        and all(dict(p.get("images") or {}) == found.images for p in judged)
        and all(p.get("adapter", "") == _adapter_of(found) for p in judged)
        and all(_binds(p, found) for p in judged)
        and (switch is None or found.adapter is None)
        and (found.adapter is None or all(adapt.found_for(store, p) for p in judged))
    )


def _binds(p: dict[str, Any], found: UpdateReview) -> bool:
    """Whether the step installs what the review tried where it was built from source."""
    tried = dict(p.get("tried") or {})
    if tried != found.tried or str(p.get("basis") or "") != found.basis:
        return False
    source = p.get("source")
    return not source or (bool(tried) and set(source.get("services") or []) <= set(tried))


def _adapter_of(found: UpdateReview) -> str:
    """The adapter version the takeover of a passed review installs ("" for none)."""
    if found.adapter is not None:
        return found.adapter.version  # the version Zorec adapted, approved by the review
    return found.to_version if found.kind == "adapter" else ""
