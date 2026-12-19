"""What API tokens may do beyond their role.

Making connection codes for new nodes and changing the automation policy are done by a person
signed in to the web app. An administrator can allow administrator tokens to do them as
well, for scripts that add nodes or switch automation; the choice is made in the web
app only, so a token can never allow itself.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

KEY = "api.tokens"


class TokenSettings(BaseModel):
    connection_codes_and_automation: bool = Field(
        default=False,
        description="Administrator API tokens may make connection codes for new nodes and change the automation policy.",
    )


def load(rt: Runtime) -> TokenSettings:
    raw = rt.store.meta(KEY)
    try:
        return TokenSettings.model_validate(json.loads(raw)) if raw else TokenSettings()
    except ValueError:
        return TokenSettings()


class WebAppUnlessAllowed:
    """An administrator in the web app, or an administrator's API token once allowed."""

    required_role = "admin (web app only unless allowed for API tokens)"

    def __init__(
        self,
        rt: Runtime,
        admin: Callable[[Request], Any],
        interactive: Callable[[Request], Any],
    ) -> None:
        self.rt, self.admin, self.interactive = rt, admin, interactive

    def __call__(self, request: Request) -> Any:
        if load(self.rt).connection_codes_and_automation:
            return self.admin(request)
        if request.headers.get("authorization", "")[:7].lower() == "bearer ":
            raise HTTPException(
                403,
                tr(
                    "This can only be done in the web app, unless an administrator allows "
                    "it for API tokens under Settings, API access."
                ),
            )
        return self.interactive(request)


def routes(
    app: FastAPI,
    rt: Runtime,
    admin: Callable[..., Any],
    interactive: Callable[..., Any],
) -> WebAppUnlessAllowed:
    """The settings' routes; returns the dependency of what they allow."""

    @app.get("/api/tokens/settings", tags=["API tokens"])
    async def get_token_settings(_: Any = Depends(admin)) -> TokenSettings:
        """What API tokens may do beyond their role."""
        return load(rt)

    @app.put("/api/tokens/settings", tags=["API tokens"])
    async def put_token_settings(
        body: TokenSettings, s: Any = Depends(interactive)
    ) -> TokenSettings:
        """Allow or forbid administrator API tokens to make connection codes for new nodes and to
        change the automation policy. Off by default."""
        await rt.write({"op": "meta", "key": KEY, "value": body.model_dump_json()})
        rt.audit.record(s.user, "api_token.settings", "api_token", detail=body.model_dump())
        return body

    return WebAppUnlessAllowed(rt, admin, interactive)
