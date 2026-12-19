"""OpsTend in a container of its own: where it runs, the move, the way back (core_move)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, Query

from opstend import core_move
from opstend.api.auth import Session
from opstend.core.jobs import JobError
from opstend.i18n import localize, tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime


def routes(
    app: FastAPI, rt: Runtime, viewer: Callable[..., Session], admin: Callable[..., Session]
) -> None:
    def dump(value: Any) -> Any:
        from opstend.api.app import dump as render

        return render(value)

    @app.get("/api/core/move", tags=["System services"])
    async def core_move_state(_: Session = Depends(viewer)) -> dict[str, Any]:
        """Where OpsTend's controller runs: `where` is `host` (on the Proxmox server it was
        installed on) or `guest` (in its own container). After a move: the move's `state`,
        whether a person has to confirm it (`needs_person`), the checks the new controller
        still fails, and until when the old copy is kept (`hold_until`).
        """
        return localize(core_move.overview(rt))

    @app.post("/api/core/move", tags=["System services"], status_code=202)
    async def core_move_preview(
        body: core_move.Settings, s: Session = Depends(admin)
    ) -> dict[str, Any]:
        """Preview the job that moves OpsTend's controller into a container of its own on the
        Proxmox server it runs on: make the container, move the data, join the server as a
        managed node. A person approves it first; the server takes the move back by itself
        if the new controller does not confirm in time.
        """
        return dump(await rt.engine.preview(core_move.job(rt, body, s.user)))

    @app.post("/api/core/move/confirm", tags=["System services"])
    async def core_move_confirm(s: Session = Depends(admin)) -> dict[str, Any]:
        """Say that the moved controller stays (only when the move asked for a person)."""
        return localize(await core_move.confirm(rt, s.user))

    @app.post("/api/core/move/back", tags=["System services"], status_code=202)
    async def core_move_back(s: Session = Depends(admin)) -> dict[str, Any]:
        """Preview the job that goes back to the old controller on the server, while its copy
        is kept. Everything done since the move is lost."""
        return dump(
            await rt.engine.preview(
                core_move.simple_job(core_move.BACK, tr("Go back to OpsTend on the server"), s.user)
            )
        )

    @app.post("/api/core/move/cleanup", tags=["System services"], status_code=202)
    async def core_move_cleanup(s: Session = Depends(admin)) -> dict[str, Any]:
        """Preview the job that deletes the old copy now, before its hold time ends."""
        return dump(
            await rt.engine.preview(
                core_move.simple_job(
                    core_move.CLEANUP, tr("Delete the old copy of OpsTend"), s.user
                )
            )
        )

    @app.get("/api/core/move/proof", tags=["System services"])
    async def core_move_proof(
        nonce: str = Query(max_length=64, description="A number the server made, in hex"),
    ) -> dict[str, Any]:
        """The proof the Proxmox server asks for while it decides whether a move stays: an
        HMAC of `nonce` under a key only the server and the moved controller know, once
        the controller is healthy (and confirmed, if a person was asked). Without that, no
        proof. Open to everybody: it gives nothing away without the key.
        """
        if not core_move.NONCE.fullmatch(nonce):
            raise JobError(tr("Not a number."))
        return core_move.proof(rt.data_dir, nonce)
