"""The page "My API keys": people's own keys for the fleet's AI models (see ai_keys)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from opstend import ai_keys, person_binding
from opstend.api.auth import Role, Session
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class NewKey(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60, description="What the key is for")


def routes(
    app: FastAPI,
    rt: Runtime,
    person: Callable[[Request], Session],
) -> None:
    """`person`: a signed-in person in the web app, any role (never an API token)."""

    def is_admin(s: Session) -> bool:
        return s.role == Role.ADMIN and not s.ai

    def mine(s: Session) -> str | None:
        return person_binding.person_of(rt, rt.store.get("user", s.user))

    def failed(exc: ai_keys.Failed) -> HTTPException:
        return HTTPException(409, exc.reason)

    @app.get("/api/ai-keys", tags=["AI keys"])
    async def list_keys(all: bool = False, s: Session = Depends(person)) -> dict[str, Any]:
        """Your API keys for the fleet's AI models, with when they were made and last
        used and how many requests they made today. `all`: every person's keys
        (administrators only). `person` is empty for an account that is not in the
        Directory: such an account cannot have keys. The keys themselves are never shown
        again after they are made."""
        if all and not is_admin(s):
            raise HTTPException(403, tr("Your role does not allow this. Ask an administrator."))
        who = mine(s)
        out: dict[str, Any] = {
            "person": who,
            "blocked": who is None
            and bool(person_binding.about(rt, rt.store.get("user", s.user))["blocked"]),
            "admin": is_admin(s),
            "gateway": ai_keys.gateway(rt),
            "address": ai_keys.public_address(rt),
            "keys": [],
            "problem": None,
        }
        if out["gateway"] is None:
            out["problem"] = tr("There is no AI gateway. Set up the AI model service first.")
            return out
        if who is None and not all:
            return out
        try:
            out["keys"] = await ai_keys.keys(rt, None if all else who)
        except ai_keys.Failed as exc:
            out["problem"] = exc.reason
        return out

    @app.post("/api/ai-keys", tags=["AI keys"])
    async def create_key(body: NewKey, s: Session = Depends(person)) -> dict[str, Any]:
        """Make an API key for yourself. The answer holds the key (`key`, starting with
        `gwp_`): it is shown this once and kept nowhere, only a hash at the AI gateway.
        Only people from the Directory who are in the group ai (or an administrators'
        group) get one; it stops working when they leave it."""
        who = mine(s)
        if who is None:
            otherwise = tr(
                "API keys are for people from the Directory. Sign in with your "
                "Directory account to make one."
            )
            user = rt.store.get("user", s.user)
            raise HTTPException(409, person_binding.refusal(rt, user, otherwise))
        try:
            return await ai_keys.create(rt, who, body.name, s.user)
        except ai_keys.Failed as exc:
            raise failed(exc) from exc

    @app.delete("/api/ai-keys/{key_id}", tags=["AI keys"])
    async def revoke_key(key_id: str, s: Session = Depends(person)) -> dict[str, bool]:
        """Revoke a key: it is refused from the next request on. Your own keys, or any
        person's for an administrator."""
        try:
            owners = {k["id"]: k["person"] for k in await ai_keys.keys(rt)}
        except ai_keys.Failed as exc:
            raise failed(exc) from exc
        owner = owners.get(key_id)
        if owner is None or (owner != mine(s) and not is_admin(s)):
            raise HTTPException(404, tr("No such key."))
        try:
            await ai_keys.revoke(rt, key_id, s.user)
        except ai_keys.Failed as exc:
            raise failed(exc) from exc
        return {"revoked": True}

    @app.get("/api/ai-keys/publication", tags=["AI keys"])
    async def publication(s: Session = Depends(person)) -> dict[str, Any]:
        """Administrators: the AI gateway's public port (it takes person keys only) and
        where it is published. Publish it with `POST /api/publications` (kind workload,
        this workload, service and port, `sign_in` mode none, `upstream_https`): an API
        client cannot sign in on a web page, the gateway checks the key itself."""
        if not is_admin(s):
            raise HTTPException(403, tr("Your role does not allow this. Ask an administrator."))
        return ai_keys.publication(rt)
