"""A job whose action took its change back completely says so and ends rolled back (#744),
and one whose action changed nothing says that. Only then: whatever may still be there
stays a failure to follow up."""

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
    Untouched,
)
from opstend.core.store import Store

NOTHING_LEFT = "A step failed. Its change was taken back; nothing is left to do."
UNTOUCHED = "A step failed. Nothing was changed."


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


async def test_what_the_step_had_to_show_is_kept(tmp_path):
    job = await ran(tmp_path, TookBack("no", {"trial": {"logs": "x"}}))
    assert (job.message, job.steps[0].output) == (NOTHING_LEFT, {"trial": {"logs": "x"}})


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


async def test_a_step_that_changed_nothing_says_so(tmp_path):
    job = await ran(tmp_path, Untouched("The service does not answer."))
    assert (job.state, job.message) == (JobState.FAILED, UNTOUCHED)
    step = job.steps[0]
    assert (step.state, step.error) == (StepState.FAILED, "The service does not answer.")


@pytest.mark.parametrize(
    "undo, state, says",
    [
        (None, JobState.ROLLED_BACK, "Completed steps were rolled back"),
        (Kept(), JobState.FAILED, "stays in place"),
        (RuntimeError("stuck"), JobState.FAILED, "manual follow-up"),
    ],
)
async def test_what_an_earlier_step_changed_is_still_said(tmp_path, undo, state, says):
    job = await ran(tmp_path, Untouched("no"), undo)
    assert job.state == state and says in job.message


@pytest.mark.parametrize("earlier", ["the step before", "the same step"])
async def test_what_another_node_may_have_changed_is_not_denied(tmp_path, earlier):
    """A new leader carries the job on: of what ran before, this one knows nothing."""

    async def nothing(params: dict[str, Any], ctx: Any) -> dict[str, Any]:
        return {}

    store, registry = Store(":memory:"), ActionRegistry()
    registry.register(FunctionAction("test.first", "network", describe=str, execute=nothing))
    registry.register(
        FunctionAction("test.fails", "network", describe=str, execute=raises(Untouched("no")))
    )
    engine = Engine(store, AuditLog(tmp_path / "audit.log"), registry)
    job = await engine.preview(
        Job(
            title="t",
            category="network",
            target="x",
            requested_by="anna",
            reason="r",
            steps=[Step(action="test.first"), Step(action="test.fails")],
        )
    )
    await engine.approve(job.id, "anna", job.fingerprint, in_person=True)
    doc = store.get("job", job.id)
    if earlier == "the step before":
        doc["steps"][0] |= {"state": "done", "output": {}}
    else:
        doc["steps"] = doc["steps"][1:]
        doc["steps"][0]["started_at"] = "2026-12-23T10:00:00Z"
    store.put("job", job.id, doc)
    done = await engine.run(job.id)
    assert done.state in (JobState.FAILED, JobState.ROLLED_BACK)
    assert "Nothing was changed" not in done.message


async def test_an_action_that_failed_after_its_run_did_change_something(tmp_path):
    """Said by the readback, it is not believed: the step has run."""
    store, registry = Store(":memory:"), ActionRegistry()

    async def run(params: dict[str, Any], ctx: Any) -> dict[str, Any]:
        return {}

    async def verify(params: dict[str, Any], ctx: Any, result: Any) -> bool:
        raise Untouched("no")

    registry.register(FunctionAction("test.x", "network", describe=str, execute=run, check=verify))
    engine = Engine(store, AuditLog(tmp_path / "audit.log"), registry)
    job = await engine.preview(
        Job(
            title="t",
            category="network",
            target="x",
            requested_by="anna",
            reason="r",
            steps=[Step(action="test.x")],
        )
    )
    await engine.approve(job.id, "anna", job.fingerprint, in_person=True)
    done = await engine.run(job.id)
    assert done.state == JobState.FAILED and "manual follow-up" in done.message
