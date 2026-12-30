"""API for Zorec's AI settings, permissions, providers and the model search."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import asdict, replace
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.responses import StreamingResponse
from starlette.types import Message

from opstend import i18n, settings_change
from opstend.api import settings_index_api
from opstend.api.console_api import parse_target, shell_on
from opstend.core.host_names import name_of
from opstend.core.jobs import Job, Step
from opstend.core.policy import PRESETS as POLICY_PRESETS
from opstend.core.policy import preset as policy_preset
from opstend.i18n import tr, trn
from opstend.settings_index import GROUPS, same_server
from opstend.zorec import agents, answering, steps
from opstend.zorec.answering import Left, Watched
from opstend.zorec.assistant import ConsoleAnswer, console_help
from opstend.zorec.commands import Decision, classify, decide, redact
from opstend.zorec.page import Page
from opstend.zorec.providers import (
    PRESETS,
    ModelInfo,
    OpenAICompatible,
    ProviderConfig,
    ProviderError,
    build,
)
from opstend.zorec.reasons import reason
from opstend.zorec.settings import (
    SHARE_TYPED,
    AISettings,
    Capability,
    catalog,
    share_typed_effect,
    shares_typed,
    status,
)

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class SettingsChange(BaseModel):
    settings: dict[str, Any]  # AISettings as returned by GET (with has_key flags)
    api_keys: dict[str, str] = Field(default_factory=dict)  # provider id -> key (write-only)


class ShareTyped(BaseModel):
    on: bool = Field(description="Whether Zorec's language model may read typed text.")


class ProviderTest(BaseModel):
    provider: ProviderConfig
    api_key: str | None = None
    list_only: bool = Field(default=False, description="List models without asking for an answer.")


class PresetChoice(BaseModel):
    preset: str


class RunCommand(BaseModel):
    target: str = Field(max_length=200)
    command: str = Field(max_length=4000)
    confirmed: bool = False  # the person clicked "Run"


class ConsoleQuestion(BaseModel):
    target: str = Field(max_length=200)
    question: str = Field(max_length=2000)
    output: str = Field(default="", max_length=400_000)
    history: list[dict[str, str]] = Field(default_factory=list, max_length=12)


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=8000)


class AgentAsk(BaseModel):
    question: str = Field(min_length=1, max_length=2000, description="The question or task")
    prepare: bool = Field(
        default=False,
        description="Prepare the jobs Zorec proposes; they wait for a person's approval. "
        "Needs an access that may prepare changes.",
    )
    history: list[Turn] = Field(
        default_factory=list, max_length=20, description="Earlier turns of this conversation"
    )
    request_id: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_-]{12,80}$",
        description="Durable ID of this question. Asking again with the same ID returns the "
        "same answer and never prepares a second job.",
    )


def describe_target(rt: Runtime, target: str) -> str:
    """Where the console runs, so Zorec proposes commands that exist there."""
    kind, _, rest = target.partition(":")
    if kind == "host":
        host = rt.store.get("host", rest) or {}
        apps = [w["name"] for w in rt.store.list("workload") if w.get("host_id") == rest]
        return (
            f"a root shell on the host {name_of(rt.store, rest)} ({host.get('os', 'Linux')}; "
            f"tools: {', '.join(host.get('tags', [])) or 'unknown'}). Applications run there as "
            f"Podman containers ({', '.join(apps) or 'none'}); use podman, not docker."
        )
    host_id, _, name = rest.rpartition(":")
    for w in rt.store.list("workload"):
        for svc in w.get("services", []):
            if f"{w['id']}-{svc['name']}" == name:
                ports = ", ".join(
                    f"{p['container']}/{p.get('protocol', 'tcp')}" for p in svc.get("ports", [])
                )
                return (
                    f"a shell INSIDE the container {name} (service {svc['name']} of the application "
                    f"{w['name']}, image {svc.get('image')}, listens on {ports or 'no ports'}) on host "
                    f"{host_id}. There is no podman or docker in here and possibly no curl or wget; "
                    "use what the image has (ps, ls, cat, the app's own tools) and 127.0.0.1 for its ports."
                )
    return f"a shell inside the container {name} on host {host_id}; no podman or docker in here."


def reached(rt: Runtime, target: str) -> list[dict[str, Any]]:
    """The applications a console target reaches: the one whose container it is, or every
    application on the host (a host shell, or a container OpsTend does not know)."""
    try:
        host_id, agent = parse_target(target)
    except ValueError:
        return []
    on_host = [w for w in rt.store.list("workload") if w.get("host_id") == host_id]
    name = agent.removeprefix("container:")
    if agent != "host":
        own = [
            w
            for w in on_host
            if any(f"{w['id']}-{svc['name']}" == name for svc in w.get("services", []))
        ]
        return own or on_host
    return on_host


async def known_values(rt: Runtime, target: str) -> list[str]:
    """The values of the secrets of the applications the console reaches, to take out of
    what goes to the model. A secret that cannot be read now (OpenBao unreachable) makes
    this refuse: better no output for Zorec than output with a value in it."""
    out = []
    for w in reached(rt, target):
        for secret_id in sorted(set(w.get("secrets", {}).values())):
            try:
                out.append(str(await asyncio.to_thread(rt.vault.reveal, secret_id)))
            except KeyError:  # gone: there is no value to print
                continue
            except Exception as exc:
                raise HTTPException(
                    503,
                    tr(
                        "Zorec gets no console output while the secrets of {app} cannot be "
                        "read: without them it cannot take them out of the output. Try again "
                        "when OpenBao answers.",
                        app=w.get("name", w["id"]),
                    ),
                ) from exc
    return out


async def seen_page(rt: Runtime, raw: dict[str, Any] | None) -> tuple[Page, list[str]]:
    """What of the open page Zorec's model may see, and the secret values that were looked
    for: those of every application the page names. While one of them cannot be read
    (OpenBao unreachable) Zorec still answers, without the values the page shows."""
    text = json.dumps(raw or {}, ensure_ascii=False)
    named = [
        w
        for w in rt.store.list("workload")
        if w["id"] in text or (w.get("name") or w["id"]) in text
    ]
    ids = sorted({sid for w in named for sid in w.get("secrets", {}).values()})
    found = await asyncio.gather(
        *(asyncio.to_thread(rt.vault.reveal, sid) for sid in ids), return_exceptions=True
    )
    known = [str(v) for v in found if not isinstance(v, BaseException)]
    # A secret that is gone (KeyError) has no value a page could show.
    blind = any(isinstance(v, BaseException) and not isinstance(v, KeyError) for v in found)
    page = await asyncio.to_thread(
        Page.read, raw, known, share_typed=shares_typed(rt.store), blind=blind
    )
    return page, known


def public(ai: AISettings) -> dict[str, Any]:
    data = ai.model_dump(mode="json")
    for p in data["providers"]:
        p["has_key"] = bool(p.pop("secret_id", None))
    return data


@contextlib.asynccontextmanager
async def leaving(request: Request) -> AsyncIterator[Watched]:
    """Says whether the person stopped waiting for this answer. `Request.is_disconnected`
    does not: behind an HTTP middleware it never sees the connection close. So one task
    waits for that message while the answer is written; the body must be read already."""

    async def message() -> Message:
        return await request.receive()

    closed = asyncio.create_task(message())
    try:
        yield Watched(closed)
    finally:
        closed.cancel()


log = logging.getLogger("opstend.api")

KEEPALIVE = 10  # seconds of silence after which a stream says that it lives
_working: set[asyncio.Task[None]] = set()  # kept until done: a started tool call ends


def shown_name(store: Any, ident: str) -> str:
    """What a person calls the object of this id, or nothing for an id that is none."""
    if store.get("host", ident):
        return str(name_of(store, ident))
    for kind, key in (("workload", "name"), ("service", "name"), ("job", "title")):
        if doc := store.get(kind, ident):
            return str(doc.get(key) or "")
    return ""


def streamed(
    answer: Callable[[Callable[[], Awaitable[bool]]], Awaitable[dict[str, Any]]],
    named: Callable[[str], str],
    lang: str,
) -> StreamingResponse:
    """The same question as lines of JSON: what is being done, then the answer. Closing
    the connection stops it: nobody is asked any more, what began ends."""

    async def lines() -> AsyncIterator[str]:
        said: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        left: asyncio.Future[Any] = asyncio.get_running_loop().create_future()

        async def work() -> None:
            steps.current.set(steps.Steps(said.put_nowait, named))
            i18n.current.set(lang)  # this task's own, also for what fails outside the answer
            try:
                said.put_nowait({**await answer(answering.Watched(left)), "type": "answer"})
            except Left:
                pass
            except HTTPException as exc:  # a refusal says why, as without the stream
                said.put_nowait({"type": "error", "status": exc.status_code, "detail": exc.detail})
            except Exception:
                log.exception("a question to Zorec failed")
                detail = tr("The question failed.")
                said.put_nowait({"type": "error", "status": 500, "detail": detail})
            finally:
                said.put_nowait(None)

        task = asyncio.create_task(work())
        _working.add(task)
        task.add_done_callback(_working.discard)
        try:
            while True:
                try:
                    line = await asyncio.wait_for(said.get(), KEEPALIVE)
                except TimeoutError:
                    line = {"type": "keepalive"}
                if line is None:
                    return
                token = i18n.current.set(lang)
                try:
                    line = i18n.localize(line)
                finally:
                    i18n.current.reset(token)
                yield json.dumps(line, ensure_ascii=False) + "\n"
        finally:
            if not left.done():
                left.set_result({"type": "http.disconnect"})

    return StreamingResponse(
        lines(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"}
    )


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    admin: Callable[..., Any],
    dump: Callable[[Any], Any],
    automation: Callable[..., Any],
) -> None:
    @app.get("/api/zorec/status")
    async def zorec_status(_: Any = Depends(viewer)) -> dict[str, Any]:
        """Whether AI is on, which model answers and what Zorec may do."""
        ai = rt.ai
        return {
            **dump(status(ai)),
            "enabled": ai.enabled,
            "share_typed": shares_typed(rt.store),
            "capabilities": sorted(c.value for c in Capability if ai.allowed(c)),
            "execution": ai.execution.model_dump(mode="json"),
            "kill_switch": rt.policy.kill_switch,
        }

    @app.get("/api/zorec/settings")
    async def get_settings(_: Any = Depends(admin)) -> dict[str, Any]:
        """The AI settings (API keys are never returned), provider presets and the permission
        catalog.
        """
        history = json.loads(rt.store.meta("zorec.selection") or "[]")
        return {
            "settings": public(rt.ai),
            "share_typed": shares_typed(rt.store),
            "status": dump(status(rt.ai)),
            "catalog": dump(catalog()),
            "presets": [
                {**asdict(p), "label": tr(p.label), "note": tr(p.note) if p.note else ""}
                for p in PRESETS.values()
            ],
            "selection": {"running": rt._selection_running, "history": history[-5:]},
            "policy_presets": list(POLICY_PRESETS),
        }

    @app.put("/api/zorec/settings")
    async def put_settings(body: SettingsChange, request: Request, s: Any = Depends(admin)) -> Any:
        """Change the AI settings: prepares a job (`202`). New API keys are encrypted. Whether
        the model may read typed text is not one of them: that is changed by a job of its own
        (`POST /api/zorec/share-typed`).
        """
        raw = dict(body.settings)
        if "share_typed" in raw or SHARE_TYPED in raw:
            raise HTTPException(
                422,
                tr(
                    "Whether Zorec's model may read typed text is changed by a job, not saved "
                    "with the other settings."
                ),
            )
        raw["providers"] = [
            {k: v for k, v in p.items() if k not in ("has_key", "secret_id")}
            for p in raw.get("providers", [])
        ]
        named = {str(p.get("id")) for p in raw["providers"]}
        return await settings_index_api.replace(
            rt, request, s, "ai", raw,
            lambda: {"settings": public(rt.ai), "status": dump(status(rt.ai))},
            secrets={f"ai/keys/{k}": v for k, v in body.api_keys.items() if v and k in named},
        )  # fmt: skip

    @app.post("/api/zorec/share-typed")
    async def share_typed(body: ShareTyped, s: Any = Depends(admin)) -> Any:
        """Prepare the job that lets Zorec's language model read what is typed into fields, or
        that stops it (off by default). Secrets and passwords stay out in every case. The job
        waits for an administrator's approval.
        """
        effect = share_typed_effect(body.on)
        return dump(
            await rt.engine.preview(
                Job(
                    title=effect,
                    category="deploy",
                    target="zorec",
                    requested_by=s.user,
                    steps=[Step(action=SHARE_TYPED, params={"on": body.on})],
                )
            )
        )

    @app.post("/api/zorec/providers/test")
    async def test_provider(body: ProviderTest, _: Any = Depends(admin)) -> dict[str, Any]:
        """List models or try a model provider before saving it."""
        cfg = body.provider
        key = body.api_key
        if not key:
            stored = rt.ai.provider(cfg.id)
            # The stored key only for the server it was given for; for another address
            # the person enters the key again.
            if stored and stored.secret_id and same_server(stored, cfg):
                key = rt.vault.reveal(stored.secret_id)
        try:
            provider = build(cfg, key)
        except ProviderError as exc:
            address = (cfg.url or "").rstrip("/")
            said = reason(exc, address=address, command=cfg.command or "")
            return {"ok": False, "error": said, "models": [], "catalog": [], "reply": None}
        # What the provider was given, so a reason can name it without repeating its words.
        given = {"address": str(getattr(provider, "url", "")), "command": cfg.command or ""}
        models: list[str] = []
        catalog_info: list[ModelInfo] = []
        error: str | None = None
        try:
            if isinstance(provider, OpenAICompatible):
                catalog_info = await provider.catalog()
                models = [m.id for m in catalog_info]
            else:
                models = await provider.models()
        except ProviderError as exc:
            error = reason(exc, **given)
        listed = [
            {
                "id": m.id,
                "backend": m.backend,
                "state": m.catalog_state,
                "access": m.catalog_access,
                "checked_at": m.catalog_checked_at,
            }
            for m in catalog_info
            if m.catalog_state is not None
        ]
        if body.list_only:
            return {
                "ok": error is None,
                "error": error,
                "models": models,
                "catalog": listed,
                "reply": None,
            }
        if not cfg.model and models:
            cfg.model = models[0]
        reply = None
        if cfg.model:
            try:
                r = await provider.complete(
                    "Reply with exactly: OK", [{"role": "user", "content": "Ping"}], 16
                )
                reply = {"text": r.text[:80], "model": r.model, "seconds": round(r.seconds, 1)}
            except ProviderError as exc:
                error = reason(exc, **given)
        return {
            "ok": reply is not None,
            "error": error,
            "models": models,
            "catalog": listed,
            "reply": reply,
        }

    @app.post("/api/zorec/selection", status_code=202)
    async def start_selection(s: Any = Depends(admin)) -> dict[str, Any]:
        """Start the automatic model search now."""
        if rt._selection_running:
            raise HTTPException(409, tr("A model search is already running."))
        if not rt.ai.enabled:
            raise HTTPException(409, tr("Turn on AI first."))

        async def run() -> None:
            try:
                await rt.run_selection(s.user)
            except Exception as exc:  # reported through the history and the log
                rt.publish({"type": "zorec.selection", "error": i18n.said(exc)})
            rt.publish({"type": "zorec.selection", "done": True})

        rt._tasks.append(asyncio.create_task(run()))
        return {"running": True}

    @app.get("/api/zorec/selection")
    async def get_selection(_: Any = Depends(admin)) -> dict[str, Any]:
        """The state and recent results of the automatic model search."""
        history = json.loads(rt.store.meta("zorec.selection") or "[]")
        return {"running": rt._selection_running, "history": history[-5:]}

    limiter = agents.Limiter()

    @app.post("/api/zorec/agent")
    async def ask_for_an_agent(body: AgentAsk, s: Any = Depends(viewer)) -> Any:
        """Ask Zorec as an AI access over MCP or A2A, or as a scoped REST host or application management
        token. With `prepare`, Zorec can submit jobs within the caller's permissions.
        Scoped host and application requests can run under server policy.
        At most 20 questions per access in 5 minutes.
        """
        if not s.ai:
            if not s.api_token_id or not (s.host_access or s.application_access):
                raise HTTPException(
                    403, tr("This is for AI programs. People ask Zorec in the app.")
                )
            s = replace(s, ai=True, via="api")
        if not rt.ai.allowed(Capability.AGENTS):
            raise HTTPException(
                403,
                tr("Zorec does not answer other AI programs. Allow it in Settings → Zorec & AI."),
            )

        async def run() -> Any:
            if not limiter.allow(s.name):
                raise HTTPException(
                    429,
                    tr(
                        "Zorec answers at most {questions} in {minutes} for one AI access. Wait a "
                        "moment.",
                        questions=trn("{count} question", "{count} questions", count=limiter.limit),
                        minutes=trn(
                            "{minutes} minute",
                            "{minutes} minutes",
                            minutes=round(limiter.window / 60),
                            by="minutes",
                        ),
                    ),
                )
            return await agents.delegate(
                app,
                rt,
                s,
                body.question,
                prepare=body.prepare,
                history=[t.model_dump() for t in body.history],
                dump=dump,
            )

        if body.request_id:
            return await agents.once(rt, s, body.request_id, body.question, body.prepare, run)
        return await run()

    @app.post("/api/zorec/console")
    async def console_question(
        body: ConsoleQuestion, request: Request, s: Any = Depends(admin)
    ) -> Any:
        """`@zorec` in a console: explain the output and propose commands, which run only when you
        press Enter.
        """
        if not rt.ai.allowed(Capability.CONSOLE):
            raise HTTPException(
                403, tr("Zorec may not work in consoles. Allow it in Settings → Zorec & AI.")
            )
        known = await known_values(rt, body.target)
        answer = ConsoleAnswer("", [])  # stays when nobody waits for it any more
        async with leaving(request) as gone:
            with contextlib.suppress(Left):
                answer = await console_help(
                    rt.provider,
                    redact(body.question, known),
                    describe_target(rt, body.target),
                    redact(body.output, known),
                    s.lang,
                    [{**t, "content": redact(t.get("content", ""), known)} for t in body.history],
                    mode=rt.ai.execution.console,
                    kill_switch=rt.policy.kill_switch,
                    gone=gone,
                )
        rt.audit.record(
            s.user,
            "zorec.console",
            body.target,
            detail={
                "question": body.question[:200],
                "proposed": [c["command"] for c in answer.commands],
            },
        )
        return dump(answer)

    @app.post("/api/zorec/run")
    async def run_command(body: RunCommand, s: Any = Depends(admin)) -> dict[str, Any]:
        """Run a command Zorec proposed in the chat, if the settings allow it."""
        ai = rt.ai
        if not ai.allowed(Capability.EXECUTE) or ai.execution.chat == "off":
            raise HTTPException(
                403,
                tr("Zorec may not run commands from the chat. Allow it in Settings → Zorec & AI."),
            )
        kind = classify(body.command)
        decision = decide(ai.execution.chat, kind, rt.policy.kill_switch)
        if decision == Decision.BLOCKED:
            raise HTTPException(
                403, tr("This command is blocked: it could destroy data or weaken security.")
            )
        if decision == Decision.CONFIRM and not body.confirmed:
            raise HTTPException(409, tr("This command needs your confirmation."))
        known = await known_values(rt, body.target)
        try:
            out = await shell_on(rt, body.target, body.command)
        except (ValueError, LookupError, PermissionError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc
        # The chat shows the output and sends it back to the model: keys stay out.
        out = {
            **out,
            "stdout": redact(out.get("stdout", ""), known),
            "stderr": redact(out.get("stderr", ""), known),
        }
        rt.audit.record(
            s.user,
            "zorec.run",
            body.target,
            detail={
                "command": body.command[:500],
                "kind": kind,
                "code": out.get("code"),
                "confirmed": body.confirmed,
            },
        )
        return {**out, "kind": kind}

    @app.post("/api/policy/preset")
    async def apply_preset(
        body: PresetChoice, request: Request, s: Any = Depends(automation)
    ) -> Any:
        """Apply an automation preset: `careful`, `balanced` or `full`. Prepares a job (`202`).
        With an API token only when an administrator allowed it (`PUT /api/tokens/settings`).
        """
        if body.preset not in POLICY_PRESETS:
            raise HTTPException(422, tr("Unknown preset"))
        ai = GROUPS["ai"].read(rt, "")
        ai["capabilities"][Capability.RUN.value] = body.preset == "full"
        policy = policy_preset(body.preset, rt.policy).model_dump(mode="json")
        changes = [
            settings_change.compared(rt, GROUPS[group], "", doc)
            for group, doc in (("automation", policy), ("ai", ai))
        ]
        return await settings_index_api.answer(
            rt, request, s, changes, lambda: dump(rt.policy), reviewed=("automation",)
        )
