"""Zorec as an agent of the **Agent2Agent protocol** (A2A 1.0, JSON-RPC binding).

Other agent systems (Hermes Agent, agents built with the official `a2a-sdk`, Google ADK,
LangGraph and others) find Zorec by its Agent Card at `/.well-known/agent-card.json`
and send it questions and tasks at `/a2a`. The same **AI access** as for MCP opens it,
as a Bearer token; every message is carried out by `ask_zorec` with the rights of
that access (see `zorec.agents`), so the same checks, limits and audit records apply.

What is implemented: `SendMessage` (the answer comes back as a completed task with an
artifact), `GetTask`, `ListTasks` and `CancelTask` for the tasks of the same access.
Zorec answers within the request, so there is no streaming and there are no push
notifications; the card says so. Tasks are kept in the memory of the node that
answered, for a day; what matters for people (the jobs) is in OpsTend itself.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from opstend import __version__
from opstend.ai_tools import bridge
from opstend.ai_tools.catalog import BY_NAME
from opstend.ai_tools.http import same_origin
from opstend.api.auth import Session

log = logging.getLogger("opstend.a2a")

VERSION = "1.0"
PATH = "/a2a"
CARD_PATH = "/.well-known/agent-card.json"
KEEP_TASKS = 500
KEEP_SECONDS = 24 * 3600
HISTORY_TURNS = 10
MAX_BODY = 256 * 1024

# JSON-RPC 2.0 and the A2A errors (A2A 1.0, section 5.4).
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602
TASK_NOT_FOUND, TASK_NOT_CANCELABLE, PUSH_NOT_SUPPORTED = -32001, -32002, -32003
UNSUPPORTED, CONTENT_TYPE, EXTENDED_CARD, VERSION_NOT_SUPPORTED = -32004, -32005, -32007, -32009

COMPLETED, FAILED, REJECTED = "TASK_STATE_COMPLETED", "TASK_STATE_FAILED", "TASK_STATE_REJECTED"
PUSH_METHODS = {
    "CreateTaskPushNotificationConfig",
    "GetTaskPushNotificationConfig",
    "ListTaskPushNotificationConfigs",
    "DeleteTaskPushNotificationConfig",
}

DESCRIPTION = (
    "Zorec, the infrastructure agent of OpsTend. It knows the live state of a fleet of "
    "machines, VMs, containers, applications and networks, answers questions about it and "
    "takes on tasks. Changes become jobs that wait until a person approves them in OpsTend; "
    "Zorec never runs or approves them itself."
)


# `ask_zorec` with the earlier turns of the conversation, which A2A keeps by `contextId`.
ASK = replace(
    BY_NAME["ask_zorec"],
    params={**BY_NAME["ask_zorec"].params, "history": {"type": "array"}},
)


def card(origin: str) -> dict[str, Any]:
    """The Agent Card (A2A 1.0, section 8)."""
    origin = origin.rstrip("/")
    return {
        "name": "Zorec (OpsTend)",
        "description": DESCRIPTION,
        "supportedInterfaces": [
            {"url": origin + PATH, "protocolBinding": "JSONRPC", "protocolVersion": VERSION}
        ],
        "provider": {"organization": "OpsTend", "url": "https://github.com/grethel-labs/opstend"},
        "version": __version__,
        "documentationUrl": "https://grethel-labs.github.io/opstend/agents/",
        "capabilities": {"streaming": False, "pushNotifications": False},
        "securitySchemes": {
            "opstend": {
                "httpAuthSecurityScheme": {
                    "scheme": "Bearer",
                    "description": "An AI access of OpsTend (Settings → API, for an AI "
                    "program), sent as `Authorization: Bearer ot_…`.",
                },
            }
        },
        "securityRequirements": [{"schemes": {"opstend": {"list": []}}}],
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain", "application/json"],
        "skills": [
            {
                "id": "fleet-questions",
                "name": "Questions about the fleet",
                "description": "Answers from the live state: machines, VMs and containers, "
                "applications and their backups, network paths, security findings, updates, "
                "jobs and incidents.",
                "tags": ["infrastructure", "operations", "monitoring", "security"],
                "examples": [
                    "What needs attention right now?",
                    "Which machines have security updates waiting?",
                    "Can the web server reach the database on port 5432?",
                ],
            },
            {
                "id": "infrastructure-tasks",
                "name": "Infrastructure tasks for approval",
                "description": "Takes on a task (restart, back up, update, move, fix the "
                "network) and prepares it as jobs that a person approves in OpsTend. Needs "
                "an AI access that may prepare changes.",
                "tags": ["infrastructure", "operations", "change", "approval"],
                "examples": [
                    "Restart the photos application.",
                    "Prepare the security updates for all web servers.",
                ],
            },
        ],
    }


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _error(ident: Any, code: int, message: str, status: int = 200) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}, status
    )


def _result(ident: Any, result: Any) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": ident, "result": result})


def _text_of(message: dict[str, Any]) -> str:
    parts = message.get("parts")
    if not isinstance(parts, list):
        return ""
    return "\n".join(
        p["text"] for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)
    )


def _agent_message(text: str, context_id: str, task_id: str) -> dict[str, Any]:
    return {
        "messageId": uuid.uuid4().hex,
        "contextId": context_id,
        "taskId": task_id,
        "role": "ROLE_AGENT",
        "parts": [{"text": text}],
    }


def summary(found: dict[str, Any]) -> str:
    """Zorec's answer as one text, with the jobs and proposals, for agents that read text."""
    lines = [str(found.get("text") or "")]
    jobs = found.get("jobs") or []
    if jobs:
        lines.append("")
        lines.append("Prepared jobs (they wait for a person's approval in OpsTend):")
        lines += [f"- {j['title']} [{j['state']}] {j['url']}" for j in jobs]
        if found.get("approval"):
            lines.append(str(found["approval"]))
    proposals = found.get("proposals") or []
    if proposals:
        lines.append("")
        lines.append("Proposed, not prepared:")
        lines += [f"- {p['title']}: {p['not_prepared']}" for p in proposals]
    return "\n".join(lines).strip()


