"""Proving again who you are, before something that is hard to undo.

A local account types its password. Someone signed in at an identity provider has no
password here; for them a sign-in of the last ten minutes counts instead.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import HTTPException

from opstend.api.auth import Session, Sessions, check_password
from opstend.i18n import tr

FRESH_SECONDS = 600


def confirm(rt: Any, sessions: Sessions, s: Session, password: str) -> None:
    if rt.demo:
        return
    if not sessions.allow_login(f"account:{s.user}"):
        raise HTTPException(429, tr("Too many attempts. Wait five minutes."))
    stored = rt.store.get("user", s.user)
    if stored is not None and stored.get("source") == "oidc":
        if time.time() - s.signed_in_at <= FRESH_SECONDS:
            return
        raise HTTPException(
            403,
            tr(
                "To confirm this, sign out and sign in again with your identity provider; "
                "your sign-in is older than ten minutes."
            ),
        )
    if not stored or not check_password(password, stored.get("password", "")):
        raise HTTPException(403, tr("Wrong password"))
