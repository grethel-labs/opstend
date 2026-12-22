"""A draft that nobody wants any more: the application an installation was going to start,
when a person said no to it before anything started. The draft goes at once and its short
name is free again; the job stays in the log and says what happened.

Only a rejection is final. A job that was withdrawn (cancelled) is often asked again at
once, with the same application (it was busy for a moment), so it never clears a draft;
nor does one that failed or ran out of time: the draft stays for a look, and a person
discards it (`discard`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from opstend.core.jobs import TERMINAL, JobState
from opstend.workloads.models import WorkloadState

if TYPE_CHECKING:
    from opstend.core.jobs import Job
    from opstend.runtime import Runtime

KEEPS = (JobState.FAILED, JobState.CANCELLED, JobState.ROLLED_BACK)


def never_started(doc: dict[str, Any] | None) -> bool:
    """A draft that was never deployed: nothing of it exists outside the store."""
    return doc is not None and doc.get("state") == WorkloadState.DRAFT and not doc.get("started_at")


def waiting_jobs(rt: Runtime, workload_id: str, *, besides: str = "") -> list[Job]:
    """The jobs that could still start the application."""
    return [
        j
        for j in rt.engine.list()
        if j.id != besides and j.state not in TERMINAL and j.target == f"workload/{workload_id}"
    ]


async def discard(rt: Runtime, workload_id: str) -> bool:
    """Clear away a draft that never started, with the secrets sealed for it. False when
    there is none to clear (it started, or is not a draft)."""
    doc = rt.store.get("workload", workload_id)
    if doc is None or not never_started(doc):
        return False
    for secret_id in sorted(set((doc.get("secrets") or {}).values())):
        found = rt.store.get("secret", secret_id)
        if found is not None and found.get("owner") == f"workload/{workload_id}":
            await rt.write({"op": "delete", "kind": "secret", "id": secret_id})
    await rt.write({"op": "delete", "kind": "workload", "id": workload_id})
    return True


async def after_rejection(rt: Runtime, job: Job) -> None:
    """A person rejected an installation: its draft goes, unless another job still waits
    to start it."""
    if job.state != JobState.REJECTED:
        return
    for step in job.steps:
        if step.action != "workload.deploy" or not step.params.get("fresh"):
            continue
        workload_id = str(step.params.get("workload", ""))
        if workload_id and not waiting_jobs(rt, workload_id, besides=job.id):
            if await discard(rt, workload_id):
                rt.audit.record(
                    "opstend", "workload.discard", f"workload/{workload_id}", job_id=job.id,
                    detail={"why": "installation rejected"},
                )  # fmt: skip
