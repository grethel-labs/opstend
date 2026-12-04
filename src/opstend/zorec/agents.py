"""Zorec for other AI agents: one question or task in, Zorec's answer and the jobs it
prepared out.

Another agent system (Hermes Agent, Claude Code, Codex, an agent of your own) reaches
this over MCP (`ask_zorec`) or A2A, always with an **AI access**. The access decides:

* what Zorec may look at and prepare: never more than the access's role, and never
  more than an operator;
* whether jobs are prepared at all: only an access that may prepare changes, and only
  when the caller asks for it (A2A always asks, MCP says so with `prepare`).

A prepared job waits for a person's approval in OpsTend like every other job; nothing
here approves or runs anything. Zorec uses the model the settings choose, under the
same permission to send fleet data out of the network. It gets no shell and no app to
act in: proposed commands and guidance in the app are for people in the app.
"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from starlette.types import ASGIApp

from opstend import actions
from opstend.ai_tools import bridge
from opstend.ai_tools.catalog import BY_NAME, Tool
from opstend.api.auth import RANK, Role, Session
from opstend.i18n import tr
from opstend.zorec.assistant import Answer, Mode, ProposedAction
from opstend.zorec.settings import Capability
from opstend.zorec.toolbox import Toolbox

if TYPE_CHECKING:
    from opstend.runtime import Runtime

# Questions one AI access may ask in WINDOW seconds. A question can cost a model many
# tokens and look up much of the fleet; an agent in a loop must not spend that.
QUESTIONS = 20
WINDOW = 300.0
# Capabilities that only make sense for a person in the web app.
ONLY_IN_THE_APP = {Capability.GUIDE.value, Capability.EXECUTE.value, Capability.CONSOLE.value}

# The route the web app uses when a person presses a button Zorec offered for one of
# the actions of the registry. Not a tool for models: only this module calls it.
_JOB = Tool(
    "prepare_job",
    "Prepare a job",
    "A job from registered actions.",
    "POST",
    "/api/jobs",
    params={
        "title": {"type": "string"},
        "target": {"type": "string"},
        "reason": {"type": "string"},
        "steps": {"type": "array"},
    },
    required=("title", "target", "steps"),
    role=Role.OPERATOR,
    changes=True,
)


class Limiter:
    """At most `limit` calls per key in `window` seconds."""

    def __init__(self, limit: int | None = None, window: float | None = None) -> None:
        self.limit, self.window = limit or QUESTIONS, window or WINDOW
        self._calls: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        calls = self._calls[key]
        while calls and now - calls[0] > self.window:
            calls.popleft()
        if len(calls) >= self.limit:
            return False
        calls.append(now)
        return True


def may_prepare(session: Session) -> bool:
    return RANK[session.role] >= RANK[Role.OPERATOR]


def _target(params: dict[str, Any]) -> str:
    for key in ("guest", "device", "host", "service", "workload"):
        if params.get(key):
            return str(params[key])
    return "fleet"


def _job(found: dict[str, Any], origin: str) -> dict[str, Any]:
    return {
        "id": found.get("id"),
        "title": found.get("title"),
        "state": found.get("state"),
        "target": found.get("target"),
        "steps": [
            {"action": s.get("action"), "effect": s.get("effect") or s.get("title") or ""}
            for s in found.get("steps", [])
        ],
        "url": f"{origin}/#/jobs/{found.get('id')}",
    }


async def _prepare(
    app: ASGIApp, session: Session, proposed: ProposedAction
) -> tuple[dict[str, Any] | None, str]:
    """The job for one of Zorec's proposals, prepared as the AI access; or why not."""
    if proposed.tool:
        tool = BY_NAME.get(proposed.tool)
        if tool is None or not tool.changes:
            return None, "not a tool that prepares a job"
        call, arguments = tool, dict(proposed.params)
    elif proposed.action == "rollout.plan":  # in the app: the updates page; here: all of them
        call, arguments = BY_NAME["prepare_update_rollout"], {}
    elif proposed.action == "deploy.analyze" or proposed.action in actions.OWN_ENDPOINT:
        return None, tr(
            "This is prepared in OpsTend's web app, where a person enters what it needs."
        )
    else:
        call = _JOB
        arguments = {
            "title": proposed.title or proposed.action,
            "target": _target(proposed.params),
            "reason": "Zorec",
            "steps": [{"action": proposed.action, "params": proposed.params}],
        }
    try:
        found = await bridge.call(app, session, call, arguments, session.lang)
    except bridge.ToolError as exc:
        return None, bridge.reason(exc)
    if not isinstance(found, dict) or "id" not in found:
        return None, "no job came back"
    return found, ""


async def delegate(
    app: ASGIApp,
    rt: Runtime,
    session: Session,
    question: str,
    *,
    prepare: bool,
    history: list[dict[str, str]],
    dump: Callable[[Any], Any],
) -> dict[str, Any]:
    """Ask Zorec for another agent; prepare the jobs it proposes when allowed."""
    mode = Mode.EDIT if prepare and may_prepare(session) else Mode.READ
    zorec = rt.zorec()
    zorec.capabilities = set(zorec.capabilities) - ONLY_IN_THE_APP
    answer: Answer = await zorec.ask(
        question,
        mode=mode,
        lang=session.lang,
        history=history,
        toolbox=Toolbox(app, session, rt.audit.record),
        agent=True,
    )
    origin = session.origin.rstrip("/")
    jobs: list[dict[str, Any]] = []
    proposals: list[dict[str, Any]] = []
    for proposed in answer.actions:
        found, why = (None, "") if mode != Mode.EDIT else await _prepare(app, session, proposed)
        if found is not None:
            jobs.append(_job(found, origin))
            continue
        proposals.append(
            {
                "title": proposed.title,
                "tool" if proposed.tool else "action": proposed.tool or proposed.action,
                "arguments": proposed.params,
                "not_prepared": why
                or (
                    tr("This access may only look.")
                    if prepare and not may_prepare(session)
                    else tr("Ask with prepare to have it prepared as a job.")
                ),
            }
        )
    result: dict[str, Any] = {
        "text": answer.text,
        "source": answer.source,
        "model": answer.model,
        "used": answer.used,
        "mode": "prepare" if mode == Mode.EDIT else "read",
        "jobs": jobs,
        "proposals": proposals,
        "links": [
            {"label": link.label, "url": f"{origin}/{link.href.lstrip('/')}"}
            for link in answer.links
        ],
    }
    if jobs:
        result["approval"] = tr(
            "Nothing has changed yet. Each job waits until a person approves it in OpsTend: {url}",
            url=f"{origin}/#/jobs",
        )
    rt.audit.record(
        session.user,
        "zorec.agent",
        "zorec",
        detail={
            "access": session.name,
            "agent": session.agent[:80],
            "via": session.via,
            "question": question[:200],
            "mode": result["mode"],
            "jobs": [j["id"] for j in jobs],
            "proposed": len(proposals),
            "source": answer.source,
            "model": answer.model,
        },
    )
    return dump(result)
