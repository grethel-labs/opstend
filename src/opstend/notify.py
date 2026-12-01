"""Tell a person's phone when OpsTend needs them.

Two ways out: **ntfy** (an app for Android and iOS; the server can be your own) and a
**webhook** that receives the same message as JSON, for anything else. Webhooks follow
the Standard Webhooks specification (https://www.standardwebhooks.com): with a secret,
every message is signed with HMAC-SHA256 over its id, time and body, so that the
receiver can check where it came from and refuse old ones.

What is sent: entries under *needs you*, and changes the automation prepared that wait
for an approval. Each is sent once, after it has lasted a moment, so that something
that sorts itself out stays quiet. When it goes away and later comes back, it is sent
again. Messages hold names of machines and applications, never secrets or logs.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import Field, field_validator

from opstend import i18n
from opstend.core.models import Stored
from opstend.i18n import tr

log = logging.getLogger("opstend.notify")

CONFIG = "notifications"  # store meta
SENT = "notifications.sent"  # store meta: item id -> {"since": …, "sent": bool}
TOKEN_SECRET = "notifications-token"  # noqa: S105 - the id of a secret
# Short-lived states (a restart that works, a node that reboots) stay quiet.
SETTLE = timedelta(minutes=2)
# More new entries than this arrive as one message.
EACH = 3


class Channel(Stored):
    enabled: bool = False
    kind: str = Field(default="ntfy", pattern="^(ntfy|webhook)$")
    url: str = Field(default="https://ntfy.sh", max_length=500)
    topic: str = Field(default="", max_length=64, pattern="^[A-Za-z0-9_-]*$")
    language: str = Field(default="de", pattern="^[a-z]{2}$")
    # Where the message's link leads; empty sends no link.
    app_url: str = Field(default="", max_length=300)

    @field_validator("url", "app_url")
    @classmethod
    def _address(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value:
            parts = urlsplit(value)
            if parts.scheme not in ("http", "https") or not parts.hostname or parts.username:
                raise ValueError("an http(s) address without a user name is expected")
        return value

    def problem(self) -> str:
        if not self.url:
            return tr("Give the address of the server.")
        if self.kind == "ntfy" and not self.topic:
            return tr("Give the topic your phone subscribes to.")
        return ""


@dataclass(frozen=True)
class Item:
    id: str
    title: str
    detail: str
    path: str  # in the web app
    urgent: bool


def waiting(incidents: list[dict[str, Any]], jobs: list[Any], lang: str) -> list[Item]:
    """Everything that waits for a person right now."""
    out = []
    covered = set()
    for incident in i18n.localize(incidents, lang):
        if incident["state"] == "needs_operator":
            out.append(
                Item(incident["id"], incident["title"], incident["detail"], "/", urgent=True)
            )
            covered.add(incident.get("job_id"))
    for job in jobs:
        # What a person created themselves, they know about.
        if (
            job.state == "awaiting_approval"
            and job.requested_by == "system"
            and job.id not in covered
        ):
            data = i18n.localize(job.model_dump(mode="json"), lang)
            out.append(
                Item(f"job:{job.id}", data["title"], data["reason"], f"/jobs/{job.id}", False)
            )
    return out


def due(
    items: list[Item], state: dict[str, Any], now: datetime
) -> tuple[list[Item], dict[str, Any]]:
    """The items to send now, and what to remember. What disappeared is forgotten."""
    remembered: dict[str, Any] = {}
    out = []
    for item in items:
        # A copy: marking it as sent must show as a change against what was stored.
        known = dict(state.get(item.id) or {"since": now.isoformat(), "sent": False})
        if not known["sent"] and now - datetime.fromisoformat(known["since"]) >= SETTLE:
            out.append(item)
        remembered[item.id] = known
    return out, remembered


def messages(items: list[Item], channel: Channel) -> list[dict[str, Any]]:
    """One message per item, or one for all when there are many."""

    def link(path: str) -> str:
        return f"{channel.app_url}/#{path}" if channel.app_url else ""

    if len(items) <= EACH:
        return [
            {
                "title": i.title,
                "message": i.detail or i.title,
                "urgent": i.urgent,
                "link": link(i.path),
            }
            for i in items
        ]
    token = i18n.current.set(channel.language)
    try:
        title = str(tr("{count} things need you", count=len(items)))
    finally:
        i18n.current.reset(token)
    return [
        {
            "title": title,
            "message": "\n".join(f"• {i.title}" for i in items[:12]),
            "urgent": any(i.urgent for i in items),
            "link": link("/"),
        }
    ]


def secret_bytes(secret: str) -> bytes:
    """A Standard Webhooks secret is `whsec_` and base64; any other text counts as is."""
    if secret.startswith("whsec_"):
        try:
            return base64.b64decode(secret.removeprefix("whsec_"), validate=True)
        except ValueError:
            pass
    return secret.encode()


def sign(secret: str, content: bytes, now: float | None = None, msg_id: str = "") -> dict[str, str]:
    """The three headers of Standard Webhooks for one message."""
    msg_id = msg_id or f"msg_{secrets.token_urlsafe(18)}"
    stamp = str(int(now if now is not None else time.time()))
    signed = f"{msg_id}.{stamp}.".encode() + content
    digest = hmac.new(secret_bytes(secret), signed, hashlib.sha256).digest()
    return {
        "webhook-id": msg_id,
        "webhook-timestamp": stamp,
        "webhook-signature": "v1," + base64.b64encode(digest).decode(),
    }


async def deliver(
    channel: Channel,
    message: dict[str, Any],
    token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """Send one message; raises RuntimeError with a sentence for people."""
    headers = {"content-type": "application/json"}
    if channel.kind == "ntfy" and token:
        headers["authorization"] = f"Bearer {token}"
    if channel.kind == "ntfy":
        url = channel.url
        body: dict[str, Any] = {
            "topic": channel.topic,
            "title": message["title"][:250],
            "message": message["message"][:3500],
            "priority": 4 if message["urgent"] else 3,
        }
        if message["link"]:
            body["click"] = message["link"]
    else:
        url, body = channel.url, {"type": "opstend.attention", "source": "opstend", **message}
    content = json.dumps(body, ensure_ascii=False).encode()
    if channel.kind == "webhook" and token:
        headers.update(sign(token, content))
    try:
        # No redirects: the address is the one a person entered, and the token stays there.
        async with httpx.AsyncClient(timeout=15, transport=transport) as client:
            response = await client.post(url, content=content, headers=headers)
    except httpx.HTTPError as exc:
        raise RuntimeError(
            tr("The server cannot be reached ({kind}).", kind=type(exc).__name__)
        ) from exc
    if response.status_code >= 300:
        raise RuntimeError(tr("The server answered {status}.", status=response.status_code))
