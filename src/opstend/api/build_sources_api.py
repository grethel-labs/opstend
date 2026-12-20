"""API of the forges OpsTend builds from (see opstend.builder.forges): a Forgejo, Gitea or
GitLab of your own, or a token for a private repository on GitHub, GitLab.com or Codeberg.
Never returns a token; it is held in OpenBao and only the host that fetches reads it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException

from opstend.builder import forges
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime


def routes(
    app: FastAPI, rt: Runtime, viewer: Callable[..., Any], interactive: Callable[..., Any]
) -> None:
    @app.get("/api/build-sources")
    async def sources(_: Any = Depends(viewer)) -> list[dict[str, Any]]:
        """The forges images are built from, whether each has a token (never its value)."""
        return forges.listing(rt.store)

    @app.post("/api/build-sources")
    async def add(body: forges.Registration, s: Any = Depends(interactive)) -> dict[str, Any]:
        """Name a forge, and give a read-only token for its private repositories."""
        try:
            found = await forges.register(rt, body, s.user)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            from opstend.secrets import NotReady

            if isinstance(exc, NotReady):
                raise HTTPException(409, str(exc)) from exc
            raise
        return {"host": found.host, "kind": found.kind, "token": bool(found.secret)}

    @app.delete("/api/build-sources/{host}")
    async def remove(host: str, s: Any = Depends(interactive)) -> dict[str, Any]:
        """Forget a forge and delete its token. Images already built stay."""
        if not await forges.forget(rt, host, s.user):
            raise HTTPException(404, tr("No such forge."))
        return {"removed": True}
