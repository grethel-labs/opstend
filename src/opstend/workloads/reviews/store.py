"""Reading and writing reviews. Only the leader writes, and only once every node can
read them (node feature `update-reviews`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from opstend.i18n import tr
from opstend.workloads import reviews
from opstend.workloads.reviews.model import OPEN, ReviewState, UpdateReview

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


async def save(rt: Runtime, review: UpdateReview) -> None:
    if old := reviews.old_nodes(rt):
        raise NotEverywhere(
            tr("Autonomous updates need every node to be up to date first: {nodes}.",
               nodes=", ".join(old))
        )  # fmt: skip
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
    """What the applications page shows of the newest review (`Instance.update` of
    `GET /api/apps/overview`): `reviewing` with `step` and `steps`, `scheduled` with
    `scheduled_for` and `job`, `running`, `taken_back`, `waits`, `failed`; each with
    `review`. None when there is nothing to show."""
    newest = next(iter(of(store, workload_id, 1)), None)
    if newest is None or newest.state not in _SHOWN:
        return None
    out: dict[str, Any] = {"review": newest.id}
    if newest.state == ReviewState.RUNNING:
        steps = [s.model_dump(mode="json", exclude={"findings"}) for s in newest.steps]
        return {**out, "state": "reviewing", "step": newest.step, "steps": steps}
    if newest.state == ReviewState.PASSED:
        job = store.get("job", newest.job) if newest.job else None
        state = (job or {}).get("state")
        if state in ("running", "verifying"):
            return {**out, "state": "running", "job": newest.job}
        return {
            **out,
            "state": "scheduled",
            "job": newest.job,
            "scheduled_for": newest.scheduled_for or (job or {}).get("not_before"),
        }
    return {**out, "state": str(newest.state)}
