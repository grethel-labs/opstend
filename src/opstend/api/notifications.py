"""API for notifications to a person's phone (see opstend.notify)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import ConfigDict, Field

from opstend import i18n, notify
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class NewChannel(notify.Channel):
    """As sent by a person: strict, with an optional access token that is never returned."""

    model_config = ConfigDict(extra="forbid")
    token: str | None = Field(default=None, max_length=500)  # "" removes the stored one


def routes(app: FastAPI, rt: Runtime, admin: Callable[..., Any]) -> None:
    def shown() -> dict[str, Any]:
        return {
            **rt.notification_channel.model_dump(mode="json"),
            "has_token": rt.store.get("secret", notify.TOKEN_SECRET) is not None,
        }

    @app.get("/api/notifications")
    async def get_notifications(_: Any = Depends(admin)) -> dict[str, Any]:
        """Where messages about things that need a person are sent."""
        return shown()

    @app.put("/api/notifications")
    async def save_notifications(body: NewChannel, s: Any = Depends(admin)) -> dict[str, Any]:
        """Set up notifications: `kind` is `ntfy` (with `url` and `topic`) or `webhook`.
        `token` is stored encrypted.
        """
        channel = notify.Channel.model_validate(body.model_dump(exclude={"token"}))
        if channel.enabled and (problem := channel.problem()):
            raise HTTPException(422, problem)
        before = rt.notification_channel
        # A stored token belongs to one server; it must not follow to another address.
        moved = before.url != channel.url or before.kind != channel.kind
        if body.token:
            sealed = rt.vault.seal(
                notify.TOKEN_SECRET, body.token, label="Notification token", owner="notifications"
            )
            await rt.write(
                {"op": "put", "kind": "secret", "id": notify.TOKEN_SECRET, "data": sealed}
            )
        elif body.token == "" or moved:
            await rt.write({"op": "delete", "kind": "secret", "id": notify.TOKEN_SECRET})
        await rt.write({"op": "meta", "key": notify.CONFIG, "value": channel.model_dump_json()})
        rt.audit.record(
            s.user, "notifications.save", "notifications", detail={"kind": channel.kind}
        )
        return shown()

    @app.post("/api/notifications/test")
    async def test_notifications(s: Any = Depends(admin)) -> dict[str, bool]:
        """Send a test message to the saved channel."""
        channel = rt.notification_channel
        if problem := channel.problem():
            raise HTTPException(422, problem)
        token = i18n.current.set(channel.language)
        try:
            message = {
                "title": str(tr("OpsTend can reach you")),
                "message": str(
                    tr("This is a test message. You will hear from OpsTend when it needs you.")
                ),
                "urgent": False,
                "link": f"{channel.app_url}/#/" if channel.app_url else "",
            }
        finally:
            i18n.current.reset(token)
        if rt.demo:
            return {"sent": True}
        try:
            await notify.deliver(channel, message, rt.notification_token())
        except RuntimeError as exc:
            raise HTTPException(502, str(exc)) from exc
        return {"sent": True}
