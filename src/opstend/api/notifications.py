"""API for notifications: the channel (see opstend.notify), Web Push in a person's own
browsers (opstend.webpush), and approving through a link (opstend.approval_links).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from opstend import approval_links, i18n, notify, webpush
from opstend.api.auth import RANK, Role
from opstend.core.jobs import JobError, JobState
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class NewChannel(notify.Channel):
    """As sent by a person: strict, with an optional access token that is never returned."""

    model_config = ConfigDict(extra="forbid")
    token: str | None = Field(default=None, max_length=500)  # "" removes the stored one


class PushSubscription(BaseModel):
    """What the browser's `PushManager.subscribe()` returns, as `toJSON()` gives it."""

    model_config = ConfigDict(extra="ignore")
    endpoint: str = Field(max_length=1000)
    keys: dict[str, str]


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject"]


def push_service(endpoint: str) -> bool:
    """A push service on the internet: https, a host name, its default port."""
    parts = urlsplit(endpoint)
    host = parts.hostname or ""
    return (
        parts.scheme == "https"
        and "." in host
        and not host.replace(".", "").isdigit()
        and ":" not in host
        and parts.port in (None, 443)
        and not parts.username
        and not host.endswith((".local", ".lan", ".internal", ".home.arpa", "localhost"))
    )


