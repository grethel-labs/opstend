"""First start: restore OpsTend from its copy in the storage outside the fleet.

Proven by the setup code, like every other way to set up a fresh machine. The storage's
details, its password and the recovery code are used for this one request: they are not
stored, not logged and never part of an answer.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field

from opstend import i18n
from opstend.cluster.enrollment import EnrollmentError
from opstend.core.models import Model
from opstend.disaster import archive, rebuild
from opstend.disaster import outside as from_outside
from opstend.i18n import tr
from opstend.workloads import locations, outside

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.setup")

COPIES = "/api/setup/outside/copies"
RESTORE = "/api/setup/outside"
PATHS = (COPIES, RESTORE)


class Place(Model):
    """Where the copies are: the settings of one storage location of any kind."""

    kind: str = Field(pattern="^(s3|sftp|webdav|rclone|internxt|rest)$")
    endpoint: str = Field(default="", max_length=300, description="S3")
    bucket: str = Field(default="", max_length=63, description="S3")
    prefix: str = Field(default="", max_length=200, description="S3")
    region: str = Field(default="", max_length=40, description="S3")
    host: str = Field(default="", max_length=253, description="SFTP")
    port: int = Field(default=22, ge=1, le=65535, description="SFTP")
    host_key: str = Field(default="", max_length=1300, description="SFTP: ssh-ed25519 AAAA…")
    url: str = Field(default="", max_length=300, description="WebDAV or REST server address")
    vendor: str = Field(default="", max_length=20, description="WebDAV: the server's kind")
    email: str = Field(default="", max_length=100, description="Internxt: the account")
    user: str = Field(default="", max_length=128, description="SFTP, WebDAV or REST user")
    path: str = Field(default="", max_length=300, description="The folder")
    cacert: str = Field(default="", max_length=8192, description="REST or WebDAV: a PEM CA")

    def given(self) -> dict[str, Any]:
        """The settings the kind uses, as the node-side operation reads them."""
        dumped = self.model_dump()
        keys = ("kind", *locations.TARGET_KEYS[self.kind])
        return {k: dumped[k] for k in keys if dumped[k] not in ("", None)}


class Storage(Model):
    code: str = Field(default="", max_length=40, description="The setup code of this installation")
    target: Place = Field(description="Where the copies are, as in the storage locations")
    password: str = Field(default="", max_length=200, description="The repository password")
    access_key: str = Field(default="", max_length=200, description="S3 only")
    secret_key: str = Field(default="", max_length=200, description="S3 only")
    ssh_key: str = Field(default="", max_length=8000, description="SFTP only: the private key")
    login: str = Field(
        default="", max_length=500, description="WebDAV, REST or Internxt: the server's password"
    )
    remote: str = Field(
        default="", max_length=8000, description="rclone only: the one remote section"
    )
    login_code: str = Field(
        default="", max_length=40, description="Internxt only: the two-factor code, when asked for"
    )


class FromOutside(Storage):
    snapshot: str = Field(pattern="^[0-9a-f]{8,64}$", description="The copy, from the list")
    recovery_code: str = Field(max_length=200, description="The recovery code of the copy")
    take_over: str = Field(
        default="", max_length=45, description="The lost controller this machine replaces"
    )


def refusal(exc: outside.Refused) -> HTTPException:
    """What the storage refused, said so that a person knows what to do."""
    if exc.kind == "password":
        return HTTPException(
            422,
            tr(
                "The repository password is wrong. Use the one OpsTend showed when the storage was set up."
            ),
        )
    if exc.kind == "missing":
        return HTTPException(
            404,
            tr(
                "No repository was found there. Check the address, the bucket or folder, and the keys."
            ),
        )
    if exc.kind == "large":
        return too_large()
    return HTTPException(404, tr("That copy is not there any more. Look for copies again."))


def too_large() -> HTTPException:
    return HTTPException(
        413,
        tr(
            "This copy is larger than any copy of OpsTend's state can be (256 MiB). Choose another one."
        ),
    )


def reason(exc: Exception) -> Any:
    """Why the restore refused, kept translatable when it was written with `tr`: it then
    appears in the reader's language too."""
    first = exc.args[0] if exc.args else ""
    return first if isinstance(first, i18n.I18nStr) else str(exc)


