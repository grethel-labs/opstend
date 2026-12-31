"""Backups outside the fleet in the web app."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import Field

from opstend.api.auth import Session, Sessions
from opstend.api.confirm import confirm as confirm_identity
from opstend.api.storage import forget, lock, machinery, operations
from opstend.api.users import Confirmed
from opstend.core.jobs import Job, Step
from opstend.core.models import Model, NodeState
from opstend.disaster.copies import outside_copies
from opstend.i18n import tr
from opstend.workloads import locations, outside
from opstend.workloads.backups import (
    DIRECTORY_DATA,
    DIRECTORY_FULL,
    KIND,
    data_volumes,
    good_record,
)
from opstend.workloads.models import Environment, Workload

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class SetUp(Confirmed):
    settings: outside.Settings
    # Left empty, the stored value stays; an empty password for a new repository makes one.
    password: str = Field(default="", max_length=200)
    access_key: str = Field(default="", max_length=200)
    secret_key: str = Field(default="", max_length=200)
    ssh_key: str = Field(default="", max_length=8000)


class Verify(Model):
    workload: str = Field(max_length=41)
    # Read all of the repository's data back, not a part of it.
    thorough: bool = False
    snapshot: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    location: str | None = Field(default=None, max_length=80)


class Fetch(Model):
    workload: str = Field(max_length=41)
    snapshot: str = Field(pattern="^[0-9a-f]{64}$")  # the whole name, as listed
    node: str | None = Field(default=None, max_length=80)
    # The storage location to bring it from; without one, the first backup target.
    location: str | None = Field(default=None, max_length=80)


def routes(
    app: FastAPI,
    rt: Runtime,
    sessions: Sessions,
    admin: Callable[..., Any],
    operator: Callable[..., Any],
    interactive: Callable[..., Any],
) -> None:
    def confirm(s: Session, password: str) -> None:
        confirm_identity(rt, sessions, s, password)

    def overview() -> dict[str, Any]:
        stored = outside.settings(rt.store)
        apps = [
            Workload.model_validate(d)
            for d in rt.store.list("workload")
            if d.get("environment") == Environment.PRODUCTION and d.get("state") != "removed"
        ]
        with_data = [w for w in apps if data_volumes(w)]
        newest: dict[str, dict[str, Any]] = {}
        for d in sorted(rt.store.list(KIND), key=lambda d: d["created_at"]):
            if good_record(d):
                newest[d["workload_id"]] = d
        # The first backup target, which the single storage became (`locations.migration`).
        first = locations.chosen(rt.store, None)
        rows = []
        for w in with_data:
            last = newest.get(w.id) or {}
            if first is not None:
                copy = locations.copy_state(last, first)
            else:
                copy = outside.copy_of(last, stored["target"]) if stored else {}
            rows.append(
                {
                    "workload": w.id,
                    "name": w.name,
                    "backup": last.get("created_at"),
                    "outside": copy.get("state"),
                    "at": copy.get("at"),
                    "error": copy.get("error", ""),
                    "verified": (copy.get("verified") or {}).get("at"),
                    "verify_failed": copy.get("verify_failed"),
                    "damage": copy.get("damage"),
                }
            )
        shown = None
        if first is not None:
            keep = next(
                t.keep for t in locations.rules(rt.store).backup_targets if t.location == first.id
            )
            shown = {
                "target": {**first.target, "kind": first.kind},
                "where": locations.describe(first),
                "keep": keep.model_dump(),
                "set_at": first.created_at.isoformat(),
            }
        elif stored:
            shown = {
                "target": stored["target"],
                "where": outside.describe(stored["target"]),
                "keep": stored["keep"],
                "set_at": stored["set_at"],
            }
        state_copy = outside_copies(rt.store).get(first.id, {}) if first else {}
        return {
            "configured": shown,
            "applications": rows,
            # OpsTend's own state, which goes along with the applications' backups.
            "state": {
                "state": state_copy.get("state"),
                "at": state_copy.get("at"),
                "error": state_copy.get("error", ""),
                "verified": (state_copy.get("verified") or {}).get("at"),
                "verify_failed": state_copy.get("verify_failed"),
                "damage": state_copy.get("damage"),
            }
            if state_copy
            else None,
        }

    @app.get("/api/offsite", tags=["Backups outside the fleet"])
    async def state(_: Session = Depends(admin)) -> dict[str, Any]:
        """Where backups are copied to, and whether each application's newest one is there."""
        return overview()

    @app.put("/api/offsite", tags=["Backups outside the fleet"])
    async def set_up(
        body: SetUp, request: Request, s: Session = Depends(interactive)
    ) -> dict[str, Any]:
        """Try the storage and remember it as the first backup target. A storage of
        another kind than that target becomes a new location in front of it; the old one
        stays until someone removes it. For a new repository the answer holds the
        password OpsTend made, **once**: keep it with the recovery code.
        """
        confirm(s, body.your_password)
        if rt.demo:
            raise HTTPException(409, tr("The demo does not connect to any storage."))
        given = {name: getattr(body, name) for name in outside.SECRETS}
        ops, nodes = machinery(rt)
        try:
            async with lock(rt):
                answer = await outside.configure(
                    body.settings,
                    given,
                    store=rt.store,
                    vault=rt.vault,
                    write=rt.write,
                    ops=ops,
                    nodes=nodes,
                )
        except locations.Invalid as exc:
            raise HTTPException(422, str(exc)) from exc
        except (RuntimeError, ValueError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc
        rt.audit.record(
            s.user,
            "offsite.set",
            "cluster",
            detail={"where": outside.describe(body.settings.target.model_dump())},
        )
        return answer

    @app.delete("/api/offsite", tags=["Backups outside the fleet"])
    async def turn_off(body: Confirmed, s: Session = Depends(interactive)) -> dict[str, Any]:
        """Stop copying backups to the first backup target. That location is removed
        with its secrets, except those another location still uses; what is stored there
        stays there. Needs `your_password`, as `DELETE /api/storage/locations/{id}` does.
        """
        confirm(s, body.your_password)
        async with lock(rt):
            first = locations.chosen(rt.store, None)
            if first is not None:
                rest = [
                    t for t in locations.rules(rt.store).backup_targets if t.location != first.id
                ]
                await locations.write_rules(rt.write, rest)
                await forget(rt, first)
                rt.audit.record(s.user, "offsite.off", "cluster")
            stored = outside.settings(rt.store)
            if stored:
                kept = rt.store.meta(locations.SHARED)  # other locations may still use it
                left = locations.list_locations(rt.store)
                used = {sid for loc in left for sid in loc.secrets.values()}
                for sid in stored.get("secrets", {}).values():
                    if sid in used or (sid == kept and left):
                        continue
                    await rt.write({"op": "delete", "kind": "secret", "id": sid})
                    if sid == kept:  # nothing may point at a secret that is gone
                        await rt.write({"op": "meta", "key": locations.SHARED, "value": ""})
                await rt.write({"op": "meta", "key": outside.META, "value": ""})
                if first is None:
                    rt.audit.record(s.user, "offsite.off", "cluster")
        return overview()

    @app.get("/api/offsite/copies", tags=["Backups outside the fleet"])
    async def copies(
        location: str | None = None, _: Session = Depends(admin)
    ) -> list[dict[str, Any]]:
        """Every copy in a storage location, newest first, asked there right now. With
        `location` (an id from `/api/storage`) that location; without, the first backup
        target. An unknown location answers 404.
        """
        first = locations.chosen(rt.store, location)
        if location and first is None:
            raise HTTPException(404, tr("This storage location no longer exists."))
        stored = outside.settings(rt.store)
        if (first is None and stored is None) or rt.demo:
            return []
        try:
            runner = rt.runner_for(rt.config.node.id)
            if first is not None:
                found = await operations(rt).storage_call(runner, first, "list")
            elif stored is not None:
                body = outside.request("list", stored["target"], outside.reveal(rt.vault, stored))
                found = await outside.call(runner, body)
            else:
                return []
        except (RuntimeError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc
        names = {d["id"]: d.get("name", d["id"]) for d in rt.store.list("workload")}
        names |= dict.fromkeys((DIRECTORY_DATA, DIRECTORY_FULL), tr("the Directory"))
        known = {d["id"] for d in rt.store.list(KIND)}
        return sorted(
            (
                {**c, "name": names.get(c["workload"]), "listed": c["backup"] in known}
                for c in found.get("copies", [])
            ),
            key=lambda c: c["time"],
            reverse=True,
        )

    @app.post("/api/offsite/verify", tags=["Backups outside the fleet"])
    async def verify(body: Verify, s: Session = Depends(operator)) -> Any:
        """Read the newest copy of an application outside the fleet back and check it
        (and OpsTend's own copy there): what passes is marked verified and kept when
        old copies are thinned out. Returns the job to approve.
        """
        loc = locations.chosen(rt.store, body.location)
        if loc is None:
            code = 404 if body.location else 409
            message = (
                tr("This storage location no longer exists.")
                if body.location
                else tr("No storage outside the fleet is set up.")
            )
            raise HTTPException(code, message)
        w = rt.store.get("workload", body.workload)
        if body.workload in (DIRECTORY_DATA, DIRECTORY_FULL):
            w = {"name": tr("the Directory")}
        newest = [
            d
            for d in sorted(rt.store.list(KIND), key=lambda d: d["created_at"])
            if d.get("workload_id") == body.workload
            and (good_record(d) or (d.get("state") == "complete" and body.snapshot is not None))
            and (saved := locations.copy_state(d, loc)).get("state") == "copied"
            and (body.snapshot is None or saved.get("snapshot") == body.snapshot)
        ]
        if w is None or not newest:
            raise HTTPException(404, tr("This application has no copy outside the fleet yet."))
        job = await rt.engine.preview(
            Job(
                title=tr(
                    "Check the copy of {name} outside the fleet", name=w.get("name", body.workload)
                ),
                category="backup",
                target=f"workload/{body.workload}",
                requested_by=s.user,
                steps=[
                    Step(
                        action="workload.offsite_verify",
                        params={
                            "workload": body.workload,
                            "backup": newest[-1]["id"],
                            "thorough": body.thorough,
                            "location": loc.id,
                        },
                    )
                ],
            )
        )
        return job.model_dump(mode="json")

    @app.post("/api/offsite/fetch", tags=["Backups outside the fleet"])
    async def fetch(body: Fetch, s: Session = Depends(operator)) -> Any:
        """Bring a copy back to one of your machines, so it can be restored. Returns the
        job to approve. `location` names the storage location it is brought from (the
        first backup target without it); an unknown one answers 404.
        """
        if body.location and locations.get(rt.store, body.location) is None:
            raise HTTPException(404, tr("This storage location no longer exists."))
        w = rt.store.get("workload", body.workload)
        if body.workload in (DIRECTORY_DATA, DIRECTORY_FULL):
            # The Directory's backups have no application; its own VM is never where
            # they are kept.
            w = {"name": tr("the Directory")}
        if w is None:
            raise HTTPException(
                404,
                tr("Install the application again first; the copy then restores into it."),
            )
        usable = [
            n
            for n in rt.fleet().nodes()
            if n.state == NodeState.HEALTHY
            and n.host_id
            and outside.may_copy(n)
            and n.labels.get("role") != "directory"
        ]
        wanted = body.node or next(
            (n.id for n in usable if n.host_id == w.get("host_id")),
            usable[0].id if usable else "",
        )
        if wanted not in {n.id for n in usable}:
            raise HTTPException(409, tr("Choose one of your own machines to bring the copy to."))
        job = await rt.engine.preview(
            Job(
                title=tr("Bring a backup of {name} back", name=w.get("name", body.workload)),
                category="deploy",
                target=f"workload/{body.workload}",
                requested_by=s.user,
                steps=[
                    Step(
                        action="workload.offsite_fetch",
                        params={
                            "workload": body.workload,
                            "snapshot": body.snapshot,
                            "node": wanted,
                            **({"location": body.location} if body.location else {}),
                        },
                    )
                ],
            )
        )
        return job.model_dump(mode="json")
