"""The stored review of one offered version (document kind `update_review`)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import Field

from opstend.core.models import Localized, Stored

STEP_NAMES = ("found", "notes", "function", "security", "adapter", "plan")


class ReviewState(StrEnum):
    RUNNING = "running"
    PASSED = "passed"
    WAITS = "waits"
    FAILED = "failed"
    TAKEN_OVER = "taken_over"
    TAKEN_BACK = "taken_back"
    CANCELLED = "cancelled"


OPEN = (ReviewState.RUNNING, ReviewState.PASSED, ReviewState.WAITS)


class StepState(StrEnum):
    TODO = "todo"
    RUNNING = "running"
    OK = "ok"
    CHANGED = "changed"
    ATTENTION = "attention"
    FAILED = "failed"
    SKIPPED = "skipped"


class Finding(Stored):
    text: str
    level: Literal["info", "attention", "blocker"] = "info"
    # What the new version may do more than the running one (`verdict.growth`): the
    # notifications name it. Left out when false.
    growth: bool = Field(default=False, exclude_if=lambda value: not value)


class Step(Stored):
    n: int
    name: Literal["found", "notes", "function", "security", "adapter", "plan"]
    state: StepState = StepState.TODO
    findings: list[Finding] = Field(default_factory=list)
    started_at: str | None = None
    ended_at: str | None = None


class Probe(Stored):
    kind: Literal["http", "tcp", "command", "page", "same"]
    target: str
    ok_running: bool | None = None
    ok_copy: bool = False
    detail: str = ""


class AdapterChange(Stored):
    version: str
    pending: str
    diff: list[str] = Field(default_factory=list)
    drafts: int = 0


# Why a review waits or failed. `held`: a person held its takeover; an operator may
# resume it. `rebuilt`: the takeover builds its images from source again, so it would
# not install exactly the bytes tried. Every other kind waits for an administrator's
# approval (or failed).
ReasonKind = Literal[
    "held", "wider_rights", "major", "manual_step", "new_setting", "finding", "no_trial",
    "observe", "failed_trial", "failed_check", "failed_probe", "moved", "rebuilt", "other",
]  # fmt: skip


class Reason(Stored):
    text: str
    kind: ReasonKind = "other"
    # A step by hand only the keyword rules named, in a fix: the switch `marked_fixes`
    # would have let it through. Older nodes ignore it.
    marked: bool = Field(default=False, exclude_if=lambda value: not value)


class UpdateReview(Localized):
    id: str
    workload: str
    kind: Literal["rebuild", "patch", "minor", "major", "adapter"]
    # The switches of the rule a pass rested on: its takeover runs by itself only while
    # they are still on.
    relied_on: list[Literal["majors", "wider_rights"]] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    # A fix whose notes the keyword rules mark got through because of the switch
    # `marked_fixes`: like `relied_on`, but a field of its own, which older nodes ignore.
    despite_marks: bool = Field(default=False, exclude_if=lambda value: not value)
    # The policy category of its takeover (an adapter update that only fixes: "patch").
    category: Literal["patch", "upgrade"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # For an adapter update built from source: the image ID per such service that the
    # passed trial ran, and what it was built and tried for (`redefine.tried_basis`).
    # The takeover of the rule `autonomous` installs exactly these, or nothing.
    tried: dict[str, str] = Field(default_factory=dict, exclude_if=lambda value: not value)
    basis: str = Field(default="", exclude_if=lambda value: not value)
    from_version: str = ""
    to_version: str = ""
    images: dict[str, str] = Field(default_factory=dict)
    state: ReviewState = ReviewState.RUNNING
    step: int = Field(default=1, ge=1, le=6)
    model: str | None = None
    steps: list[Step] = Field(default_factory=list)
    probes: list[Probe] = Field(default_factory=list)
    adapter: AdapterChange | None = None
    reasons: list[Reason] = Field(default_factory=list)
    # What a rule a person switched on later did to this review (`reviews.again`).
    note: str = Field(default="", exclude_if=lambda value: not value)
    job: str | None = None
    scheduled_for: str | None = None
    created_at: str = ""
    updated_at: str = ""

    def at(self, name: str) -> Step:
        return next(s for s in self.steps if s.name == name)

    def touch(self) -> None:
        self.updated_at = now()


def now() -> str:
    return datetime.now(UTC).isoformat()


def review_id(workload_id: str, images: dict[str, str], adapter_version: str) -> str:
    """One review per application and offered version: its exact images (and the adapter
    version an adapter update brings)."""
    key = " ".join(f"{s}={i}" for s, i in sorted(images.items())) + f" adapter={adapter_version}"
    return f"{workload_id}:{hashlib.sha256(key.encode()).hexdigest()[:12]}"


def needs_key(review: str) -> str:
    """The key of what the rule shows in Operations while a review needs a person (it
    waits, failed or was taken back)."""
    return f"app-update-review-needs:{review}"


def new_review(
    workload_id: str,
    kind: str,
    from_version: str,
    to_version: str,
    images: dict[str, str],
    adapter_version: str = "",
    **more: Any,
) -> UpdateReview:
    at = now()
    return UpdateReview(
        id=review_id(workload_id, images, adapter_version),
        workload=workload_id,
        kind=kind,  # type: ignore[arg-type]
        from_version=from_version,
        to_version=to_version,
        images=images,
        steps=[Step(n=i + 1, name=name) for i, name in enumerate(STEP_NAMES)],  # type: ignore[arg-type]
        created_at=at,
        updated_at=at,
        **more,
    )
