"""Where old backups are not cleared away because a repository does not pass its check
(#1128): kept in the store until a later check passes, and told until then.

One entry per place and application: "<location>|<application>", the location empty for
the repository on the keeping host, the application empty for OpsTend's own copy. Its
kind is "damaged" (the check found the repository damaged), "copy" (a copy was read back
and is not what was stored), "unchecked" (locked or not reached: looked at again) or
"outdated" (the keeping host is too old to check)."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from opstend.core.store import Store
from opstend.i18n import tr
from opstend.workloads import locations, outside_damage

META = "backups.thinning-held"


def entries(db: Store) -> dict[str, dict[str, Any]]:
    return dict(json.loads(db.meta(META) or "{}"))


def held(db: Store, location: str, application: str = "") -> bool:
    """Whether something is held back there: the whole repository of a location, or the
    one an application has on its keeping host."""
    found = entries(db)
    if location:
        return any(k.startswith(f"{location}|") for k in found)
    return f"|{application}" in found


async def note(
    write: Callable[[dict[str, Any]], Awaitable[Any]],
    db: Store,
    location: str,
    application: str,
    why: dict[str, str] | None,
) -> None:
    """Keep or drop what a clearing said. A check of a location's repository that passed
    speaks for every application there, except where a copy read back did not pass."""
    before = entries(db)
    after = dict(before)
    key = f"{location}|{application}"
    if why:
        old = after.get(key) or {}
        kind = "damaged" if old.get("kind") == "damaged" else why["kind"]
        since = old.get("since") or datetime.now(UTC).isoformat()
        after[key] = {"kind": kind, "reason": why.get("reason", ""), "since": since}
    else:
        after.pop(key, None)
        if location:
            after = {
                k: v
                for k, v in after.items()
                if not k.startswith(f"{location}|") or v["kind"] == "copy"
            }
    if after != before:
        await write({"op": "meta", "key": META, "value": json.dumps(after, sort_keys=True)})


@dataclass(frozen=True)
class Told:
    """One thing that is held back, in words for a person."""

    location: str  # empty: the repository on the keeping host
    application: str  # empty: speaks for the whole repository of the location
    kind: str
    title: str
    detail: str  # what it means and what to do
    reason: str  # what the check said
    since: datetime

    def shown(self) -> dict[str, str]:
        """As the browser gets it."""
        return {
            "title": self.title,
            "detail": self.detail,
            "reason": self.reason,
            "since": self.since.isoformat(),
        }


def _touched(db: Store, location: str, apps: dict[str, str]) -> list[str]:
    """The applications with a copy at a location that the damage there touches, or may."""
    found = set()
    for record in db.list("backup"):
        copy = (record.get("outside") or {}).get(location)
        if isinstance(copy, dict) and copy.get("damage") in outside_damage.BROKEN:
            found.add(apps.get(str(record.get("workload_id")), ""))
    return sorted(found - {""})


def told(db: Store) -> list[Told]:
    """What is held back, once per repository; a copy that did not pass per application.
    Places and applications that are gone are left out."""
    apps = {d["id"]: str(d.get("name") or d["id"]) for d in db.list("workload")}
    places = {loc.id: locations.shown_name(db, loc) for loc in locations.list_locations(db)}
    kept_there = {loc.id for loc in locations.list_locations(db) if loc.append_only}
    # A replaced location gets nothing new: there is nothing left to remind of.
    places = {k: v for k, v in places.items() if not db.get(locations.SUPERSEDED, k)}
    out: dict[tuple[str, str, str], Told] = {}
    for key, entry in sorted(entries(db).items()):
        location, application = key.split("|", 1)
        kind = str(entry["kind"])
        if location and location not in places:
            continue
        if (not location or kind == "copy") and application not in apps:
            continue
        of = application if (not location or kind == "copy") else ""
        named = {"name": apps.get(application, ""), "place": places.get(location, "")}
        if kind == "outdated":
            title = tr("Backups of {name} are not checked until their machine is updated", **named)
        elif not location:
            title = tr("Old backups of {name} are not cleared away", **named)
        elif kind == "copy":
            title = tr("Old backups of {name} in {place} are not cleared away", **named)
        else:
            title = tr("Old backups in {place} are not cleared away", **named)
        if kind == "outdated":
            detail = tr(
                "The machine that keeps the backups of {name} runs an older version of OpsTend: they are not checked there until it is updated, and nothing old of them is removed by itself. Update it first, above all if its disk fills up. OpsTend deletes nothing there by itself.",
                **named,
            )
        elif kind == "copy":
            detail = tr(
                "A copy of {name} in {place} was read back and is not what was stored. Nothing old of it is removed there, so it takes more and more room. Repair the repository and check that copy again: see “Kept sound” in the documentation of backups.",
                **named,
            )
        elif kind == "unchecked" and location:
            detail = tr(
                "The repository in {place} could not be checked: it is in use or not reached. Nothing old is removed there until a check passes.",
                **named,
            )
        elif kind == "unchecked":
            detail = tr(
                "The repository of {name} on the machine that keeps its backups could not be checked: it is in use or not reached. Nothing old is removed until a check passes.",
                **named,
            )
        elif location in kept_there and kind == "damaged":
            title = tr("The storage {place} is damaged", **named)
            detail = tr(
                "The repository in {place} does not pass the check. Affected there, or not to be told: {names}. Use another storage location: see “Kept sound” in the documentation of backups.",
                names=", ".join(_touched(db, location, apps)) or "-",
                **named,
            )
        elif location and kind == "damaged" and (names := _touched(db, location, apps)):
            detail = tr(
                "The repository in {place} does not pass the check. Affected there, or not to be told: {names}. Nothing old is removed there, so it takes more and more room. Repair it or use another storage location: see “Kept sound” in the documentation of backups.",
                names=", ".join(names),
                **named,
            )
        elif location:
            detail = tr(
                "The repository in {place} does not pass the check. Nothing old is removed there, so it takes more and more room. Repair it or use another storage location: see “Kept sound” in the documentation of backups.",
                **named,
            )
        else:
            detail = tr(
                "The repository of {name} on the machine that keeps its backups does not pass the check. Nothing old is removed by itself, so it takes more and more room. Repair it or start a new one: see “Kept sound” in the documentation of backups.",
                **named,
            )
        found = Told(location, of, kind, title, detail, str(entry.get("reason", "")),
                     datetime.fromisoformat(entry["since"]))  # fmt: skip
        out.setdefault((location, of, kind), found)
    return list(out.values())