class Tasks:
    """The tasks of the last day, per AI access, in this node's memory."""

    def __init__(self) -> None:
        self._items: OrderedDict[str, tuple[str, float, dict[str, Any]]] = OrderedDict()

    def _expire(self) -> None:
        now = time.monotonic()
        while self._items:
            first = next(iter(self._items.values()))
            if len(self._items) <= KEEP_TASKS and now - first[1] < KEEP_SECONDS:
                break
            self._items.popitem(last=False)

    def put(self, owner: str, task: dict[str, Any]) -> None:
        self._expire()
        self._items[task["id"]] = (owner, time.monotonic(), task)

    def get(self, owner: str, task_id: str) -> dict[str, Any] | None:
        self._expire()
        found = self._items.get(task_id)
        return found[2] if found and found[0] == owner else None

    def of(self, owner: str) -> list[dict[str, Any]]:
        self._expire()
        return [task for who, _, task in self._items.values() if who == owner]


def _history(tasks: list[dict[str, Any]], context_id: str) -> list[dict[str, str]]:
    turns: list[dict[str, str]] = []
    for task in tasks:
        if task.get("contextId") != context_id or task["status"]["state"] != COMPLETED:
            continue
        asked = _text_of(task["history"][0]) if task.get("history") else ""
        answered = _text_of(task["status"].get("message") or {})
        if asked and answered:
            turns += [
                {"role": "user", "content": asked[:8000]},
                {"role": "assistant", "content": answered[:8000]},
            ]
    return turns[-2 * HISTORY_TURNS :]


def _shown(task: dict[str, Any], history_length: Any) -> dict[str, Any]:
    if isinstance(history_length, int) and history_length >= 0:
        return {
            **task,
            "history": task.get("history", [])[-history_length:] if history_length else [],
        }
    return task


