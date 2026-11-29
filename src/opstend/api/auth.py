"""Accounts, sessions and CSRF protection.

* Passwords: scrypt with a per-user salt.
* Sessions: random tokens in an HttpOnly, SameSite=Strict cookie; idle timeout.
* CSRF: every state-changing request repeats the session's CSRF token in the
  `X-CSRF-Token` header.
* Roles: viewer (read), operator (approve and run jobs), admin (settings,
  users, cluster membership).
* Login attempts are rate limited per address.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Role(StrEnum):
    VIEWER = "viewer"
    OPERATOR = "operator"
    ADMIN = "admin"


RANK = {Role.VIEWER: 0, Role.OPERATOR: 1, Role.ADMIN: 2}


def hash_password(password: str, salt: bytes | None = None) -> str:
    if len(password) < 12:
        raise ValueError("passwords need at least 12 characters")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024
    )
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, digest_hex = stored.split("$")
        digest = hashlib.scrypt(
            password.encode(),
            salt=bytes.fromhex(salt_hex),
            n=2**15,
            r=8,
            p=1,
            maxmem=64 * 1024 * 1024,
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


@dataclass
class Session:
    token: str
    user: str
    name: str
    role: Role
    csrf: str
    expires: float
    lang: str = "de"
    # The account's state at sign-in; a changed password or role ends older sessions.
    epoch: int = 0


@dataclass
class Sessions:
    idle_seconds: int = 30 * 60
    _items: dict[str, Session] = field(default_factory=dict)
    _attempts: dict[str, deque[float]] = field(default_factory=lambda: defaultdict(deque))

    def create(self, user: str, name: str, role: Role, lang: str = "de", epoch: int = 0) -> Session:
        s = Session(
            secrets.token_urlsafe(32),
            user,
            name,
            role,
            secrets.token_urlsafe(24),
            time.monotonic() + self.idle_seconds,
            lang,
            epoch,
        )
        self._items[s.token] = s
        return s

    def get(self, token: str | None) -> Session | None:
        if not token:
            return None
        s = self._items.get(token)
        if s is None or s.expires < time.monotonic():
            self._items.pop(token or "", None)
            return None
        s.expires = time.monotonic() + self.idle_seconds
        return s

    def drop(self, token: str | None) -> None:
        self._items.pop(token or "", None)

    def drop_others(self, user: str, keep: str) -> None:
        """End a person's other sessions, e.g. after the way of signing in changed."""
        for token in [t for t, s in self._items.items() if s.user == user and t != keep]:
            self._items.pop(token)

    def allow_login(self, address: str, limit: int = 10, window: float = 300) -> bool:
        now = time.monotonic()
        q = self._attempts[address]
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True


# --- API tokens ----------------------------------------------------------------
#
# For scripts and `opstend apply`: `Authorization: Bearer ot_<id>_<secret>`. The secret
# is not stored in any form: it is derived from the token's id and a random value with a
# cluster key, which is itself stored encrypted. The replicated data alone can neither
# check nor forge a token. A token never has more rights than its creator has now.

API_TOKEN_PREFIX = "ot"  # noqa: S105 - a prefix, not a secret


def new_api_token(key: str) -> tuple[str, str, str]:
    """(the token, shown once; its id; the random value to store with it)."""
    token_id, nonce = secrets.token_hex(6), secrets.token_hex(16)
    return f"{API_TOKEN_PREFIX}_{token_id}_{_derive(key, token_id, nonce)}", token_id, nonce


def _derive(key: str, token_id: str, nonce: str) -> str:
    bound = f"opstend api token\0{token_id}\0{nonce}".encode()
    digest = hmac.new(key.encode(), bound, "sha256").digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def parse_api_token(value: str) -> tuple[str, str] | None:
    parts = value.split("_", 2)
    if len(parts) != 3 or parts[0] != API_TOKEN_PREFIX or not parts[1] or not parts[2]:
        return None
    return parts[1], parts[2]


def api_token_session(
    secret: str, record: dict[str, Any], owner: dict[str, Any] | None, now: float, key: str
) -> Session | None:
    """The rights a presented token gives right now, or None."""
    if owner is None or not record.get("nonce"):
        return None
    expected = _derive(key, str(record["id"]), str(record["nonce"]))
    if not hmac.compare_digest(expected.encode(), secret.encode()):
        return None
    expires = record.get("expires")
    if expires is not None and now >= float(expires):
        return None
    role = min(Role(record["role"]), Role(owner["role"]), key=RANK.__getitem__)
    return Session(
        token="",
        user=f"api:{record['name']}",
        name=str(record["name"]),
        role=role,
        csrf="",
        expires=0,
    )