def routes(app: FastAPI, rt: Runtime, claim: Callable[[Request, str], None]) -> None:
    busy = asyncio.Lock()

    @app.exception_handler(RequestValidationError)
    async def unusable(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Never send back what was given here: it holds passwords and keys.
        if request.url.path in PATHS:
            fields = sorted({str(e["loc"][-1]) for e in exc.errors() if e.get("loc")})
            text = tr("Check these fields: {fields}", fields=", ".join(fields))
            return JSONResponse({"detail": text}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    def secrets(body: Storage) -> dict[str, str]:
        if not body.password:
            raise HTTPException(
                422,
                tr("Enter the repository password. OpsTend showed it when the storage was set up."),
            )
        names = ("password", *locations.SECRET_KEYS[body.target.kind])
        if body.target.kind == "internxt":  # the sign-in gives `remote`, the login is not kept
            names = ("password",)
        return {name: getattr(body, name) for name in names if getattr(body, name)}

    def ready(request: Request, body: Storage) -> dict[str, str]:
        claim(request, body.code)
        if rt.demo:
            raise HTTPException(409, tr("The demo does not connect to any storage."))
        if busy.locked() or from_outside.staged(rt.data_dir):
            raise HTTPException(
                409, tr("This machine is restoring already. Wait until it has restarted.")
            )
        return secrets(body)

    async def signed_in(body: Storage, given: dict[str, str]) -> dict[str, str]:
        """For Internxt: sign in on this machine first and use the remote that gives. The
        login and the code are used for this request only; a missing code answers 409
        with `need: code` so that the page can ask for it."""
        if body.target.kind != "internxt":
            return given
        if not body.login:
            raise HTTPException(422, tr("Enter the password of the Internxt account."))
        runner = rt.runner_for(rt.config.node.id)
        try:
            remote = await locations.sign_in_internxt(
                runner, body.target.given(), body.login, body.login_code
            )
        except locations.Conflict as exc:
            raise HTTPException(409, {"need": exc.need, "detail": str(exc)}) from exc
        except (outside.Refused, RuntimeError) as exc:
            raise HTTPException(
                422,
                tr(
                    "Internxt did not accept the sign-in. Check the email, the password and the code."
                ),
            ) from exc
        return {**given, "remote": remote}

    async def storage(work: Any) -> Any:
        try:
            return await work
        except outside.Refused as exc:
            raise refusal(exc) from exc
        except (RuntimeError, OSError) as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.post(COPIES, tags=["Disaster recovery"])
    async def copies_outside(body: Storage, request: Request) -> list[dict[str, Any]]:
        """On a fresh machine, with its setup code: the copies of OpsTend's state in the
        storage outside the fleet, newest first (`snapshot`, `time`, `name`, `bytes`).
        The storage's details and password are used for this answer only.
        """
        given = await signed_in(body, ready(request, body))
        found: list[dict[str, Any]] = await storage(
            from_outside.find(rt.runner_for(rt.config.node.id), body.target.given(), given)
        )
        if not found:
            raise HTTPException(
                404,
                tr(
                    "There is no copy of OpsTend in this storage. Check the folder: it is the one in OpsTend's off-site settings."
                ),
            )
        return found

    @app.post(RESTORE, tags=["Disaster recovery"])
    async def restore_from_outside(body: FromOutside, request: Request) -> dict[str, Any]:
        """On a fresh machine, with its setup code: fetch a copy of OpsTend's state from
        the storage outside the fleet, open it with the recovery code and restore it. The
        machine then restarts as the controller it replaces (`take_over`, or the first
        one); sign in with your account as before. Nothing given here is stored: the
        storage's settings come back with the state.
        """
        ready(request, body)
        async with busy:
            given = await signed_in(body, secrets(body))
            try:
                blob: bytes = await storage(
                    from_outside.fetch(
                        rt.runner_for(rt.config.node.id),
                        body.target.given(),
                        given,
                        body.snapshot,
                        rt.data_dir,
                    )
                )
            except from_outside.TooLarge as exc:
                raise too_large() from exc
            except archive.ArchiveError as exc:
                raise HTTPException(
                    502,
                    tr(
                        "What the storage sent is not a copy of OpsTend's state. Choose another one."
                    ),
                ) from exc
            try:
                done = await asyncio.to_thread(
                    from_outside.stage,
                    rt.data_dir,
                    blob,
                    body.recovery_code,
                    address=rt.config.node.address,
                    cluster_port=int(rt.config.listen.cluster.rpartition(":")[2]),
                    take_over=body.take_over.strip(),
                )
            except archive.ArchiveError as exc:
                rt.audit.record("setup", "setup.restore", "cluster", "refused")
                if str(exc) == archive.DAMAGED:
                    raise HTTPException(
                        422, tr("This copy is damaged. Choose an older one.")
                    ) from exc
                raise HTTPException(
                    422,
                    tr(
                        "The recovery code does not open this copy. Check it; a copy needs the code that was current when it was made."
                    ),
                ) from exc
            except from_outside.Unusable as exc:
                raise HTTPException(422, reason(exc)) from exc
            except (rebuild.RebuildError, EnrollmentError, KeyError) as exc:
                raise HTTPException(
                    409, tr("This copy cannot be restored here: {reason}", reason=reason(exc))
                ) from exc
        rt.audit.record(
            "setup",
            "setup.restore",
            f"node/node-{done['node']}",
            detail={"cluster": done["cluster"], "saved": done["created"]},
        )
        asyncio.get_running_loop().call_later(1.0, rt.request_restart)
        return {
            "restarting": True,
            "node": done["node"],
            "created": done["created"],
            "cancelled_jobs": done["cancelled_jobs"],
        }
