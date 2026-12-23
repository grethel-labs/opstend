"""A job whose action took its change back completely says so and ends rolled back (#744).
Only then: whatever may still be there stays a failure to follow up."""

from __future__ import annotations

from typing import Any

import pytest

from opstend.core.audit import AuditLog
from opstend.core.jobs import (
    ActionRegistry,
    Engine,
    FunctionAction,
    Job,
    JobError,
    JobState,
    Kept,
    Step,
    StepState,
    TookBack,
)
from opstend.core.store import Store

NOTHING_LEFT = "A step failed. Its change was taken back; nothing is left to do."


def raises(error: Exception):
    async def run(params: dict[str, Any], ctx: Any) -> dict[str, Any]:
        raise error

    return run


async def ran(tmp_path, error: Exception, *before: Exception | None) -> Job:
    """A job of one step per entry of `before` (its value: what its rollback raises), then
    the step that fails with `error`."""
    store = Store(":memory:")
    registry = ActionRegistry()
    for n, undo_fails in enumerate(before):

        async def run(params: dict[str, Any], ctx: Any) -> dict[str, Any]:
            return {}

        async def rollback(params, ctx, result, failing=undo_fails) -> None:
            if failing is not None:
                raise failing

        registry.register(
            FunctionAction(f"test.step{n}", "network", describe=str, execute=run, undo=rollback)
        )
    registry.register(FunctionAction("test.fails", "network", describe=str, execute=raises(error)))
    engine = Engine(store, AuditLog(tmp_path / "audit.log"), registry)
    steps = [Step(action=f"test.step{n}") for n in range(len(before))]
    job = Job(title="t", category="network", target="x", requested_by="anna",
              reason="r", steps=[*steps, Step(action="test.fails")])  # fmt: skip
    job = await engine.preview(job)
    await engine.approve(job.id, "anna", job.fingerprint, in_person=True)
    return await engine.run(job.id)


async def test_the_job_says_that_nothing_is_left(tmp_path):
    job = await ran(tmp_path, TookBack("The change was taken back: nobody answered."))
    assert (job.state, job.message) == (JobState.ROLLED_BACK, NOTHING_LEFT)
    step = job.steps[0]
    assert (step.state, step.error) == (
        StepState.FAILED,
        "The change was taken back: nobody answered.",
    )


async def test_the_steps_before_it_are_taken_back_too(tmp_path):
    job = await ran(tmp_path, TookBack("no"), None)
    assert (job.state, job.message) == (JobState.ROLLED_BACK, NOTHING_LEFT)


@pytest.mark.parametrize(
    "undo, says",
    [(Kept(), "stays in place"), (RuntimeError("stuck"), "manual follow-up")],
)
async def test_a_step_before_it_that_stays_is_still_said(tmp_path, undo, says):
    job = await ran(tmp_path, TookBack("no"), undo)
    assert job.state == JobState.FAILED and says in job.message


async def test_any_other_failure_is_as_before(tmp_path):
    job = await ran(tmp_path, JobError("no"))
    assert job.state == JobState.FAILED and "manual follow-up" in job.message
