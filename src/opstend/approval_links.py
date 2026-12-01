"""Approving a job from a notification, through a signed one-time link.

A link is made for one job as previewed (its fingerprint), for one account, and lasts
a few hours. Opening it shows the preview; only pressing *Approve* or *Reject* on that
page decides (a POST), so that programs that look at links in advance (mail filters,
chat previews) decide nothing. It works once. When it is used, the account must still
exist and still be allowed to approve that job; changes that need an administrator are
never approved this way. Turning the feature off makes every link invalid at once,
since its key is deleted.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

KEY_SECRET = "approval-links"  # noqa: S105 - the id of a secret: the signing key
USED = "approval-links.used"  # store meta: nonce -> expiry
LIFETIME = 4 * 3600


@dataclass(frozen=True)
class Link:
    job: str
    fingerprint: str
    user: str
    expires: int
    nonce: str


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def new_key() -> str:
    return secrets.token_urlsafe(32)


def make(key: str, job: str, fingerprint: str, user: str, now: float | None = None) -> str:
    payload = {
        "j": job,
        "f": fingerprint,
        "u": user,
        "x": int((now or time.time()) + LIFETIME),
        "n": secrets.token_urlsafe(12),
    }
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    mac = hmac.new(key.encode(), body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64(mac)}"


class Invalid(Exception):
    """Not a link of this cluster, expired, or used."""


def read(key: str, token: str, used: dict[str, Any], now: float | None = None) -> Link:
    body, _, mac = token.partition(".")
    if len(token) > 600 or not body or not mac:
        raise Invalid("malformed")
    expected = hmac.new(key.encode(), body.encode(), hashlib.sha256).digest()
    try:
        if not hmac.compare_digest(expected, _unb64(mac)):
            raise Invalid("signature")
        data = json.loads(_unb64(body))
        link = Link(str(data["j"]), str(data["f"]), str(data["u"]), int(data["x"]), str(data["n"]))
    except (ValueError, KeyError, TypeError) as exc:
        raise Invalid("malformed") from exc
    if link.expires < (now or time.time()):
        raise Invalid("expired")
    if link.nonce in used:
        raise Invalid("used")
    return link


def remember(used: dict[str, Any], link: Link, now: float | None = None) -> dict[str, Any]:
    """Mark a link used; forget those that expired anyway."""
    moment = now or time.time()
    return {n: x for n, x in used.items() if x >= moment} | {link.nonce: link.expires}
