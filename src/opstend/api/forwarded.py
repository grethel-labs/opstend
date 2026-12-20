"""The address a person opened OpsTend from, also behind a public entry.

OpsTend published under a public name (its own web app as a host target) is reached
through an entry: every request then arrives from that entry's tunnel address. Caddy
writes the address it was opened from into `X-Forwarded-For` and drops a value the
client sent itself. Only on requests from an entry's tunnel address is that header
believed, so rate limits and the audit see the person instead of the entry; any other
request keeps its own address, whatever headers it carries.
"""

from __future__ import annotations

import ipaddress
import time
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

HEADER = b"x-forwarded-for"
CACHE_SECONDS = 30.0


def person(value: str) -> str | None:
    """The last address in an X-Forwarded-For value (the one the entry saw), if valid."""
    last = value.rsplit(",", 1)[-1].strip()
    try:
        return str(ipaddress.ip_address(last))
    except ValueError:
        return None


class ForwardedFor:
    """ASGI middleware: for requests from an entry, the person's address as the client."""

    def __init__(
        self,
        app: ASGIApp,
        entries: Callable[[], frozenset[str]],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.app = app
        self.entries = entries
        self.clock = clock
        self._known: frozenset[str] = frozenset()
        self._until = 0.0

    def trusted(self) -> frozenset[str]:
        now = self.clock()
        if now >= self._until:
            try:
                self._known = self.entries()
            except Exception:  # no entries known: believe nobody
                self._known = frozenset()
            self._until = now + CACHE_SECONDS
        return self._known

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        client = scope.get("client")
        if scope["type"] in ("http", "websocket") and client and client[0] in self.trusted():
            values = [v for k, v in scope.get("headers", []) if k == HEADER]
            found = person(values[-1].decode("latin-1")) if values else None
            if found is not None:
                scope = dict(scope)
                scope["client"] = (found, 0)
        await self.app(scope, receive, send)
