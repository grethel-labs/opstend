"""Backups outside the fleet in the web app."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import Field

from opstend.api.auth import Session, Sessions
from opstend.api.confirm import confirm as confirm_identity
from opstend.api.users import Confirmed
from opstend.core.jobs import Job, Step
from opstend.core.models import Model, NodeState
from opstend.disaster.copies import OUTSIDE as STATE_OUTSIDE
from opstend.i18n import tr
from opstend.workloads import outside
from opstend.workloads.backups import KIND, data_volumes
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


class Fetch(Model):
    workload: str = Field(max_length=41)
    snapshot: str = Field(pattern="^[0-9a-f]{64}$")  # the whole name, as listed
    node: str | None = Field(default=None, max_length=80)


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
            if d.get("state") == "complete":
                newest[d["workload_id"]] = d
        rows = []
        for w in with_data:
            last = newest.get(w.id) or {}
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
                }
            )
        shown = None
        if stored:
            shown = {
                "target": stored["target"],
                "where": outside.describe(stored["target"]),
                "keep": stored["keep"],
                "set_at": stored["set_at"],
            }
        state_copy = json.loads(rt.store.meta(STATE_OUTSIDE) or "{}")
        if stored and state_copy.get("to") != outside.describe(stored["target"]):
            state_copy = {}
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
        """Try the storage and remember it. For a new repository the answer holds the
        password OpsTend made, **once**: keep it with the recovery code.
        """
        confirm(s, body.your_password)
        if rt.demo:
            raise HTTPException(409, tr("The demo does not connect to any storage."))
        given = {name: getattr(body, name) for name in outside.SECRETS}
        try:
            answer = await outside.configure(
                body.settings,
                given,
                store=rt.store,
                vault=rt.vault,
                write=rt.write,
                runner=rt.runner_for(rt.config.node.id),
            )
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
    async def turn_off(s: Session = Depends(interactive)) -> dict[str, Any]:
        """Stop copying backups outside. What is there stays there."""
        stored = outside.settings(rt.store)
        if stored:
            for sid in stored.get("secrets", {}).values():
                await rt.write({"op": "delete", "kind": "secret", "id": sid})
            await rt.write({"op": "meta", "key": outside.META, "value": ""})
            rt.audit.record(s.user, "offsite.off", "cluster")
        return overview()

    @app.get("/api/offsite/copies", tags=["Backups outside the fleet"])
    async def copies(_: Session = Depends(admin)) -> list[dict[str, Any]]:
        """Every copy in the storage outside, newest first, asked there right now."""
        stored = outside.settings(rt.store)
        if stored is None:
            return []
        if rt.demo:
            return []
        body = outside.request("list", stored["target"], outside.reveal(rt.vault, stored))
        try:
            found = await outside.call(rt.runner_for(rt.config.node.id), body)
        except (RuntimeError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc
        names = {d["id"]: d.get("name", d["id"]) for d in rt.store.list("workload")}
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
        stored = outside.settings(rt.store)
        if stored is None:
            raise HTTPException(409, tr("No storage outside the fleet is set up."))
        w = rt.store.get("workload", body.workload)
        newest = [
            d
            for d in sorted(rt.store.list(KIND), key=lambda d: d["created_at"])
            if d.get("workload_id") == body.workload
            and d.get("state") == "complete"
            and outside.copy_of(d, stored["target"]).get("state") == "copied"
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
                        },
                    )
                ],
            )
        )
        return job.model_dump(mode="json")

    @app.post("/api/offsite/fetch", tags=["Backups outside the fleet"])
    async def fetch(body: Fetch, s: Session = Depends(operator)) -> Any:
        """Bring a copy back to one of your machines, so it can be restored. Returns the
        job to approve.
        """
        w = rt.store.get("workload", body.workload)
        if w is None:
            raise HTTPException(
                404,
                tr("Install the application again first; the copy then restores into it."),
            )
        usable = [
            n
            for n in rt.fleet().nodes()
            if n.state == NodeState.HEALTHY and n.host_id and outside.may_copy(n)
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
                        },
                    )
                ],
            )
        )
        return job.model_dump(mode="json")
