"""Zorec for other AI agents: one question or task in, Zorec's answer and the jobs it
prepared out.

Another agent system (Hermes Agent, Claude Code, Codex, an agent of your own) reaches
this over MCP (`ask_zorec`) or A2A, always with an **AI access**. The access decides:

* what Zorec may look at and prepare: never more than the access's role, and never
  more than an operator;
* whether jobs are prepared at all: only an access that may prepare changes, and only
  when the caller asks for it (A2A always asks, MCP says so with `prepare`).

A prepared job ordinarily waits for a person's approval. The server policy may authorize
a scoped host-management job. Zorec uses the model the settings choose, under the
same permission to send fleet data out of the network. It gets no shell and no app to
act in: proposed commands and guidance in the app are for people in the app.
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from fastapi import HTTPException
from starlette.types import ASGIApp

from opstend import actions
from opstend.ai_tools import bridge
from opstend.ai_tools.catalog import BY_NAME, Tool
from opstend.api.auth import RANK, Role, Session
from opstend.api.names import by_id_or_name
from opstend.core.models import utcnow
from opstend.i18n import tr
from opstend.workloads.models import Workload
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


NO_JOB = "no job came back"


async def _call(
    app: ASGIApp, session: Session, call: Tool, arguments: dict[str, Any]
) -> tuple[dict[str, Any] | None, str]:
    try:
        found = await bridge.call(app, session, call, arguments, session.lang)
    except bridge.ToolError as exc:
        return None, bridge.reason(exc)
    if not isinstance(found, dict) or "id" not in found:
        return None, NO_JOB
    return found, ""


async def _prepare(
    app: ASGIApp, session: Session, proposed: ProposedAction
) -> tuple[dict[str, Any] | None, str]:
    """The job for one of Zorec's proposals, prepared as the AI access; or why not."""
    if proposed.tool:
        tool = BY_NAME.get(proposed.tool)
        if tool is None or not tool.changes:
            return None, "not a tool that prepares a job"
        return await _call(app, session, tool, dict(proposed.params))
    if proposed.action == "rollout.plan":  # in the app: the updates page; here: all of them
        return await _call(app, session, BY_NAME["prepare_update_rollout"], {})
    if proposed.action == "deploy.analyze" or proposed.action in actions.OWN_ENDPOINT:
        return None, tr(
            "This is prepared in OpsTend's web app, where a person enters what it needs."
        )
    arguments = {
        "title": proposed.title or proposed.action,
        "target": _target(proposed.params),
        "reason": "Zorec",
        "steps": [{"action": proposed.action, "params": proposed.params}],
    }
    return await _call(app, session, _JOB, arguments)


def _page(rt: Runtime, name: str, params: dict[str, Any]) -> str:
    """Where in the web app a person does what was proposed."""
    wanted = str(params.get("id") or "")
    try:
        if name == "prepare_application_action":
            workloads = [Workload.model_validate(d) for d in rt.store.list("workload")]
            found = by_id_or_name(workloads, wanted, "")
            return f"#/apps/{quote(found.id, safe=':')}"
        if name == "prepare_vm_or_container_action":
            guest = by_id_or_name(rt.fleet().guests(), wanted, "")
            return f"#/guests/{quote(guest.id, safe=':')}"
    except HTTPException:
        return "#/apps" if name == "prepare_application_action" else "#/infra"
    if name in ("prepare_update_rollout", "rollout.plan"):
        return "#/updates"
    if name == "prepare_network_fix":
        return "#/network"
    if params.get("workload"):
        return f"#/apps/{quote(str(params['workload']), safe=':')}"
    target = _target(params)
    return "#/" if target == "fleet" else f"#/object/{quote(target, safe=':')}"


@dataclass
class Outcome:
    """What really happened to the changes Zorec proposed for another program."""

    jobs: list[dict[str, Any]] = field(default_factory=list)
    proposals: list[dict[str, Any]] = field(default_factory=list)  # not prepared, with why
    unsure: bool = False  # a preparation broke off: its job may or may not be there


