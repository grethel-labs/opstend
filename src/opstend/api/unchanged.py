"""Sending less of long answers: nothing when the reader already has it (RFC 9110, `ETag`
and `If-None-Match`), and compressed otherwise."""

from __future__ import annotations

import hashlib
import json
import secrets

from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from opstend import __version__, i18n

# Counters of changes start again with the program: a tag says nothing across a restart.
_RUN = secrets.token_hex(8)


def tag(*parts: object) -> str:
    """The `ETag` of an answer made of `parts`, in the language of this request. Weak,
    because the same answer may go out compressed or not."""
    said = json.dumps([_RUN, __version__, i18n.current.get(), *parts], default=str)
    return f'W/"{hashlib.sha256(said.encode()).hexdigest()[:32]}"'


def holds(asked: str | None, tag: str) -> bool:
    """Whether `If-None-Match` names `tag` (the weak comparison)."""
    names = {name.strip().removeprefix("W/") for name in (asked or "").split(",")}
    return tag.removeprefix("W/") in names or "*" in names


class Compressed:
    """gzip for these paths only. Compressing a secret together with words someone else
    chose can give the secret away by the length (BREACH), so a path is named here only
    when its answer holds no secret."""

    def __init__(self, app: ASGIApp, paths: set[str]) -> None:
        self.plain = app
        # The lowest level already makes long JSON about thirty times smaller.
        self.compressed = GZipMiddleware(app, minimum_size=1024, compresslevel=1)
        self.paths = paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        asked = scope["type"] == "http" and scope["method"] == "GET"
        chosen = self.compressed if asked and scope["path"] in self.paths else self.plain
        await chosen(scope, receive, send)
