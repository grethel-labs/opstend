"""Accounts of the people who use this OpsTend.

Administrators manage accounts; every person manages their own password and second
factor. There is always at least one administrator. Changing a role or password, or
removing an account, takes effect at once on every node: each request reads the
account from the replicated store.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from opstend import accounts, ai_keys
from opstend.api import account
from opstend.api.auth import Role, Session, Sessions, hash_password
from opstend.api.confirm import confirm as confirm_identity
from opstend.core.models import utcnow
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

USER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{1,31}")


class Confirmed(BaseModel):
    """Changing who may do what also needs the acting administrator's own password: an
    unlocked screen must not be enough.
    """

    model_config = ConfigDict(extra="forbid")
    your_password: str = Field(default="", max_length=256)


class NewUser(Confirmed):
    username: str = Field(max_length=32)
    password: str = Field(max_length=256)
    role: Role = Role.VIEWER


class ChangeUser(Confirmed):
    role: Role | None = None
    password: str | None = Field(default=None, max_length=256)  # a new one for them
    remove_second_factor: bool = False
    # Hand the emergency account over to this one (only `true`: there is always one).
    emergency: bool | None = None


class OwnPassword(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current: str = Field(default="", max_length=256)
    new: str = Field(max_length=256)


def _hashed(password: str) -> str:
    try:
        return hash_password(password)
    except ValueError as exc:
        raise HTTPException(422, tr("Use at least 12 characters")) from exc


def routes(
    app: FastAPI,
    rt: Runtime,
    sessions: Sessions,
    interactive: Callable[..., Any],
    person: Callable[..., Any],
) -> None:
    def confirm(request: Request, acting: Session, password: str) -> None:
        confirm_identity(rt, sessions, acting, password)

    def users() -> list[dict[str, Any]]:
        return list(rt.store.list("user"))

    def get(user_id: str) -> dict[str, Any]:
        found = rt.store.get("user", user_id)
        if found is None:
            raise HTTPException(404, tr("This account does not exist."))
        return dict(found)

    def another_admin(user_id: str) -> bool:
        """A local administrator besides this one. Administrators from an identity
        provider do not count: when it fails, the local one is the way back in.
        """
        return any(
            u["id"] != user_id and u["role"] == Role.ADMIN and u.get("source") != "oidc"
            for u in users()
        )

    def shown(user: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": user["id"],
            "name": user["name"],
            "role": user["role"],
            "second_factor": bool(user.get("second_factor")),
            "created_at": user.get("created_at"),
            "source": user.get("source", "local"),
            "emergency": accounts.is_emergency(user),
        }

    async def save(user: dict[str, Any]) -> None:
        await rt.write({"op": "put", "kind": "user", "id": user["id"], "data": user})

    @app.get("/api/users", tags=["Accounts"])
    async def list_users(s: Session = Depends(interactive)) -> list[dict[str, Any]]:
        """The accounts, without anything secret."""
        return sorted((shown(u) for u in users()), key=lambda u: u["id"])

    @app.post("/api/users", tags=["Accounts"])
    async def create_user(
        body: NewUser, request: Request, s: Session = Depends(interactive)
    ) -> dict[str, Any]:
        """Add an account: `viewer` sees, `operator` also changes and approves, `admin` also
        manages accounts, the cluster and settings.
        """
        confirm(request, s, body.your_password)
        if not USER_NAME.fullmatch(body.username):
            raise HTTPException(
                422, tr("User names have 2 to 32 letters, digits, dots, dashes or underscores.")
            )
        uid = body.username.lower()
        if uid == "demo" or rt.store.get("user", uid) is not None:
            raise HTTPException(409, tr("This user name is taken."))
        user = {
            "id": uid,
            "name": body.username,
            "role": body.role,
            "password": _hashed(body.password),
            "lang": s.lang,
            "created_at": utcnow().isoformat(),
        }
        await save(user)
        rt.audit.record(s.user, "user.create", f"user/{uid}", detail={"role": body.role})
        return shown(user)

    @app.put("/api/users/{user_id}", tags=["Accounts"])
    async def change_user(
        user_id: str, body: ChangeUser, request: Request, s: Session = Depends(interactive)
    ) -> dict[str, Any]:
        """Change someone's role, give them a new password or remove their second factor
        (for a lost phone). Their sessions end.
        """
        confirm(request, s, body.your_password)
        user = get(user_id)
        if body.emergency is False:
            raise HTTPException(
                409,
                tr(
                    "There is always one emergency account. Choose another account as the emergency account instead."
                ),
            )
        if body.emergency and not accounts.is_local_admin(
            {**user, "role": body.role or user["role"]}
        ):
            raise HTTPException(
                409,
                tr(
                    "The emergency account must be a local administrator: an account that signs in with a password stored here."
                ),
            )
        if user.get("source") == "oidc" and (body.role is not None or body.password):
            raise HTTPException(
                409,
                tr(
                    "This account's role follows its groups at the identity provider; it has no password here."
                ),
            )
        if body.role is not None and body.role != user["role"]:
            if accounts.is_emergency(user):
                raise HTTPException(
                    409,
                    tr(
                        "This is the emergency account and stays an administrator. Choose another account as the emergency account first."
                    ),
                )
            if (
                user["role"] == Role.ADMIN
                and user.get("source") != "oidc"
                and not another_admin(user_id)
            ):
                raise HTTPException(409, tr("There must be at least one administrator."))
            user["role"] = body.role
        if body.password:
            user["password"] = _hashed(body.password)
        user["epoch"] = int(user.get("epoch", 0)) + 1
        handed_from = None
        if body.emergency and not accounts.is_emergency(user):
            # The new holder first, then the old one: there is never none.
            holder = accounts.emergency(rt.store)
            handed_from = holder["id"] if holder else None
            user[accounts.FLAG] = True
        await save(user)
        if handed_from and handed_from != user_id:
            old = get(handed_from)
            old.pop(accounts.FLAG, None)
            await save(old)
        if body.remove_second_factor:
            await account.turn_off(rt, user_id)
        await ai_keys.forget_account(rt, user, s.user)
        rt.audit.record(
            s.user,
            "user.change",
            f"user/{user_id}",
            detail={
                "role": user["role"],
                "new_password": bool(body.password),
                "second_factor_removed": body.remove_second_factor,
                "emergency_from": handed_from,
            },
        )
        if user_id == s.user:
            s.epoch = user["epoch"]  # the person doing it stays signed in
            sessions.save(s)
        return shown(get(user_id))

    @app.post("/api/users/{user_id}/remove", tags=["Accounts"])
    async def remove_user(
        user_id: str, body: Confirmed, request: Request, s: Session = Depends(interactive)
    ) -> dict[str, bool]:
        """Remove an account. Their sessions and API tokens stop working at once."""
        confirm(request, s, body.your_password)
        user = get(user_id)
        if user_id == s.user:
            raise HTTPException(409, tr("You cannot remove your own account."))
        if accounts.is_emergency(user):
            raise HTTPException(
                409,
                tr(
                    "This is the emergency account, the way back in when everything else fails. It cannot be removed. Choose another account as the emergency account first."
                ),
            )
        if (
            user["role"] == Role.ADMIN
            and user.get("source") != "oidc"
            and not another_admin(user_id)
        ):
            raise HTTPException(409, tr("There must be at least one administrator."))
        await account.turn_off(rt, user_id)
        for token in rt.store.list("api_token"):
            if token.get("created_by") == user_id:
                await rt.write({"op": "delete", "kind": "api_token", "id": token["id"]})
        await rt.write({"op": "delete", "kind": "user", "id": user_id})
        rt.audit.record(s.user, "user.remove", f"user/{user_id}")
        return {"removed": True}

    @app.put("/api/account/password", tags=["Accounts"])
    async def change_own_password(
        body: OwnPassword, request: Request, s: Session = Depends(person)
    ) -> dict[str, bool]:
        """Change your own password. Your other sessions end."""
        confirm(request, s, body.current)
        user = get(s.user)
        user["password"] = _hashed(body.new)
        user["epoch"] = int(user.get("epoch", 0)) + 1
        await save(user)
        s.epoch = user["epoch"]
        sessions.save(s)
        rt.audit.record(s.user, "account.password", "user")
        return {"changed": True}
