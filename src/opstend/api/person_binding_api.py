"""Sign-ins that carry a person's name without owning its entries, and how an
administrator hands a name over (see person_binding)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from opstend import person_binding
from opstend.api.auth import Session, Sessions
from opstend.api.confirm import confirm
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class Account(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=64, description="The person's user name")
    uid: str = Field(max_length=64, description="The account that is to have the name")


class Release(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accounts: list[Account] = Field(min_length=1, max_length=100)
    fresh: bool = Field(description="Somebody else made what the name holds: throw it away unread")
    recovery_code: str | None = Field(
        default=None, max_length=200, description="With it the release counts at once"
    )
    your_password: str = Field(default="", max_length=1000, description="To confirm")


def routes(
    app: FastAPI,
    rt: Runtime,
    sessions: Sessions,
    interactive: Callable[[Request], Session],
    person: Callable[[Request], Session],
) -> None:
    """`interactive`: an administrator in the web app; `person`: anyone signed in to the
    web app, whatever their role (never an API token)."""

    def user(s: Session) -> dict[str, Any] | None:
        return rt.store.get("user", s.user)

    @app.get("/api/people/sign-ins", tags=["Accounts"])
    async def waiting(_: Session = Depends(interactive)) -> dict[str, Any]:
        """Accounts that carry a person's name but do not get its entries and keys,
        because those belong to another account (`reason` other) or point at several
        (`several`). `due_at`: a release is asked and takes effect then."""
        return {
            "waiting": person_binding.waiting(rt),
            "recovery_code": person_binding.has_code(rt),
            "delay_hours": int(person_binding.DELAY.total_seconds() // 3600),
        }

    @app.post("/api/people/sign-ins/release", tags=["Accounts"])
    async def release(body: Release, s: Session = Depends(interactive)) -> dict[str, Any]:
        """Hand names over to the accounts listed. With the fleet's recovery code at
        once; without it after 72 hours, in which the account a name belongs to can say
        no. Needs your password."""
        confirm(rt, sessions, s, body.your_password)
        open_now = {(w["name"], w["uid"]) for w in person_binding.waiting(rt)}
        chosen = {a.name: a.uid for a in body.accounts}
        if len(chosen) != len(body.accounts) or any(
            (name, uid) not in open_now for name, uid in chosen.items()
        ):
            raise HTTPException(409, tr("This list has changed. Load the page again."))
        if not body.recovery_code:
            for name in chosen:
                again = person_binding.asked_again_from(rt, name)
                if again and datetime.now(UTC) < again:
                    raise HTTPException(
                        409,
                        tr(
                            "{name} declined this. It can be asked again from {day}, or "
                            "handed over now with the recovery code.",
                            name=name,
                            day=again.date().isoformat(),
                        ),
                    )
            for name, uid in chosen.items():
                await person_binding.ask(rt, name, uid, by=s.user, fresh=body.fresh)
            return {"released": False}
        if not sessions.allow_login(f"recovery-release:{s.user}"):
            raise HTTPException(429, tr("Too many attempts. Wait five minutes."))
        if not person_binding.code_fits(rt, body.recovery_code):
            rt.audit.record(s.user, "person.binding.release", "person", outcome="refused")
            raise HTTPException(403, tr("This is not the fleet's recovery code."))
        await person_binding.release(rt, list(chosen), chosen, by=s.user, fresh=body.fresh)
        return {"released": True}

    @app.get("/api/people/mine", tags=["Accounts"])
    async def mine(s: Session = Depends(person)) -> dict[str, Any]:
        """Whether your own sign-in gets what your name holds (`blocked` is empty then),
        and a release of your name to another account that you can decline."""
        return person_binding.about(rt, user(s))

    @app.post("/api/people/mine/decline", tags=["Accounts"])
    async def decline(s: Session = Depends(person)) -> dict[str, bool]:
        """Say no to handing your name to another account."""
        found = user(s)
        name = person_binding.about(rt, found)["name"]
        try:
            if name is None or found is None:
                raise KeyError(name)
            await person_binding.decline(rt, name, found)
        except (KeyError, PermissionError) as exc:
            raise HTTPException(404, tr("Nothing is waiting for your answer.")) from exc
        return {"declined": True}
