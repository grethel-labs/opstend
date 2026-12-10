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

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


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
    # A model acts in this session: it may look and prepare, never approve.
    ai: bool = False
    signed_in_at: float = 0.0  # wall clock; how fresh the proof of identity is
    source: str = "local"  # or "oidc": signed in at an identity provider
    # An AI program over MCP or A2A: what it calls itself (its own word, not proven),
    # which protocol, and the address it used to reach OpsTend (for links back).
    agent: str = ""
    via: str = ""
    origin: str = ""
    api_token_id: str = ""
    host_access: bool = False
    application_access: bool = False


@dataclass
class Sessions:
    idle_seconds: int = 30 * 60
    _items: dict[str, Session] = field(default_factory=dict)
    _attempts: dict[str, deque[float]] = field(default_factory=lambda: defaultdict(deque))

    def create(
        self,
        user: str,
        name: str,
        role: Role,
        lang: str = "de",
        epoch: int = 0,
        source: str = "local",
    ) -> Session:
        s = Session(
            secrets.token_urlsafe(32),
            user,
            name,
            role,
            secrets.token_urlsafe(24),
            time.monotonic() + self.idle_seconds,
            lang,
            epoch,
            signed_in_at=time.time(),
            source=source,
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
# is the private half of a key pair and exists only in the token. Stored is the public
# half, which checks a presented secret but cannot produce it: neither a copy of the
# cluster's data nor the data key gives anybody a working token. A token never has more
# rights than its creator has now.

API_TOKEN_PREFIX = "ot"  # noqa: S105 - a prefix, not a secret


def new_api_token() -> tuple[str, str, str]:
    """(the token, shown once; its id; the public key to store)."""
    token_id, seed = secrets.token_hex(6), secrets.token_bytes(32)
    secret = base64.urlsafe_b64encode(seed).decode().rstrip("=")
    return f"{API_TOKEN_PREFIX}_{token_id}_{secret}", token_id, _public_of(seed)


def _public_of(seed: bytes) -> str:
    key = Ed25519PrivateKey.from_private_bytes(seed)
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def parse_api_token(value: str) -> tuple[str, str] | None:
    parts = value.split("_", 2)
    if len(parts) != 3 or parts[0] != API_TOKEN_PREFIX or not parts[1] or not parts[2]:
        return None
    return parts[1], parts[2]


def api_token_session(
    secret: str, record: dict[str, Any], owner: dict[str, Any] | None, now: float
) -> Session | None:
    """The rights a presented token gives right now, or None."""
    if owner is None or not record.get("public"):
        return None
    try:
        seed = base64.urlsafe_b64decode(secret + "=" * (-len(secret) % 4))
        presented = _public_of(seed)
    except ValueError:  # not base64, or not a key of this length
        return None
    if not hmac.compare_digest(presented, str(record["public"])):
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
        api_token_id=str(record["id"]),
        host_access=bool(record.get("host_grants")) and owner.get("role") == Role.ADMIN,
        application_access=bool(record.get("application_grants")),
    )
