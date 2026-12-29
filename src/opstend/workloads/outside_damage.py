"""What is known of each copy outside the fleet when the repository holding it is damaged
(#1128). A copy is "affected" (it holds data found bad), "untouched" by the damage found
(its data was not read back), "read" (all of it read back although the storage is damaged)
or "unknown" (what the damage touches cannot be told)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

# What a node names when it can check a repository without clearing anything from it.
FEATURE = "offsite.sound"
BROKEN = ("affected", "unknown")


def mark(copy: dict[str, Any], held: dict[str, Any] | None) -> dict[str, Any]:
    """A copy after the check of its repository said `held` (None: it passed). What was
    once found affected stays so until the copy itself is read back and passes; a check
    that could not be made says nothing."""
    if held and held.get("kind") != "damaged":
        return copy
    out = {k: v for k, v in copy.items() if k != "damage"}
    if copy.get("damage") == "affected":
        out["damage"] = "affected"
    elif held:
        affected = held.get("affected")
        if copy.get("damage") == "read" and copy.get("snapshot") not in (affected or []):
            out["damage"] = "read"
        elif affected is None:
            out["damage"] = "unknown"
        else:
            out["damage"] = "affected" if copy.get("snapshot") in affected else "untouched"
    return out


def whole(copy: dict[str, Any]) -> bool:
    """Whether nothing is known that speaks against restoring from a copy."""
    if copy.get("state") != "copied" or copy.get("damage") in BROKEN:
        return False
    # "untouched" says more than a check that stopped at the damage before this copy.
    failed = (copy.get("verify_failed") or {}).get("damaged")
    return not failed or copy.get("damage") in ("untouched", "read")


def lacking(records: Iterable[dict[str, Any]], places: set[str] | None = None) -> list[str]:
    """The applications, by id, that have copies outside and not one of them whole."""
    found: dict[str, bool] = {}
    for record in records:
        for place, copy in (record.get("outside") or {}).items():
            if (places is not None and place not in places) or not isinstance(copy, dict):
                continue
            if copy.get("state") == "copied":
                application = str(record.get("workload_id"))
                found[application] = found.get(application, False) or whole(copy)
    return sorted(application for application, sound in found.items() if not sound)


def shown(outside: dict[str, Any] | None) -> dict[str, Any] | None:
    """The copies of a backup as the browser gets them: without the tree of each, a hash
    over its file names, sizes and times that stays in OpsTend's record."""
    if not outside:
        return outside
    return {
        place: {k: v for k, v in copy.items() if k != "tree"} if isinstance(copy, dict) else copy
        for place, copy in outside.items()
    }
