"""Accounts, sessions and CSRF protection.

* Passwords: scrypt with a per-user salt.
* Sessions: random tokens in an HttpOnly, SameSite=Strict cookie; idle timeout. A node
  keeps only a hash of each token (see `Sessions`), so a restart signs nobody out.
* CSRF: every state-changing request repeats the session's CSRF token in the
  `X-CSRF-Token` header. It is derived from the session token (`csrf_for`).
* Roles: ai (their own AI API keys only, no fleet data), viewer (read), operator
  (approve and run jobs), admin (settings, users, cluster membership).
* Login attempts are rate limited per address.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


class Role(StrEnum):
    AI = "ai"  # only their own API keys of the AI gateway and their account
    VIEWER = "viewer"
    OPERATOR = "operator"
    ADMIN = "admin"


RANK = {Role.AI: -1, Role.VIEWER: 0, Role.OPERATOR: 1, Role.ADMIN: 2}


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
    # An API token limited to reading one list ("web-apps"); "" is the role's own reach.
    only: str = ""
    # Zorec's session for an administrator who asks it in the web app: the one AI session
    # that keeps the administrator's role (`zorec.toolbox.Toolbox`, the only place to set it).
    zorec_admin: bool = False


SESSIONS_FILE = "sessions.db"


def _digest(token: str) -> str:
    """What is kept of a session token: its SHA-256. The token has 256 random bits, so
    the hash cannot be turned back into a cookie that works."""
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_for(token: str) -> str:
    """The CSRF token of a session, derived from its token: nothing more to keep, and
    only someone holding the session token can know it."""
    mac = hmac.new(token.encode(), b"opstend-csrf", hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode().rstrip("=")[:32]


# What of a session is kept on the node besides the hash: who, and how fresh the proof.
_KEPT = ("user", "name", "role", "lang", "epoch", "signed_in_at", "source")


class Sessions:
    """The sessions of the web app on this node.

    With `path` they survive a restart of the service (a self-update): kept are a hash
    of each token, the account, its epoch at sign-in, the language and when it expires,
    in a file of this node only (mode 0600), never in the replicated store. Signing
    out, ending the other sessions, an expired idle time and a newer account epoch end a
    kept session just like one in memory.
    """

    def __init__(
        self,
        idle_seconds: int = 30 * 60,
        *,
        path: str | Path | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.idle_seconds = idle_seconds
        self._clock = clock
        self._items: dict[str, Session] = {}
        self._attempts: dict[str, deque[float]] = defaultdict(deque)
        self._kept_until: dict[str, float] = {}  # token -> the expiry written to the file
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        if path is not None:
            self._db = _open(Path(path))
            self._purge()

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    def create(
        self,
        user: str,
        name: str,
        role: Role,
        lang: str = "de",
        epoch: int = 0,
        source: str = "local",
    ) -> Session:
        token = secrets.token_urlsafe(32)
        s = Session(
            token,
            user,
            name,
            role,
            csrf_for(token),
            self._clock() + self.idle_seconds,
            lang,
            epoch,
            signed_in_at=time.time(),
            source=source,
        )
        self._items[s.token] = s
        self._purge()
        self.save(s)
        return s

    def get(self, token: str | None) -> Session | None:
        if not token:
            return None
        now = self._clock()
        s = self._items.get(token) or self._load(token)
        if s is None or s.expires < now:
            self.drop(token)
            return None
        s.expires = now + self.idle_seconds
        # Written again only now and then, not on every request.
        if s.expires - self._kept_until.get(token, 0.0) > 60:
            self.save(s)
        return s

    def save(self, s: Session) -> None:
        """Keep the session as it is now (after its epoch or language changed)."""
        if self._db is None or not s.token:
            return
        data = json.dumps({k: getattr(s, k) for k in _KEPT})
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO sessions(digest, user, data, expires) VALUES(?,?,?,?)",
                (_digest(s.token), s.user, data, s.expires),
            )
        self._kept_until[s.token] = s.expires

    def drop(self, token: str | None) -> None:
        self._items.pop(token or "", None)
        self._kept_until.pop(token or "", None)
        if self._db is not None and token:
            with self._lock:
                self._db.execute("DELETE FROM sessions WHERE digest = ?", (_digest(token),))

    def drop_others(self, user: str, keep: str) -> None:
        """End a person's other sessions, e.g. after the way of signing in changed."""
        for token in [t for t, s in self._items.items() if s.user == user and t != keep]:
            self._items.pop(token)
            self._kept_until.pop(token, None)
        if self._db is not None:
            with self._lock:
                self._db.execute(
                    "DELETE FROM sessions WHERE user = ? AND digest != ?", (user, _digest(keep))
                )

    def _load(self, token: str) -> Session | None:
        if self._db is None:
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT data, expires FROM sessions WHERE digest = ?", (_digest(token),)
            ).fetchone()
        if row is None:
            return None
        try:
            kept = json.loads(row[0])
            s = Session(
                token,
                str(kept["user"]),
                str(kept["name"]),
                Role(kept["role"]),
                csrf_for(token),
                float(row[1]),
                str(kept["lang"]),
                int(kept["epoch"]),
                signed_in_at=float(kept["signed_in_at"]),
                source=str(kept["source"]),
            )
        except (ValueError, KeyError, TypeError):
            return None  # an unreadable entry signs nobody in; `get` removes it
        self._items[token] = s
        self._kept_until[token] = s.expires
        return s

    def _purge(self) -> None:
        if self._db is not None:
            with self._lock:
                self._db.execute("DELETE FROM sessions WHERE expires < ?", (self._clock(),))

    def allow_login(self, address: str, limit: int = 10, window: float = 300) -> bool:
        now = time.monotonic()
        q = self._attempts[address]
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True


def _open(path: Path) -> sqlite3.Connection:
    """The node's session file, readable only by the service's own user."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    path.chmod(0o600)
    db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
    # No -wal or -shm files beside it, whose mode would follow the umask.
    db.execute("PRAGMA journal_mode=DELETE")
    db.execute(
        """CREATE TABLE IF NOT EXISTS sessions (
            digest TEXT PRIMARY KEY, user TEXT NOT NULL, data TEXT NOT NULL,
            expires REAL NOT NULL)"""
    )
    return db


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
        only=str(record.get("only") or ""),
    )
