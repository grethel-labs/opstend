"""Disaster recovery in the web app: the recovery kit and copies of OpsTend's state."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from opstend.api.auth import Session, Sessions
from opstend.api.confirm import confirm as confirm_identity
from opstend.api.users import Confirmed
from opstend.cluster import datakey
from opstend.core.models import utcnow
from opstend.disaster import archive, copies, drills, inventory
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.disaster")


class Drill(BaseModel):
    """The result of a recovery drill, as a person records it."""

    model_config = ConfigDict(extra="forbid")
    scope: str = Field(max_length=41)  # "fleet", "controller" or an application's id
    what: str = Field(min_length=1, max_length=200)  # what was restored
    ok: bool
    from_offsite: bool  # from the storage outside the fleet, not from a local copy
    failure_at: datetime  # when the site's data was taken as lost
    recovery_point: datetime  # how old the restored data was: the time of the copy
    recovered_at: datetime  # when the service worked again
    snapshot: str = Field(default="", max_length=64, pattern="^[0-9a-f]*$")
    note: str = Field(default="", max_length=500)


def routes(
    app: FastAPI,
    rt: Runtime,
    sessions: Sessions,
    admin: Callable[..., Any],
    interactive: Callable[..., Any],
) -> None:
    def confirm(request: Request, s: Session, password: str) -> None:
        confirm_identity(rt, sessions, s, password)

    async def make() -> dict[str, Any]:
        try:
            return await copies.make_anywhere(rt)
        except (RuntimeError, httpx.HTTPError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/data-key", tags=["Disaster recovery"])
    async def key_state(_: Session = Depends(admin)) -> dict[str, Any]:
        """The key stored secrets are sealed with: when it was last replaced, and whether
        it is being replaced right now.
        """
        return datakey.overview(rt)

    @app.post("/api/data-key/replace", tags=["Disaster recovery"])
    async def replace_key(
        body: Confirmed, request: Request, s: Session = Depends(interactive)
    ) -> dict[str, Any]:
        """Replace the data key: all stored secrets are sealed with a new one. Do this
        after removing a machine you no longer trust. It does not make passwords secret
        again that somebody may already have read; change those.
        """
        confirm(request, s, body.your_password)
        try:
            await datakey.start(rt, s.user)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        rt.audit.record(s.user, "datakey.replace", "cluster")
        return datakey.overview(rt)

    @app.get("/api/disaster", tags=["Disaster recovery"])
    async def state(_: Session = Depends(admin)) -> dict[str, Any]:
        """Whether OpsTend's own state is saved, and which nodes hold a current copy."""
        return copies.overview(rt)

    @app.get("/api/disaster/inventory", tags=["Disaster recovery"])
    async def recovery_inventory(_: Session = Depends(admin)) -> list[dict[str, Any]]:
        """For every system-service slot: the durable state of its provider, how it is
        backed up, where it goes, what is made again and who owns backup and restore;
        and for what is backed up, the newest backup, copy outside the fleet and restore
        test, each apart, with the steps that are overdue or failed."""
        return inventory.overview(rt)

    @app.get("/api/disaster/drills", tags=["Disaster recovery"])
    async def recorded_drills(_: Session = Depends(admin)) -> list[dict[str, Any]]:
        """The recorded recovery drills, newest first, with the recovery point and the
        recovery time each reached."""
        return drills.history(rt)

    @app.post("/api/disaster/drills", tags=["Disaster recovery"])
    async def record_drill(body: Drill, s: Session = Depends(admin)) -> dict[str, Any]:
        """Record the result of a recovery drill: what was restored, from where, and the
        recovery point (RPO) and recovery time (RTO) it reached. Both are worked out from
        the three moments given."""
        known = {d["id"] for d in rt.store.list("workload")}
        if body.scope not in (drills.FLEET, drills.CONTROLLER) and body.scope not in known:
            raise HTTPException(404, tr("There is no application of that name."))
        try:
            entry = await drills.record(
                rt, **body.model_dump(exclude={"scope"}), scope=body.scope, by=s.user
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        rt.audit.record(
            s.user, "disaster.drill", body.scope, detail={"ok": body.ok, "from": entry["from"]}
        )
        return entry

    @app.post("/api/disaster/kit", tags=["Disaster recovery"])
    async def new_kit(
        body: Confirmed, request: Request, s: Session = Depends(interactive)
    ) -> dict[str, Any]:
        """Create a recovery kit. The **recovery code is in this answer only**: without
        it, copies of the state cannot be opened by anybody. A new kit replaces the old
        one; older copies still need the old code.
        """
        confirm(request, s, body.your_password)
        code, public = archive.new_kit()
        value = json.dumps({"public": public, "created_at": utcnow().isoformat()})
        await rt.write({"op": "meta", "key": copies.KIT, "value": value})
        rt.audit.record(s.user, "disaster.kit", "cluster")
        # The code must reach the person whatever happens now: the leader saves a copy
        # by itself within a minute if this first one fails.
        try:
            await copies.make_anywhere(rt)
        except (RuntimeError, httpx.HTTPError) as exc:
            log.warning("the first copy with the new kit comes later: %s", exc)
        return {"code": code}

    @app.post("/api/disaster/copy", tags=["Disaster recovery"])
    async def copy_now(s: Session = Depends(interactive)) -> dict[str, Any]:
        """Save OpsTend's state now."""
        record = await make()
        rt.audit.record(s.user, "disaster.copy", "cluster")
        return {k: record[k] for k in ("name", "created", "bytes")}

    @app.get("/api/disaster/copy", tags=["Disaster recovery"])
    async def download(s: Session = Depends(interactive)) -> Response:
        """The newest copy of the state, encrypted for the recovery code. Keep it with
        the code in a safe place outside the fleet.
        """
        names = copies.local_names(rt)
        if not names:
            raise HTTPException(404, tr("There is no copy on this node yet."))
        rt.audit.record(s.user, "disaster.download", "cluster")
        return Response(
            copies.read(rt, names[-1]),
            media_type="application/octet-stream",
            headers={"content-disposition": f'attachment; filename="{names[-1]}"'},
        )
