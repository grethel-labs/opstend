"""A damaged storage outside the fleet is left as it is and a new folder there takes the
copies (#1128). Nothing is rewritten and nothing of the old one is removed: it stays for
reading only, until a person forgets it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from opstend.core.store import Store
from opstend.disaster import audit_archive
from opstend.disaster import copies as state_copies
from opstend.i18n import joined, said, tr
from opstend.secrets import Vault
from opstend.workloads import locations, outside_damage, thinning

# {"id": the old location, "at": the day, "by": the new location}
KIND = locations.SUPERSEDED
_DAY = re.compile(r"(^|/)\d{4}-\d{2}-\d{2}(-\d+)?$")
_NAMED_DAY = re.compile(r" \(\d{4}-\d{2}-\d{2}\)$")


class Refused(RuntimeError):
    """Why no new folder is started."""


def get(store: Store, location_id: str) -> dict[str, Any] | None:
    return store.get(KIND, location_id)


def damaged(store: Store, location_id: str) -> bool:
    """Whether anything was found damaged at a location."""
    held = [(d.get("outside") or {}).get(location_id) for d in store.list("backup")]
    held.append(state_copies.outside_copies(store).get(location_id))
    if any(
        isinstance(c, dict) and (c.get("damage") or (c.get("verify_failed") or {}).get("damaged"))
        for c in held
    ):
        return True
    return str(thinning.entries(store).get(f"{location_id}|", {}).get("kind")) == "damaged"


def refused(store: Store, loc: locations.Location) -> str | None:
    """Why no new folder can take the place of a location, or None."""
    if get(store, loc.id):
        return tr("This storage is already replaced and for reading only.")
    if all(t.location != loc.id for t in locations.rules(store).backup_targets):
        return tr("This storage is not a backup target, so there is nothing to replace.")
    if not damaged(store, loc.id):
        return tr("Nothing damaged was found in this storage.")
    if loc.kind == "internxt":
        return tr(
            "Internxt keeps one sign-in for one storage location, so no second folder can be "
            "added beside it. Add a new storage location yourself and put it in place of this "
            "one in the backup targets."
        )
    return None


def folder(
    loc: locations.Location, now: datetime, taken: Iterable[dict[str, Any]], made: bool = False
) -> dict[str, Any]:
    """The settings of the new folder: inside the old one, where the account can write for
    certain, and named after the day alone. A second time (`made`: the location's folder is
    itself one OpsTend started) it lies beside the first."""
    key = "prefix" if loc.kind == "s3" else "path"
    held = str(loc.target.get(key) or "")
    base = _DAY.sub("", held.rstrip("/")) if made else held.rstrip("/")
    root = "/" if held.startswith("/") else ""
    day = now.date().isoformat()
    used = list(taken)
    number = 1
    while True:
        name = day if number == 1 else f"{day}-{number}"
        found = {**loc.target, key: f"{base}/{name}" if base else f"{root}{name}"}
        if found != loc.target and found not in used:
            return found
        number += 1


def _started(store: Store, location_id: str) -> bool:
    return any(d.get("by") == location_id for d in store.list(KIND))


def named(name: str, now: datetime) -> str:
    """The new location's name: the old one's with the day, so that both can be told apart."""
    day = f" ({now.date().isoformat()})"
    return _NAMED_DAY.sub("", name)[: 80 - len(day)] + day


def to_copy(store: Store, location_id: str) -> int:
    """About how much goes to the new folder: the newest complete backup of each
    application that has a copy asked at the old one."""
    asked = set()
    for doc in store.list("workload"):
        outside = (doc.get("backup") or {}).get("outside", "all")
        if outside == "all" or (outside != "none" and location_id in outside):
            asked.add(doc["id"])
    newest: dict[str, tuple[str, int]] = {}
    for record in store.list("backup"):
        app = str(record.get("workload_id"))
        if app in asked and record.get("state") == "complete" and not record.get("partial"):
            size = sum(int(v.get("bytes") or 0) for v in record.get("volumes") or ())
            found = (str(record.get("created_at")), size)
            newest[app] = max(newest.get(app, ("", 0)), found)
    return sum(size for _at, size in newest.values())


def only_there(store: Store, location_id: str) -> list[str]:
    """The applications, by name, with a whole copy at a location and nowhere else outside
    the fleet: what forgetting that location would lose sight of."""
    found = set()
    for record in store.list("backup"):
        copies = record.get("outside") or {}
        here = copies.get(location_id)
        if isinstance(here, dict) and outside_damage.whole(here):
            others = (c for k, c in copies.items() if k != location_id and isinstance(c, dict))
            if not any(outside_damage.whole(c) for c in others):
                app = str(record.get("workload_id"))
                found.add(str((store.get("workload", app) or {}).get("name") or app))
    return sorted(found)


def within(store: Store, loc: locations.Location) -> list[str]:
    """The folders of other locations that lie inside a location's folder, as they are
    called there: deleting that folder at the provider would delete them too."""
    key = "prefix" if loc.kind == "s3" else "path"
    held = str(loc.target.get(key) or "").strip("/")
    base = f"{held}/" if held else ""
    server = {k: v for k, v in loc.target.items() if k != key}
    found = set()
    for other in locations.list_locations(store):
        path = str(other.target.get(key) or "").strip("/")
        same = (
            other.kind == loc.kind and {k: v for k, v in other.target.items() if k != key} == server
        )
        if other.id != loc.id and same and path.startswith(base) and path != held:
            found.add(path[len(base) :])
    return sorted(found)


def shown(store: Store, loc: locations.Location) -> dict[str, Any]:
    """What the page says of a location about starting anew: since when it is replaced,
    whether a new folder can be offered (and if not, why), and what lies only there."""
    held = get(store, loc.id)
    offered = None
    if not held and damaged(store, loc.id):
        offered = {"refused": refused(store, loc)}
    return {
        "replaced_on": held["at"] if held else None,
        "start_new": offered,
        "only_there": only_there(store, loc.id) if held else [],
        "inside": within(store, loc) if held else [],
        "only_there_years": sorted(
            {r["year"] for r in audit_archive.records(store) if held and r["location"] == loc.id}
        ),
    }


async def _forget(store: Store, write: Any, ident: str) -> None:
    loc = locations.get(store, ident)
    for sid in loc.secrets.values() if loc else ():
        await write({"op": "delete", "kind": "secret", "id": sid})
    await write({"op": "delete", "kind": locations.KIND, "id": ident})


async def switch(store: Store, write: Any, old: str, new: str, now: datetime) -> None:
    """Put the new location where the old one stood: in the backup targets, in what each
    application asks for, and as the place for finished years of the log."""
    targets = locations.rules(store).backup_targets
    for target in targets:
        if target.location == old:
            target.location = new
    await locations.write_rules(write, targets)
    for ident in [str(d["id"]) for d in store.list("workload")]:
        while True:
            version = store.version("workload", ident)
            doc = store.get("workload", ident)
            outside = ((doc or {}).get("backup") or {}).get("outside")
            if not doc or not isinstance(outside, list) or old not in outside:
                break
            backup = {**doc["backup"], "outside": [new if x == old else x for x in outside]}
            command = {"op": "put", "kind": "workload", "id": ident}
            if await write(
                command | {"data": {**doc, "backup": backup}, "expect_version": version}
            ):
                break
    if audit_archive.chosen(store) == old:
        await write({"op": "meta", "key": audit_archive.SETTING, "value": new})
    data = {"id": old, "at": now.date().isoformat(), "by": new}
    await write({"op": "put", "kind": KIND, "id": old, "data": data})


async def start_new(
    *,
    store: Store,
    vault: Vault,
    write: Any,
    ops: Any,
    nodes: dict[str, Any],
    location_id: str,
    now: datetime,
) -> dict[str, Any]:
    """Make a new folder with the settings and the way in of a damaged location, test it,
    and put it in that one's place. The answer is the new location's id."""
    old = locations.get(store, location_id)
    if old is None:
        raise Refused(tr("This storage location no longer exists."))
    if why := refused(store, old):
        raise Refused(why)
    taken = [x.target for x in locations.list_locations(store) if x.kind == old.kind]
    again = tr(
        "Nothing was changed. Add a storage location with another folder yourself and put it "
        "in place of this one in the backup targets."
    )
    try:
        answer = await locations.save(
            store=store,
            vault=vault,
            write=write,
            ops=ops,
            nodes=nodes,
            location_id=None,
            name=named(old.name, now),
            kind=old.kind,
            target=folder(old, now, taken, made=_started(store, old.id)),
            append_only=old.append_only,
            given={name: vault.reveal(sid) for name, sid in old.secrets.items()},
        )
    except (ValueError, RuntimeError) as exc:
        reason = tr("The new folder could not be used: {reason}", reason=said(exc))
        raise Refused(joined([reason, again], " ")) from exc
    if answer["copies"]:
        await _forget(store, write, str(answer["id"]))
        raise Refused(joined([tr("The new folder holds copies already."), again], " "))
    await switch(store, write, old.id, str(answer["id"]), now)
    return {"id": answer["id"]}
