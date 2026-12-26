"""OpsTend's own OpenBao is stopped by some of its jobs (its backup, its update). A job
that needs a secret meanwhile would fail (#687), so the two do not run at the same time.
This only decides whether a job may **start**; a job that runs never waits here, so no
two jobs can wait for each other."""

from __future__ import annotations

from datetime import datetime, timedelta

from opstend import i18n, secrets_carry
from opstend.actions import REBUILDS
from opstend.core.jobs import Job, Step
from opstend.core.store import Store
from opstend.i18n import tr

# A job that needs a secret starts after this and then fails with its own reason.
NEEDS_AT_MOST = timedelta(seconds=900)
# A job that stops OpenBao gives a running one longer: it may download a model.
STOPS_AT_MOST = timedelta(hours=2)
# Repairs do not wait.
REPAIRS = ("workload.restore", "workload.recover")
# A move makes the application again on the other side (`workloads.relocate_job`).
MOVES = frozenset({"workload.relocate", "workload.relocate_back"})
STARTING = REBUILDS | MOVES
STOPPING = STARTING | {"workload.backup"}
ALWAYS_NEEDS = ("vulnerability_data.", "model_service.")


def _stopped_for(title: str) -> str:
    return tr(
        "Waits: OpsTend has stopped OpenBao, which keeps the secrets, for “{title}”.", title=title
    )


def _needed_by(title: str) -> str:
    return tr("Waits until “{title}” is done: it needs OpenBao, which this job stops.", title=title)


def says_waiting(job: Job) -> bool:
    said = i18n.capture({"one": _stopped_for(""), "other": _needed_by("")})
    return job.i18n.get("message", {}).get("t") in {meta["t"] for meta in said.values()}


class Round:
    """One look of the dispatcher at the jobs that are due, oldest first. `running` grows
    with every job it starts. `openbao`: the application, "" when OpsTend runs none."""

    def __init__(self, store: Store, openbao: str, running: list[Job], now: datetime) -> None:
        self.store, self.openbao, self.running, self.now = store, openbao, running, now
        self.waiting: Job | None = None  # a job that stops OpenBao and waits for others
        self.gave_up: set[str] = set()  # jobs that start although they waited

    def holds(self, job: Job) -> str | None:
        """Why `job` does not start now, or None."""
        if not self.openbao or self._repairs(job):
            return None
        if self._stops(job):
            # A person who stops OpenBao now is not made to wait.
            if not job.by_policy and job.not_before is None:
                return None
            limit, other = STOPS_AT_MOST, next((j for j in self.running if self._needs(j)), None)
            said = _needed_by
        elif self._needs(job):
            limit, said = NEEDS_AT_MOST, _stopped_for
            other = next((j for j in self.running if self._stops(j)), self.waiting)
        else:
            return None
        if other is None:
            return None
        # Since when it waits is kept with the job: the same for the next leader.
        late = says_waiting(job) and self.now - job.updated_at >= limit
        if late and not secrets_carry.pending(self.store):
            self.gave_up.add(job.id)
            return None
        if said is _needed_by:
            self.waiting = job
        return said(other.stored_text("title"))

    def _repairs(self, job: Job) -> bool:
        return any(s.action.startswith("secrets.") or s.action in REPAIRS for s in job.steps)

    def _stops(self, job: Job) -> bool:
        return any(
            (s.action in STOPPING and s.params.get("workload") == self.openbao)
            or self.openbao in (s.params.get("workloads") or [])
            for s in job.steps
        )

    def _needs(self, job: Job) -> bool:
        return not self._stops(job) and any(self._step_needs(s) for s in job.steps)

    def _step_needs(self, step: Step) -> bool:
        if step.action.startswith(ALWAYS_NEEDS):
            return True
        workload = step.params.get("workload")
        if step.action not in STARTING or not workload:
            return False
        doc = self.store.get("workload", str(workload))
        return doc is None or bool(doc.get("secrets"))  # not made yet: it will have them