def routes(
    app: FastAPI,
    rt: Runtime,
    admin: Callable[..., Any],
    person: Callable[..., Any],
    allow: Callable[[str], bool],
) -> None:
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
        if channel.approve_links:
            approver = rt.store.get("user", channel.approve_as)
            if approver is None or RANK[Role(approver["role"])] < RANK[Role.OPERATOR]:
                raise HTTPException(
                    422, tr("Links can approve only as an operator or administrator.")
                )
        before = rt.notification_channel
        # A stored token belongs to one server; it must not follow to another address.
        moved = (before.url, before.kind, before.smtp_host, before.smtp_user) != (
            channel.url, channel.kind, channel.smtp_host, channel.smtp_user,
        )  # fmt: skip
        if channel.approve_links and rt.approval_key() is None:
            sealed = rt.vault.seal(
                approval_links.KEY_SECRET, approval_links.new_key(),
                label="Key of approval links", owner="notifications",
            )  # fmt: skip
            await rt.write(
                {"op": "put", "kind": "secret", "id": approval_links.KEY_SECRET, "data": sealed}
            )
        elif not channel.approve_links and rt.approval_key() is not None:
            # Every link sent so far stops working.
            await rt.write({"op": "delete", "kind": "secret", "id": approval_links.KEY_SECRET})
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
            s.user,
            "notifications.save",
            "notifications",
            detail={"kind": channel.kind, "approve_links": channel.approve_links},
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
                "approve": "",
            }
        finally:
            i18n.current.reset(token)
        if rt.demo:
            return {"sent": True}
        try:
            await notify.deliver(channel, message, rt.notification_token())
        except RuntimeError as exc:
            await rt.write(
                {
                    "op": "meta",
                    "key": notify.DELIVERY,
                    "value": notify.delivery(False, channel, str(exc)),
                }
            )
            raise HTTPException(502, str(exc)) from exc
        await rt.write(
            {"op": "meta", "key": notify.DELIVERY, "value": notify.delivery(True, channel)}
        )
        return {"sent": True}

    # -- Web Push in a person's own browsers ------------------------------------------

    async def vapid() -> str:
        key = rt.vapid_key()
        if key is None:
            pem = webpush.new_key()
            sealed = rt.vault.seal(
                webpush.VAPID_SECRET, pem, label="Web Push key", owner="notifications"
            )
            await rt.write(
                {"op": "put", "kind": "secret", "id": webpush.VAPID_SECRET, "data": sealed}
            )
            key = pem
        return key

    def mine(user: str) -> list[dict[str, Any]]:
        return [d for d in rt.store.list(webpush.KIND) if d.get("user") == user]

    @app.get("/api/push")
    async def push_state(s: Any = Depends(person)) -> dict[str, Any]:
        """The cluster's public VAPID key (`applicationServerKey`) and the endpoints of
        your browsers that receive notifications.
        """
        return {
            "key": webpush.public_key(await vapid()),
            "endpoints": [d["endpoint"] for d in mine(s.user)],
        }

    @app.post("/api/push/subscriptions")
    async def push_subscribe(
        body: PushSubscription, request: Request, s: Any = Depends(person)
    ) -> dict[str, Any]:
        """Receive notifications in this browser. Send what `PushManager.subscribe()`
        returned.
        """
        if not push_service(body.endpoint):
            raise HTTPException(422, tr("This is not the address of a push service."))
        try:
            p256dh, auth = webpush.unb64(body.keys["p256dh"]), webpush.unb64(body.keys["auth"])
        except (KeyError, ValueError) as exc:
            raise HTTPException(422, tr("The browser sent no keys for its subscription.")) from exc
        if len(p256dh) != 65 or len(auth) != 16:
            raise HTTPException(422, tr("The browser sent no keys for its subscription."))
        origin = f"{request.url.scheme}://{request.url.netloc}"
        sub = webpush.Subscription(
            body.endpoint, body.keys["p256dh"], body.keys["auth"], s.user, origin
        )
        if len(mine(s.user)) >= 10 and not any(
            d["endpoint"] == body.endpoint for d in mine(s.user)
        ):
            raise HTTPException(
                409, tr("Ten browsers already receive your notifications; turn one off first.")
            )
        doc = {**sub.__dict__, "id": sub.id, "created": time.time()}
        await rt.write({"op": "put", "kind": webpush.KIND, "id": sub.id, "data": doc})
        rt.audit.record(s.user, "push.subscribe", f"push/{sub.id}")
        return {"subscribed": True}

    @app.post("/api/push/unsubscribe")
    async def push_unsubscribe(body: PushSubscription, s: Any = Depends(person)) -> dict[str, Any]:
        """Stop notifications in this browser."""
        for d in mine(s.user):
            if d["endpoint"] == body.endpoint:
                await rt.write({"op": "delete", "kind": webpush.KIND, "id": d["id"]})
        return {"subscribed": False}

    @app.post("/api/push/test")
    async def push_test(s: Any = Depends(person)) -> dict[str, int]:
        """Send a test message to each of your browsers."""
        key, sent = await vapid(), 0
        for d in mine(s.user):
            sub = webpush.Subscription.of(d)
            message = {
                "title": str(tr("OpsTend can reach you")),
                "body": str(
                    tr("This is a test message. You will hear from OpsTend when it needs you.")
                ),
                "url": f"{sub.origin}/#/",
            }
            if rt.demo:
                sent += 1
                continue
            try:
                await webpush.send(sub, message, key)
                sent += 1
            except webpush.Gone:
                await rt.write({"op": "delete", "kind": webpush.KIND, "id": sub.id})
            except RuntimeError as exc:
                raise HTTPException(502, str(exc)) from exc
        return {"sent": sent}

    # -- approving through a link -----------------------------------------------------

    def link_holder(request: Request) -> None:
        """Anyone holding a link; the link proves what it allows."""
        address = request.client.host if request.client else "?"
        if not allow(f"link:{address}"):
            raise HTTPException(429, tr("Too many attempts. Wait five minutes."))

    link_holder.required_role = "anyone with a signed link"  # type: ignore[attr-defined]

    def opened(token: str) -> tuple[approval_links.Link, Any, dict[str, Any]]:
        """The link, its job and account - or 403 with what happened, in words."""
        key = rt.approval_key()
        used = json.loads(rt.store.meta(approval_links.USED) or "{}")
        if key is None:
            raise HTTPException(403, tr("Approving through links is turned off."))
        try:
            link = approval_links.read(key, token, used)
        except approval_links.Invalid as exc:
            reason = {
                "expired": tr("This link has expired. Open OpsTend to decide."),
                "used": tr("This link was used already."),
            }.get(str(exc), tr("This link is not valid."))
            raise HTTPException(403, reason) from exc
        try:
            job = rt.engine.get(link.job)
        except JobError as exc:
            raise HTTPException(
                403, tr("This change no longer exists. Open OpsTend to see what waits for you.")
            ) from exc
        user = rt.store.get("user", link.user)
        if user is None or RANK[Role(user["role"])] < RANK[Role.OPERATOR]:
            raise HTTPException(403, tr("The account of this link may no longer approve changes."))
        if not rt.linkable(job):
            raise HTTPException(403, tr("Only administrators can approve this."))
        return link, job, user

    @app.get("/api/approval-links/{token}")
    async def approval_link(token: str, _: None = Depends(link_holder)) -> dict[str, Any]:
        """What a link from a notification would approve. Deciding is a POST."""
        link, job, user = opened(token)
        waiting = job.state == JobState.AWAITING_APPROVAL
        shown = i18n.localize(job.model_dump(mode="json"))
        return {
            # What the change does, in words; not its parameters.
            "job": {
                **{k: shown[k] for k in ("id", "title", "reason")},
                "steps": [{"title": st["title"], "effect": st["effect"]} for st in shown["steps"]],
            },
            "as": user["name"],
            "expires": link.expires,
            "waiting": waiting,
            "changed": waiting and job.fingerprint != link.fingerprint,
        }

    @app.post("/api/approval-links/{token}")
    async def decide_by_link(
        token: str, body: Decision, _: None = Depends(link_holder)
    ) -> dict[str, Any]:
        """Approve or reject the change of a link, once."""
        link, job, user = opened(token)
        if job.state != JobState.AWAITING_APPROVAL:
            raise HTTPException(409, tr("This change no longer waits for a decision."))
        if body.decision == "approve" and job.fingerprint != link.fingerprint:
            raise HTTPException(
                409, tr("The facts changed since the message was sent. Open OpsTend to decide.")
            )
        used = json.loads(rt.store.meta(approval_links.USED) or "{}")
        await rt.write(
            {"op": "meta", "key": approval_links.USED,
             "value": json.dumps(approval_links.remember(used, link))}
        )  # fmt: skip
        try:
            if body.decision == "approve":
                done = await rt.engine.approve(job.id, link.user, link.fingerprint)
            else:
                done = await rt.engine.reject(
                    job.id, link.user, str(tr("Rejected from a notification"))
                )
        except JobError as exc:
            raise HTTPException(409, str(exc)) from exc
        rt.audit.record(
            link.user,
            f"job.{body.decision}",
            f"job/{job.id}",
            detail={"through": "notification link"},
        )
        await rt.dispatch()
        title = i18n.localize(done.model_dump(mode="json"))["title"]
        return {"state": done.state, "title": title, "as": user["name"]}
