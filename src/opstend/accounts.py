"""The one local emergency account: the way back in when everything else fails.

OpsTend keeps exactly one account on itself that can always sign in: a local
administrator with `emergency: true` on its user document. It works with an identity
provider down, on a node cut off from the cluster and after a disaster restore. More
local accounts stay possible; this one only has extra protection: it cannot be removed
or demoted by mistake, and `opstend emergency-reset` gives it a new password when it is
lost.

The flag is plain data on the account. A node of an older release ignores it (it reads
the keys it knows and writes the others back unchanged), so a rolling update is safe.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from opstend.core.store import Store
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.accounts")

FLAG = "emergency"


def is_local_admin(user: dict[str, Any]) -> bool:
    """An administrator whose password is kept here (not one from an identity provider)."""
    return user.get("role") == "admin" and user.get("source", "local") != "oidc"


def is_emergency(user: dict[str, Any]) -> bool:
    """Marked as the emergency account, and able to be one."""
    return bool(user.get(FLAG)) and is_local_admin(user)


def _age(user: dict[str, Any]) -> tuple[str, str]:
    # The first administrator of a fresh installation has no creation time: it is the oldest.
    return str(user.get("created_at") or ""), str(user.get("id", ""))


def marked(users: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The accounts that are the emergency account, oldest first (one, as a rule)."""
    return sorted((u for u in users if is_emergency(u)), key=_age)


def emergency(store: Store) -> dict[str, Any] | None:
    """The emergency account, or None while nobody holds the mark."""
    found = marked(store.list("user"))
    return found[0] if found else None


def candidate(users: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Who should hold the mark when nobody does: the oldest local administrator."""
    return min((u for u in users if is_local_admin(u)), key=_age, default=None)


def problems(users: list[dict[str, Any]]) -> list[tuple[str, bool]]:
    """What has to change so that exactly one account holds the mark: (id, mark)."""
    holders = marked(users)
    wanted = holders[0] if holders else candidate(users)
    changes = []
    for user in sorted(users, key=_age):
        has = bool(user.get(FLAG))
        should = wanted is not None and user["id"] == wanted["id"]
        if has != should:
            changes.append((user["id"], should))
    return changes


async def ensure(rt: Runtime, settle: float = 0.0) -> int:
    """Make exactly one local administrator the emergency account. Returns the changes.

    This marks the oldest local administrator in an installation that has none yet (an
    installation from before the mark existed, or one whose account an older node
    removed). It waits `settle` seconds and looks again before writing, so that a change
    that is under way (an account handed over to another) is not undone.
    """
    if not problems(rt.store.list("user")):
        return 0
    if settle:
        await asyncio.sleep(settle)
    changes = problems(rt.store.list("user"))
    for user_id, mark in changes:
        user = rt.store.get("user", user_id)
        if user is None:
            continue
        if mark:
            user[FLAG] = True
        else:
            user.pop(FLAG, None)
        await rt.write({"op": "put", "kind": "user", "id": user_id, "data": user})
        if mark:
            rt.audit.record("opstend", "account.emergency", f"user/{user_id}")
            log.info("account %s is now the emergency account", user_id)
    return len(changes)


# No 0/o, 1/l/i: a password read from a terminal is typed on another device.
SAFE_LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"


def new_password() -> str:
    """A random password for `opstend emergency-reset`: four groups of five, about 99 bits."""
    return "-".join("".join(secrets.choice(SAFE_LETTERS) for _ in range(5)) for _ in range(4))
