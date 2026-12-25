"""Carrying out a tool: the same REST request the web app would send, inside this
process, as the person (or AI access) the model acts for.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote

import httpx
from starlette.types import ASGIApp, Receive, Scope, Send

from opstend.ai_tools.catalog import Tool
from opstend.api.auth import Session

# Where the REST layer finds who a bridged request acts for. Only code in this
# process can put it into a request; nothing sent over the network can.
SESSION = "opstend.ai_session"
OWN_PATH = re.compile(r"/api(/(?!\.{1,2}(?:/|$))[A-Za-z0-9._~%:@!$&'()*+,;=-]+)+")
MAX_ANSWER = 60_000  # characters of one result: more would drown a model's context


class _As:
    def __init__(self, app: ASGIApp, session: Session) -> None:
        self.app, self.session = app, session

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.app({**scope, SESSION: self.session}, receive, send)


class ToolError(Exception):
    """Why a call did not work, in words the model can act on."""


def refusal(exc: ToolError) -> tuple[str, str]:
    """The HTTP status of a refused call (or "") and its words, without the JSON quoting."""
    status, sep, detail = str(exc).partition(": ")
    if not sep or not status.isdigit():
        return "", str(exc)
    try:
        found = json.loads(detail)
    except ValueError:
        found = detail
    return status, found if isinstance(found, str) else detail


def reason(exc: ToolError) -> str:
    return refusal(exc)[1]


def request_for(tool: Tool, arguments: dict[str, Any]) -> tuple[str, dict[str, Any], Any]:
    """The path, query and body of a call; refuses what the tool does not take."""
    schema = tool.input_schema()
    unknown = sorted(set(arguments) - set(schema["properties"]))
    if unknown:
        raise ToolError(f"unknown argument: {unknown[0]}")
    missing = [name for name in tool.required if arguments.get(name) in (None, "")]
    if missing:
        raise ToolError(f"missing argument: {missing[0]}")
    for name, value in arguments.items():
        allowed = schema["properties"][name].get("enum")
        if allowed and value not in allowed:
            raise ToolError(f"{name} must be one of: {', '.join(allowed)}")
    path, rest = tool.path, {}
    for name, value in arguments.items():
        if f"{{{name}}}" in path:
            # An id may hold ":" but never leaves its place in the address.
            text = str(value)
            if "/" in text or text in (".", ".."):
                raise ToolError(f"{name} is not an id")
            path = path.replace(f"{{{name}}}", quote(text, safe=":@"))
        elif name not in ("search", "limit"):
            rest[name] = value
    if tool.method == "GET":
        query = {k: str(v).lower() if isinstance(v, bool) else v for k, v in rest.items()}
        return path, query, None
    return path, {}, {**rest, **tool.fixed}


def narrow(tool: Tool, found: Any, arguments: dict[str, Any]) -> Any:
    """Apply `search` and `limit` to the list in an answer, and `bare_job` to a job."""
    if tool.bare_job and isinstance(found, dict) and "steps" in found:
        steps = [
            {k: v for k, v in x.items() if k != "params"} if isinstance(x, dict) else x
            for x in found["steps"]
        ]
        return {**found, "steps": steps}
    if tool.items is None:
        return found
    entries = found if tool.items == "" else found.get(tool.items)
    if not isinstance(entries, list):
        return found
    wanted = str(arguments.get("search") or "").casefold()
    if wanted:
        entries = [
            e
            for e in entries
            if wanted in json.dumps(e, default=str, ensure_ascii=False).casefold()
        ]
    limit = int(arguments.get("limit") or tool.shown)
    shown = entries[: max(1, min(limit, 500))]
    if tool.items == "":
        return {"total": len(entries), "entries": shown}
    return {**found, tool.items: shown, f"{tool.items}_total": len(entries)}


def as_text(result: Any) -> str:
    text = json.dumps(result, default=str, ensure_ascii=False, separators=(",", ":"))
    if len(text) <= MAX_ANSWER:
        return text
    return (
        text[:MAX_ANSWER]
        + f"\n[cut: {len(text)} characters in all. Narrow it with search or limit, or look at "
        "one entry.]"
    )


async def call(
    app: ASGIApp,
    session: Session,
    tool: Tool,
    arguments: dict[str, Any],
    language: str = "en",
) -> Any:
    path, query, body = request_for(tool, arguments)
    # Only OpsTend's own API, inside this process: the transport below never opens a
    # network connection, and the path cannot name another host.
    if not OWN_PATH.fullmatch(path):
        raise ToolError("not a path of OpsTend's API")
    transport = httpx.ASGITransport(app=_As(app, session), raise_app_exceptions=False)
    async with httpx.AsyncClient(
        transport=transport, base_url="https://opstend.internal", timeout=300
    ) as client:
        response = await client.request(
            tool.method,
            path,
            params=query or None,
            json=body,
            headers={"accept-language": language},
        )
    try:
        found = response.json()
    except ValueError:
        found = {"detail": response.text[:500]}
    if response.status_code >= 400:
        detail = found.get("detail") if isinstance(found, dict) else found
        raise ToolError(f"{response.status_code}: {as_text(detail)}")
    return narrow(tool, found, arguments)