class Endpoint:
    """`POST /a2a`: JSON-RPC 2.0, A2A 1.0."""

    def __init__(
        self,
        app: ASGIApp,
        authenticate: Callable[[Request], Session],
        refusal: Callable[[Request], str | None],
    ) -> None:
        self.app, self.authenticate, self.refusal = app, authenticate, refusal
        self.tasks = Tasks()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        response = await self.handle(request)
        await response(scope, receive, send)

    async def handle(self, request: Request) -> Response:
        if not same_origin(request):
            return JSONResponse({"detail": "foreign Origin"}, 403)
        reason = self.refusal(request)
        if reason is not None:
            return JSONResponse({"detail": reason}, 403)
        try:
            session = self.authenticate(request)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, 401, headers={"WWW-Authenticate": "Bearer"})
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return _error(None, CONTENT_TYPE, "send JSON-RPC as application/json")
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return _error(None, INVALID_REQUEST, "request too large", 413)
        try:
            body = json.loads(raw)
        except ValueError:
            return _error(None, PARSE_ERROR, "not JSON")
        if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or "method" not in body:
            return _error(None, INVALID_REQUEST, "one JSON-RPC 2.0 request, no batches")
        ident, method = body.get("id"), body.get("method")
        params = body.get("params") or {}
        if not isinstance(params, dict):
            return _error(ident, INVALID_PARAMS, "params is an object")
        asked = request.headers.get("a2a-version") or request.query_params.get("A2A-Version") or ""
        if ".".join(asked.strip().split(".")[:2]) != VERSION:
            # An empty version means 0.3 (A2A 1.0, section 3.6.2).
            return _error(
                ident,
                VERSION_NOT_SUPPORTED,
                f"A2A version {asked or '0.3'} is not supported; send A2A-Version: {VERSION}",
            )
        handlers: dict[str, Callable[[Session, Any, dict[str, Any]], Awaitable[Response]]] = {
            "SendMessage": self.send_message,
            "GetTask": self.get_task,
            "ListTasks": self.list_tasks,
            "CancelTask": self.cancel_task,
        }
        if method in handlers:
            return await handlers[method](session, ident, params)
        if method in ("SendStreamingMessage", "SubscribeToTask"):
            return _error(ident, UNSUPPORTED, "Zorec answers within the request; no streaming")
        if method in PUSH_METHODS:
            return _error(ident, PUSH_NOT_SUPPORTED, "no push notifications")
        if method == "GetExtendedAgentCard":
            return _error(ident, EXTENDED_CARD, "there is no extended Agent Card")
        return _error(ident, METHOD_NOT_FOUND, f"there is no method {method!r}")

    async def send_message(self, session: Session, ident: Any, params: dict[str, Any]) -> Response:
        message = params.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("messageId"), str):
            return _error(ident, INVALID_PARAMS, "message with messageId, role and parts")
        if message.get("role") != "ROLE_USER":
            return _error(ident, INVALID_PARAMS, "role must be ROLE_USER")
        if message.get("taskId"):
            # Zorec's tasks end with the answer; a new message starts a new task.
            if self.tasks.get(session.name, str(message["taskId"])) is None:
                return _error(ident, TASK_NOT_FOUND, "no such task")
            return _error(ident, UNSUPPORTED, "the task is complete; send without taskId")
        question = _text_of(message).strip()
        if not question:
            return _error(ident, CONTENT_TYPE, "Zorec reads text parts; this message has none")
        context_id = str(message.get("contextId") or uuid.uuid4().hex)[:200]
        task_id = uuid.uuid4().hex
        history = _history(self.tasks.of(session.name), context_id)
        asked = {**message, "contextId": context_id, "taskId": task_id}
        state, found, text = COMPLETED, None, ""
        try:
            found = await bridge.call(
                self.app,
                session,
                ASK,
                {"question": question[:2000], "prepare": True, "history": history},
                session.lang,
            )
        except bridge.ToolError as exc:
            status, text = bridge.refusal(exc)
            if status == "429":
                return JSONResponse({"detail": text}, 429, headers={"Retry-After": "60"})
            state = REJECTED if status in ("401", "403", "422") else FAILED
        except Exception:
            log.exception("Zorec could not answer an A2A message")
            state, text = FAILED, "Zorec could not answer; OpsTend's log has the reason."
        if found is not None:
            text = summary(found)
        task: dict[str, Any] = {
            "id": task_id,
            "contextId": context_id,
            "status": {
                "state": state,
                "message": _agent_message(text, context_id, task_id),
                "timestamp": _now(),
            },
            "history": [asked],
        }
        if found is not None:
            task["artifacts"] = [
                {
                    "artifactId": uuid.uuid4().hex,
                    "name": "answer",
                    "description": "Zorec's answer, the jobs it prepared and what it proposed",
                    "parts": [
                        {"text": text, "mediaType": "text/plain"},
                        {
                            "data": {k: v for k, v in found.items() if k != "text"},
                            "mediaType": "application/json",
                        },
                    ],
                }
            ]
        self.tasks.put(session.name, task)
        return _result(
            ident, {"task": _shown(task, (params.get("configuration") or {}).get("historyLength"))}
        )

    async def get_task(self, session: Session, ident: Any, params: dict[str, Any]) -> Response:
        found = self.tasks.get(session.name, str(params.get("id") or ""))
        if found is None:
            return _error(ident, TASK_NOT_FOUND, "no such task")
        return _result(ident, _shown(found, params.get("historyLength")))

    async def list_tasks(self, session: Session, ident: Any, params: dict[str, Any]) -> Response:
        found = self.tasks.of(session.name)
        if params.get("contextId"):
            found = [t for t in found if t.get("contextId") == params["contextId"]]
        if params.get("status"):
            found = [t for t in found if t["status"]["state"] == params["status"]]
        found.sort(key=lambda t: t["status"]["timestamp"], reverse=True)
        size = params.get("pageSize")
        size = max(1, min(size, 100)) if isinstance(size, int) else 50
        shown = [_shown(t, params.get("historyLength")) for t in found[:size]]
        if not params.get("includeArtifacts"):
            shown = [{k: v for k, v in t.items() if k != "artifacts"} for t in shown]
        return _result(
            ident,
            {"tasks": shown, "nextPageToken": "", "pageSize": size, "totalSize": len(found)},
        )

    async def cancel_task(self, session: Session, ident: Any, params: dict[str, Any]) -> Response:
        if self.tasks.get(session.name, str(params.get("id") or "")) is None:
            return _error(ident, TASK_NOT_FOUND, "no such task")
        return _error(ident, TASK_NOT_CANCELABLE, "the task is already complete")


class CardEndpoint:
    """`GET /.well-known/agent-card.json`: public, like the sign-in page; it says what
    Zorec is and that an AI access is needed, nothing about the fleet."""

    def __init__(self, refusal: Callable[[Request], str | None]) -> None:
        self.refusal = refusal

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        reason = self.refusal(request)
        if reason is not None:
            response: Response = JSONResponse({"detail": reason}, 403)
        else:
            origin = f"{request.url.scheme}://{request.headers.get('host', request.url.netloc)}"
            response = JSONResponse(
                card(origin),
                headers={"Cache-Control": "public, max-age=3600", "ETag": f'"{__version__}"'},
            )
        await response(scope, receive, send)