def _facts(outcome: Outcome, look_only: bool, origin: str) -> str:
    """The outcome in plain words, written by code from the results, never by the model."""
    lines: list[str] = []
    if outcome.jobs:
        if all(j["state"] == "awaiting_approval" for j in outcome.jobs):
            lines.append(tr("Prepared, each waiting until a person approves it in OpsTend:"))
            lines += [f"- {j['title']}: {j['url']}" for j in outcome.jobs]
        else:
            lines += [f"- {j['title']} ({j['state']}): {j['url']}" for j in outcome.jobs]
    elif not outcome.unsure:
        lines.append(tr("Nothing was prepared, and nothing has changed."))
    if outcome.unsure:
        lines.append(tr("Whether a job was prepared is not certain: look under Jobs."))
    if outcome.proposals:
        lines.append(tr("Not prepared:"))
        for p in outcome.proposals:
            line = f"- {p['title']}: {p['not_prepared']}"
            if p.get("page"):
                line += " " + tr("A person can do it on its page in OpsTend: {url}", url=p["page"])
            lines.append(line)
    elif look_only:
        lines.append(
            tr(
                "This access may only look. A person can make changes in OpsTend: {url}",
                url=f"{origin}/#/",
            )
        )
    return "\n".join(lines)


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
    """Ask Zorec for another agent; prepare the jobs it proposes when allowed.

    The text an agent acts on never claims more than happened: with `prepare`, its last
    part is written from the real results, and when the model meant to prepare something
    that was not prepared, that part replaces the model's words.
    """
    origin = session.origin.rstrip("/")
    allowed = prepare and may_prepare(session)
    look_only = prepare and not allowed
    outcome = Outcome()

    async def prepare_now(tool: Tool, arguments: dict[str, Any], title: str) -> str:
        if len(outcome.jobs) + len(outcome.proposals) >= 5:
            raise bridge.ToolError("five jobs are enough for one answer")
        try:
            found, why = await _call(app, session, tool, arguments)
        except Exception:
            outcome.unsure = True
            raise
        outcome.unsure = outcome.unsure or why == NO_JOB
        if found is None:
            outcome.proposals.append(
                {"title": title, "tool": tool.name, "arguments": arguments, "not_prepared": why}
            )
            raise bridge.ToolError(f"Not prepared: {why}")
        job = _job(found, origin)
        outcome.jobs.append(job)
        if tool.host_access or tool.application_access:
            return f"Scoped job {job['id']}: {job['title']} (state {job['state']})."
        return (
            f"Prepared job {job['id']}: {job['title']} (state {job['state']}). It waits until "
            "a person approves it in OpsTend; nothing has happened yet."
        )

    mode = Mode.EDIT if prepare else Mode.READ
    zorec = rt.zorec()
    zorec.capabilities = set(zorec.capabilities) - ONLY_IN_THE_APP
    toolbox = Toolbox(
        app,
        session,
        rt.audit.record,
        prepare=prepare_now if allowed else None,
        propose_only=look_only,
    )
    answer: Answer = await zorec.ask(
        question, mode=mode, lang=session.lang, history=history, toolbox=toolbox, agent=True
    )
    for proposed in answer.actions:
        name = proposed.tool or proposed.action
        if allowed:
            found, why = await _prepare(app, session, proposed)
            if found is not None:
                outcome.jobs.append(_job(found, origin))
                continue
        else:
            why = tr("This access may only look.") if look_only else ""
            why = why or tr("Ask with prepare to have it prepared as a job.")
        proposal = {
            "title": proposed.title,
            "tool" if proposed.tool else "action": name,
            "arguments": proposed.params,
            "not_prepared": why,
        }
        if look_only:
            proposal["page"] = f"{origin}/{_page(rt, name, proposed.params)}"
        outcome.proposals.append(proposal)
    text = answer.text
    if prepare:
        facts = _facts(outcome, look_only, origin)
        # A model may have said it prepared what failed; the rules' own texts never do.
        claims = allowed and outcome.proposals and answer.source != "rules"
        text = facts if claims else f"{text}\n\n{facts}".strip()
    elif answer.notice and not outcome.proposals:
        text = f"{text}\n\n{answer.notice}"
    result: dict[str, Any] = {
        "text": text,
        "source": answer.source,
        "model": answer.model,
        "used": answer.used,
        "mode": "prepare" if allowed else "read",
        "jobs": outcome.jobs,
        "proposals": outcome.proposals,
        "links": [
            {"label": link.label, "url": f"{origin}/{link.href.lstrip('/')}"}
            for link in answer.links
        ],
    }
    if outcome.jobs:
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
            "jobs": [j["id"] for j in outcome.jobs],
            "proposed": len(outcome.proposals),
            "source": answer.source,
            "model": answer.model,
        },
    )
    return dump(result)


