"""Getting started: the first-steps card and searching OpsTend's own guide."""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel, ConfigDict

from opstend import docs_search, first_steps, i18n
from opstend.api.auth import Session

if TYPE_CHECKING:
    from opstend.runtime import Runtime

TAG: list[str | Enum] = ["Getting started"]


class Dismissed(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dismissed: bool


def routes(
    app: FastAPI, rt: Runtime, viewer: Callable[..., Any], admin: Callable[..., Any]
) -> None:
    def dismissed(s: Session) -> bool:
        return s.user in first_steps.dismissed(rt)

    @app.get("/api/first-steps", tags=TAG)
    async def get_first_steps(s: Session = Depends(admin)) -> dict[str, Any]:
        """What a new fleet still needs, step by step. Each step's `state` is `done`,
        `open` or `failing` and comes from what really happened (for example, off-site is
        `done` only after a copy reached the storage outside); `detail` says why a step
        fails, `link` is the page of the web app that does it. `dismissed`: this account
        hid the card.
        """
        found = first_steps.steps(rt)
        return {
            "steps": found,
            "done": sum(step["state"] == "done" for step in found),
            "total": len(found),
            "dismissed": dismissed(s),
        }

    @app.put("/api/first-steps", tags=TAG)
    async def put_first_steps(body: Dismissed, s: Session = Depends(admin)) -> dict[str, Any]:
        """Hide (`dismissed: true`) or show the first-steps card for your own account."""
        await first_steps.dismiss(rt, s.user, body.dismissed)
        return {"dismissed": body.dismissed}

    @app.get("/api/docs/search", tags=TAG)
    async def search_docs(
        q: str = Query(min_length=1, max_length=300),
        lang: str | None = Query(default=None, pattern="^[a-z]{2}$"),
        limit: int = Query(default=5, ge=1, le=20),
        s: Session = Depends(viewer),
    ) -> dict[str, Any]:
        """Search OpsTend's own documentation, as installed with this version: the guide
        from installation to a working fleet, operations, backups, security and the rest.
        Pages in `lang` (default: the language of the session) come first, English ones
        too. Each result has the page's title, the section, an excerpt and the address of
        the page on the documentation site. Lexical: name the words that would appear.
        """
        language = lang if lang in i18n.languages() else s.lang
        return docs_search.search(q, language, limit)
