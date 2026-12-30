"""One job model for every change.

Every change, whether a person or the automation starts it, is a job with the
same lifecycle:

    preview -> (approval) -> run -> verify (readback) -> done
                                \\-> rollback on failure

A preview records a fingerprint of its steps, their parameters and the state it was
computed from. Approving
a stale preview is refused, so nobody approves a change against facts that no
longer hold; the job is withdrawn (cancelled, not rejected: nobody said no).
Each job carries the leader term that admitted it; a deposed leader cannot
execute steps (fencing).
"""

from __future__ import annotations

import asyncio
import builtins
import functools
import hashlib
import json
import logging
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable, Collection
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

from pydantic import Field

from opstend import i18n
from opstend.core import inflight, journal
from opstend.core.audit import AuditLog
from opstend.core.models import Localized, utcnow
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.refusals import ForReader


class JobState(StrEnum):
    PREVIEWED = "previewed"
    AWAITING_APPROVAL = "awaiting_approval"
    SCHEDULED = "scheduled"
    RUNNING = "running"
    VERIFYING = "verifying"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


# Steps that may be run again after the node running them stopped: each first looks
# at what is already so. Updating OpsTend ends with the leader restarting itself; the
# update of a machine with a way back may begin with its controller handing over its
# vote, and the lead with it (see `cluster.lent_votes`).
RESUMABLE = frozenset(
    {
        "opstend.self_update",
        "host.reboot",
        "host.update_vote",
        "host.update_apps_stop",
        "host.update_snapshot",
        "host.patch",
        "host.update_check",
        "host.update_keep",
        "host.update_apps_start",
        "host.update_vote_back",
        "model_service.start",
        "model_service.connect",
        "vulnerability_data.load",
        "vulnerability_data.use",
        "workload.first_start",
        "core.move_cutover",
        "core.move_settle",
    }
)

# Later steps of a job whose earlier step restarts OpsTend (a rollout: its nodes, then the
# firmware of a switch). They run after the restart if they had not begun; one that had is
# not run again.
AFTER_RESTART = frozenset({"network.device_upgrade", "unifi.device_upgrade"})

log = logging.getLogger("opstend.jobs")

# Where the key of a job's commands and the machines they may run on are kept, so that
# they are still found after a restart. Deleted once the job ended; never in a recovery
# copy, and no API serves this kind.
COMMANDS = "job_commands"
NOTE_STEP = 900  # seconds; the latest end of a command is written in these steps

# Steps that try a change on a sealed copy of the application first. The copy and its
# secrets belong to the node that ran them; another node taking over has neither, and
# these steps are not run again from the middle: a whole new job tries again.
TRIALS = frozenset({"workload.update", "workload.configure"})


def only_node(store: Store) -> bool:
    """Whether the fleet is known to be one node, so no other node can have done anything."""
    return len([n for n in store.list("node") if n.get("state") != "left"]) == 1


TERMINAL = {
    JobState.SUCCEEDED,
    JobState.FAILED,
    JobState.ROLLED_BACK,
    JobState.REJECTED,
    JobState.CANCELLED,
}


def unfinished(store: Store) -> builtins.list[dict[str, Any]]:
    """The documents of the jobs that are not over: every state but `TERMINAL`. The one
    way to ask for them: however long the history grows, it is not read."""
    # "" is a job that says no state: it is new.
    return store.where_in("job", "state", ["", *sorted(set(JobState) - TERMINAL)])


# A step whose result has this key did nothing on purpose: what it was for no longer
# applies (see `Engine._steps`). The value says why, in a whole sentence.
SKIP = "skipped"
# A step that did its work, but less than all of it, says what it left out under this key
# of its result: that becomes what the job has to say (a restore test that could restore
# the data but not start the application).
NOTE = "note"
# A step that did only part of what it was for puts here what it did and what not: the
# entry of the log says "partial" with it, never "ok" (the job's words are `NOTE`).
PARTLY = "partly"
# A step with this parameter set only runs after a person approved its job while signed
# in to OpsTend: never the policy, an AI, an API token or a link in a message (the API
# says who approves). An update without a trial on a copy is such a step.
PERSON = "approved_by_a_person"


# Steps that wait for a person whenever they carry this parameter, whether or not who
# made the job set `PERSON`: the engine knows what they do.
PERSON_WITH = {
    "opstend.self_update": "interrupt",  # it ends other people's jobs (#839)
    "host.reboot": "anyway",  # it cuts off what still works on the computer (#972)
    # It deletes a virtual machine (#966), or gives up on data that is gone (#1121).
    "workload.deploy": ("replaces_vm", "empty"),
    "host.memory_guard": "on",  # it changes what a machine ends first (#568)
    "workload.restore": "unsaved",  # what is there now is lost
    "workload.put_back_aside": "aside",  # it overwrites what the application holds
}


def _waits_for_a_person(step: Step, store: Store | None = None) -> bool:
    """`store`: also what the fleet says of the step, for one that has not run yet."""
    if step.params.get(PERSON) is True:
        return True
    if store is not None and step.action == "host.reboot":
        from opstend import hostpower

        if hostpower.needs_a_person(store, str(step.params.get("host"))):
            return True
    names = PERSON_WITH.get(step.action, ())
    names = (names,) if isinstance(names, str) else names
    return any(step.params.get(name) for name in names)


def _left(name: str, finished: builtins.list[tuple[datetime, bool | None]]) -> str:
    """What an ended job says of a command that could not be cut off, once it is over."""
    if not finished or any(ok is None for _, ok in finished):
        return tr("Ended by {name}. What it changed may partly stay. Check the target.", name=name)
    at = max(when for when, _ in finished).strftime("%H:%M:%S")
    if all(ok for _, ok in finished):
        return tr(
            "Ended by {name}. The command that was under way finished without an error at "
            "{time} UTC. The rest of the job was not done. What it changed may partly stay. "
            "Check the target.",
            name=name,
            time=at,
        )
    return tr(
        "Ended by {name}. The command that was under way finished with an error at {time} UTC. "
        "The rest of the job was not done. What it changed may partly stay. Check the target.",
        name=name,
        time=at,
    )


def _stopping(task: asyncio.Task[Any], commands: inflight.Commands) -> bool:
    """Whether the task was cancelled by somebody else than the one ending its job."""
    return task.cancelling() > int(commands.cancelled)


def _settled(commands: inflight.Commands | None) -> None:
    """The end asked for has taken hold, or comes too late: no cancel of its own follows,
    and one already made is off the task."""
    if commands is None:
        return
    commands.stop = False
    task = asyncio.current_task()
    if commands.cancelled and task is not None and task.cancelling():
        task.uncancel()
    commands.cancelled = False


