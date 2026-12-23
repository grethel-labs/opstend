"""Connecting and disconnecting the password manager, each as a job a person approves.

A job's parameters are kept and shown, so the sign-in is not among them: it waits sealed
with the cluster's data key in a document of its own, the job holds only that id, and the
document goes when the job ends, however it ends.
"""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, SecretStr

from opstend.core.jobs import TERMINAL, Context, Job, JobError, Step
from opstend.i18n import tr
from opstend.secrets import SIGN_IN_WAITING
from opstend.subscriptions.vault import client, setup
from opstend.subscriptions.vault.setup import SetupFailed

if TYPE_CHECKING:
    from opstend.runtime import Runtime

CONNECT = "subscriptions.vault.connect"
DISCONNECT = "subscriptions.vault.disconnect"
TARGET = "subscriptions:vault"
STAGED = SIGN_IN_WAITING  # store: the sign-in of a job that waits, sealed
BEING_MADE = timedelta(minutes=5)  # a sign-in this young may not have its job yet
CODES = (
    "not_an_api_key", "no_password_manager", "no_openbao", "no_organisation", "not_confirmed",
    "wrong_role", *client.CODES, client.UNSUPPORTED,
)  # fmt: skip


class Connection(BaseModel):
    """What `PUT /api/subscriptions/vault` takes. `connected: false` disconnects."""

    connected: bool
    organisation: str = "OpsTend"
    client_id: str = ""
    client_secret: SecretStr = SecretStr("")
    password: SecretStr = SecretStr("")


def sentence(code: str) -> str:
    """Why it cannot be connected, for a person."""
    said = {
        "not_an_api_key": tr("Give the personal API key of OpsTend's own account and its master password."),
        "no_password_manager": tr("Install Vaultwarden first, and keep it running."),
        "no_openbao": tr("The secrets service is needed to keep the sign-in."),
        "no_organisation": tr("The account is not a member of this organisation."),
        "not_confirmed": tr("Confirm the account as a member of the organisation."),
        "wrong_role": tr(
            "The account must be a plain member (role User): any other role sees more than "
            "what is shared with it."
        ),
        "sign_in_failed": tr("The password manager refused the API key."),
        "wrong_password": tr("The master password does not open this account."),
        "rate_limited": tr("The password manager refused after too many sign-ins. Try again later."),
        "unreachable": tr("The password manager could not be read."),
        "unsupported": tr(
            "The password manager runs in a way OpsTend cannot read it yet (not as a container "
            "on Podman)."
        ),
    }  # fmt: skip
    return str(said.get(code, said["unreachable"]))


async def request(rt: Runtime, user: str, body: Connection) -> Job:
    """The job for what was asked, waiting for approval. Raises `SetupFailed` for what
    cannot work, and `JobError` while an earlier one is running."""
    if body.connected:
        client_secret, password = (
            body.client_secret.get_secret_value(),
            body.password.get_secret_value(),
        )
        if not body.client_id.startswith("user.") or not client_secret or not password:
            raise SetupFailed("not_an_api_key")
        if client.provider(rt) is None:
            raise SetupFailed("no_password_manager")
    for earlier in rt.engine.list(open_only=True):
        if earlier.target == TARGET:
            await rt.engine.withdraw(earlier.id, tr("Replaced by a newer request."))
    if any(j.target == TARGET for j in rt.engine.list(open_only=True)):
        raise JobError(tr("The password manager is being connected right now."))
    if not body.connected:
        return await rt.engine.preview(
            Job(title=tr("Disconnect the password manager"), category="system", target=TARGET,
                steps=[Step(action=DISCONNECT)], requested_by=user)
        )  # fmt: skip
    staged = secrets.token_hex(12)
    fields = {"client_id": body.client_id, "client_secret": client_secret, "password": password}
    sealed = rt.vault.inside(staged, json.dumps(fields), "Sign-in waiting for approval", STAGED)
    await rt.write({"op": "put", "kind": STAGED, "id": staged, "data": sealed})
    organisation = body.organisation.strip() or "OpsTend"
    step = Step(action=CONNECT, params={"staged": staged, "organisation": organisation})
    try:
        return await rt.engine.preview(
            Job(title=tr("Connect the password manager"), category="system", target=TARGET,
                steps=[step], requested_by=user)
        )  # fmt: skip
    except Exception:
        await _drop(rt, staged)
        raise


