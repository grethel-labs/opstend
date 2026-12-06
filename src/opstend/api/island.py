"""The web app on a node cut off from the cluster (see selfmanage.island).

Reading keeps working from the node's own copy of the cluster's data, with the accounts
and sessions it knows. What needs the cluster is refused with one clear reason; what an
island may do for its own machine is offered here to operators and kept in its journal.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException

from opstend import i18n
from opstend.api.auth import Session
from opstend.i18n import tr
from opstend.selfmanage import island as island_mode

if TYPE_CHECKING:
    from opstend.runtime import Runtime


def needs_cluster() -> str:
    """Why a change is refused while this node is cut off."""
    return tr(
        "This machine is cut off from the cluster, and this needs the cluster. "
        "OpsTend acts only for this machine, within your automation rules."
    )


def banner(rt: Runtime) -> dict[str, Any] | None:
    """What every page says while this node is cut off; None while it is not."""
    if not rt.island.cut_off:
        return None
    since, state_from = rt.island.times()
    return {"since": since, "state_from": state_from}


def _entries(rt: Runtime) -> list[dict[str, Any]]:
    out = []
    for entry in reversed(rt.island.journal.entries):
        out.append({**entry, "text": i18n.localize(island_mode.describe(entry))})
    return out


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Session],
    operator: Callable[..., Session],
) -> None:
    def refuse(error: island_mode.IslandError) -> HTTPException:
        return HTTPException(409, i18n.localize(str(error)))

    def person(s: Session) -> str:
        if s.ai:
            raise HTTPException(403, tr("An AI can prepare changes. A person approves them."))
        return s.user

    @app.get("/api/island")
    async def island_status(_: Session = Depends(viewer)) -> dict[str, Any]:
        """Whether this node is cut off from the cluster (`active`, since when, how old its
        data is), what its automation rules let it do for its own machine meanwhile, its
        applications, and its journal (newest first). `history` is what nodes did while
        they were cut off, as recorded by the cluster.
        """
        status = rt.island.status()
        return {
            **status,
            "node": {"id": rt.config.node.id, "name": rt.config.node.name},
            "apps": rt.island.apps() if status["active"] else [],
            "journal": _entries(rt),
            "dropped": int(rt.island.journal.data.get("dropped") or 0),
            "history": [
                {**e, "text": i18n.localize(e["text"])} for e in island_mode.history(rt.store)
            ],
        }

    @app.post("/api/island/apps/{workload_id}/restart")
    async def island_restart(workload_id: str, s: Session = Depends(operator)) -> dict[str, Any]:
        """While cut off: restart an application of this machine, or deploy it again from
        its stored definition if parts are missing, then check it. Recorded in the journal.
        """
        try:
            return await rt.island.restart_by(person(s), workload_id)
        except island_mode.IslandError as exc:
            raise refuse(exc) from exc

    @app.post("/api/island/apps/{workload_id}/backup")
    async def island_backup(workload_id: str, s: Session = Depends(operator)) -> dict[str, Any]:
        """While cut off, if the automation rules allow backups while cut off: back up an
        application of this machine to this same machine now. Recorded in the journal.
        """
        try:
            return await rt.island.backup_by(person(s), workload_id)
        except island_mode.IslandError as exc:
            raise refuse(exc) from exc