# A step with this parameter names a proof only a person can give ("password"): its job is
# approved only by a caller that checked that proof (`settings_change`, `api.proof`).
ASKS = "asks"


def asks(job: Job) -> set[str]:
    return {str(step.params[ASKS]) for step in job.steps if step.params.get(ASKS)}


def needs_a_person(job: Job, store: Store | None = None) -> bool:
    return any(_waits_for_a_person(step, store) for step in job.steps)


def _not_by_a_person() -> str:
    return tr("Only a person signed in to OpsTend can approve this change.")


class NotStored(Exception):
    """Taking up a job could not be written. Nothing is wrong with the job: it stays as
    it is, and the next round tries again."""


class StepState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"
    ROLLED_BACK = "rolled_back"


class Step(Localized):
    action: str
    params: dict[str, Any] = Field(default_factory=dict)
    title: str = ""
    state: StepState = StepState.PENDING
    effect: str = ""
    output: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


# Who worked out the job being prepared, where that is not who asks for it.
DRAFTED_BY: ContextVar[str] = ContextVar("job_drafted_by", default="")


class Job(Localized):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    title: str
    category: str
    target: str
    reason: str = ""
    requested_by: str = "system"
    state: JobState = JobState.PREVIEWED
    steps: list[Step] = Field(default_factory=list)
    fingerprint: str = ""
    approved_by: str | None = None
    # A person who chose when a job already approved starts (it stays approved by whom it
    # was): its time is theirs, and the rules leave it alone.
    moved_by: str | None = None
    moved_at: datetime | None = None
    term: int = 0
    idempotency_key: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    not_before: datetime | None = None
    # Does not wait for the maintenance window (an acute risk).
    urgent: bool = False
    message: str = ""
    # "zorec": a person prepared it with a button Zorec offered. The server says so (`DRAFTED_BY`).
    drafted_by: str = ""
    # The person who ended it while it ran (`Engine.end`); while it is still running,
    # it is being ended.
    ended_by: str = ""

    @property
    def by_policy(self) -> bool:
        """Approved by the policy and not moved by a person since: the rules own it (its
        time, the window, the kill switch, asking a person again)."""
        return self.approved_by == "policy" and self.moved_by is None


class JobError(RuntimeError):
    pass


