"""The signed-in person's own account: the second factor at sign-in."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from opstend import second_factor
from opstend.api.auth import Session, Sessions, check_password
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.account")

# How long a key that was shown but not yet confirmed stays usable.
PENDING_SECONDS = 15 * 60


class Password(BaseModel):
    password: str = Field(default="", max_length=256)


class Code(BaseModel):
    code: str = Field(max_length=32)


class PasswordAndCode(Password):
    code: str = Field(max_length=32)


def secret_id(user: str) -> str:
    return f"second-factor-{user}"


async def check_code(rt: Runtime, user: dict[str, Any], code: str) -> bool:
    """Accept a one-time or recovery code, once. The use is stored before it counts."""
    factor = user.get("second_factor")
    if not factor:
        return False
    key = rt.vault.reveal(factor["secret_id"])
    used = int(factor.get("last_step", 0))
    if rt.island.cut_off:
        # Cut off: the code counts as used on this machine, and the leader learns it
        # once the link is back (see island). A recovery code is used up everywhere at
        # once, which needs the cluster.
        used = max(used, rt.island.code_step(user["id"]))
        step = second_factor.matching_step(key, code, time.time(), used)
        if step is None:
            return False
        rt.island.use_code_step(user["id"], step)
        return True
    step = second_factor.matching_step(key, code, time.time(), used)
    if step is not None:
        changed = {**factor, "last_step": step}
    else:
        left = await asyncio.to_thread(second_factor.use_recovery_code, code, factor["recovery"])
        if left is None:
            return False
        changed = {**factor, "recovery": left}
    await rt.write(
        {"op": "put", "kind": "user", "id": user["id"], "data": {**user, "second_factor": changed}}
    )
    return True


async def turn_off(rt: Runtime, user_id: str) -> bool:
    user = rt.store.get("user", user_id)
    if not user or not user.get("second_factor"):
        return False
    stored = user.pop("second_factor")
    await rt.write({"op": "put", "kind": "user", "id": user_id, "data": user})
    await rt.write({"op": "delete", "kind": "secret", "id": stored["secret_id"]})
    return True


def routes(
    app: FastAPI,
    rt: Runtime,
    sessions: Sessions,
    person: Callable[..., Any],
) -> None:
    pending: dict[str, tuple[str, float]] = {}  # session token -> (key, until)

    def account(s: Session) -> dict[str, Any]:
        user = rt.store.get("user", s.user)
        if user is None:
            if not rt.demo:
                raise HTTPException(409, tr("This account cannot be changed."))
            user = {"id": s.user, "name": s.name, "role": s.role, "password": "", "lang": s.lang}
        return dict(user)

    def confirm_password(request: Request, user: dict[str, Any], password: str) -> None:
        """Someone at an unlocked screen must not be able to change how one signs in."""
        if rt.demo:
            return
        if user.get("source") == "oidc":
            raise HTTPException(
                409, tr("Your identity provider handles how you sign in, also a second factor.")
            )
        if not sessions.allow_login(f"account:{user['id']}"):
            raise HTTPException(429, tr("Too many attempts. Wait five minutes."))
        if not check_password(password, user["password"]):
            raise HTTPException(403, tr("Wrong password"))

    @app.get("/api/account/security")
    async def security(s: Session = Depends(person)) -> dict[str, Any]:
        """Whether signing in asks for a second factor, and how many recovery codes are left."""
        factor = account(s).get("second_factor")
        return {
            "second_factor": bool(factor),
            "recovery_codes_left": len(factor["recovery"]["hashes"]) if factor else 0,
        }

    @app.post("/api/account/second-factor")
    async def start(body: Password, request: Request, s: Session = Depends(person)) -> Any:
        """A new key for an authenticator app. Nothing changes until a code confirms it."""
        user = account(s)
        confirm_password(request, user, body.password)
        if user.get("second_factor"):
            raise HTTPException(409, tr("A second factor is already set up."))
        key = second_factor.new_key()
        for token, (_, until) in list(pending.items()):
            if until < time.monotonic():
                pending.pop(token)
        pending[s.token] = (key, time.monotonic() + PENDING_SECONDS)
        uri = second_factor.uri(key, user["name"], rt.store.meta("site.name") or "OpsTend")
        return {"key": key, "uri": uri, "qr": second_factor.qr_svg(uri)}

    @app.post("/api/account/second-factor/confirm")
    async def confirm(body: Code, s: Session = Depends(person)) -> dict[str, Any]:
        """Turn the second factor on with a code from the app. Returns the recovery codes,
        which are shown only now.
        """
        user = account(s)
        key, until = pending.get(s.token, ("", 0.0))
        if not key or until < time.monotonic():
            raise HTTPException(409, tr("Start again: the new key has expired."))
        if not sessions.allow_login(f"second-factor:{user['id']}"):
            raise HTTPException(429, tr("Too many attempts. Wait five minutes."))
        step = second_factor.matching_step(key, body.code, time.time())
        if step is None:
            raise HTTPException(422, tr("That code is not right. Check the clock of your phone."))
        codes, stored = await asyncio.to_thread(second_factor.new_recovery_codes)
        sealed = rt.vault.seal(
            secret_id(user["id"]), key, label="Second factor", owner=f"user/{user['id']}"
        )
        await rt.write({"op": "put", "kind": "secret", "id": secret_id(user["id"]), "data": sealed})
        user["second_factor"] = {
            "secret_id": secret_id(user["id"]),
            "last_step": step,
            "recovery": stored,
        }
        # Sessions that never proved the second factor end, on every node.
        user["epoch"] = int(user.get("epoch", 0)) + 1
        await rt.write({"op": "put", "kind": "user", "id": user["id"], "data": user})
        s.epoch = user["epoch"]
        pending.pop(s.token, None)
        sessions.drop_others(user["id"], s.token)
        rt.audit.record(s.user, "account.second_factor.on", "user")
        return {"recovery_codes": codes}

    async def proven(request: Request, s: Session, body: PasswordAndCode) -> dict[str, Any]:
        user = account(s)
        confirm_password(request, user, body.password)
        if not sessions.allow_login(f"second-factor:{user['id']}"):
            raise HTTPException(429, tr("Too many attempts. Wait five minutes."))
        if not await check_code(rt, user, body.code):
            raise HTTPException(422, tr("That code is not right. Check the clock of your phone."))
        return dict(rt.store.get("user", user["id"]) or user)

    @app.post("/api/account/second-factor/off")
    async def off(
        body: PasswordAndCode, request: Request, s: Session = Depends(person)
    ) -> dict[str, bool]:
        """Turn the second factor off. Needs the password and a code."""
        user = await proven(request, s, body)
        await turn_off(rt, user["id"])
        rt.audit.record(s.user, "account.second_factor.off", "user")
        return {"second_factor": False}

    @app.post("/api/account/second-factor/recovery-codes")
    async def renew_codes(
        body: PasswordAndCode, request: Request, s: Session = Depends(person)
    ) -> dict[str, Any]:
        """New recovery codes; the old ones stop working. Needs the password and a code."""
        user = await proven(request, s, body)
        codes, stored = await asyncio.to_thread(second_factor.new_recovery_codes)
        user["second_factor"] = {**user["second_factor"], "recovery": stored}
        await rt.write({"op": "put", "kind": "user", "id": user["id"], "data": user})
        rt.audit.record(s.user, "account.second_factor.recovery_codes", "user")
        return {"recovery_codes": codes}


REQUEST = "second-factor-off"


async def apply_local_requests(rt: Runtime) -> None:
    """`sudo opstend second-factor-off` leaves a request here; only root and the service
    can write to the data directory.
    """
    path = rt.data_dir / "requests" / REQUEST
    with contextlib.suppress(FileNotFoundError):
        user = path.read_text().strip().lower()[:64]
        if rt.restricted:
            # Root on a machine at another site does not decide about accounts.
            log.warning("run second-factor-off on a machine with a vote, not on this one")
        elif await turn_off(rt, user):
            rt.audit.record("root on this machine", "account.second_factor.off", "user")
        path.unlink()
