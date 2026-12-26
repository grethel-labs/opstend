"""The proof a job asks for with its approval (`core.jobs.ASKS`): the approver's own
password, the CA fingerprint they compared, or the key of a service. Only a signed-in
administrator gives it; a wrong one counts against the brake of the sign-in."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import partial
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from opstend import settings_change, vulndata
from opstend.api import confirm
from opstend.api.auth import Role, Session, Sessions
from opstend.core.jobs import ASKS, JobError, JobState, Step, asks
from opstend.i18n import tr
from opstend.settings_connections import SERVICE_KEY

if TYPE_CHECKING:
    from opstend.runtime import Runtime

Keep = Callable[[], Awaitable[None]] | None


async def given(
    rt: Runtime, sessions: Sessions, s: Session, job_id: str, body: Any, *, in_person: bool
) -> tuple[set[str], Keep]:
    """What of the proof the job asks for was given and holds, and what stores it for the
    run. Nothing for a job that asks for none, and nothing from a program or an AI."""
    try:
        job = rt.engine.get(job_id)
    except JobError:
        return set(), None  # the approval says that
    if not asks(job) or not in_person or job.state != JobState.AWAITING_APPROVAL:
        return set(), None  # the engine refuses it
    if s.role != Role.ADMIN:
        raise HTTPException(403, tr("Only administrators can approve this."))
    proven: set[str] = set()
    keep: Keep = None
    for step in job.steps:
        match step.params.get(ASKS):
            case "password":
                secret = body.password.get_secret_value() if body.password else ""
                confirm.confirm(rt, sessions, s, secret)
            case "fingerprint":
                _attempt(sessions, s)
                if _plain(body.compared or "") != step.params["shown"]:
                    raise HTTPException(403, tr("That is not the fingerprint of this change."))
            case "key":
                _attempt(sessions, s)
                key = body.key.get_secret_value() if body.key else ""
                await _tried(rt, step, key)
                keep = partial(settings_change.keep_proof, rt, job.id, {SERVICE_KEY: key})
            case None:
                continue
        proven.add(str(step.params[ASKS]))
    return proven, keep


def _attempt(sessions: Sessions, s: Session) -> None:
    if not sessions.allow_login(f"account:{s.user}"):
        raise HTTPException(429, tr("Too many attempts. Wait five minutes."))


def _plain(fingerprint: str) -> str:
    return fingerprint.replace(":", "").replace(" ", "").lower()


async def _tried(rt: Runtime, step: Step, key: str) -> None:
    """Ask the service at the address of the job, and nowhere else, with the key."""
    if not key:
        raise HTTPException(403, tr("Enter the key of the service."))
    try:
        new = settings_change.proposed(rt, step)
    except JobError as exc:
        raise HTTPException(409, str(exc)) from exc
    tried = await vulndata.test(rt, new["address"], key, new["ca_pem"])
    if not tried["ok"]:
        parts = [str(tried["problem"]), str(tried.get("advice") or "")]
        raise HTTPException(409, " ".join(p for p in parts if p))
