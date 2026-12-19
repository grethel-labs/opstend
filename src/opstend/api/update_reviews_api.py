"""The fleet's update rule for new installations, and the reviews of the rule
`autonomous` (docs/design-autonomous-updates.md, "Endpoints")."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI
from pydantic import BaseModel

from opstend.workloads.models import UpdateOptions, UpdatePolicy
from opstend.workloads.reviews import rules, settings

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class UpdateDefault(BaseModel):
    policy: UpdatePolicy
    options: UpdateOptions | None = None


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    operator: Callable[..., Any],
    admin: Callable[..., Any],
) -> None:
    def shown() -> dict[str, Any]:
        policy, options = settings.default(rt.store)
        return {"policy": policy, "options": options.model_dump()}

    @app.get("/api/apps/update-default")
    async def update_default(_: Any = Depends(viewer)) -> dict[str, Any]:
        """The update rule a new installation starts with, and its options."""
        return shown()

    @app.put("/api/apps/update-default")
    async def change_update_default(body: UpdateDefault, s: Any = Depends(admin)) -> dict[str, Any]:
        """Change the rule for new installations; applications keep their own."""
        before = settings.default(rt.store)[1]
        options = body.options or before
        rules.allowed(rt, s, body.policy, options, before)
        for command in settings.commands(body.policy, options):
            await rt.write(command)
        rt.audit.record(
            s.user,
            "apps.update_default",
            "apps",
            detail={"policy": body.policy, "options": options.model_dump()},
        )
        return shown()