class TookBack(JobError):
    """A step failed and its action has already put back everything it changed, and knows
    so: nothing of it is left. The job says that and ends rolled back. Whoever is not sure
    raises `JobError`. `output` is kept on the step."""

    def __init__(self, message: str, output: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.output = output or {}


class Untouched(JobError):
    """A step failed before it changed anything, and its action knows so (a check before
    the first write said no). The job says that nothing was changed, unless something else
    in it did. Whoever is not sure raises `JobError`. `output` is kept on the step."""

    def __init__(self, message: str, output: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.output = output or {}


class Explained(JobError):
    """A step that failed with a sentence which says what happened and what to do: the
    job says it, too."""


class StepFailed(RuntimeError):
    """A step that failed with something to show: `output` is kept on the step, as the
    result of a step that worked is (the logs of a sandbox that did not work, say).
    It must not hold secrets."""

    def __init__(self, message: str, output: dict[str, Any]) -> None:
        super().__init__(message)
        self.output = output


class Refused(ForReader, JobError):
    """Why a person cannot decide about a job now; `reason` is for them to read."""


class NeedsAPerson(Refused):
    """An approval of a step that waits for a person (`PERSON`), by anything else."""


class Kept(Exception):
    """Raised by a rollback: what this step changed stays, on purpose. Its update proved
    good already, or there is no way back; the step is left done, like one that cannot
    be taken back."""


@dataclass
class Context:
    """What an action can use while it runs."""

    job: Job
    store: Store
    log: Callable[[str], None]


class Action(Protocol):
    name: str
    category: str

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        """Describe the effect in one sentence, without changing anything."""

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]: ...

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        """Read back the target and confirm the intended state."""

    async def rollback(
        self, params: dict[str, Any], ctx: Context, result: dict[str, Any]
    ) -> None: ...

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        """Facts the preview depends on, besides the parameters (they always count). A
        change invalidates approval."""


class ActionRegistry:
    def __init__(self) -> None:
        self._actions: dict[str, Action] = {}

    def register(self, action: Action) -> None:
        if action.name in self._actions:
            raise ValueError(f"action {action.name} already registered")
        self._actions[action.name] = action

    def get(self, name: str) -> Action:
        try:
            return self._actions[name]
        except KeyError:
            raise JobError(f"unknown action {name!r}") from None

    def names(self) -> list[str]:
        return sorted(self._actions)

    def may_tell_success(self, action: str) -> bool:
        """Whether an action can have something to tell once it worked (`success_notice`)."""
        return callable(getattr(self._actions.get(action), "success_notice", None))

    def success_notice(self, step: Step) -> tuple[str, str] | None:
        """What to tell once a job with this step worked (title, text), or nothing: the
        action says so with a function `success_notice`. Other jobs stay silent."""
        says = getattr(self._actions.get(step.action), "success_notice", None)
        if not callable(says) or step.state != StepState.DONE:
            return None
        return says(step.params, step.output)

    def carries_on(self, step: Step) -> bool:
        """Whether a step may be run again after the node running it stopped. The action
        says so, never the step: its name is among `RESUMABLE`, or it has a function
        `survives_restart` that reads the parameters."""
        if step.action in RESUMABLE:
            return True
        says = getattr(self._actions.get(step.action), "survives_restart", None)
        return bool(says(step.params)) if callable(says) else False


async def _never(node: str) -> bool:
    return False


class Engine:
    """Creates, approves and runs jobs. Only the current leader runs jobs."""

    def __init__(
        self,
        store: Store,
        audit: AuditLog,
        registry: ActionRegistry,
        term: Callable[[], int] = lambda: 1,
        is_leader: Callable[[], bool] = lambda: True,
        writer: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
        unrivalled: Callable[[], bool] = lambda: True,
    ) -> None:
        self.store = store
        self._writer = writer
        self.audit = audit
        self.registry = registry
        self._term = term
        # Whether only an administrator may approve such steps (`actions.admin_only`,
        # set by the runtime); until it is set, every drafted job waits.
        self.admin_only: Callable[[builtins.list[Step]], bool] = lambda _steps: True
        self._is_leader = is_leader
        self._unrivalled = unrivalled
        self._listeners: list[Callable[[Job], Awaitable[None] | None]] = []
        self._locks: dict[str, asyncio.Lock] = {}
        self._running: dict[str, Job] = {}  # the jobs this node runs right now
        # Of those: the task that runs each, and its commands on machines.
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._commands: dict[str, inflight.Commands] = {}
        self._ending: set[asyncio.Task[None]] = set()
        # Of those jobs: the key of their commands and where some may still be running,
        # each with the time it is over at the latest (stored as `COMMANDS`, for after a restart).
        self._records: dict[str, dict[str, Any]] = {}
        # Set by the runtime: this node's name, the runner that reaches a node, and whether
        # a node counts as down (nothing is waited for on it then).
        self.node_id: Callable[[], str] = lambda: ""
        self.runner_of: Callable[[str], Any] = lambda node: None
        self.is_gone: Callable[[str], bool] = lambda node: False
        # Whether a node is a virtual machine its server says is switched off (#971).
        self.is_off: Callable[[str], Awaitable[bool]] = _never
        # What the fleet says of a step when its job is made (`actions.with_a_yes`).
        self.prepare: Callable[[Step], Step] = lambda step: step
        # Why this node may not run a step at all, or "": asked right before it starts.
        self.refuses: Callable[[str, dict[str, Any]], str] = lambda action, params: ""

    def on_change(self, listener: Callable[[Job], Awaitable[None] | None]) -> None:
        self._listeners.append(listener)

    # -- persistence -----------------------------------------------------

    def get(self, job_id: str) -> Job:
        data = self.store.get("job", job_id)
        if data is None:
            raise Refused(f"job {job_id} not found")
        return Job.model_validate(data)

    def list(
        self, *, open_only: bool = False, target: str | None = None, key: str | None = None
    ) -> builtins.list[Job]:
        """The jobs, newest first: all, those not over, those of one `target` or those
        with one idempotency `key`. Only what is asked for is read."""
        if target is not None:
            docs = self.store.where("job", "target", target)
        elif key is not None:
            docs = self.store.where("job", "idempotency_key", key)
        else:
            docs = unfinished(self.store) if open_only else self.store.list("job")
        jobs = [Job.model_validate(d) for d in docs]
        if open_only and (target is not None or key is not None):
            jobs = [j for j in jobs if j.state not in TERMINAL]
        return sorted(jobs, key=lambda j: j.created_at, reverse=True)

    async def _say(self, job: Job, message: str) -> None:
        """A running step says what it waits for. Not over what a person's end says."""
        if job.state == JobState.RUNNING and not job.ended_by and job.message != message:
            job.message = message
            await self._save(job)

    async def _save(self, job: Job) -> None:
        job.updated_at = utcnow()
        job.remember_texts("title", "reason", "message")
        for step in job.steps:
            step.remember_texts("title", "effect", "error")
        if self._writer is not None:
            # Replicated: the write returns once a majority stored it.
            await self._writer(
                {"op": "put", "kind": "job", "id": job.id, "data": job.model_dump(mode="json")}
            )
        else:
            self.store.put("job", job.id, job)
        if job.state in TERMINAL and self._record(job.id):
            await self._keep(job.id, None)
        for listener in self._listeners:
            result = listener(job)
            if asyncio.iscoroutine(result):
                await result

    # -- lifecycle -------------------------------------------------------

    def _fingerprint(self, job: Job) -> str:
        """Every step counts with its parameters, whatever facts its action names: two jobs
        that do different things never look the same (#620). The parameters count as they
        are stored, so that reading the job again changes nothing. They hold no secrets,
        only the ids sealed values wait under."""
        facts = []
        for step in job.steps:
            action = self.registry.get(step.action)
            params = step.model_dump(mode="json", include={"params"})["params"]
            facts.append([step.action, params, action.fingerprint(step.params, self.store)])
        blob = json.dumps(facts, sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]

    def waits_as_drafted(self, job: Job) -> bool:
        """What Zorec drafted of an administrator's is never started by the rules."""
        return bool(job.drafted_by) and self.admin_only(job.steps)

    def preview_matches(self, job: Job) -> bool:
        """Whether the facts still match the approved preview."""
        return self._fingerprint(job) == job.fingerprint

    async def preview(self, job: Job, *, auto_approve: bool = False) -> Job:
        if job.idempotency_key:
            for existing in self.list(open_only=True):
                if existing.idempotency_key == job.idempotency_key:
                    return existing
        ctx = Context(job=job, store=self.store, log=lambda _m: None)
        job.steps = [self.prepare(step) for step in job.steps]
        for step in job.steps:
            action = self.registry.get(step.action)
            step.effect = await action.preview(step.params, ctx)
            if not step.title:
                step.title = step.effect
        if not job.reason and len(job.steps) == 1:  # an action may say why by itself
            why = getattr(self.registry.get(job.steps[0].action), "reason", None)
            job.reason = why(job.steps[0].params) if callable(why) else ""
        job.fingerprint = self._fingerprint(job)
        job.drafted_by = DRAFTED_BY.get()
        auto_approve = (
            auto_approve and not needs_a_person(job, self.store) and not self.waits_as_drafted(job)
        )
        job.state = JobState.SCHEDULED if auto_approve else JobState.AWAITING_APPROVAL
        if auto_approve:
            job.approved_by = "policy"
        await self._save(job)
        self.audit.record(
            job.requested_by,
            "job.preview",
            job.target,
            job_id=job.id,
            detail={"title": job.title, "auto": auto_approve}
            | ({"drafted_by": job.drafted_by} if job.drafted_by else {}),
        )
        return job

    async def approve(
        self,
        job_id: str,
        actor: str,
        fingerprint: str | None = None,
        *,
        in_person: bool = False,
        proven: Collection[str] = (),
        keep: Callable[[], Awaitable[None]] | None = None,
        detail: dict[str, Any] | None = None,
    ) -> Job:
        """`detail`: for the audit entry, where the approval was not given to this job
        itself. `in_person`: a person approves while signed in to OpsTend (see `PERSON`).
        `proven`: the proofs that were checked for this approval (see `ASKS`). `keep`
        stores what of them the run needs, only once nothing else refuses."""
        async with self._locks.setdefault(job_id, asyncio.Lock()):
            job = self.get(job_id)
            # A person may also take over a job only the policy approved: the kill switch
            # holds policy jobs, and one a person approved expressly runs as approved.
            takeover = job.state == JobState.SCHEDULED and job.approved_by == "policy"
            if job.state != JobState.AWAITING_APPROVAL and not takeover:
                raise JobError(f"job is {job.state}, not awaiting approval")
            if takeover and actor == "policy":
                raise JobError("the policy has approved this job already")
            if actor == "policy" and self.waits_as_drafted(job):
                raise JobError("only a person approves this job")
            await self._check_approval(job, actor, fingerprint, in_person=in_person, proven=proven)
            if keep is not None:
                await keep()
            job.state = JobState.SCHEDULED
            job.approved_by = actor
            await self._save(job)
            self.audit.record(actor, "job.approve", job.target, job_id=job_id, detail=detail)
        await self._replaces(job)
        return job

    async def _replaces(self, job: Job) -> None:
        """A restart a person wants anyway takes the place of the one still waiting for
        the same computer: it would restart it a second time."""
        forced = {
            s.params.get("host")
            for s in job.steps
            if s.action == "host.reboot" and s.params.get("anyway")
        }
        if not forced:
            return
        for other in self.list(open_only=True):
            if other.id != job.id and all(
                s.action == "host.reboot"
                and s.params.get("host") in forced
                and not s.params.get("anyway")
                for s in other.steps
            ):
                await self.withdraw(other.id, tr("Replaced by a restart without waiting."))

    async def _check_approval(
        self,
        job: Job,
        actor: str,
        fingerprint: str | None,
        *,
        in_person: bool,
        proven: Collection[str] = (),
    ) -> None:
        if needs_a_person(job) and not in_person:
            self.audit.record(actor, "job.approve", job.target, "refused", job.id)
            raise NeedsAPerson(_not_by_a_person())
        # Only `approve` is told of proofs, so every other way to approve refuses. Moving
        # the time of a job that is approved asks for none.
        if job.state == JobState.AWAITING_APPROVAL and asks(job) - set(proven):
            self.audit.record(actor, "job.approve", job.target, "refused", job.id)
            raise NeedsAPerson(
                tr("This change needs your proof. Approve it on the page of the job.")
            )
        if fingerprint is not None and fingerprint != job.fingerprint:
            raise Refused("approval refers to a different preview")
        if not self.preview_matches(job):
            # Withdrawn, not declined: nobody said no, so the same change may be proposed
            # again from a fresh preview.
            job.state = JobState.CANCELLED
            job.message = tr("The target changed after the preview. Create a new preview.")
            await self._save(job)
            self.audit.record(actor, "job.stale", job.target, "refused", job.id)
            raise Refused(job.message)

    async def reject(self, job_id: str, actor: str, reason: str = "") -> Job:
        job = self.get(job_id)
        if job.state in TERMINAL or job.state == JobState.RUNNING:
            raise JobError(f"job is {job.state}")
        job.state = JobState.REJECTED
        job.message = reason
        await self._save(job)
        self.audit.record(actor, "job.reject", job.target, job_id=job.id, detail={"reason": reason})
        return job

    async def withdraw(self, job_id: str, reason: str) -> Job:
        """Cancel a job that has not started, because what it was for is gone."""
        job = self.get(job_id)
        if job.state not in (JobState.AWAITING_APPROVAL, JobState.SCHEDULED):
            return job
        job.state = JobState.CANCELLED
        job.message = reason
        await self._save(job)
        self.audit.record("opstend", "job.withdraw", job.target, job_id=job.id)
        return job

    async def ask_again(self, job_id: str, reason: str) -> Job:
        """A job the policy approved, which the policy no longer allows by itself: a
        person decides.
        """
        job = self.get(job_id)
        if job.state != JobState.SCHEDULED or not job.by_policy:
            return job
        job.state, job.approved_by, job.not_before = JobState.AWAITING_APPROVAL, None, None
        job.message = reason
        await self._save(job)
        self.audit.record("opstend", "job.ask", job.target, job_id=job.id)
        return job

    async def reconsider(
        self, job_id: str, *, urgent: bool, reason: str, not_before: datetime | None
    ) -> Job:
        """A job that has not started, judged again by the rules that made it: whether it
        is urgent, why, and (when the policy approved it) when it may start. What it does,
        and so its fingerprint, stays."""
        job = self.get(job_id)
        if job.state not in (JobState.AWAITING_APPROVAL, JobState.SCHEDULED):
            return job
        job.urgent, job.reason = urgent, reason
        if job.state == JobState.SCHEDULED and job.by_policy:
            job.not_before = not_before
        await self._save(job)
        self.audit.record("opstend", "job.reconsider", job.target, job_id=job.id)
        return job

    async def retime(self, job_id: str, not_before: datetime | None, message: str = "") -> Job:
        """When a waiting job may start, and why it waits."""
        job = self.get(job_id)
        if job.state != JobState.SCHEDULED:
            return job
        job.not_before, job.message = not_before, message
        await self._save(job)
        return job

    async def start_at(
        self,
        job_id: str,
        actor: str,
        not_before: datetime | None,
        fingerprint: str | None = None,
        *,
        in_person: bool = False,
    ) -> Job:
        """A person decides when a job starts: approves one that awaits approval, or moves
        one that is already approved (also one that waits for the maintenance window). The
        job is then the person's own: the rules that put policy jobs in the window leave it
        where it is. Moving does not approve: `approved_by` stays, `moved_by` and
        `moved_at` say who chose the time (#442). `not_before` None: now. Refused: a time in the past, a job that is not
        waiting, a preview that is not the one the person saw."""
        async with self._locks.setdefault(job_id, asyncio.Lock()):
            if not_before is not None and not_before <= datetime.now(UTC):
                raise Refused(tr("The start time is in the past."))
            job = self.get(job_id)
            approving = job.state == JobState.AWAITING_APPROVAL
            if not approving and job.state != JobState.SCHEDULED:
                raise Refused(f"job is {job.state}, not waiting")
            if not_before is not None and asks(job):
                raise Refused(
                    tr("This change starts right after the approval. A later time cannot be set.")
                )
            await self._check_approval(job, actor, fingerprint, in_person=in_person)
            job.state = JobState.SCHEDULED
            job.not_before, job.message = not_before, ""
            if approving:
                job.approved_by = actor
            else:
                job.moved_by, job.moved_at = actor, datetime.now(UTC)
            await self._save(job)
            if approving:
                self.audit.record(actor, "job.approve", job.target, job_id=job_id)
            self.audit.record(
                actor,
                "job.start_at",
                job.target,
                job_id=job.id,
                detail={
                    "title": job.title,
                    "start": not_before.isoformat() if not_before else "now",
                },
            )
        if approving:  # outside the lock: it withdraws other jobs
            await self._replaces(job)
        return job

    def waiting(self, now: datetime | None = None) -> builtins.list[Job]:
        """Jobs a person can start in one go: those that await approval and those that are
        approved but wait for a time (the maintenance window)."""
        now = now or datetime.now(UTC)
        return [
            job
            for job in self.list(open_only=True)
            if job.state == JobState.AWAITING_APPROVAL
            or (job.state == JobState.SCHEDULED and job.not_before and job.not_before > now)
        ]

    def survives_restart(self, job: Job) -> bool:
        """Whether the job carries on by itself when the leader restarts (see `adopt`)."""
        under_way = any(s.state == StepState.RUNNING for s in job.steps)
        return all(
            self.registry.carries_on(s)
            or (under_way and s.state == StepState.PENDING and s.action in AFTER_RESTART)
            for s in job.steps
            if s.state != StepState.DONE
        )

    # -- commands that may outlast the service ------------------------------

    def _record(self, job_id: str) -> dict[str, Any] | None:
        return self.store.get(COMMANDS, job_id)

    async def _keep(self, job_id: str, record: dict[str, Any] | None) -> None:
        if self._writer is not None:
            op: dict[str, Any] = {"kind": COMMANDS, "id": job_id}
            await self._writer(op | ({"op": "put", "data": record} if record else {"op": "delete"}))
        elif record:
            self.store.put(COMMANDS, job_id, record)
        else:
            self.store.delete(COMMANDS, job_id)

    async def _note(self, job_id: str, where: str, limit: float) -> None:
        """A command starts that may go on after a restart. Written only when a machine
        is new or the latest end moves by a quarter of an hour, not for every command."""
        record = self._records.get(job_id)
        if record is None:
            return
        node = self.node_id() if where == "local" else where
        until = (int(time.time() + limit) // NOTE_STEP + 1) * NOTE_STEP
        if record["machines"].get(node, 0) < until:
            record["machines"][node] = until
            await self._keep(job_id, record)

    def _from_before(self, job: Job) -> bool:
        """Whether an earlier leader, or this one before a restart, ran the job. A node
        that does not lead knows nothing of what runs."""
        return self._is_leader() and job.term < self._term()

    async def still_running(self, job: Job, *, stop: bool | None = None) -> bool:
        """Whether a command of an earlier run of this job may still be running. A job
        that will not carry on has the ones that may be cut off stopped."""
        record = self._record(job.id)
        if not record:
            return False
        if stop is None:
            stop = bool(job.ended_by) or not self.survives_restart(job)

        async def asked(node: str) -> bool:
            runner = self.runner_of(node)
            if runner is None:
                return not await self.is_off(node)
            try:
                found = await runner.commands(record["key"], stop)
            except Exception as exc:  # out of reach: it cannot say, its server may
                log.info("could not ask %s for commands under way: %s", node, exc)
                return not await self.is_off(node)
            return found is None or bool(found)

        # A machine that counts as down is not waited for: OpsTend gives its roles and,
        # later, its applications to others whatever it may still be doing.
        nodes = [
            node
            for node, until in record["machines"].items()
            if until > time.time() and not self.is_gone(node)
        ]
        # All at once: one that does not answer keeps none of the others waiting.
        return any(await asyncio.gather(*(asked(node) for node in nodes)))

    async def _seal(self, job: Job) -> None:
        """No further command of this job starts on the machines it ran some on: the
        leader that ran it may be alive, only cut off, and go on with it (#953). A machine
        out of reach or of an earlier version is not sealed; what brings an application
        back asks it for the proof again (`workloads.comeback`)."""
        record = self._record(job.id)
        if not record:
            return

        async def sealed(node: str) -> None:
            if (runner := self.runner_of(node)) is not None:
                try:
                    await runner.commands(record["key"], False, seal=True)
                except Exception as exc:
                    log.info("could not seal the job's commands on %s: %s", node, exc)

        nodes = [node for node in record["machines"] if not self.is_gone(node)]
        await asyncio.gather(*(sealed(node) for node in nodes))

    async def answers(self, job_id: str, node: str) -> bool:
        """Whether `node` says what of a job runs on it. True too where the job ran
        nothing there: there is nothing to wait for."""
        record = self._record(job_id)
        if not record or node not in record["machines"] or self.is_gone(node):
            return True
        if (runner := self.runner_of(node)) is None:
            return False
        try:
            await runner.commands(record["key"], False)
        except Exception:
            return False
        return True

    async def forget_machine(self, job_id: str, node: str) -> None:
        """Nothing of the job runs on `node` any more, or nobody waits for it."""
        if record := self._record(job_id):
            record["machines"].pop(node, None)
            await self._keep(job_id, record)

    async def hold(self, job_id: str, said: str | None = None) -> bool:
        """Before a job of an earlier leader is taken up: while a command of it may still
        run, it stays as it is and keeps its target."""
        job = self.get(job_id)
        if job.state not in (JobState.RUNNING, JobState.VERIFYING):
            return False
        try:
            goes_on = self.survives_restart(job)
        except Exception:  # said by `adopt`, which ends such a job
            goes_on = False
        if not goes_on:
            await self._seal(job)
        elif not job.ended_by and self._waits_for_a_restart(job):
            return False
        if not await self.still_running(job):
            return False
        async with self._locks.setdefault(job_id, asyncio.Lock()):
            job = self.get(job_id)  # it may have been ended while the machines were asked
            if job.state not in (JobState.RUNNING, JobState.VERIFYING):
                return False
            message = said or tr(
                "A command from before the restart may still be running on a machine. "
                "The target stays taken until it is gone."
            )
            if not job.ended_by and job.message != message:
                job.message = message
                await self._save(job)
            return True

    async def adopt(self, job_id: str) -> Job:
        """Deal with a job whose runner is gone (the leader stopped or lost the lead)."""
        async with self._locks.setdefault(job_id, asyncio.Lock()):
            job = self.get(job_id)
            if job.state in (JobState.RUNNING, JobState.VERIFYING):
                await self._abandoned(job)
            return job

    async def explain(self, job_id: str, message: str) -> None:
        """Say what really happened to a job that was adopted and ended, where what is
        known about its target tells more than the job did."""
        async with self._locks.setdefault(job_id, asyncio.Lock()):
            job = self.get(job_id)
            if job.state == JobState.FAILED and not job.ended_by:
                job.message = message
                await self._save(job)

    async def finished(self, job_id: str, message: str) -> bool:
        """An adopted job whose work was found done after all. Only where every other step
        ran: one that never did is not said to be done."""
        async with self._locks.setdefault(job_id, asyncio.Lock()):
            job = self.get(job_id)
            left = [s for s in job.steps if s.state != StepState.DONE]
            if job.state != JobState.FAILED or job.ended_by or len(left) != 1:
                return False
            if left[0].state != StepState.FAILED:
                return False
            left[0].state = StepState.DONE
            job.state = JobState.SUCCEEDED
            job.message = message
            await self._save(job)
            self.audit.record("opstend", "job.found_finished", job.target, job_id=job.id)
            return True

    async def give_up(self, job_id: str) -> Job:
        """End a job that could not be taken up (`adopt` failed): it frees its target."""
        async with self._locks.setdefault(job_id, asyncio.Lock()):
            job = self.get(job_id)
            if job.state in (JobState.RUNNING, JobState.VERIFYING):
                self._stopped(job)
                await self._save(job)
                self.audit.record("opstend", "job.adopt", job.target, "failed", job_id=job.id)
            return job

    def _stopped(self, job: Job) -> None:
        """The job ended with the node that ran it; nobody knows how far its step came."""
        open_steps = [s for s in job.steps if s.state != StepState.DONE]
        for step in open_steps:
            running = step.state == StepState.RUNNING
            step.state = StepState.FAILED if running else StepState.SKIPPED
        job.state = JobState.FAILED
        if job.ended_by:
            job.message = tr("Ended by {name}.", name=job.ended_by)
        elif any(s.action in TRIALS for s in open_steps) and only_node(self.store):
            job.message = tr(
                "OpsTend was restarted during the job, and the trial copy's secrets were lost. "
                "Check the target, then try the whole job again."
            )
        elif any(s.action in TRIALS for s in open_steps):
            job.message = tr(
                "The trial copy's secrets were lost when another node took over the job. "
                "Check the target, then try the whole job again."
            )
        else:
            job.message = tr(
                "The node that ran this job stopped before it finished. Check the target."
            )

    def _waits_for_a_restart(self, job: Job) -> bool:
        """Whether all the job does right now is wait for a computer it has restarted.
        The restart was its command, it is never sent twice, and the computer that is
        down cannot say what runs on it: the new leader waits on at once."""
        from opstend import hostpower
        from opstend.state import Fleet

        running = [s for s in job.steps if s.state == StepState.RUNNING]
        return bool(running) and all(
            s.action == "host.reboot"
            and hostpower.under_way(
                self.store, Fleet(self.store).host_id(str(s.params.get("host"))), job.id
            )
            is not None
            for s in running
        )

    async def _abandoned(self, job: Job) -> None:
        open_steps = [s for s in job.steps if s.state != StepState.DONE]
        if self.survives_restart(job) and not job.ended_by:
            for step in open_steps:
                step.state = StepState.PENDING
            job.state = JobState.SCHEDULED
            job.not_before = None  # it was under way; no waiting for another window
            job.message = tr("The node that ran this job stopped. The new leader carries on.")
        else:
            self._stopped(job)
        job.model_dump(mode="json")  # what is wrong with the job itself shows here
        try:
            await self._save(job)
        except Exception as exc:
            if self.get(job.id).state not in (JobState.RUNNING, JobState.VERIFYING):
                raise  # it is written; what failed came after
            raise NotStored(job.id) from exc
        self.audit.record("opstend", "job.adopt", job.target, job_id=job.id)

    async def run(self, job_id: str, *, now: datetime | None = None) -> Job:
        lock = self._locks.setdefault(job_id, asyncio.Lock())
        async with lock:
            job = self.get(job_id)
            if job.state != JobState.SCHEDULED or (
                job.not_before is not None and job.not_before > (now or utcnow())
            ):
                return job
            if not self._is_leader():
                raise JobError("only the leader runs jobs")
            job.term = self._term()
            job.state = JobState.RUNNING
            # Known to run here before anybody can see it running, so it can be ended.
            self._running[job.id] = job
            task = asyncio.current_task()
            assert task is not None  # noqa: S101 - we are in one
            self._tasks[job.id] = task
            record = self._record(job.id) or {"key": secrets.token_hex(16), "machines": {}}
            self._records[job.id] = record
            commands = self._commands[job.id] = inflight.Commands(
                key=record["key"],
                note=functools.partial(self._note, job.id),
                say=functools.partial(self._say, job),
                leads=lambda: not self._deposed(job),
                job=job.id,
                heard=self._unrivalled,
            )
            token = inflight.CURRENT.set(commands)
            try:
                try:
                    await self._keep(job.id, record)
                    await self._save(job)
                    self.audit.record("opstend", "job.start", job.target, job_id=job.id)
                    return await self._steps(job)
                except asyncio.CancelledError:
                    if not job.ended_by or _stopping(task, commands):
                        raise  # not us: the service is stopping
                    return await self._ended(job)
            finally:
                _settled(commands)
                commands.leads = None  # the job's task is over, what it started is not held
                inflight.CURRENT.reset(token)
                self._running.pop(job.id, None)
                self._tasks.pop(job.id, None)
                self._commands.pop(job.id, None)
                self._records.pop(job.id, None)

    def end_preview(self, job_id: str) -> dict[str, Any]:
        """What ending a running job leaves behind, before a person does it."""
        job = self._running.get(job_id) or self.get(job_id)
        if job.state not in (JobState.RUNNING, JobState.VERIFYING):
            raise Refused(tr("Only a running job can be ended."))
        done = [s for s in job.steps if s.state == StepState.DONE]
        back = [s for s in done if self._reversible(s)]
        commands = self._commands.get(job_id)
        wait = commands.longest() if commands else 0.0
        if commands is None and self._from_before(job) and (record := self._record(job_id)):
            wait = max([0.0, *(u - time.time() for u in record["machines"].values())])
        facts = json.dumps([job.id, [s.state for s in job.steps], job.ended_by])
        return {
            "running": [s.title for s in job.steps if s.state == StepState.RUNNING],
            "takes_back": [s.title for s in back],
            "stays": [s.title for s in done if s not in back],
            "not_started": [s.title for s in job.steps if s.state == StepState.PENDING],
            "wait_seconds": int(wait),
            "ended_by": job.ended_by,
            "fingerprint": hashlib.sha256(facts.encode()).hexdigest()[:16],
        }

    async def how_it_ends(self, job_id: str) -> str:
        """What ending does about the commands under way: "none" runs, they are stopped
        ("stops"), one must not be cut off ("protected"), a machine cannot stop them
        ("unable"), or one from before a restart may still run ("leftover")."""
        commands = self._commands.get(job_id)
        if commands is None:
            job = self.get(job_id)
            left = self._from_before(job) and await self.still_running(job, stop=False)
            return "leftover" if left else "none"
        under_way = builtins.list(commands.under_way.values())
        if not under_way:
            return "none"
        if not all(stoppable for stoppable, _ in under_way):
            return "protected"
        answers = await asyncio.gather(
            *(runner.commands(commands.key) for _, runner in under_way), return_exceptions=True
        )
        if any(a is None or isinstance(a, BaseException) for a in answers):
            return "unable"
        return "stops"

    def _reversible(self, step: Step) -> bool:
        return bool(getattr(self.registry.get(step.action), "reversible", True))

    async def end(
        self, job_id: str, actor: str, fingerprint: str | None = None, *, release: bool = False
    ) -> Job:
        """A person ends a running job. It stops waiting once no command of it is under
        way (those that may be cut off are stopped; every other one is waited for, each
        within its own time limit), takes back what it can, and says who ended it. Asked
        again while it takes back, it stops that too.

        `release`: a person who was warned asks again for a job held by a command from
        before a restart; its target is freed without waiting for that command."""
        if not self._is_leader():
            raise Refused(tr("Only the leading controller can end a job."))
        if fingerprint is not None and fingerprint != self.end_preview(job_id)["fingerprint"]:
            raise Refused(tr("The job moved on since you looked. Look again."))
        job = self._running.get(job_id)
        if job is None:  # nothing here runs it: like a node that stopped, but said so
            return await self._end_elsewhere(job_id, actor, release and fingerprint is not None)
        commands, task = self._commands[job_id], self._tasks[job_id]
        if commands.stop:
            return job  # being ended already
        commands.stop = True
        if not job.ended_by:
            job.ended_by = actor
            job.message = tr(
                "Being ended by {name}. It ends once the commands under way are done.",
                name=actor,
            )
        self.audit.record(actor, "job.end", job.target, job_id=job.id)

        async def cancel() -> None:
            deaf: set[int] = set()  # machines that cannot stop a command
            while commands.stop and commands.until and not task.done():
                pause = 0.2
                for stoppable, runner in builtins.list(commands.under_way.values()):
                    if not stoppable or id(runner) in deaf:
                        continue
                    try:
                        if await runner.commands(commands.key, True) is None:
                            deaf.add(id(runner))
                    except Exception as exc:
                        log.info("could not stop a command of job %s: %s", job_id, exc)
                        pause = 2.0
                await asyncio.sleep(pause)
            if commands.stop and not task.done():
                commands.cancelled = True
                task.cancel()

        watcher = asyncio.create_task(cancel())
        self._ending.add(watcher)
        watcher.add_done_callback(self._ending.discard)
        await self._save(job)
        return job

    async def _end_elsewhere(self, job_id: str, actor: str, release: bool) -> Job:
        job = self.get(job_id)
        if job.state not in (JobState.RUNNING, JobState.VERIFYING):
            raise Refused(tr("Only a running job can be ended."))
        again = bool(job.ended_by)
        job.ended_by = job.ended_by or actor
        running = await self.still_running(job)
        async with self._locks.setdefault(job_id, asyncio.Lock()):
            job = self.get(job_id)
            if job.state not in (JobState.RUNNING, JobState.VERIFYING):
                return job
            job.ended_by = job.ended_by or actor
            if running and not (again and release):
                job.message = tr(
                    "Being ended by {name}. It ends once the commands under way are done.",
                    name=job.ended_by,
                )
                self.audit.record(actor, "job.end", job.target, job_id=job.id)
            else:
                self._stopped(job)
                if running:
                    self.audit.record(actor, "job.end.release", job.target, job_id=job.id)
                else:
                    self.audit.record(actor, "job.end", job.target, job_id=job.id)
            await self._save(job)
            return job

    async def _ended(self, job: Job) -> Job:
        """The task of a job a person ends was stopped: take back and say what is left."""
        commands = self._commands[job.id]
        _settled(commands)  # taking back runs commands of its own
        if self._deposed(job):
            return job
        for step in job.steps:
            if step.state == StepState.RUNNING:
                step.state = StepState.FAILED
                step.error = tr("Ended by {name}.", name=job.ended_by)
                step.i18n.update(i18n.capture({"error": tr("Ended by {name}.", name=job.ended_by)}))
                step.finished_at = datetime.now(UTC)
        completed = [(s, s.output or {}) for s in job.steps if s.state == StepState.DONE]
        ctx = Context(job=job, store=self.store, log=lambda m: None)
        try:
            await self._rollback(job, completed, ctx)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and _stopping(task, commands):
                raise
            _settled(commands)
            job.state = JobState.FAILED
            job.message = tr(
                "Ended by {name}, before everything was taken back. Check the target.",
                name=job.ended_by,
            )
            await self._save(job)
            self.audit.record("opstend", "job.failed", job.target, "failed", job.id)
        return job

    async def progress(self, job_id: str, message: str) -> None:
        """While a long step runs: say on the job how far it is. Only the node that
        runs the job can; everybody sees it, because the job is saved.
        """
        job = self._running.get(job_id)
        if job is not None and job.message != message:
            job.message = message
            await self._save(job)

    async def _steps(self, job: Job) -> Job:
        completed: list[tuple[Step, dict[str, Any]]] = []
        skipped: list[str] = []
        noted: list[str] = []
        ctx = Context(job=job, store=self.store, log=lambda m: None)
        for step in job.steps:
            if step.state == StepState.DONE:  # carried on after a change of leader
                # What an earlier leader did is taken back like the rest if a later
                # step fails.
                completed.append((step, step.output or {}))
                continue
            if self._term() != job.term or not self._is_leader():
                _settled(self._commands.get(job.id))
                with inflight.apart():  # the one thing still said of a job taken over
                    await self._abandoned(job)
                return job
            action = self.registry.get(step.action)
            again = step.started_at is not None  # it ran before, on a node that stopped
            if job.ended_by:
                raise asyncio.CancelledError
            step.state = StepState.RUNNING
            step.started_at = datetime.now(UTC)
            await self._save(job)
            made: dict[str, Any] | None = None  # what this step's run made, not yet confirmed
            told: list[str] = []  # for the record: what happened on the way
            try:
                looked = None if again else self.store  # not once it has begun
                if _waits_for_a_person(step, looked) and job.approved_by in (None, "policy"):
                    raise NeedsAPerson(_not_by_a_person())
                if refused := self.refuses(step.action, step.params):
                    raise Untouched(refused)
                with journal.collect() as told:
                    result = await action.run(step.params, ctx)
                if self._deposed(job):
                    return job
                step.output = result
                if told:
                    step.output = {**(result or {}), "attempts": journal.stored(told)}
                if isinstance(result, dict) and result.get(SKIP):
                    # Nothing was done, so there is nothing to read back or take back.
                    step.state = StepState.SKIPPED
                    step.finished_at = datetime.now(UTC)
                    skipped.append(result[SKIP])
                    self.audit.record(
                        "opstend",
                        step.action,
                        job.target,
                        SKIP,
                        job.id,
                        {"reason": str(result[SKIP])},
                    )
                    await self._save(job)
                    continue
                if isinstance(result, dict) and result.get(NOTE):
                    noted.append(result[NOTE])
                made = result if isinstance(result, dict) else {}
                job.state = JobState.VERIFYING
                await self._save(job)
                if not await action.verify(step.params, ctx, result):
                    raise JobError("readback did not confirm the intended state")
                job.state = JobState.RUNNING
                step.state = StepState.DONE
                completed.append((step, result))
                partly = made.get(PARTLY) or {}
                self.audit.record(
                    "opstend",
                    step.action,
                    job.target,
                    "partial" if partly else "ok",
                    job.id,
                    detail={"effect": step.effect, **partly},
                )
            except Exception as exc:
                if self._deposed(job):
                    return job
                if job.ended_by:  # what the stopping broke is no failure of its own
                    raise asyncio.CancelledError from exc
                step.state = StepState.FAILED
                step.error = i18n.said(exc)
                if isinstance(exc, StepFailed | TookBack | Untouched):
                    step.output = exc.output
                if told:
                    step.output = {**step.output, "attempts": journal.stored(told)}
                # The reason in the reader's language, where the step gave a text of ours.
                said = exc.args[0] if len(exc.args) == 1 else None
                step.i18n.update(i18n.capture({"error": said}))
                step.finished_at = datetime.now(UTC)
                self.audit.record(
                    "opstend", step.action, job.target, "failed", job.id, {"error": i18n.said(exc)}
                )
                # An action that says so has a change it made but could not confirm taken
                # back too: half a firewall must not stay (it cut people off once). Others
                # keep theirs - a withdrawal that did not take stays withdrawn, say.
                undo = made is not None and getattr(action, "take_back_unconfirmed", False)
                await self._rollback(
                    job,
                    completed,
                    ctx,
                    failed=(step, made or {}) if undo else None,
                    took_back=isinstance(exc, TookBack),
                    untouched=isinstance(exc, Untouched) and made is None and not again,
                )
                if isinstance(exc, Explained) and not job.ended_by:
                    job.message = exc.args[0]
                    await self._save(job)
                return job
            step.finished_at = datetime.now(UTC)
        _settled(self._commands.get(job.id))
        job.state = JobState.SUCCEEDED
        job.ended_by = ""  # it was done before the end took hold
        # Not a failure: the reason a step was skipped is what the job has to say.
        under_way = self._commands.get(job.id)
        noted += under_way.notes if under_way else []
        job.message = (skipped or noted or [tr("Done and confirmed by readback.")])[0]
        await self._save(job)
        self.audit.record("opstend", "job.succeeded", job.target, job_id=job.id)
        return job

    def _deposed(self, job: Job) -> bool:
        """This node no longer leads in the term the job runs in. It saves nothing more
        of the job: the new leader carries it on where that is safe, and says so where
        it is not (`adopt`). Two nodes never write one job at the same time.
        """
        return self._term() != job.term or not self._is_leader()

    def taken_over(self, job_id: str) -> bool:
        """Whether a task here still runs a job that another leader has had since."""
        job = self._running.get(job_id)
        return job is not None and self._deposed(job)

    async def _rollback(
        self,
        job: Job,
        completed: builtins.list[tuple[Step, dict[str, Any]]],
        ctx: Context,
        failed: tuple[Step, dict[str, Any]] | None = None,
        took_back: bool = False,
        untouched: bool = False,
    ) -> None:
        rolled, kept = True, False
        under_way = self._commands.get(job.id)
        # How the commands that were waited for came out, before taking back runs its own.
        finished = builtins.list(under_way.finished) if under_way else []
        if failed is not None:
            # The failed step's own change first, the newest; it stays FAILED.
            step, result = failed
            try:
                await self.registry.get(step.action).rollback(step.params, ctx, result)
            except Kept:
                kept = True
            except Exception as exc:
                rolled = False
                step.error = f"{step.error}; rollback failed: {exc}"
        for step, result in reversed(completed):
            try:
                action = self.registry.get(step.action)
                if not getattr(action, "reversible", True):
                    kept = True  # it stays done, and is not called anything else
                    continue
                await action.rollback(step.params, ctx, result)
                step.state = StepState.ROLLED_BACK
            except Kept:
                kept = True
            except Exception as exc:
                rolled = False
                step.error = f"rollback failed: {exc}"
        for step in job.steps:
            if step.state == StepState.PENDING:
                step.state = StepState.SKIPPED
        _settled(self._commands.get(job.id))  # from here on there is nothing to stop
        undone = bool(completed) or failed is not None or took_back
        job.state = JobState.ROLLED_BACK if undone and rolled and not kept else JobState.FAILED
        if job.ended_by:
            job.message = (
                tr("Ended by {name}. What it had done was taken back.", name=job.ended_by)
                if job.state == JobState.ROLLED_BACK
                else _left(job.ended_by, finished)
            )
        elif job.state == JobState.ROLLED_BACK and took_back:
            job.message = tr("A step failed. Its change was taken back; nothing is left to do.")
        elif job.state == JobState.ROLLED_BACK:
            job.message = tr("A step failed. Completed steps were rolled back.")
        elif kept:
            job.message = tr(
                "A step failed. What the completed steps changed stays in place. Check the target."
            )
        elif untouched and not completed:
            job.message = tr("A step failed. Nothing was changed.")
        else:
            job.message = tr("A step failed. Check the target; manual follow-up may be needed.")
        await self._save(job)
        self.audit.record("opstend", "job." + job.state, job.target, "failed", job.id)

    def due(self, now: datetime | None = None) -> builtins.list[Job]:
        now = now or datetime.now(UTC)
        return [
            job
            for job in self.list(open_only=True)
            if job.state == JobState.SCHEDULED and (job.not_before is None or job.not_before <= now)
        ]

    async def run_due(self, now: datetime | None = None) -> builtins.list[Job]:
        return [await self.run(job.id, now=now) for job in self.due(now)]


class FunctionAction:
    """Build an action from plain callables. Used by adapters and tests."""

    def __init__(
        self,
        name: str,
        category: str,
        *,
        describe: Callable[[dict[str, Any]], str],
        execute: Callable[[dict[str, Any], Context], Awaitable[dict[str, Any]]],
        check: Callable[[dict[str, Any], Context, dict[str, Any]], Awaitable[bool]] | None = None,
        undo: Callable[[dict[str, Any], Context, dict[str, Any]], Awaitable[None]] | None = None,
        facts: Callable[[dict[str, Any], Store], Any] | None = None,
    ) -> None:
        self.name = name
        self.category = category
        self._describe = describe
        self._execute = execute
        self._check = check
        self._undo = undo
        self._facts = facts

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        return self._describe(params)

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        return await self._execute(params, ctx)

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return True if self._check is None else await self._check(params, ctx, result)

    @property
    def reversible(self) -> bool:
        """Whether there is a way back. Without one, a rollback leaves the step done."""
        return self._undo is not None

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        if self._undo is not None:
            await self._undo(params, ctx, result)

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return None if self._facts is None else self._facts(params, store)
