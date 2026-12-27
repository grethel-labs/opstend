"""Finished years of the audit log, moved out to a storage location (#917). Off unless a
person chooses a location.

Every controller has a log and a chain of its own (see `auditlogs`), and each does all of
this for its own: it writes the year into a file, copies it to the location, reads it back
from there, checks it, and only then removes those entries. The leader only says for which
job. No node can make another one remove anything: the node reads in its own state whether
that job was approved, where the files go, and which year is over.

The job's step is safe to run again. Whatever stops it, the entries stay where they were
until the copy was read back.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from opstend.core import audit
from opstend.core.jobs import (
    NOTE,
    PARTLY,
    Context,
    JobError,
    JobState,
    Step,
    StepFailed,
)
from opstend.core.models import Node
from opstend.core.policy import Category
from opstend.core.store import Store
from opstend.disaster import auditlogs
from opstend.i18n import I18nStr, joined, said, tr, trn
from opstend.workloads import locations, outside

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.disaster")

ACTION = "audit.archive"
TARGET = "system/audit-archive"
SETTING = "audit.archive"  # store meta: the id of the location; "" or unset: off
FINISHED = "audit.finished"  # store meta: {node id: the oldest finished year in its log}
KIND = "audit_archive"  # store documents: one for each file that was moved out
FOLDER = "audit-archive"  # as `workloads.offsite.AUDIT_FOLDER`
EVERY = timedelta(hours=24)
YEARS = 30  # at most in one job


class Stopped(RuntimeError):
    """Why nothing (more) is moved out here; for a person to read. `error` is what the
    storage said, a detail for whoever looks closer."""

    def __init__(self, reason: str, error: str = "") -> None:
        super().__init__(reason)
        self.error = error


def chosen(store: Store) -> str:
    return store.meta(SETTING) or ""


def records(store: Store) -> list[dict[str, Any]]:
    """What was moved out, by year and node."""
    return sorted(store.list(KIND), key=lambda r: (r["year"], r["node"], r["first"]))


def _approved(rt: Runtime, job_id: str) -> str:
    """The location an approved, running job of this kind moves to, when it is the one
    the setting names now."""
    job = rt.store.get("job", job_id) or {}
    steps = [s for s in job.get("steps", []) if s.get("action") == ACTION]
    location = str(steps[0]["params"].get("location", "")) if steps else ""
    if job.get("state") != JobState.RUNNING or not job.get("approved_by") or not location:
        raise Stopped(tr("This node knows of no approved job that asks for this."))
    if location != chosen(rt.store):
        raise Stopped(tr("Moving old log entries out was switched off or changed meanwhile."))
    return location


async def _wait_for(rt: Runtime, job_id: str) -> None:
    """This node may hear of the job a moment after the leader."""
    for _ in range(50):
        if (rt.store.get("job", job_id) or {}).get("state") == JobState.RUNNING:
            return
        await asyncio.sleep(0.2)


async def archive_own(rt: Runtime, job_id: str) -> dict[str, Any]:
    """On a controller: move the finished years of its own log out."""
    await _wait_for(rt, job_id)
    me = rt.config.node.id
    files: list[dict[str, Any]] = []
    for _ in range(YEARS):
        location_id = _approved(rt, job_id)
        year = rt.audit.finished_year()
        if year is None:
            break
        loc = locations.get(rt.store, location_id)
        node = rt.store.get("node", me)
        if loc is None:
            raise Stopped(tr("The storage location chosen for the log is gone."))
        if node is None or not outside.may_copy(Node.model_validate(node)):
            raise Stopped(
                tr("This machine does not get the credentials of storage: its log stays on it.")
            )
        files.append(await _move(rt, job_id, loc, year))
    return {"files": files}


async def _move(rt: Runtime, job_id: str, loc: locations.Location, year: int) -> dict[str, Any]:
    me = rt.config.node.id
    rows, early = await asyncio.to_thread(rt.audit.segment, year)
    packed = await asyncio.to_thread(audit.pack_year, rows, me, year)
    name = audit.year_name(me, year, rows[-1][9])
    folder = Path(rt.config.data_dir) / FOLDER
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / name
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        file.write(packed)
    try:
        done = await rt.backend.backup_ops().storage_call(  # type: ignore[attr-defined]
            rt.runner_for(me), loc, "audit", name=name, create=False
        )
    except (outside.Failed, locations.Busy, ConnectionError, OSError) as exc:
        if isinstance(exc, outside.Refused) and exc.kind == "damaged":
            raise Stopped(
                tr(
                    "The copy in {location} does not match the original. The storage could be "
                    "damaged; check it before you rely on other backups there.",
                    location=loc.name,
                ),
                str(exc)[:500],
            ) from exc
        raise Stopped(
            tr(
                "The storage location {location} could not be reached or used from here.",
                location=loc.name,
            ),
            str(exc)[:500],
        ) from exc
    finally:
        path.unlink(missing_ok=True)
    if done.get("sha256") != hashlib.sha256(packed).hexdigest():
        raise Stopped(tr("The storage did not confirm the file: nothing was removed here."))
    record = {
        "id": f"{me}:{year}:{rows[-1][9][:12]}",
        "node": me,
        "year": year,
        "name": name,
        "entries": len(rows),
        "first": rows[0][0],
        "last": rows[-1][0],
        "follows": rows[0][8],
        "ends": rows[-1][9],
        "sha256": done["sha256"],
        "location": loc.id,
        "where": locations.describe(loc),
        "at": datetime.now(UTC).isoformat(),
        "early": early,
    }
    # The setting and the job may have changed while the file travelled.
    _approved(rt, job_id)
    await rt.write({"op": "put", "kind": KIND, "id": record["id"], "data": record})
    detail = {k: record[k] for k in ("year", "name", "sha256", "entries", "ends", "where")}
    try:
        await asyncio.to_thread(rt.audit.trim, rows, "opstend", detail, job_id=job_id)
    except audit.Moved as exc:
        await rt.write({"op": "delete", "kind": KIND, "id": record["id"]})
        raise Stopped(
            tr("The log changed while the file was written: nothing was removed.")
        ) from exc
    return record


async def _ask(rt: Runtime, node_id: str, job_id: str) -> dict[str, Any]:
    """Have another controller do the same for its own log."""
    peers = json.loads(rt.store.meta("peers") or "{}")
    if rt.identity is None or node_id not in peers:
        raise Stopped(tr("This machine cannot be reached."))
    try:
        async with httpx.AsyncClient(
            verify=rt.identity.client_context(node_id), timeout=outside.TIMEOUT
        ) as client:
            answer = await client.post(
                f"{peers[node_id]}/cluster/audit/archive", json={"job": job_id}
            )
        if answer.status_code == 404:
            raise Stopped(tr("It runs an older OpsTend, which cannot do this yet."))
        if answer.status_code != 200:
            refused = answer.json()
            reason = str(refused.get("detail", answer.status_code))[:500]
            if meta := refused.get("i18n"):  # its template: told in the reader's language
                reason = I18nStr(
                    reason, meta["t"], meta.get("p") or {}, meta.get("one"), meta.get("by")
                )
            raise Stopped(reason, str(refused.get("error", ""))[:500])
        return dict(answer.json())
    except (httpx.HTTPError, OSError, ValueError) as exc:
        raise Stopped(tr("This machine cannot be reached.")) from exc


class Archive:
    name = ACTION
    category = "backup"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, chosen(store)]

    def survives_restart(self, params: dict[str, Any]) -> bool:
        return True

    def reason(self, params: dict[str, Any]) -> str:
        """Why the job is there, also when somebody started it by hand."""
        year = self._over()
        if year is None:
            return ""
        return tr("The log holds entries of {year}, which is over", year=str(year))

    def _over(self) -> int | None:
        """The oldest year that is over and still on a controller, as far as known."""
        over = json.loads(self.rt.store.meta(FINISHED) or "{}")
        over[self.rt.config.node.id] = self.rt.audit.finished_year()
        return min((y for y in over.values() if y), default=None)

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        loc = locations.get(self.rt.store, str(params.get("location", "")))
        if loc is None or loc.id != chosen(self.rt.store):
            raise JobError(tr("Moving old log entries out is not set to this storage location."))
        what = tr(
            "Each controller writes the finished years of its audit log into files, copies "
            "them to {location}, reads them back and checks them, and only then removes "
            "those entries from itself. The entries of this year stay.",
            location=loc.name,
        )
        over = self._over()
        if over is None:
            return what
        year = tr("The log holds entries of {year}, which is over.", year=str(over))
        return joined([what, year], " ")

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        rt = self.rt
        me = rt.config.node.id
        files: list[dict[str, Any]] = []
        missing: dict[str, str] = {}
        details: dict[str, str] = {}
        for node_id in [me, *([] if rt.demo else auditlogs.controllers(rt))]:
            name = (rt.store.get("node", node_id) or {}).get("name", node_id)
            try:
                if rt.demo:
                    continue
                if node_id == me:
                    done = await archive_own(rt, ctx.job.id)
                else:
                    done = await _ask(rt, node_id, ctx.job.id)
            except Stopped as exc:
                missing[name] = said(exc)
                if exc.error:
                    details[name] = exc.error
                ctx.log(
                    tr("The log of {name} stays as it is: {reason}", name=name, reason=said(exc))
                )
                continue
            for record in done["files"]:
                files.append(record)
                ctx.log(
                    trn(
                        "Log of {name}, {year}: {count} entry moved out.",
                        "Log of {name}, {year}: {count} entries moved out.",
                        name=name,
                        year=str(record["year"]),
                        count=record["entries"],
                    )
                )
                if record.get("early"):
                    ctx.log(
                        tr(
                            "The log of {name} holds older entries behind newer ones (its "
                            "clock was wrong). They stay for now.",
                            name=name,
                        )
                    )
        kept = joined(
            [tr("{name}: {reason}", name=n, reason=why) for n, why in missing.items()], " "
        )
        if missing and not files:
            raise StepFailed(
                tr(
                    "{missing} Nothing was removed. OpsTend proposes the job again, a day from "
                    "now at the earliest.",
                    missing=kept,
                ),
                {"missing": missing, "details": details},
            )
        await _note(rt, {})
        names = [f["name"] for f in files]
        result: dict[str, Any] = {"files": names, "missing": missing, "details": details}
        if missing:
            result[NOTE] = tr(
                "Not every controller moved its years out. {missing} Nothing was removed there. "
                "OpsTend proposes the job again, a day from now at the earliest.",
                missing=kept,
            )
            result[PARTLY] = {"files": names, "missing": missing}
        return result

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return True  # each file was read back before anything was removed

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        """What was moved out is in the storage and read back: it stays there."""


async def _note(rt: Runtime, found: dict[str, int]) -> None:
    if json.loads(rt.store.meta(FINISHED) or "{}") != found:
        await rt.write({"op": "meta", "key": FINISHED, "value": json.dumps(found)})


async def watch(rt: Runtime) -> None:
    """On the leader: which controllers hold a finished year, when the setting is on."""
    if rt.demo or not chosen(rt.store):
        return
    found: dict[str, int] = {}
    year = rt.audit.finished_year()
    if year:
        found[rt.config.node.id] = year
    for node_id in auditlogs.controllers(rt):
        try:
            answer = await auditlogs.ask(rt, node_id, size_only=True)
            answer.raise_for_status()
            if older := int(answer.json().get("finished_year") or 0):
                found[node_id] = older
        except (httpx.HTTPError, OSError, ValueError):
            continue  # asked again at the next round
    await _note(rt, found)


def wanted(rt: Runtime, now: datetime | None = None) -> list[dict[str, Any]]:
    """A proposal when a controller holds a finished year; after a job (worked or not),
    the next one a day later at the earliest."""
    location = "" if rt.demo else chosen(rt.store)
    loc = locations.get(rt.store, location) if location else None
    finished = json.loads(rt.store.meta(FINISHED) or "{}")
    if loc is None or not finished:
        return []
    now = now or datetime.now(UTC)
    jobs = [j for j in rt.engine.list() if j.target == TARGET]
    if jobs and now - max(j.created_at for j in jobs) < EVERY:
        return []
    return [
        {
            "target": TARGET,
            "category": Category.BACKUP,
            "title": tr("Move old audit log entries to {location}", location=loc.name),
            "reason": tr(
                "The log holds entries of {year}, which is over", year=str(min(finished.values()))
            ),
            "rule": tr("Settings, Automation, “Backups” decides whether this waits for you"),
            "steps": [Step(action=ACTION, params={"location": location})],
            "key": TARGET,
        }
    ]


def overview(rt: Runtime) -> dict[str, Any]:
    """What was moved out and where it is: for the log's page and the settings."""
    known = {loc.id for loc in locations.list_locations(rt.store)}
    names = {d["id"]: d.get("name", d["id"]) for d in rt.store.list("node")}
    return {
        "files": [
            {
                **{k: r[k] for k in ("node", "year", "name", "entries", "where", "at", "early")},
                "node_name": names.get(r["node"], r["node"]),
                "known": r["location"] in known,
            }
            for r in records(rt.store)
        ]
    }


def notice(store: Store) -> list[dict[str, Any]]:
    """A storage location was removed which still holds files of the log."""
    known = {loc.id for loc in locations.list_locations(store)}
    lost: dict[str, set[int]] = {}
    for r in records(store):
        if r["location"] not in known:
            lost.setdefault(r["where"], set()).add(r["year"])
    return [
        {
            "id": f"audit-files-left:{where}",
            "target": "cluster",
            "workload": None,
            "severity": "medium",
            "title": tr("Audit log files are in a storage OpsTend no longer knows"),
            "detail": tr(
                "Files of the years {years} are still in {where}. OpsTend removed nothing "
                "there; keep its address and repository password to read them.",
                years=", ".join(str(y) for y in sorted(years)),
                where=where,
            ),
        }
        for where, years in sorted(lost.items())
    ]
