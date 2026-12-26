"""`/mcp`: OpsTend as an MCP server for other AI programs (Streamable HTTP).

Only an **AI access** token opens it: a token made for this, which works nowhere else.
So a program holding one can look and prepare, and has no route to approve anything.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from mcp.server.lowlevel.server import ServerRequestContext
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from opstend.ai_tools import server
from opstend.api.auth import Session
from opstend.i18n import said

CALLER = "opstend.mcp_session"


def same_origin(request: Request) -> bool:
    """A browser sends where a page came from. Only OpsTend's own pages may call; a
    program sends no Origin at all. (Protects against DNS rebinding.)
    """
    origin = request.headers.get("origin")
    if origin is None:
        return True
    return urlsplit(origin).netloc == request.headers.get("host", "")


class Endpoint:
    def __init__(
        self,
        app: ASGIApp,
        authenticate: Callable[[Request], Session],
        refusal: Callable[[Request], str | None],
        note: server.Note,
    ) -> None:
        self.authenticate = authenticate
        self.refusal = refusal

        def who(ctx: ServerRequestContext[Any]) -> Session:
            session: Session = ctx.request.scope[CALLER]  # type: ignore[union-attr]  # set below
            return session

        self.manager = StreamableHTTPSessionManager(
            server.build(app, who, note=note),
            json_response=True,
            stateless=True,  # any controller can answer any request
            security_settings=TransportSecuritySettings(
                enable_dns_rebinding_protection=False  # `same_origin` checks this here
            ),
            max_request_body_size=1024 * 1024,
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        if not same_origin(request):
            await JSONResponse({"detail": "foreign Origin"}, 403)(scope, receive, send)
            return
        reason = self.refusal(request)
        if reason is not None:
            await JSONResponse({"detail": reason}, 403)(scope, receive, send)
            return
        try:
            session = self.authenticate(request)
        except PermissionError as exc:
            await JSONResponse({"detail": said(exc)}, 401, headers={"WWW-Authenticate": "Bearer"})(
                scope, receive, send
            )
            return
        await self.manager.handle_request({**scope, CALLER: session}, receive, send)
