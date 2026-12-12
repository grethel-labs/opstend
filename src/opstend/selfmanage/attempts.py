"""Bounded automatic attempts at setting a system service up.

Self-management sets OpsTend's own system services up by itself (OpenBao, the
vulnerability data service). When a setup job fails, it tries again by itself, waiting
longer each time (`BACKOFF_S`), at most `LIMIT` times in all. Then it stops and asks a
person once: one incident that names the step that failed and its last error, and one
job that tries again when a person approves it. Nobody approves each try.

A new run of attempts starts after a job that succeeded, after a person's retry (the
job offered once the limit was reached, approved and run), or when what the job would
do changed (`planned`: another host, other mirrors). Jobs a person declined or that were
withdrawn neither count nor end a run.

Everything is worked out from the jobs in the replicated store, so a new leader carries
on where the old one stopped.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime

from opstend import i18n
from opstend.core.jobs import Job, JobState, Step
from opstend.i18n import tr, trn

LIMIT = 3
# Before the second and the third attempt. No shorter than the policy's default cooldown
# (10 minutes per target), which would otherwise hold the next attempt as "needs you",
# and all three fit its default budget (3 in 60 minutes).
BACKOFF_S = (600.0, 1800.0)
# Jobs that fix a cause on a host (the Proxmox repository, ...) carry keys with this
# prefix: once one succeeded, what failed before it no longer counts.
FIX_PREFIX = "system:fix:"
# Store meta: slot -> id of the job that was offered to a person once LIMIT was reached.
RETRIES = "system.retries"

_FAILED = (JobState.FAILED, JobState.ROLLED_BACK)
_IGNORED = (JobState.REJECTED, JobState.CANCELLED)


@dataclass(frozen=True)
class Attempts:
    failed: tuple[Job, ...] = ()  # the failed jobs of the current run, newest first

    @property
    def count(self) -> int:
        return len(self.failed)

    @property
    def last(self) -> Job | None:
        return self.failed[0] if self.failed else None

    @property
    def exhausted(self) -> bool:
        """No automatic attempt is left: a person decides on the next."""
        return self.count >= LIMIT

    def wait(self, now: datetime) -> float:
        """Seconds until the next automatic attempt may start; 0 when it may start now
        (and when none is left: then it is a person's turn)."""
        if not self.failed or self.exhausted:
            return 0.0
        last = self.failed[0]
        pause = BACKOFF_S[min(self.count, len(BACKOFF_S)) - 1]
        return max(0.0, last.updated_at.timestamp() + pause - now.timestamp())


def inputs(steps: Iterable[Step]) -> str:
    """What a setup job would do, comparable between jobs: actions and parameters."""
    return json.dumps([[s.action, s.params] for s in steps], sort_keys=True, default=str)


def series(
    jobs: Iterable[Job],
    *,
    retried: set[str] | None = None,
    planned: str | None = None,
    measure: Callable[[list[Step]], str] = inputs,
    since: datetime | None = None,
) -> Attempts:
    """The current run of failed attempts among the setup jobs of one slot.

    `retried`: jobs a person started after the limit; each begins a run of its own.
    `planned`: what the job made now would do, as `measure` (by default `inputs`) says
    it; a failed job made for something else ends the run.
    `since`: when a fix for the cause succeeded (`fixed_at`); older failures end the run.
    """
    retried = retried or set()
    failed: list[Job] = []
    for job in sorted(jobs, key=lambda j: j.created_at, reverse=True):
        if job.state in _IGNORED:
            continue
        if job.state not in _FAILED:
            if job.state == JobState.SUCCEEDED:
                break
            continue  # still open: the caller waits for it
        if planned is not None and measure(job.steps) != planned:
            break
        if since is not None and job.created_at < since:
            break
        failed.append(job)
        if job.id in retried:
            break
    return Attempts(tuple(failed))


def fixed_at(jobs: Iterable[Job]) -> datetime | None:
    """When the latest job that fixed a cause on a host succeeded, or None."""
    done = [
        j.updated_at
        for j in jobs
        if j.state == JobState.SUCCEEDED and (j.idempotency_key or "").startswith(FIX_PREFIX)
    ]
    return max(done) if done else None


def failure(job: Job) -> tuple[str, str]:
    """The step that failed and its error, each with its template where it has one."""
    for step in job.steps:
        if step.error:
            title = i18n.stored(step.title or step.action, step.i18n.get("title"))
            return title, i18n.stored(step.error, step.i18n.get("error"))
    return str(job.title), job.stored_text("message") or tr("The job failed.")


def summary(service: str, tries: Attempts) -> str:
    """One sentence for the incident: how often, which step, which error."""
    if tries.last is None:
        return ""
    step, error = failure(tries.last)
    return trn(
        "Setting up {service} failed {count} time. The step that failed: {step}. "
        "The last error: {error}",
        "Setting up {service} failed {count} times in a row. The step that failed: {step}. "
        "The last error: {error}",
        by="count",
        count=tries.count,
        service=service,
        step=str(step).rstrip("."),
        error=str(error).rstrip("."),
    )


def offered(meta: str | None, slot: str) -> str:
    """The job offered to a person for `slot` once the limit was reached, or ""."""
    return str(json.loads(meta or "{}").get(slot) or "")


def offer(meta: str | None, slot: str, job_id: str) -> str:
    """The meta value with `job_id` as the job offered for `slot`."""
    return json.dumps({**json.loads(meta or "{}"), slot: job_id}, sort_keys=True)
