"""Repositories a keeping host set aside because their check found them damaged (#1128),
as the leading node keeps them: one list per application and node, the node being the
source of truth. Also which keeping hosts are too old to check at all."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from opstend.core.store import Store
from opstend.i18n import tr, trn

# A node that says this checks its repository after every backup, sets a damaged one
# aside and removes nothing from one that does not pass.
FEATURE = "backup-store.checked"
# A node that says this can be told that a person checked its disk.
ALLOWS = "backup-store.disk-checked"
# "<application>|<node>" of backups whose keeping host refused to start a fresh repository
# because the last damage was so recent.
SUSPECT = "backups.disk-suspect"
META = "backups.set-aside"  # "<application>|<node>" -> [{"name", "bytes", "backups"}]


def outdated(db: Store, node: str) -> bool:
    """Whether a node is too old to check what it keeps. Every version that says what it
    can says something, so a node without any word is not judged."""
    said = (db.get("node", node) or {}).get("features") or []
    return bool(said) and FEATURE not in said


def entries(db: Store) -> dict[str, list[dict[str, Any]]]:
    return dict(json.loads(db.meta(META) or "{}"))


def entry(db: Store, application: str, node: str, name: str) -> dict[str, Any] | None:
    listed = entries(db).get(f"{application}|{node}") or []
    return next((e for e in listed if e["name"] == name), None)


async def note(
    write: Callable[[dict[str, Any]], Awaitable[Any]],
    db: Store,
    application: str,
    node: str,
    found: list[dict[str, Any]],
    *,
    complete: bool,
) -> list[dict[str, Any]]:
    """Keep what a node says is set aside there; with `complete`, that is all of it.
    Returns what was not known before."""
    before = entries(db)
    key = f"{application}|{node}"
    known = {e["name"]: e for e in before.get(key) or []}
    said = {str(e["name"]): e for e in found}
    merged = said if complete else {**known, **said}
    after = {k: v for k, v in before.items() if k != key}
    if merged:
        after[key] = [merged[name] for name in sorted(merged)]
    if after != before:
        await write({"op": "meta", "key": META, "value": json.dumps(after, sort_keys=True)})
    return [e for name, e in said.items() if name not in known]


async def forget(
    write: Callable[[dict[str, Any]], Awaitable[Any]],
    db: Store,
    application: str,
    node: str = "",
    name: str = "",
) -> None:
    """Drop one entry, or with neither node nor name all of an application, with what
    is doubted about the disks that kept it."""
    if not node and not name:
        for key in json.loads(db.meta(SUSPECT) or "[]"):
            app, at = key.split("|", 1)
            if app == application:
                await suspect(write, db, app, at, still=False)
    before = entries(db)
    after = {}
    for key, listed in before.items():
        app, at = key.split("|", 1)
        if app == application and node in ("", at):
            listed = [e for e in listed if name and e["name"] != name]
        if listed:
            after[key] = listed
    if after != before:
        await write({"op": "meta", "key": META, "value": json.dumps(after, sort_keys=True)})


def size(count: int) -> str:
    for unit, factor in (("GB", 10**9), ("MB", 10**6)):
        if count >= factor:
            return f"{count / factor:.1f} {unit}"
    return f"{max(1, round(count / 1000))} kB"


@dataclass(frozen=True)
class Told:
    """One repository set aside, in words for a person."""

    application: str
    node: str
    name: str
    title: str
    detail: str

    def shown(self) -> dict[str, str]:
        """As the browser gets it."""
        return {"node": self.node, "name": self.name, "title": self.title, "detail": self.detail}


def told(db: Store) -> list[Told]:
    """What is set aside, of applications and on machines that are still there."""
    apps = {d["id"]: str(d.get("name") or d["id"]) for d in db.list("workload")}
    nodes = {d["id"]: str(d.get("name") or d["id"]) for d in db.list("node")}
    out = []
    for key, listed in sorted(entries(db).items()):
        application, node = key.split("|", 1)
        if application not in apps or node not in nodes:
            continue
        for found in listed:
            stamp = found["name"].rsplit("-", 1)[-1]
            named = {
                "name": apps[application],
                "machine": nodes[node],
                "when": datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC),
                "size": size(int(found.get("bytes") or 0)),
            }
            only = len(found.get("backups") or [])
            title = tr("The backups of {name} on {machine} were damaged", **named)
            kept_only = trn(
                "{count} backup is only there.", "{count} backups are only there.", count=only
            )
            detail = tr(
                "On {when:%Y-%m-%d} the check found their repository damaged. A fresh one holds the newest backup; the damaged one is kept as it is and takes {size} on {machine}. Older backups are still read from it. {only} Check the disk of that machine, and delete the damaged backups once you do not need them.",
                only=kept_only,
                **named,
            )
            out.append(Told(application, node, str(found["name"]), title, detail))
    return out


def suspected(db: Store, application: str, node: str) -> bool:
    return f"{application}|{node}" in json.loads(db.meta(SUSPECT) or "[]")


async def suspect(
    write: Callable[[dict[str, Any]], Awaitable[Any]],
    db: Store,
    application: str,
    node: str,
    *,
    still: bool = True,
) -> None:
    """Keep in mind that the disk of a keeping host is doubted, or with `still` False that
    it no longer is."""
    before = set(json.loads(db.meta(SUSPECT) or "[]"))
    key = f"{application}|{node}"
    after = before | {key} if still else before - {key}
    if after != before:
        await write({"op": "meta", "key": SUSPECT, "value": json.dumps(sorted(after))})


def suspects(db: Store) -> list[Told]:
    """Where a person can say the disk was checked, in words."""
    apps = {d["id"]: str(d.get("name") or d["id"]) for d in db.list("workload")}
    nodes = {d["id"]: str(d.get("name") or d["id"]) for d in db.list("node")}
    out = []
    for key in json.loads(db.meta(SUSPECT) or "[]"):
        application, node = key.split("|", 1)
        if application not in apps or node not in nodes:
            continue
        named = {"name": apps[application], "machine": nodes[node]}
        title = tr("{name} is not backed up on {machine} until its disk is checked", **named)
        detail = tr(
            "The repository of its backups was damaged twice within 30 days, so the disk "
            "of {machine} is probably failing and OpsTend does not start another one by "
            "itself. If you checked or repaired the disk, its cable or its memory, say so: "
            "a fresh repository is then started and the damaged one is kept.",
            **named,
        )
        out.append(Told(application, node, "", title, detail))
    return out
