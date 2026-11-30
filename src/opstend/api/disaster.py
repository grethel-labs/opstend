"""Disaster recovery in the web app: the recovery kit and copies of OpsTend's state."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response

from opstend.api.auth import Session, Sessions, check_password
from opstend.api.users import Confirmed
from opstend.cluster.consensus import Role
from opstend.core.models import utcnow
from opstend.disaster import archive, copies
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime


def routes(
    app: FastAPI,
    rt: Runtime,
    sessions: Sessions,
    admin: Callable[..., Any],
    interactive: Callable[..., Any],
) -> None:
    def confirm(request: Request, s: Session, password: str) -> None:
        if rt.demo:
            return
        if not sessions.allow_login(f"account:{s.user}"):
            raise HTTPException(429, tr("Too many attempts. Wait five minutes."))
        stored = rt.store.get("user", s.user)
        if not stored or not check_password(password, stored["password"]):
            raise HTTPException(403, tr("Wrong password"))

    async def make() -> dict[str, Any]:
        if rt.raft.role != Role.LEADER and not rt.demo:
            raise HTTPException(
                409, tr("Open this page on the node that currently leads the cluster.")
            )
        try:
            return await copies.make(rt)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/disaster", tags=["Disaster recovery"])
    async def state(_: Session = Depends(admin)) -> dict[str, Any]:
        """Whether OpsTend's own state is saved, and which nodes hold a current copy."""
        return copies.overview(rt)

    @app.post("/api/disaster/kit", tags=["Disaster recovery"])
    async def new_kit(
        body: Confirmed, request: Request, s: Session = Depends(interactive)
    ) -> dict[str, Any]:
        """Create a recovery kit. The **recovery code is in this answer only**: without
        it, copies of the state cannot be opened by anybody. A new kit replaces the old
        one; older copies still need the old code.
        """
        confirm(request, s, body.your_password)
        if rt.raft.role != Role.LEADER and not rt.demo:
            raise HTTPException(
                409, tr("Open this page on the node that currently leads the cluster.")
            )
        code, public = archive.new_kit()
        value = json.dumps({"public": public, "created_at": utcnow().isoformat()})
        await rt.write({"op": "meta", "key": copies.KIT, "value": value})
        await make()
        rt.audit.record(s.user, "disaster.kit", "cluster")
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