# What an AI access asked with a `request_id`, and what came of it: a program that lost
# the answer (or was stopped after Zorec had prepared a job) asks again with the same ID
# and gets the same answer, never a second job.
ASKS = "zorec_ask"
ASK_KEPT_SECONDS = 7 * 86400
_ask_locks: dict[str, asyncio.Lock] = {}


def _asked_since(rt: Runtime, session: Session, started: str, origin: str) -> list[dict[str, Any]]:
    """The jobs this access has requested since `started` (an earlier attempt's work)."""
    return [
        _job(job.model_dump(mode="json"), origin)
        for job in rt.engine.list()
        if job.requested_by == session.user and job.created_at.isoformat() >= started
    ]


async def once(
    rt: Runtime,
    session: Session,
    request_id: str,
    question: str,
    prepare: bool,
    run: Callable[[], Any],
) -> dict[str, Any]:
    """Answer `request_id` once: the stored answer on a repeat, the jobs found after an
    attempt that was cut off, and an error if the ID belongs to another question."""
    key = f"{session.api_token_id or session.name}:{request_id}"
    origin = session.origin.rstrip("/")
    lock = _ask_locks.setdefault(key, asyncio.Lock())
    async with lock:
        kept = rt.store.get(ASKS, key)
        if kept is not None:
            if kept["question"] != question or kept["prepare"] != prepare:
                raise HTTPException(
                    409, tr("This request ID already belongs to a different question.")
                )
            if kept.get("result") is not None:
                return {**kept["result"], "replayed": True}
            jobs = _asked_since(rt, session, kept["started"], origin)
            result = {
                "text": tr(
                    "An earlier attempt of this request was cut off. Zorec was not asked "
                    "again; these are the jobs it had prepared."
                ),
                "source": "request",
                "model": None,
                "used": [],
                "mode": "prepare" if prepare else "read",
                "jobs": jobs,
                "proposals": [],
                "links": [],
                "replayed": True,
                "interrupted": True,
            }
            rt.store.put(ASKS, key, {**kept, "result": result})
            return result
        started = utcnow().isoformat()
        stale = utcnow().timestamp() - ASK_KEPT_SECONDS
        for old in rt.store.list(ASKS):
            if old.get("at", 0) < stale:
                rt.store.delete(ASKS, old["key"])
        record = {
            "key": key,
            "at": utcnow().timestamp(),
            "question": question,
            "prepare": prepare,
            "started": started,
            "access": session.name,
            "result": None,
        }
        rt.store.put(ASKS, key, record)
        try:
            result = await run()
        except BaseException:
            # Nothing was prepared: the same ID may ask again. Otherwise it stays, so a
            # repeat reports the jobs instead of preparing them a second time.
            if not _asked_since(rt, session, started, origin):
                rt.store.delete(ASKS, key)
            raise
        rt.store.put(ASKS, key, {**record, "result": result})
        return result