async def _drop(rt: Runtime, staged: str) -> None:
    if rt.store.get(STAGED, staged) is not None:
        await rt.write({"op": "delete", "kind": STAGED, "id": staged})


class _Connect:
    name = CONNECT
    category = "system"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Any) -> Any:
        return params

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        return tr(
            "Sign OpsTend's own account in to the password manager and read what the "
            "organisation {organisation} shares with it.",
            organisation=params["organisation"],
        )

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        rt, staged = self.rt, str(params["staged"])
        doc = rt.store.get(STAGED, staged)
        try:
            if doc is None:
                raise JobError(tr("The sign-in is no longer there. Connect again."))
            fields = json.loads(rt.vault.open(staged, doc["sealed"]))
            user = ctx.job.approved_by or ctx.job.requested_by
            found = await setup.connect(rt, params["organisation"], fields["client_id"],
                                        fields["client_secret"], fields["password"], user)  # fmt: skip
        except SetupFailed as failed:
            raise JobError(sentence(failed.code)) from None
        finally:
            await _drop(rt, staged)
        # The password manager is asked before OpenBao from now on: applications bound to
        # an entry it holds get a job when their value differs.
        from opstend.subscriptions import changes

        jobs = await changes.followed(rt, found.changed, user, lambda service: tr(
            "The password manager was connected and has an entry for {service}.", service=service
        ))  # fmt: skip
        return {
            "organisation": found.status.organisation,
            "collections": found.status.collections,
            "jobs": jobs,
        }

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return setup.connection(self.rt) is not None

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        return None


class _Disconnect(_Connect):
    name = DISCONNECT

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        return tr(
            "Forget the sign-in of OpsTend's account and what was read. The password manager "
            "itself is not changed."
        )

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        await setup.disconnect(self.rt, ctx.job.approved_by or ctx.job.requested_by)
        await withdraw_followers(self.rt)
        return {}

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return setup.connection(self.rt) is None


async def withdraw_followers(rt: Runtime) -> list[str]:
    """The waiting jobs that would take a value read from the password manager over
    (`configure.follow_source`), withdrawn once it is disconnected: the applications keep
    the values they have. Answers their ids."""
    from opstend.core.jobs import JobState
    from opstend.workloads.subscribed import FOLLOWED

    out = []
    for job in rt.engine.list(open_only=True):
        if job.state not in (JobState.AWAITING_APPROVAL, JobState.SCHEDULED):
            continue
        if not (job.idempotency_key or "").startswith(FOLLOWED):
            continue
        read = [
            where
            for step in job.steps
            for where in (step.params.get("sources") or {}).values()
            if str(where.get("found_in", "")).startswith("vault-")
        ]
        if read:
            await rt.engine.withdraw(
                job.id,
                tr("The password manager was disconnected; the application keeps the value "
                   "it has."),
            )  # fmt: skip
            out.append(job.id)
    return out


def register(rt: Runtime) -> None:
    rt.engine.registry.register(_Connect(rt))
    rt.engine.registry.register(_Disconnect(rt))

    async def ended(job: Job) -> None:
        if job.target == TARGET and job.state in TERMINAL:
            for step in job.steps:
                if staged := step.params.get("staged"):
                    await _drop(rt, str(staged))

    rt.engine.on_change(ended)


async def tick(rt: Runtime) -> None:
    """Every 15 minutes on the leader: clear a sign-in no job waits for (a leader that
    stopped between the two writes). A young one is left: `request` writes it before its
    job. The read of the password manager follows in `subscriptions.changes.tick`."""
    waiting = {
        str(step.params.get("staged"))
        for job in rt.engine.list(open_only=True)
        if job.target == TARGET
        for step in job.steps
    }
    for doc in rt.store.list(STAGED):
        young = datetime.now(UTC) - datetime.fromisoformat(doc["updated_at"]) < BEING_MADE
        if doc["id"] not in waiting and not young:
            await _drop(rt, doc["id"])
