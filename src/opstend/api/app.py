"""HTTP API and web app server."""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi import Path as ApiPath
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, SecretStr
from starlette.routing import Route

from opstend import (
    __version__,
    accounts,
    actions,
    directory,
    directory_groups,
    directory_realm,
    directory_setup,
    directory_vm,
    i18n,
    openbao,
    secretstore,
    settings_change,
    system_services,
    web_apps,
    webtls,
)
from opstend import metrics as opstend_metrics
from opstend import setup as first_start
from opstend.adapters.base import Capability
from opstend.ai_tools import a2a, bridge
from opstend.ai_tools import catalog as tools_catalog
from opstend.ai_tools import http as mcp_http
from opstend.ai_tools import server as mcp_server
from opstend.api import account as account_api
from opstend.api import (
    ai_keys_api,
    apps_api,
    browser_cache,
    build_sources_api,
    carrier_api,
    catalog_sources_api,
    console_api,
    containers_api,
    core_move_api,
    deprecation,
    diagnose_api,
    emergency_api,
    entry_api,
    guide_api,
    host_storage_api,
    memory_api,
    model_service_api,
    network_sources_api,
    onboarding_api,
    panel_api,
    person_binding_api,
    proof,
    proxmox_api,
    relocate_api,
    secrets_api,
    settings_index_api,
    setup_restore,
    subscriptions_api,
    token_settings,
    unchanged,
    update_reviews_api,
    validation,
    vulnerability_api,
    zorec_api,
)
from opstend.api import builds as builds_api
from opstend.api import disaster as disaster_api
from opstend.api import identity as identity_api
from opstend.api import island as island_api
from opstend.api import notifications as notifications_api
from opstend.api import offsite as offsite_api
from opstend.api import storage as storage_api
from opstend.api import users as users_api
from opstend.api import workloads as workloads_api
from opstend.api.asking import bearer_value, by_program, in_person
from opstend.api.auth import (
    RANK,
    SESSIONS_FILE,
    Role,
    Session,
    Sessions,
    api_token_session,
    check_password,
    hash_password,
    new_api_token,
    parse_api_token,
)
from opstend.api.forwarded import ForwardedFor
from opstend.api.names import by_id_or_name
from opstend.builder import sources, webdocs
from opstend.cluster import controllers, follow, moved, rollout, vote_notes, webauthority
from opstend.cluster.consensus import NotLeader
from opstend.cluster.enrollment import EnrollmentError
from opstend.cluster.node import web_routes
from opstend.cluster.placement import ROLES
from opstend.config import DirectoryMode
from opstend.core import starting
from opstend.core.audit import condensed
from opstend.core.jobs import (
    DRAFTED_BY,
    PERSON,
    Job,
    JobError,
    JobState,
    NeedsAPerson,
    Refused,
    Step,
    asks,
    needs_a_person,
)
from opstend.core.models import GuestKind, Health, Host, NodeState, Platform
from opstend.core.policy import Category, Policy
from opstend.core.store import StaleKey
from opstend.deploy import analyzer
from opstend.deploy.spec import validate
from opstend.disaster import audit_archive, auditlogs
from opstend.disaster import copies as state_copies
from opstend.entry import service as entry_service
from opstend.i18n import tr, trn
from opstend.network import graph as netgraph
from opstend.network import modules as network_modules
from opstend.network import plantuml
from opstend.onboarding import host_changes
from opstend.runtime import Runtime
from opstend.secrets import MissingKey
from opstend.security import fleet as security_scan
from opstend.security import names as security_names
from opstend.selfmanage import backups as backup_plans
from opstend.selfmanage import computers, own_update
from opstend.settings_index import GROUPS
from opstend.state import Fleet
from opstend.updates import host_mode, host_way_back, releases, selfupdate
from opstend.workloads import guest_door, holdback, operations, subscribed
from opstend.workloads.holdback import HeldBack
from opstend.workloads.models import Workload
from opstend.zorec import answering
from opstend.zorec.assistant import Mode
from opstend.zorec.commands import redact
from opstend.zorec.toolbox import Toolbox

log = logging.getLogger("opstend.api")

STATIC = Path(__file__).parent / "static"
COOKIE = "opstend_session"
# All a person with only the role `ai` reaches: their session and language, their account
# and their own API keys of the AI gateway (regular expressions over the path).
AI_PATHS = (
    r"/api/session(/lang)?",
    r"/api/account/.*",
    r"/api/ai-keys(/.*)?",
    r"/api/subscriptions/mine(/.*)?",
    r"/api/i18n(/.*)?",
)


# -- request models -------------------------------------------------------------


class SignIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    code: str = Field(default="", max_length=32)  # the second factor, when one is set up


class Login(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


class FirstAdmin(Login):
    code: str = Field(default="", max_length=40, description="The setup code of this installation")
    secrets: Literal["openbao", "own"] = Field(
        default="openbao",
        description="`openbao`: OpsTend runs OpenBao for the secrets by itself; `own`: your "
        "own OpenBao or Vault, entered under Settings, Secrets (nothing is installed)",
    )
    directory: DirectoryMode = Field(
        default="directory",
        description="Select Grethel Labs Directory, connect your own FreeIPA, or disable it",
    )


class NewToken(BaseModel):
    application_grants: list[operations.Grant] = Field(
        default_factory=list,
        max_length=50,
        description="Exact application IDs and allowed operations. Limits this operator token to application maintenance and read access.",
    )
    host_grants: list[host_changes.Grant] = Field(
        default_factory=list,
        max_length=50,
        description="Explicit host-management operations and exact node IDs or SSH targets.",
    )
    only: Literal["", "web-apps"] = Field(
        default="",
        description="`web-apps`: the token reads `GET /api/web-apps` and nothing else (with "
        "the role viewer), for a program that only shows a start page or bookmarks.",
    )
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,47}$")
    role: Role = Role.OPERATOR
    days: int = Field(default=90, ge=0, le=730, description="0: does not expire")
    kind: Literal["api", "ai"] = Field(
        default="api",
        description="`ai`: for an AI program. It works only on `/mcp`, cannot approve "
        "anything and has at most the operator role.",
    )


class JoinExisting(BaseModel):
    code: str = Field(default="", max_length=40, description="The setup code of this installation")
    connection_code: str = Field(
        max_length=2000, description="A connection code created on the existing OpsTend"
    )
    name: str = Field(default="", max_length=39, description="Optional other name for this node")


class Lang(BaseModel):
    lang: str


class GuestJob(BaseModel):
    action: str
    params: dict[str, Any] = Field(default_factory=dict)


class Approve(BaseModel):
    fingerprint: str | None = None
    # The proof a job asks for (`asks` of its steps), only from a signed-in administrator.
    password: SecretStr | None = Field(None, max_length=256, description="Your own password")
    compared: str | None = Field(None, max_length=128, description="The CA fingerprint")
    key: SecretStr | None = Field(None, max_length=4096, description="The key of the service")


class EndJob(BaseModel):
    fingerprint: str = Field(max_length=64)


class Reject(BaseModel):
    reason: str = ""


class StartIn(BaseModel):
    """When a job starts: now, in the next maintenance window, or at a time (`at`, ISO 8601;
    without an offset it is local time in the window's time zone)."""

    when: Literal["now", "window", "at"] = "now"
    at: str | None = Field(None, max_length=40)
    fingerprint: str | None = None


class StartJob(BaseModel):
    id: str
    fingerprint: str


class StartMany(BaseModel):
    when: Literal["now", "window", "at"] = "now"
    at: str | None = Field(None, max_length=40)
    jobs: list[StartJob] = Field(max_length=200)


class Explain(BaseModel):
    src: str
    dst: str
    port: int | None = None


class Ask(BaseModel):
    # Longer than a question or a result may be: what is too long is cut and said so
    # (`zorec.answering.asked`), never refused.
    question: str = Field(max_length=100_000)
    results: list[Annotated[str, Field(max_length=100_000)]] = Field(default=[], max_length=50)
    page: dict[str, Any] | None = None
    mode: Mode = Mode.READ
    history: list[dict[str, str]] = Field(default_factory=list, max_length=40)
    deeper: bool = False  # the model looks closer than the diagnosis that answered


class UpdateMode(BaseModel):
    updates: host_mode.Mode


class Analyze(BaseModel):
    repo: str | None = None
    name: str | None = None
    files: dict[str, str] | None = None


class WebAuthority(BaseModel):
    scope: Literal["fleet", "private", "exact"] = "fleet"
    # Short names of letters only, permitted only when a person asks for them.
    extra: list[str] = Field(default_factory=list, max_length=32)
    replace: bool = False  # a new authority, after its key was lost or taken


class RouterChoice(BaseModel):
    host_id: str
    enabled: bool = True


class BlockNetworks(BaseModel):
    source: str = Field(max_length=200)
    target: str = Field(max_length=200)


class UnblockNetworks(BaseModel):
    rule: str = Field(max_length=300)


class StepIn(BaseModel):
    action: str
    params: dict[str, Any] = Field(default_factory=dict)


class JobIn(BaseModel):
    title: str = Field(max_length=200)
    target: str = Field(max_length=200)
    reason: str = Field(default="", max_length=500)
    steps: list[StepIn] = Field(min_length=1, max_length=20)


class PrepareOffer(BaseModel):
    tool: str = Field(default="", max_length=60)
    arguments: dict[str, Any] = Field(default_factory=dict)
    # A button for a free action has no typed tool: it offers the job itself.
    job: JobIn | None = None


class ControllerChoice(BaseModel):
    may: bool


class RolloutRequest(BaseModel):
    targets: list[str] | None = None


# -- helpers --------------------------------------------------------------------


def as_known(hosts: list[Host], nodes: list[Any]) -> list[Host]:
    """Hosts as far as OpsTend knows them now. A host whose facts are stale, or whose
    OpsTend node is down, cannot be reached: its last health is no longer known, so it is
    shown as unknown instead of as healthy.
    """
    down = {n.host_id for n in nodes if n.state == NodeState.DOWN}
    out = []
    for h in hosts:
        gone = h.id in down or bool(h.observed and h.observed.is_stale())
        if gone and h.health not in (Health.UNKNOWN, Health.MAINTENANCE):
            h = h.model_copy(update={"health": Health.UNKNOWN})
        out.append(h)
    return out


def dump(obj: Any) -> Any:
    """JSON-ready data with every stored text rendered in the reader's language."""
    return i18n.localize(_raw(obj))


# What a job shows in this request (`subscribed.shower`): set by the app around each one.
_SHOWN_JOB: ContextVar[Callable[[dict[str, Any]], dict[str, Any]]] = ContextVar(
    "shown_job", default=lambda job: job
)


def _raw(obj: Any) -> Any:
    if isinstance(obj, Job):
        return _SHOWN_JOB.get()(obj.model_dump(mode="json"))
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="json")
    if isinstance(obj, list):
        return [_raw(o) for o in obj]
    if isinstance(obj, i18n.I18nStr):
        return obj
    if hasattr(obj, "__dataclass_fields__"):
        return {k: _raw(v) for k, v in obj.__dict__.items()}
    return obj


DEMO_REPOS = {
    "https://github.com/workshop/weather-station": {
        "compose.yaml": """services:
  web:
    build: .
    ports: ["8080:8080"]
    environment:
      DATABASE_URL: postgres://wetter@db/wetter
      API_TOKEN: ${API_TOKEN}
    depends_on: [db]
    healthcheck:
      test: ["CMD", "wget", "-qO-", "http://localhost:8080/health"]
  db:
    image: docker.io/library/postgres:17
    environment:
      POSTGRES_PASSWORD: ${DB_PASSWORD}
    volumes: ["pgdata:/var/lib/postgresql/data"]
volumes:
  pgdata: {}
""",
        ".env.example": "API_TOKEN=\nDB_PASSWORD=\nTZ=Europe/Berlin\n",
        "README.md": "# Weather station\n\nSee the [installation guide]"
        "(https://docs.example.org/weather-station/install).\n",
    },
}


# A documentation page in the demo, which reads no other web site.
DEMO_PAGES = {
    "https://docs.example.org/weather-station/install": webdocs.Fetched(
        url="https://docs.example.org/weather-station/install",
        title="Weather station - installation",
        text="# Installation\n\nThe web interface listens on port 8080 and answers /health.\n"
        "Set API_TOKEN to the token of your weather service.",
    )
}


async def demo_page(url: str) -> webdocs.Fetched:
    """The demo reads no other web site: only its own example page."""
    found = DEMO_PAGES.get(url.strip())
    if found is None:
        raise webdocs.PageError(tr("The demo reads no other web sites."))
    return found


async def fetch_repo(url: str) -> tuple[dict[str, str], str | None]:
    """Read the declarative files and documentation of an exact source revision."""
    try:
        return await sources.fetch_public(url)
    except sources.SourceError as exc:
        raise HTTPException(422, str(exc)) from exc


def _named_tunnels(f: Fleet) -> list[dict[str, Any]]:
    """The tunnels with the names of both ends: a host or device OpsTend knows, or what the
    VPN calls the other side."""
    names = {h.id: h.name for h in f.hosts()} | {d.id: d.name for d in f.devices()}

    def name(end: str) -> str:
        if end in names:
            return names[end]
        for prefix in ("vpn-peer:", "unifi-vpn-peer:"):
            end = end.removeprefix(prefix)
        return end

    out = dump(f.tunnels())
    for t in out:
        t["a_name"], t["b_name"] = name(t["a_host"]), name(t["b_host"])
    return out


def build_app(rt: Runtime, sessions: Sessions | None = None) -> FastAPI:
    # Kept on this node, so that a restart or a self-update signs nobody out (the demo
    # keeps nothing).
    if sessions is None:
        sessions = Sessions(path=None if rt.demo else rt.data_dir / SESSIONS_FILE)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await rt.start()
        async with app.state.mcp.manager.run():
            yield
        await rt.stop()

    app = FastAPI(
        title="OpsTend",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )

    validation.install(app, setup_restore.PATHS)

    @app.exception_handler(JobError)
    async def job_refused(_request: Request, exc: JobError) -> JSONResponse:
        # Raised with a sentence written for people, e.g. for something not possible yet.
        reason = exc.args[0] if exc.args else ""
        return JSONResponse({"detail": i18n.localize(reason)}, status_code=409)

    @app.exception_handler(httpx.TransportError)
    async def server_silent(_request: Request, exc: httpx.TransportError) -> JSONResponse:
        # A server OpsTend asked while answering this did not answer: say which, not 500.
        log.warning("a server did not answer", exc_info=exc)
        return JSONResponse({"detail": i18n.localize(i18n.said(exc))}, status_code=502)

    @app.exception_handler(MissingKey)
    async def secrets_not_ready(_request: Request, exc: MissingKey) -> JSONResponse:
        # A secret this node cannot open now, or one that belongs in OpenBao before OpenBao
        # is set up (`NotReady`): the text says why.
        reason = exc.args[0] if exc.args else ""
        return JSONResponse({"detail": i18n.localize(reason)}, status_code=409)

    @app.exception_handler(openbao.Unavailable)
    async def openbao_down(_request: Request, exc: openbao.Unavailable) -> JSONResponse:
        return JSONResponse(
            {
                "detail": i18n.localize(
                    tr(
                        "OpenBao, which keeps the secrets, cannot take this now ({reason}). "
                        "Nothing was changed; try again once it is back.",
                        reason=i18n.said(exc),
                    )
                )
            },
            status_code=503,
        )

    @app.exception_handler(HeldBack)
    async def held_back(_request: Request, exc: HeldBack) -> JSONResponse:
        # Something that waits for every node to be updated; it says which.
        return JSONResponse({"detail": i18n.localize(exc.args[0])}, status_code=409)

    @app.exception_handler(StaleKey)
    async def key_replaced(_request: Request, _exc: StaleKey) -> JSONResponse:
        return JSONResponse(
            {"detail": tr("The key for stored secrets was just replaced. Please try again.")},
            status_code=409,
        )

    @app.exception_handler(NotLeader)
    async def leadership_changing(_request: Request, _exc: NotLeader) -> JSONResponse:
        if rt.island.cut_off:
            return JSONResponse({"detail": island_api.needs_cluster()}, status_code=503)
        if not rt.raft.has_quorum:
            return JSONResponse(
                {
                    "detail": tr(
                        "Too many controllers cannot be reached, so nothing can be changed. "
                        "If they do not come back, see Settings, OpsTend backup."
                    )
                },
                status_code=503,
            )
        return JSONResponse(
            {"detail": tr("The cluster is electing a new leader. Try again in a few seconds.")},
            status_code=503,
            headers={"Retry-After": "3"},
        )

    @app.middleware("http")
    async def security(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        _SHOWN_JOB.set(subscribed.shower(rt))
        bearer = bearer_value(request)
        # A tool call from inside this process (see ai_tools.bridge).
        bridged: Session | None = request.scope.get(bridge.SESSION)
        # With a token the cookie is ignored completely, so there is nothing to forge:
        # browsers never add an Authorization header to another site's request.
        session = bridged or (
            None if bearer is not None else live_session(request.cookies.get(COOKIE))
        )
        token = i18n.current.set(
            i18n.pick(request.headers.get("accept-language"), session.lang if session else None)
        )
        try:
            if (
                session is not None
                and session.role == Role.AI
                and (
                    request.url.path.startswith(("/api/", "/cluster/"))
                    or request.url.path in ("/mcp", "/metrics")
                )
                and not any(re.fullmatch(p, request.url.path) for p in AI_PATHS)
            ):
                return JSONResponse(
                    {
                        "detail": i18n.localize(
                            tr("Your role does not allow this. Ask an administrator.")
                        )
                    },
                    403,
                )
            if rt.restricted and not open_on_restricted(request):
                where = ", ".join(rt.controller_urls())
                text = tr(
                    "This machine only carries out what OpsTend decides. Open OpsTend at {addresses}.",
                    addresses=where,
                )
                return JSONResponse({"detail": i18n.localize(text)}, 403)
            if (
                bearer is None
                and bridged is None
                and request.url.path.startswith("/api/")
                and request.method not in ("GET", "HEAD")
                and request.url.path
                not in (
                    "/api/session",
                    "/api/setup",
                    "/api/setup/join",
                    *setup_restore.PATHS,
                    "/api/cluster/join",
                    carrier_api.PATH,  # proven by a key only this machine holds
                )
                # Proven by the signed link itself; the body is JSON, which a form on
                # another site cannot send.
                and not request.url.path.startswith("/api/approval-links/")
            ):
                if session is None or request.headers.get("x-csrf-token") != session.csrf:
                    return JSONResponse({"detail": "CSRF token missing or wrong"}, 403)
            response = await call_next(request)
            deprecation.mark(request, response)
        finally:
            i18n.current.reset(token)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        browser_cache.unkept(request, response)
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        return response

    def open_on_restricted(request: Request) -> bool:
        """What a machine at another site still answers in its web app: the app itself and
        where to go. Nobody signs in on the most exposed machine.
        """
        path = request.url.path
        if path == "/metrics":
            return False
        if not path.startswith("/api/") or path.startswith("/api/i18n"):
            return True
        return request.method == "GET" and path in ("/api/session", "/api/cluster/ca")

    def token_session(request: Request, value: str, kind: str = "api") -> Session:
        parsed = parse_api_token(value)
        record = rt.store.get("api_token", parsed[0]) if parsed else None
        found = None
        if parsed and record:
            owner = rt.store.get("user", record["created_by"])
            if owner is None and rt.demo:
                owner = {"role": Role.ADMIN}  # the demo account is not stored
            found = api_token_session(parsed[1], record, owner, time.time())
        if found is not None and record is not None and record.get("kind", "api") != kind:
            raise HTTPException(
                401,
                tr("This AI access works only over MCP, at /mcp.")
                if kind == "api"
                else tr("MCP needs an AI access, not an API token. Create one under API."),
            )
        if found is not None and found.role == Role.AI:
            found = None  # their own keys are made in the web app; a token opens nothing
        if found is None:
            address = request.client.host if request.client else "?"
            if not sessions.allow_login(f"token:{address}", limit=30):
                raise HTTPException(429, tr("Too many attempts. Wait five minutes."))
            raise HTTPException(401, tr("This API token is not valid or has expired."))
        found.lang = i18n.current.get()
        return found

    def live_session(token: str | None) -> Session | None:
        """The session, with the account as it is now: sessions live on one node, but
        removing or changing an account must count everywhere and at once.
        """
        s = sessions.get(token)
        if s is None or rt.restricted:
            return None
        user = rt.store.get("user", s.user)
        if user is None:
            if rt.demo:
                return s
        elif int(user.get("epoch", 0)) == s.epoch:
            s.role, s.name = Role(user["role"]), user["name"]
            return s
        sessions.drop(token)
        return None

    def current(request: Request) -> Session:
        bridged: Session | None = request.scope.get(bridge.SESSION)
        if bridged is not None:
            return bridged
        bearer = bearer_value(request)
        if bearer is not None:
            found = token_session(request, bearer)
            if found.only and (request.method, request.url.path) != ("GET", web_apps.PATH):
                raise HTTPException(403, tr("This access may only read the list of services."))
            return found
        s = live_session(request.cookies.get(COOKIE))
        if s is None:
            raise HTTPException(401, tr("Please sign in"))
        return s

    def role(minimum: Role) -> Callable[[Request], Session]:
        def check(request: Request) -> Session:
            s = current(request)
            if (
                s.application_access
                and request.method not in ("GET", "HEAD")
                and request.url.path
                not in (
                    operations.PATH,
                    "/api/zorec/agent",
                )
            ):
                raise HTTPException(
                    403, tr("This access can change only its granted application operations.")
                )
            # Whatever role a model's session claims, nothing of an administrator. The one
            # exception is Zorec for an administrator in the web app (`Session.zorec_admin`).
            most = s.role
            if s.ai and not s.zorec_admin:
                most = min(s.role, Role.OPERATOR, key=RANK.__getitem__)
            if RANK[most] < RANK[minimum]:
                raise HTTPException(403, tr("Your role does not allow this. Ask an administrator."))
            return s

        check.required_role = str(minimum)  # type: ignore[attr-defined]  # for the API docs
        return check

    viewer, operator, admin = role(Role.VIEWER), role(Role.OPERATOR), role(Role.ADMIN)
    anyone = role(Role.AI)  # every signed-in person, also one who only makes AI keys

    def insight(i: Any) -> dict[str, Any]:
        """An insight; a fix that real systems cannot carry out says so, and why."""
        d: dict[str, Any] = i.as_dict()
        fix = d.get("fix")
        if fix and not rt.demo and fix.get("action") in actions.NOT_YET_LIVE:
            d["fix"] = {**fix, "unavailable": actions.not_live_because(fix["action"])}
        return d

    def decided_by_a_person(s: Session) -> None:
        if s.ai:
            raise HTTPException(403, tr("An AI can prepare changes. A person approves them."))

    def session_json(s: Session) -> dict[str, Any]:
        return {
            "user": s.user,
            "name": s.name,
            "role": s.role,
            "csrf": s.csrf,
            "lang": s.lang,
            "demo": rt.demo,
            "version": __version__,
            "site": rt.store.meta("site.name") or "OpsTend",
            # This node was taken out of its cluster; what it shows no longer changes.
            "removed": rt.removed,
            "source": s.source,
            "island": island_api.banner(rt),
            # A self-update restarts this node's service soon: version and when.
            "restart": rt.restart_announced,
        }

    def set_cookie(resp: Response, s: Session, request: Request) -> None:
        resp.set_cookie(
            COOKIE,
            s.token,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
            path="/",
        )
        browser_cache.clear(request, resp)  # a new sign-in starts with an empty browser cache

    # -- session ---------------------------------------------------------

    @app.get("/api/session")
    async def get_session(request: Request, response: Response) -> dict[str, Any]:
        """Who is signed in. Without a session it tells whether this node is fresh (`setup`) or
        still receiving a cluster's data (`joining`).
        """
        if rt.restricted:
            return {
                "user": None,
                "setup": False,
                "joining": False,
                "managed_by": rt.controller_urls(),
                "node": {"name": rt.config.node.name, "address": rt.my_address()},
                "demo": False,
                "version": __version__,
                "removed": rt.removed,
                "island": island_api.banner(rt),
            }
        s = live_session(request.cookies.get(COOKIE))
        if s is None and rt.demo:
            s = sessions.create(
                "demo",
                "Demo",
                Role.ADMIN,
                i18n.pick(request.headers.get("accept-language")),
                int((rt.store.get("user", "demo") or {}).get("epoch", 0)),
            )
            set_cookie(response, s, request)
        # A session that ran out has no sign-out to empty the browser's cache with, and a
        # session from before an update never had one.
        elif browser_cache.never_cleared(request) or (s is None and COOKIE in request.cookies):
            browser_cache.clear(request, response)
        if s is None:
            return {
                "user": None,
                "setup": rt.fresh(),
                "joining": rt.joining(),
                "needs_code": not rt.demo,
                "node": {"name": rt.config.node.name, "address": rt.my_address()},
                "demo": rt.demo,
                "version": __version__,
                "removed": rt.removed,
                "oidc": app.state.oidc_public(),
                "island": island_api.banner(rt),
            }
        return session_json(s)

    @app.post("/api/session", response_model=None)
    async def login(body: SignIn, request: Request, response: Response) -> Any:
        """Sign in with user name and password, and a `code` when a second factor is set up
        (then a first request without it answers 401 with `second_factor: true`). Sets the
        session cookie and returns the CSRF token. Rate limited. Scripts should use an API
        token instead.
        """
        addr = request.client.host if request.client else "?"
        if not sessions.allow_login(addr):
            raise HTTPException(
                429,
                tr("Too many attempts. Wait five minutes."),
            )
        user = rt.store.get("user", body.username.lower())
        if not user or not check_password(body.password, user.get("password", "")):
            rt.audit.record(body.username, "session.login", "user", "refused")
            raise HTTPException(401, tr("Wrong user name or password"))
        if user.get("second_factor"):
            if not body.code:
                return JSONResponse(
                    {
                        "detail": i18n.localize(tr("Enter the code from your authenticator app.")),
                        "second_factor": True,
                    },
                    status_code=401,
                )
            # Counted per person too: codes are short, and addresses are easy to change.
            if not sessions.allow_login(f"second-factor:{user['id']}"):
                raise HTTPException(429, tr("Too many attempts. Wait five minutes."))
            if not await account_api.check_code(rt, user, body.code):
                rt.audit.record(user["id"], "session.second_factor", "user", "refused")
                return JSONResponse(
                    {"detail": i18n.localize(tr("That code is not right.")), "second_factor": True},
                    status_code=401,
                )
        s = sessions.create(
            user["id"],
            user["name"],
            Role(user["role"]),
            # An account that has no language of its own: the browser's.
            i18n.pick(request.headers.get("accept-language"), user.get("lang")),
            int(user.get("epoch", 0)),
        )
        set_cookie(response, s, request)
        rt.audit.record(
            s.user,
            "session.login",
            "user",
            detail={"from": request.client.host if request.client else ""},
        )
        return session_json(s)

    def claim(request: Request, code: str) -> None:
        """Only someone with the setup code may set up a fresh installation."""
        if not rt.fresh():
            raise HTTPException(409, tr("Setup is already done. Sign in instead."))
        if rt.demo:
            return
        address = request.client.host if request.client else "?"
        if not sessions.allow_login(f"setup:{address}"):
            raise HTTPException(429, tr("Too many attempts. Wait five minutes."))
        if not first_start.matches(rt.data_dir, code):
            rt.audit.record(address, "setup.refused", "node", "refused")
            raise HTTPException(
                403,
                tr("Wrong setup code. On this machine, `sudo opstend setup-code` shows it."),
            )

    @app.post("/api/setup/join")
    async def setup_join(body: JoinExisting, request: Request) -> dict[str, Any]:
        """Join an existing OpsTend and restart the node. It inherits the fleet's system services."""
        claim(request, body.code)
        if rt.demo:
            raise HTTPException(409, tr("The demo cannot join another OpsTend."))
        try:
            await rt.join_existing(body.connection_code.strip(), body.name.strip())
        except ValueError as exc:
            raise HTTPException(422, tr("That is not a valid connection code or name.")) from exc
        except EnrollmentError as exc:
            raise HTTPException(
                409, tr("The other OpsTend refused: {reason}", reason=exc.reason)
            ) from exc
        except (httpx.HTTPError, OSError) as exc:
            log.warning("joining failed: %s", exc)
            raise HTTPException(
                502,
                tr(
                    "The other OpsTend cannot be reached ({kind}). Check that this machine can reach it on the network.",
                    kind=type(exc).__name__,
                ),
            ) from exc
        asyncio.get_running_loop().call_later(1.0, rt.request_restart)
        return {"restarting": True}

    setup_restore.routes(app, rt, claim)

    @app.post("/api/setup")
    async def setup(body: FirstAdmin, request: Request, response: Response) -> dict[str, Any]:
        """Create the first administrator on a fresh node. Needs the node's setup code. OpsTend
        then sets OpenBao up for the secrets by itself, unless `secrets` is `own`. Grethel Labs
        Directory is selected by default. Choose `own` for external FreeIPA or `disabled`.
        """
        claim(request, body.code)
        try:
            hashed = hash_password(body.password)
        except ValueError as exc:
            raise HTTPException(422, tr("Use at least 12 characters")) from exc
        uid = body.username.lower()
        lang = i18n.pick(request.headers.get("accept-language"))
        await directory.select(rt, body.directory)
        # Record the fleet's choices before the account lets system-service setup begin.
        await secretstore.save(
            rt,
            secretstore.Settings(provider="managed", chosen_by=uid)
            if body.secrets == "openbao"
            else secretstore.Settings(provider="external", unseal="external"),
        )
        await rt.write(
            {
                "op": "put",
                "kind": "user",
                "id": uid,
                "data": {
                    "id": uid,
                    "name": body.username,
                    "role": Role.ADMIN,
                    "password": hashed,
                    # The language the setup page was shown in, not always German.
                    "lang": lang,
                    # The first administrator is the emergency account (see accounts).
                    accounts.FLAG: True,
                },
            }
        )
        if not rt.demo:
            first_start.consume(rt.data_dir)
        s = sessions.create(uid, body.username, Role.ADMIN, lang)
        set_cookie(response, s, request)
        rt.audit.record(uid, "setup.admin", "user")
        return session_json(s)

    @app.delete("/api/session")
    async def logout(request: Request, response: Response) -> dict[str, bool]:
        """End the session."""
        sessions.drop(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, path="/")
        browser_cache.clear(request, response)
        return {"ok": True}

    @app.put("/api/session/lang")
    async def set_lang(body: Lang, s: Session = Depends(anyone)) -> dict[str, Any]:
        """Change the language of this session and of the account (`de` or `en`): the next
        sign-in, every node and the notifications to this person use it too."""
        if body.lang not in i18n.languages():
            raise HTTPException(422, "unsupported language")
        s.lang = body.lang
        sessions.save(s)
        user = rt.store.get("user", s.user)
        if user is not None and user.get("lang") != body.lang:
            await rt.write(
                {"op": "put", "kind": "user", "id": s.user, "data": {**user, "lang": body.lang}}
            )
        return session_json(s)

    # -- API tokens ------------------------------------------------------

    def interactive(request: Request) -> Session:
        """Tokens are managed by a signed-in person, never by another token."""
        if bearer_value(request) is not None:
            raise HTTPException(
                403, tr("This can only be done in the web app, not with an API token.")
            )
        return admin(request)

    interactive.required_role = "admin (web app only)"  # type: ignore[attr-defined]

    def person(request: Request) -> Session:
        """Anyone signed in to the web app, whatever their role; never an API token."""
        if by_program(request):
            raise HTTPException(403, tr("API tokens cannot change how a person signs in."))
        return current(request)

    person.required_role = "signed-in person (web app only)"  # type: ignore[attr-defined]

    @app.post("/api/web-certificate/authority", tags=["API tokens"], status_code=202)
    async def prepare_web_authority(body: WebAuthority, s: Session = Depends(interactive)) -> Any:
        """Prepare the job that gives the web app of every computer a certificate of one
        authority. A person has to approve it.
        """
        job = webauthority.job(rt, body.scope, body.extra, body.replace, s.user)
        return dump(await rt.engine.preview(job))

    tokens_allowed = token_settings.routes(app, rt, admin, interactive)
    account_api.routes(app, rt, sessions, person)
    ai_keys_api.routes(app, rt, person)
    person_binding_api.routes(app, rt, sessions, interactive, person)
    subscriptions_api.routes(app, rt, viewer, operator, admin, interactive, person)
    users_api.routes(app, rt, sessions, interactive, person)
    disaster_api.routes(app, rt, sessions, admin, interactive)
    offsite_api.routes(app, rt, sessions, admin, operator, interactive)
    storage_api.routes(app, rt, sessions, admin, interactive)
    secrets_api.routes(app, rt, admin, interactive)
    build_sources_api.routes(app, rt, viewer, interactive)
    entry_api.routes(app, rt, viewer, operator, admin)
    update_reviews_api.routes(app, rt, viewer, operator, admin)
    model_service_api.routes(app, rt, admin, operator, viewer)
    vulnerability_api.routes(app, rt, viewer, operator, admin)
    identity_api.routes(app, rt, sessions, admin, interactive, set_cookie)
    island_api.routes(app, rt, viewer, operator)
    core_move_api.routes(app, rt, viewer, admin)
    guide_api.routes(app, rt, viewer, admin)
    diagnose_api.routes(app, rt, viewer)

    @app.get("/api/web-certificate", tags=["API tokens"])
    async def web_certificate(request: Request, _: Session = Depends(viewer)) -> dict[str, Any]:
        """This node's web certificate (it is public), and whether a program using the
        address of this request will accept its names. `pem` and `fingerprint` are what
        to trust: the certificate itself, or that of OpsTend's web authority.
        """
        found = rt.web_certificate
        try:
            pem = found.read_bytes() if found is not None else b""
        except OSError:
            pem = b""
        if not pem:
            raise HTTPException(404, tr("This node does not serve its own certificate."))
        address = urlsplit(f"//{request.headers.get('host', '')}").hostname or ""
        trusted = webauthority.shown_certificate(rt, pem)
        return {
            "pem": trusted.decode(),
            "fingerprint": webtls.fingerprint(trusted),
            "names": webtls.names(pem),
            "address": address,
            "covers": webtls.covers(pem, address),
            "authority": trusted != pem,
        }

    @app.get("/api/web-certificate/authority", tags=["API tokens"])
    async def web_authority(
        scope: Literal["fleet", "private", "exact"] = "fleet", _: Session = Depends(viewer)
    ) -> dict[str, Any]:
        """OpsTend's authority for the web certificates of all computers, if there is
        one, and what turning it on would do.
        """
        return webauthority.overview(rt, scope)

    @app.get("/api/tokens", tags=["API tokens"])
    async def list_tokens(_: Session = Depends(admin)) -> list[dict[str, Any]]:
        """The API tokens, without their secrets."""
        now = time.time()
        return sorted(
            (
                {
                    **{k: v for k, v in t.items() if k not in ("hash", "nonce", "public")},
                    "expired": t.get("expires") is not None and now >= t["expires"],
                }
                for t in rt.store.list("api_token")
            ),
            key=lambda t: t["created_at"],
        )

    @app.post("/api/tokens", tags=["API tokens"], status_code=201)
    async def create_token(body: NewToken, s: Session = Depends(interactive)) -> dict[str, Any]:
        """Create an API token. The token is in this answer only; it cannot be shown again."""
        if RANK[body.role] > RANK[s.role]:
            raise HTTPException(403, tr("Your role does not allow this. Ask an administrator."))
        if body.kind == "ai" and body.role == Role.ADMIN:
            raise HTTPException(422, tr("An AI access can read, or also prepare jobs."))
        if body.application_grants and (body.role != Role.OPERATOR or body.host_grants):
            raise HTTPException(422, tr("Application maintenance needs a separate operator token."))
        if body.host_grants and body.role == Role.VIEWER:
            raise HTTPException(422, tr("This access may only look."))
        if body.only:
            if body.role != Role.VIEWER or body.kind != "api":
                raise HTTPException(422, tr("This access may only read the list of services."))
            if old := holdback.old_nodes(rt, web_apps.TOKEN_FEATURE):
                raise HTTPException(
                    409,
                    tr(
                        "Update OpsTend on these nodes first: {names}. An older version would "
                        "let this token read everything.",
                        names=", ".join(old),
                    ),
                )
        if any(t["name"] == body.name for t in rt.store.list("api_token")):
            raise HTTPException(409, tr("There is already a token with this name."))
        value, token_id, public = new_api_token()
        now = time.time()
        record = {
            "id": token_id,
            "name": body.name,
            "role": body.role,
            "public": public,
            "created_by": s.user,
            "created_at": now,
            "expires": now + body.days * 86400 if body.days else None,
            "kind": body.kind,
            **({"only": body.only} if body.only else {}),
            **(
                {
                    "application_grants": [
                        rt.application_operations.bind(grant) for grant in body.application_grants
                    ]
                }
                if body.application_grants
                else {}
            ),
            **(
                {"host_grants": [grant.model_dump() for grant in body.host_grants]}
                if body.host_grants
                else {}
            ),
        }
        await rt.write({"op": "put", "kind": "api_token", "id": token_id, "data": record})
        rt.audit.record(
            s.user,
            "api_token.create",
            f"api_token/{body.name}",
            detail={"role": body.role, "kind": body.kind},
        )
        return {"id": token_id, "name": body.name, "token": value, "expires": record["expires"]}

    @app.delete("/api/tokens/{token_id}", tags=["API tokens"])
    async def revoke_token(token_id: str, s: Session = Depends(interactive)) -> dict[str, bool]:
        """Revoke an API token at once, on every node."""
        record = rt.store.get("api_token", token_id)
        if record is None:
            raise HTTPException(404, tr("Token not found"))
        await rt.write({"op": "delete", "kind": "api_token", "id": token_id})
        rt.audit.record(s.user, "api_token.revoke", f"api_token/{record['name']}")
        return {"revoked": True}

    # -- overview --------------------------------------------------------

    @app.get("/api/i18n")
    async def i18n_languages() -> dict[str, Any]:
        """The available languages."""
        return {"default": i18n.DEFAULT, "languages": i18n.languages()}

    @app.get("/api/i18n/{lang}")
    async def i18n_catalog(lang: str) -> Response:
        """The translation catalog of one language, keyed by the English text."""
        if lang not in i18n.languages():
            raise HTTPException(404, "unknown language")
        return JSONResponse(i18n.catalog(lang), headers={"Cache-Control": "public, max-age=300"})

    @app.get("/api/overview")
    async def overview(_: Session = Depends(viewer)) -> dict[str, Any]:
        """What needs attention: incidents, unhealthy services, offline hosts, jobs waiting or
        running, insights without hurry (`app_insights`), and totals.
        """
        f = rt.fleet()
        hosts, guests, services = as_known(f.hosts(), f.nodes()), f.guests(), f.services()
        jobs = rt.engine.list(open_only=True)  # only waiting and running ones are shown
        sites: dict[str, dict[str, Any]] = {}
        for h in hosts:
            site = sites.setdefault(
                h.site, {"name": h.site, "hosts": 0, "ok": 0, "workloads": 0, "stale": 0}
            )
            site["hosts"] += 1
            site["ok"] += int(h.health in ("ok", "warning"))
            site["stale"] += int(bool(h.observed and h.observed.is_stale()))
            site["workloads"] += sum(1 for g in guests if g.host_id == h.id and not g.template)
        cap = {
            "cpu_cores": sum(h.capacity.cpu_cores for h in hosts),
            "memory_mb": sum(h.capacity.memory_mb for h in hosts),
            "memory_used_mb": sum(h.usage.memory_mb or 0 for h in hosts),
            "disk_gb": sum(h.capacity.disk_gb for h in hosts),
            "disk_used_gb": sum(h.usage.disk_gb or 0 for h in hosts),
            "measured": sum(1 for h in hosts if h.usage.memory_mb is not None),
        }
        ups = f.updates()
        return {
            "incidents": [dump(i) for i in rt.incidents if i["state"] != "resolved"],
            "unhealthy": [dump(s) for s in services if s.health in ("critical", "warning")],
            "offline_hosts": sorted(h.name for h in hosts if h.health == "critical"),
            "decisions": dump([j for j in jobs if j.state == JobState.AWAITING_APPROVAL]),
            "working": dump(
                [
                    j
                    for j in jobs
                    if j.state in (JobState.RUNNING, JobState.VERIFYING, JobState.SCHEDULED)
                ]
            ),
            "counts": {
                "hosts": len(hosts),
                "hosts_ok": sum(h.health == "ok" for h in hosts),
                "guests": sum(not g.template for g in guests),
                "guests_running": sum(g.state == "running" for g in guests),
                "services": len(services),
                "services_ok": sum(s.health == "ok" for s in services),
                "devices": len(f.devices()),
                "clients": len(f.clients()),
                "findings_high": sum(
                    x.severity in ("critical", "high") for x in f.findings_to_count()
                ),
                "updates": len(ups),
                "updates_security": sum(u.security for u in ups),
            },
            "capacity": cap,
            "sites": list(sites.values()),
            "own_update": own_update_said().get("lag"),
            "insights": [insight(i) for i in f.insights[:4]],
            # Applications to look at without hurry (not incidents): a restore test that
            # restored the data but could not start the application.
            "app_insights": i18n.localize(
                backup_plans.insights(rt.store.list("workload"), rt.store.list("backup"))
                + state_copies.restored_notice(rt.store)
                + auditlogs.notice(rt.store)
                + audit_archive.notice(rt.store)
            ),
            # The tool calls of one Zorec answer as one entry; the log keeps each.
            "activity": condensed(rt.audit.entries(limit=200), 8),
            "cluster": {
                **rt.raft.status(),
                "nodes": len(f.nodes()),
                "island": island_api.banner(rt),
            },
        }

    # -- compute ---------------------------------------------------------

    def caps(guest_kind: str, platform: str) -> list[str]:
        if platform == Platform.PROXMOX:
            base = {c.value for c in Capability}
            return sorted(base - ({"suspend"} if guest_kind == GuestKind.LXC else set()))
        if guest_kind == GuestKind.VM:
            return ["backup", "clone", "migrate", "power", "snapshot"]
        return ["backup", "clone", "power"]

    # Before `/api/hosts/{host_id:path}`, which would answer for its longer addresses too.
    containers_api.routes(app, rt, viewer, operator, admin)
    memory_api.routes(app, rt, viewer)
    host_storage_api.routes(app, rt, viewer)

    @app.get("/api/hosts")
    async def hosts(_: Session = Depends(viewer)) -> list[dict[str, Any]]:
        """All hosts with their number of guests and pending updates."""
        f = rt.fleet()
        guests = f.guests()
        ups = f.updates()
        out = []
        for h in as_known(f.hosts(), f.nodes()):
            d = dump(h)
            d["guests"] = sum(1 for g in guests if g.host_id == h.id and not g.template)
            d["running"] = sum(1 for g in guests if g.host_id == h.id and g.state == "running")
            d["updates"] = sum(1 for u in ups if u.target == h.id)
            d["stale"] = bool(h.observed and h.observed.is_stale())
            out.append(d)
        return out

    @app.get("/api/hosts/{host_id:path}")
    async def host(host_id: str, _: Session = Depends(viewer)) -> dict[str, Any]:
        """One host with its guests, bridges, updates, findings, OpsTend node and insights."""
        f = rt.fleet()
        h = by_id_or_name(as_known(f.hosts(), f.nodes()), f.host_id(host_id), tr("Host not found"))
        host_id = h.id
        return {
            "host": dump(h),
            "guests": [
                {
                    **dump(g),
                    "host_name": h.name,
                    "platform": Platform.PROXMOX if g.hypervisor else h.platform,
                }
                for g in f.guests()
                if g.host_id == host_id
            ],
            "bridges": [b.__dict__ for b in f.bridges() if b.host_id == host_id],
            "updates": dump([u for u in f.updates() if u.target == host_id]),
            "findings": dump([x for x in f.findings() if x.target == host_id]),
            "node": dump(next((n for n in f.nodes() if n.host_id == host_id), None)),
            "insights": [insight(i) for i in f.insights if host_id in i.objects],
            "update_mode": dump(host_mode.describe(rt.store, h))
            if h.platform == Platform.LINUX
            else None,
        }

    @app.put("/api/hosts/{host_id:path}/update-mode")
    async def set_update_mode(
        host_id: str, body: UpdateMode, request: Request, s: Session = Depends(admin)
    ) -> Any:
        """Which updates of this Linux machine OpsTend installs by itself in the
        maintenance window: `auto` (what suits its distribution), `security`, `all` or
        `manual` (only when a person starts them). Prepares a job (`202`).
        """
        host_id = rt.fleet().host_id(host_id)
        h = next((x for x in rt.fleet().hosts() if x.id == host_id), None)
        if h is None or h.platform != Platform.LINUX:
            raise HTTPException(404, tr("Only Linux machines have this setting."))
        doc = {**GROUPS["hosts"].read(rt, host_id), "updates": body.updates.value}
        return await settings_index_api.replace(
            rt, request, s, "hosts", doc,
            lambda: dict(dump(host_mode.describe(rt.store, h))), subject=host_id,
        )  # fmt: skip

    @app.post("/api/hosts/{host_id}/read")
    async def read_again(host_id: str, s: Any = Depends(operator)) -> dict[str, Any]:
        """Read what a Linux machine offers (processor, Podman, free space, devices, what
        it reaches) now instead of at the next round. The node that reads the machine does
        it within a few seconds; nothing on the machine is changed.
        """
        host_id = rt.fleet().host_id(host_id)
        h = next((x for x in rt.fleet().hosts() if x.id == host_id), None)
        if h is None or h.platform != Platform.LINUX:
            raise HTTPException(404, tr("Only Linux machines are read like this."))
        await rt.ask_to_read(host_id)
        return {"asked": host_id}

    @app.get("/api/guests")
    async def guests(_: Session = Depends(viewer)) -> list[dict[str, Any]]:
        """All VMs and containers with the actions each one supports."""
        f = rt.fleet()
        platforms = {h.id: h.platform for h in f.hosts()}
        names = {h.id: h.name for h in f.hosts()}
        out = []
        for g in f.guests():
            d = dump(g)
            d["host_name"] = names.get(g.host_id, g.host_id)
            platform = Platform.PROXMOX if g.hypervisor else platforms.get(g.host_id, "")
            d["platform"] = platform or None
            d["capabilities"] = caps(g.kind, platform)
            out.append(d)
        return out

    @app.get("/api/guests/{guest_id:path}")
    async def guest(guest_id: str, _: Session = Depends(viewer)) -> dict[str, Any]:
        """One VM or container with its host, actions, service, recent jobs and insights."""
        f = rt.fleet()
        g = by_id_or_name(f.guests(), guest_id, tr("VM or container not found"))
        guest_id = g.id
        h = next((x for x in f.hosts() if x.id == g.host_id), None)
        return {
            "guest": dump(g),
            "host": dump(h),
            "capabilities": caps(
                g.kind, Platform.PROXMOX if g.hypervisor else (h.platform if h else "")
            ),
            "service": dump(next((s for s in f.services() if s.guest_id == guest_id), None)),
            "jobs": dump(rt.engine.list(target=guest_id)[:10]),
            "insights": [insight(i) for i in f.insights if guest_id in i.objects],
        }

    @app.post("/api/guests/{guest_id:path}/jobs")
    async def guest_job(guest_id: str, body: GuestJob, s: Session = Depends(operator)) -> Any:
        """Preview a job for a guest: `power`, `snapshot`, `snapshot_rollback`, `snapshot_delete`,
        `backup`, `clone` or `migrate`. Nothing runs until it is approved.
        """
        allowed = {
            "power",
            "snapshot",
            "snapshot_rollback",
            "snapshot_delete",
            "backup",
            "clone",
            "migrate",
        }
        if body.action not in allowed:
            raise HTTPException(422, "unknown action")
        # Models and people use names: a name that only one VM or container has works too.
        guest_id = by_id_or_name(rt.fleet().guests(), guest_id, tr("VM or container not found")).id
        params = {**body.params, "guest": guest_id}
        if body.action == "clone":
            params = {
                "template": guest_id,
                "name": body.params.get("name", "new"),
                "host": body.params.get("host"),
            }
        job = Job(
            title="",
            category="power",
            target=guest_id,
            requested_by=s.user,
            steps=[Step(action=f"guest.{body.action}", params=params)],
        )
        job = await rt.engine.preview(job)
        job.title = job.steps[0].effect
        await rt.engine._save(job)
        return dump(job)

    @app.get("/api/services")
    async def services(_: Session = Depends(viewer)) -> list[dict[str, Any]]:
        """All services with the guest and host they run on."""
        f = rt.fleet()
        guests = {g.id: g for g in f.guests()}
        names = {h.id: h.name for h in f.hosts()}
        out = []
        for svc in f.services():
            d = dump(svc)
            g = guests.get(svc.guest_id or "")
            d["guest"] = dump(g)
            d["host_name"] = names.get(g.host_id) if g else None
            out.append(d)
        return out

    # -- network ---------------------------------------------------------

    @app.get("/api/network")
    async def network(_: Session = Depends(viewer)) -> dict[str, Any]:
        """Devices, networks, clients, firewall rules, port forwards, tunnels, publications and
        network insights. Devices, clients, networks, rules and forwards name the network
        sources that report them (`sources`, `source_id`)."""
        f = rt.fleet()
        return {
            "devices": dump(f.devices()),
            "networks": dump(f.networks()),
            "clients": dump(f.clients()),
            "firewall": dump(f.firewall()),
            "forwards": sorted(rt.store.list("forward"), key=lambda x: str(x.get("id"))),
            "tunnels": _named_tunnels(f),
            "publications": dump(f.publications()),
            "insights": [insight(i) for i in f.insights],
        }

    @app.get("/api/network/modules")
    async def network_modules_list(_: Session = Depends(viewer)) -> list[dict[str, Any]]:
        """Deprecated: the same sources as `GET /api/network/sources`, which replaces it, with
        the ids and capability names of before (`block_between` of a Linux router)."""
        return network_modules.legacy(network_modules.overview(rt))

    @app.put("/api/network/modules/router")
    async def set_router(body: RouterChoice, request: Request, s: Session = Depends(admin)) -> Any:
        """Treat a Linux machine OpsTend manages as a router between networks, or no more.
        Prepares a job (`202`, its address in `Location`)."""
        host = rt.store.get("host", body.host_id)
        if host is None or host.get("platform") != "linux" or body.host_id not in rt.machines:
            raise HTTPException(404, tr("Only a Linux machine OpsTend manages can be a router."))
        doc = {**GROUPS["hosts"].read(rt, body.host_id), "router": body.enabled}
        return await settings_index_api.replace(
            rt, request, s, "hosts", doc,
            lambda: network_modules.legacy(network_modules.overview(rt)), subject=body.host_id,
        )  # fmt: skip

    def router_network(network_id: str) -> tuple[str, str]:
        """(host, interface) of a network a router reports."""
        doc = rt.store.get("network", network_id) or {}
        if doc.get("source") != "linux-router":
            raise HTTPException(
                422, tr("Only networks of a Linux router can be blocked from OpsTend yet.")
            )
        prefix, _, iface = network_id.rpartition(":")
        return prefix.removeprefix("router:"), iface

    @app.post("/api/network/blocks")
    async def block_networks(body: BlockNetworks, s: Session = Depends(operator)) -> Any:
        """Prepare a job that blocks traffic from one network of a router to another."""
        host, source = router_network(body.source)
        other, target = router_network(body.target)
        if host != other or source == target:
            raise HTTPException(422, tr("Choose two different networks of the same router."))
        step = Step(
            action="router.block", params={"host": host, "source": source, "target": target}
        )
        job = await rt.engine.preview(Job(title="", category="network", target=f"host/{host}",
                                          steps=[step], requested_by=s.user))  # fmt: skip
        job.title = job.steps[0].effect
        await rt.engine._save(job)
        return dump(job)

    @app.post("/api/network/blocks/remove")
    async def unblock_networks(body: UnblockNetworks, s: Session = Depends(operator)) -> Any:
        """Prepare a job that allows traffic again that OpsTend blocked on a router."""
        rule = rt.store.get("firewall", body.rule) or {}
        if rule.get("source") != "linux-router":
            raise HTTPException(404, tr("OpsTend did not set this rule."))
        host, source = router_network(str(rule["src"]))
        _, target = router_network(str(rule["dst"]))
        step = Step(action="router.unblock",
                    params={"host": host, "source": source, "target": target})  # fmt: skip
        job = await rt.engine.preview(Job(title="", category="network", target=f"host/{host}",
                                          steps=[step], requested_by=s.user))  # fmt: skip
        job.title = job.steps[0].effect
        await rt.engine._save(job)
        return dump(job)

    @app.get("/api/directory", tags=["System services"])
    async def directory_state(_: Session = Depends(viewer)) -> dict[str, Any]:
        """Selected FreeIPA provider, last verified connection, and available inventory counts."""
        return directory.overview(rt)

    @app.get("/api/directory/groups/{group}", tags=["System services"])
    async def directory_group(
        group: str = ApiPath(pattern=directory_groups.GROUP), _: Session = Depends(viewer)
    ) -> dict[str, Any]:
        """Check whether an exact group exists in FreeIPA. A failed lookup is unavailable,
        never evidence that a group does not exist. Returns no membership or credentials.
        """
        try:
            exists = await directory_groups.has_group(rt, group)
        except (TimeoutError, httpx.HTTPError, directory.freeipa.Unavailable, RuntimeError) as exc:
            raise HTTPException(503, tr("The Directory could not be queried.")) from exc
        return {"group": group, "exists": exists}

    @app.post("/api/directory/groups", tags=["System services"])
    async def directory_group_preview(
        body: directory_groups.GroupInput, s: Session = Depends(admin)
    ) -> Any:
        """Prepare an administrator's job to create an empty FreeIPA group if missing.
        Existing groups are left as they are. It never grants anyone membership.
        """
        return dump(await rt.engine.preview(directory_groups.create_job(rt, body, s.user)))

    @app.post("/api/directory/setup", tags=["System services"], status_code=202)
    async def directory_setup_preview(s: Session = Depends(interactive)) -> dict[str, Any]:
        """Preview a private Grethel Labs Directory deployment staged on the controller.
        The target comes from the controller configuration and requires an approved job.
        """
        if rt.raft.leader_id != rt.config.node.id:
            raise JobError(tr("Open System services on the controller to set up Directory."))
        return dump(await rt.engine.preview(directory_setup.job(rt, s.user)))

    @app.get("/api/directory/vm", tags=["System services"])
    async def directory_vm_state(_: Session = Depends(admin)) -> dict[str, Any]:
        """The Directory VM OpsTend runs, if any, and the Proxmox VE servers it can make
        one on, with their bridges."""
        return directory_vm.overview(rt)

    @app.post("/api/directory/vm", tags=["System services"], status_code=202)
    async def directory_vm_preview(
        body: directory_vm.Settings, s: Session = Depends(admin)
    ) -> dict[str, Any]:
        """Preview the job that makes the Directory's own VM on a Proxmox VE server and adds
        it as a node without a vote. A person approves it before anything is created."""
        try:
            job = directory_vm.job(rt, body, s.user)
        except ValueError as exc:
            raise JobError(i18n.said(exc)) from exc
        return dump(await rt.engine.preview(job))

    @app.post("/api/directory/admin-password", tags=["System services"])
    async def directory_admin_password(
        response: Response, s: Session = Depends(interactive)
    ) -> dict[str, str]:
        """The password of the administrator `admin` of the Directory OpsTend runs in its own
        VM. Only in the web app, by an administrator; each time is recorded."""
        if not directory_realm.has_secret(rt, directory_realm.ADMIN_SECRET):
            raise HTTPException(404, tr("OpsTend keeps no administrator password of a Directory."))
        value = await asyncio.to_thread(rt.vault.reveal, directory_realm.ADMIN_SECRET)
        rt.audit.record(s.user, "directory.admin_password.reveal", "system/directory")
        response.headers["Cache-Control"] = "no-store"
        return {"username": "admin", "password": value}

    @app.put("/api/directory/external", tags=["System services"])
    async def directory_external(
        body: directory.ExternalConnection, request: Request, s: Session = Depends(admin)
    ) -> Any:
        """Switch the fleet to an existing FreeIPA endpoint after verifying the private
        address, certificate hostname and independently pinned CA. Does not migrate
        identities. Prepares a job (`202`), which verifies them again; only an administrator
        signed in to the web app approves it, and for a job prepared with an API token
        confirms the CA fingerprint they compared.
        """
        proven = ("fingerprint",) if in_person(request, s) else ()
        return await settings_index_api.replace(
            rt, request, s, "directory", {"mode": "own", **body.model_dump()},
            lambda: directory.overview(rt), read_at="/api/directory", proven=proven,
        )  # fmt: skip

    @app.post("/api/directory/account", tags=["System services"], status_code=202)
    async def directory_account(
        body: directory.AccountRequest, s: Session = Depends(interactive)
    ) -> dict[str, Any]:
        """Make OpsTend's own account in the selected Directory: role `OpsTend` (DNS,
        hosts, host enrollment, people, groups) and user `opstend`. The administrator's
        login is used once by this task and kept nowhere; poll the task under
        `/api/onboarding/tasks/{id}`. Running it again gives the account a new password.
        """
        password = body.password.get_secret_value()

        async def work(progress: Any) -> dict[str, Any]:
            result = await directory.make_account(rt, body.username, password, progress)
            rt.audit.record(s.user, "directory.account", "directory")
            return result

        return dump(
            rt.tasks.start("directory-account", tr("Make OpsTend's Directory account"), work)
        )

    @app.get("/api/system-services", tags=["System services"])
    async def list_system_services(_: Session = Depends(viewer)) -> list[dict[str, Any]]:
        """Every slot the system needs and what fills it: built in, run by OpsTend, external,
        not set up, or not possible yet.
        """
        return system_services.overview(rt)

    @app.get(web_apps.PATH, tags=["Applications"])
    async def list_web_apps(_: Session = Depends(viewer)) -> list[dict[str, Any]]:
        """Every hosted service with a web interface of its own, ordered by name. Each has
        `id`, `name`, `kind` (`application` or `system-service`), `state` (as in the list
        of applications; a stopped one is listed too), `url` (the published address, or
        null), `local_url` (the address in the local network, or null), `sign_in` (the
        fleet's sign-in stands before `url`), `site`, `host_name` and `host_down` (nobody
        hears from its host, so `state` may be old). A port counts as a web interface when
        the adapter says so or a published web name leads to it.
        """
        return web_apps.listed(rt)

    @app.get("/api/network/topology")
    async def topology(
        layers: str = "physical",
        focus: str | None = None,
        clients: bool = False,
        dark: bool = False,
        _: Session = Depends(viewer),
    ) -> dict[str, Any]:
        """The network as PlantUML for excaliplant. `layers`: comma separated `physical`,
        `network`, `access`; `focus` centres one object.
        """
        f = rt.fleet()
        wanted = {x for x in layers.split(",") if x in plantuml.LAYERS} or {"physical"}
        adapters = rt.adapters()
        # OpsTend's own services belong to the system, like applications that fill a slot.
        roles = {
            d["guest_id"]: "system"
            for d in rt.store.list("service")
            if d.get("core") and d.get("guest_id")
        }
        for doc in rt.store.list("workload"):
            if doc.get("state") != "removed" and doc.get("host_id"):
                w = Workload.model_validate(doc)
                for service in w.services:
                    guest = f"{w.host_id}:podman:{w.container(service.name)}"
                    roles[guest] = system_services.role_of(adapters, w)
        source = plantuml.render(
            f.graph, wanted, f.insights, focus=focus, show_clients=clients, dark=dark, roles=roles
        )
        hooks = {
            plantuml.hook_id(v.id): {"id": v.id, "kind": v.kind, "name": v.name}
            for v in f.graph.vertices.values()
        }
        return {"source": source, "hooks": hooks}

    @app.post("/api/network/explain")
    async def explain(body: Explain, _: Session = Depends(viewer)) -> dict[str, Any]:
        """How `src` reaches `dst` (optionally on `port`): the path through VLANs and the firewall,
        and what blocks it.
        """
        result = netgraph.explain(rt.fleet().graph, body.src, body.dst, body.port)
        return dump(result)

    @app.post("/api/network/insights/{insight_id}/fix")
    async def fix(insight_id: str, s: Session = Depends(operator)) -> Any:
        """Preview the job that fixes a network insight, if it has an automatic fix."""
        insight = next((i for i in rt.fleet().insights if i.finding().id == insight_id), None)
        if insight is None or not insight.fix or insight.fix["action"] not in rt.registry.names():
            raise HTTPException(
                404,
                tr("No automatic fix for this insight"),
            )
        params = {k: v for k, v in insight.fix.items() if k not in ("summary", "action")}
        job = await rt.engine.preview(
            Job(
                title=insight.fix["summary"],
                category="network",
                target=insight.objects[0],
                reason=insight.title,
                requested_by=s.user,
                steps=[Step(action=insight.fix["action"], params=params)],
            )
        )
        return dump(job)

    # -- security and updates -------------------------------------------

    @app.get("/api/security", response_model=dict[str, Any])
    async def security_view(
        request: Request, response: Response, s: Session = Depends(viewer)
    ) -> Any:
        """Findings (vulnerabilities and hardening), most severe and most likely exploited
        first. `resolved`: findings a later scan no longer found, kept for 30 days with
        `resolved_at`. `source`: where the vulnerability data of the last scan came from
        and how old it was; while there is none, since when (`unreachable_since`) and why
        (`problem`). `names`: what each target of a finding is called (application, host,
        service); a target without a name no longer exists.

        The answer has an `ETag`; asked again with it in `If-None-Match` while nothing in
        it has changed, it is `304 Not Modified` without a body (RFC 9110).
        """
        f = rt.fleet()
        revision = rt.store.revision("finding")  # before the findings are read
        rest = {
            "network": [insight(i) for i in f.insights if i.code == "segmentation-open"],
            "source": security_scan.shown(rt.store),
            "names": security_names.names(f, sorted(f.finding_targets())),
        }
        tag = unchanged.tag(s.user, s.role, revision, f.same, rest)
        # `no-cache`: a kept answer is used only after the server, which wants the
        # session first, said it still holds.
        headers = {
            "ETag": tag,
            "Cache-Control": "private, no-cache",
            "Vary": "Accept-Language",  # `Compressed` adds `Accept-Encoding`
        }
        if unchanged.holds(request.headers.get("if-none-match"), tag):
            headers["Vary"] = "Accept-Encoding, Accept-Language"  # as the full answer says
            return Response(status_code=304, headers=headers)
        response.headers.update(headers)
        order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        findings = sorted(f.findings(), key=lambda x: (order[x.severity], -(x.epss or 0)))
        return {**rest, "findings": dump(findings), "resolved": dump(f.resolved_findings())}

    @app.post("/api/security/findings/{finding_id}/fix", tags=["Security"])
    async def fix_finding(
        finding_id: str, other: bool = False, s: Session = Depends(operator)
    ) -> Any:
        """Prepare the job that fixes a finding which has one (`action`, with `other` its
        second way out, `other_action`). Nothing changes until the job is approved; the
        answer is its preview.
        """
        found = next((x for x in rt.fleet().findings() if x.id == finding_id and x.action), None)
        wanted = (found.other_action if other else found.action) if found else ""
        if found is None or not wanted:
            raise HTTPException(404, tr("This finding has no change OpsTend can make."))
        job = Job(
            title="",
            category=Category.HARDENING,
            target=found.target,
            # With its template, so that each reader gets it in their language.
            reason=i18n.stored(found.title, found.i18n.get("title")),
            requested_by=s.user,
            steps=[Step(action=wanted, params=found.params or {"host": found.target})],
        )
        job = await rt.engine.preview(job)
        step = job.steps[0]
        job.title = actions.short_title(step.action, step.params) or step.effect
        await rt.engine._save(job)
        return dump(job)

    def rollout_targets(only: list[str] | None) -> tuple[list[rollout.Target], dict[str, str]]:
        f = rt.fleet()
        by_target: dict[str, list[Any]] = {}
        for u in f.updates():
            by_target.setdefault(u.target, []).append(u)
        voters = {n.host_id for n in f.nodes() if n.voter}
        devices = {d.id: d for d in f.devices()}
        mac_to_id = {d.mac: d.id for d in devices.values()}
        hosts = {h.id: h for h in f.hosts()}
        nodes = {n.id: n for n in f.nodes()}
        uplink_of: dict[str, str] = {}
        for e in f.graph.edges:
            if e.kind == "cable" and e.b in hosts and e.a in devices:
                uplink_of[e.b] = e.a
        targets, actions = [], {}
        # Firmware is installed only through a source that can do it.
        upgrade = {
            e["id"] for e in network_modules.overview(rt) if "device_upgrade" in e["capabilities"]
        }
        for tid, ups in by_target.items():
            if only and tid not in only:
                continue
            if tid in devices and devices[tid].sources and not set(devices[tid].sources) & upgrade:
                continue
            if tid in devices:
                d = devices[tid]
                kind = {
                    "gateway": rollout.TargetKind.NETWORK_GATEWAY,
                    "switch": rollout.TargetKind.NETWORK_SWITCH,
                    "ap": rollout.TargetKind.NETWORK_AP,
                }.get(d.kind, rollout.TargetKind.NETWORK_SWITCH)
                dep = [mac_to_id[d.uplink_mac]] if d.uplink_mac in mac_to_id else []
                targets.append(
                    rollout.Target(
                        id=tid,
                        name=d.name,
                        kind=kind,
                        depends_on=dep,
                        current=d.firmware,
                        available=d.upgrade_to or "",
                        criticality={"ap": 0, "switch": 2}.get(d.kind, 3),
                    )
                )
                actions[tid] = "network.device_upgrade"
            elif tid in hosts:
                h = hosts[tid]
                targets.append(
                    rollout.Target(
                        id=tid,
                        name=h.name,
                        kind=rollout.TargetKind.PROXMOX
                        if h.platform == "proxmox"
                        else rollout.TargetKind.LINUX,
                        voter=tid in voters,
                        site=h.site,
                        depends_on=[uplink_of[tid]] if tid in uplink_of else [],
                        reboot=any(u.reboot for u in ups),
                        criticality=2 if tid in voters else 1,
                    )
                )
                actions[tid] = "host.patch"
            elif tid in nodes:
                targets.append(
                    own_update.target(nodes[tid], rt.raft.voters, ups[0].current, ups[0].available)
                )
                actions[tid] = "self.update"
            else:
                targets.append(
                    rollout.Target(
                        id=tid,
                        name=tid.split("/")[-1],
                        kind=rollout.TargetKind.APP,
                        reboot=False,
                        criticality=1,
                    )
                )
                actions[tid] = "app.update"
        return targets, actions

    def constraints() -> rollout.Constraints:
        weak = rt.raft.weak
        host = (rt.store.get("node", weak) or {}).get("host_id") if weak else None
        return own_update.constraints(
            list(rt.raft.voters),
            weak,
            host if isinstance(host, str) else None,
            rt.raft.leader_id,
        )

    @app.post("/api/updates/check")
    async def check_updates(_: Session = Depends(operator)) -> dict[str, Any]:
        """Ask now whether there is a newer OpsTend release."""
        if rt.demo:
            raise HTTPException(409, tr("The demo does not ask for releases."))
        return await rt.check_releases()

    @app.post("/api/updates/major/dismiss")
    async def dismiss_major(_: Session = Depends(operator)) -> dict[str, Any]:
        """Put away the note about a new major version of OpsTend until a later one."""
        found = releases.known(rt.store.meta(releases.META)).get("major")
        if found:
            await rt.write(
                {"op": "meta", "key": releases.MAJOR_SEEN, "value": releases.line(found)}
            )
        return {"dismissed": bool(found)}

    def major_said() -> dict[str, Any]:
        """A later major version, until it was put away. It is only told: naming its
        version is how one takes it."""
        found = releases.known(rt.store.meta(releases.META)).get("major")
        if not found or rt.store.meta(releases.MAJOR_SEEN) == releases.line(found):
            return {"major": ""}
        return {"major": found, "major_url": releases.notes_url(found)}

    def own_update_said() -> dict[str, Any]:
        """How far the fleet lags behind OpsTend's releases, and which one it would
        propose (`own_update`); empty where nothing was looked up."""
        note = releases.known(rt.store.meta(releases.META))
        nodes = rt.fleet().nodes()
        found = own_update.status(note, nodes, datetime.now(UTC))
        if found is None or rt.demo or not rt.config.updates.check:
            return {}
        skip = rt.store.meta(own_update.SKIP_META) or ""
        wait = rt.policy.own_update_wait_days
        waiting = [
            own_update.version_of(j)
            for j in rt.engine.list(open_only=True)
            if (j.idempotency_key or "").startswith(own_update.KEY)
        ]
        proposed = (
            waiting[0]
            if waiting
            else own_update.chosen(note.get("releases") or [], nodes, datetime.now(UTC), wait, skip)
        )
        return {"lag": found, "proposed": proposed, "skipped": skip}

    @app.get("/api/updates")
    async def updates(_: Session = Depends(viewer)) -> dict[str, Any]:
        """Available updates and the coordinated rollout plan in waves."""
        f = rt.fleet()
        targets, _actions = rollout_targets(None)
        try:
            waves = rollout.plan(targets, constraints())
            plan_error = None
        except rollout.PlanError as exc:
            waves, plan_error = [], exc.reason
        names = {tg.id: tg.name for tg in targets}
        return {
            "updates": dump(f.updates()),
            "targets": dump(targets),
            "waves": dump(waves),
            "names": names,
            "plan_error": plan_error,
            "window": dump(rt.policy.window),
            "next_window": rt.policy.window.next_open()[0].isoformat(),
            "opstend": {
                **releases.known(rt.store.meta(releases.META)),
                **own_update_said(),
                **major_said(),
                "wait_days": rt.policy.own_update_wait_days,
                "versions": {n.name: n.version for n in f.nodes()},
                "checking": rt.config.updates.check and not rt.demo,
            },
        }

    @app.post("/api/rollouts")
    async def start_rollout(body: RolloutRequest, s: Session = Depends(operator)) -> Any:
        """Preview a rollout job for all or the given update targets."""
        targets, actions_for = rollout_targets(body.targets)
        try:
            waves = rollout.plan(targets, constraints())
        except rollout.PlanError as exc:
            raise HTTPException(409, exc.reason) from exc
        names = {tg.id: tg.name for tg in targets}
        steps = []
        for w in waves:
            for tid in w.targets:
                action = actions_for[tid]
                after: list[Step] = []
                if action == "host.patch":
                    removes = (rt.store.get("host", tid) or {}).get("update_removes") or []
                    found = host_way_back.steps(
                        tid, False, host_way_back.find(rt.store, tid), removes
                    )
                    at = next(i for i, x in enumerate(found) if x.action == "host.patch")
                    steps += found[:at]
                    step, after = found[at], found[at + 1 :]
                elif action == "network.device_upgrade":
                    step = Step(action=action, params={"device": tid})
                elif action == "self.update":
                    target = next(tg for tg in targets if tg.id == tid)
                    steps.append(own_update.step(tid, str(target.available), w.index, names[tid]))
                    continue
                else:
                    continue  # application updates run through their own deploy jobs
                step.title = tr(
                    "Wave {w_index_1}: {names_tid}", w_index_1=w.index + 1, names_tid=names[tid]
                )
                steps.append(step)
                steps += after
        if not steps:  # no job of nothing for a person to approve
            raise HTTPException(409, tr("There is nothing to update right now."))
        job = await rt.engine.preview(
            Job(
                title=trn(
                    "Coordinated update of {len_steps} system",
                    "Coordinated update of {len_steps} systems",
                    len_steps=len(steps),
                    by="len_steps",
                ),
                category="upgrade",
                target="fleet",
                requested_by=s.user,
                steps=steps,
                reason=tr("Waves keep quorum and update leaves before core devices"),
            )
        )
        return dump(job)

    # -- jobs and events ---------------------------------------------------

    @app.get("/api/jobs")
    async def jobs(open: bool = False, _: Session = Depends(viewer)) -> Any:
        """Jobs, newest first. `open=true`: only unfinished ones."""
        return dump(rt.engine.list(open_only=open))

    @app.post("/api/jobs")
    async def create_job(body: JobIn, s: Session = Depends(operator)) -> Any:
        """Preview a job from registered actions. The answer contains the effect of every step and
        a `fingerprint` for approval.
        """
        unknown = [st.action for st in body.steps if st.action not in rt.registry.names()]
        if unknown:
            raise HTTPException(422, f"unknown action {unknown[0]}")
        inner = [st.action for st in body.steps if st.action in actions.INTERNAL]
        if inner:
            raise HTTPException(
                422,
                tr(
                    "{action} is a step OpsTend adds by itself, never a job of its own.",
                    action=inner[0],
                ),
            )
        own = [st.action for st in body.steps if st.action not in actions.FREEFORM]
        if own:
            raise HTTPException(
                422,
                tr(
                    "{action} is prepared on its own page, which checks what it may be given.",
                    action=own[0],
                ),
            )
        try:
            for st in body.steps:
                actions.check_values(st.action, st.params)
        except actions.WrongParameter as exc:
            text = (
                tr(
                    "The parameter “{name}” of {action} must be one of: {values}.",
                    name=exc.name,
                    action=exc.action,
                    values=", ".join(exc.allowed),
                )
                if exc.allowed
                else tr(
                    "The parameter “{name}” of {action} must be text.",
                    name=exc.name,
                    action=exc.action,
                )
            )
            raise HTTPException(422, text) from exc
        job = Job(
            title=body.title,
            category=body.steps[0].action.split(".")[0],
            target=body.target,
            reason=body.reason,
            requested_by=s.user,
            steps=[Step(action=st.action, params=st.params) for st in body.steps],
        )
        for step in job.steps:  # which parameters an action needs shows when it reads them
            step.params = actions.Given(step.action, step.params)
        try:
            return dump(await rt.engine.preview(job))
        except actions.MissingParameter as exc:
            raise HTTPException(
                422,
                tr(
                    "The parameter “{name}” is missing for {action}.",
                    name=exc.name,
                    action=exc.action,
                ),
            ) from exc

    @app.post(operations.PATH, tags=["Applications"])
    async def request_application_operation(
        body: operations.Request, s: Session = Depends(operator)
    ) -> Any:
        """Request a scoped start, stop, restart, backup or configuration job by exact application ID.
        Requires an operator token with that application and operation granted. Reuse
        the same request ID to retrieve the original job, even after it has finished.
        In Full automation, policy may schedule it. Otherwise a person approves it.
        """
        try:
            return dump(await rt.application_operations.prepare(body, s))
        except PermissionError as exc:
            raise HTTPException(
                403, tr("This access has no grant for that application operation.")
            ) from exc

    def start_refusal(j: Job, s: Session, in_person: bool) -> str | None:
        """Why this session may not start (approve or move) the job; None when it may."""
        if s.ai:
            return tr("An AI can prepare changes. A person approves them.")
        if j.approved_by == "policy" and j.state == JobState.SCHEDULED:
            pass  # the policy approved it: a person only chooses when
        elif asks(j) and j.state == JobState.AWAITING_APPROVAL:
            return tr("This change needs your proof. Approve it on the page of the job.")
        elif needs_a_person(j) and not in_person:
            return tr("Only a person signed in to OpsTend can approve this change.")
        if s.role != Role.ADMIN and actions.admin_only(j.steps):
            return tr("Only administrators can approve this.")
        return None

    @app.get("/api/jobs/waiting")
    async def waiting_jobs(request: Request, s: Session = Depends(viewer)) -> Any:
        """Jobs a person can start in one go: those awaiting approval and those approved but
        waiting for the maintenance window, each with what it does, its `fingerprint` and
        whether this session may start it (`why_not` says why not). `next_window` is when
        "in the next maintenance window" is."""
        person = in_person(request, s)
        rows = []
        for j in reversed(rt.engine.waiting()):  # the oldest first: the order they run in
            why = start_refusal(j, s, person)
            full = settings_change.whole(rt, j)  # None: not a job of settings
            if full is None or not settings_index_api.may_read(j, request, s):
                full = [st.effect or st.title for st in j.steps]
            rows.append(
                {
                    "id": j.id,
                    "title": j.title,
                    "target": j.target,
                    "state": j.state,
                    "not_before": j.not_before,
                    "fingerprint": j.fingerprint,
                    "effects": full,
                    "can_start": why is None,
                    "why_not": why,
                }
            )
        window = rt.policy.window
        return dump(
            {
                "jobs": rows,
                "next_window": window.next_open()[0].isoformat(),
                "timezone": window.timezone,
            }
        )

    @app.post("/api/jobs/start")
    async def start_jobs(body: StartMany, request: Request, s: Session = Depends(operator)) -> Any:
        """Start the jobs the person saw in `GET /api/jobs/waiting`, all at the chosen time.
        Send each job's `id` and `fingerprint`: a job that changed since, that a person may
        not approve with this access, or that is no longer waiting is skipped with the
        reason, and nothing else is started. Jobs run in their usual order (a person's before the automation's),
        one after another where they touch the same target."""
        decided_by_a_person(s)
        try:
            not_before = starting.resolve(body.when, body.at, rt.policy.window)
        except starting.BadStart as exc:
            raise HTTPException(422, str(exc)) from exc
        person = in_person(request, s)
        started, skipped = [], []
        for item in body.jobs:
            try:
                j = rt.engine.get(item.id)
                waiting = j.state == JobState.AWAITING_APPROVAL or (
                    j.state == JobState.SCHEDULED and j.not_before is not None
                )
                if not waiting:
                    raise Refused(tr("This job is not waiting any more."))
                if refusal := start_refusal(j, s, person):
                    raise Refused(refusal)
                done = await rt.engine.start_at(
                    item.id, s.user, not_before, item.fingerprint, in_person=person
                )
                started.append(done.id)
            except Refused as exc:
                skipped.append({"id": item.id, "reason": exc.reason})
            except JobError:
                log.exception("job %s could not be started", item.id)
                why = tr("This job could not be started. OpsTend's log says why.")
                skipped.append({"id": item.id, "reason": why})
        await rt.dispatch()
        return {"started": started, "skipped": skipped}

    @app.post("/api/jobs/{job_id}/start")
    async def start_job(
        job_id: str, body: StartIn, request: Request, s: Session = Depends(operator)
    ) -> Any:
        """A person chooses when a job starts: `now`, `window` (the next maintenance window)
        or `at` a time. Approves a job that awaits approval; moves one that is approved and
        waits (also one that waits for the window). The choice is the person's: the rules do
        not put the job back in the window."""
        decided_by_a_person(s)
        try:
            j = rt.engine.get(job_id)
        except JobError as exc:
            raise HTTPException(404, str(exc)) from exc
        person = in_person(request, s)
        # A later time for what asks for a proof: the engine says that none can be set.
        if not (asks(j) and body.when != "now") and (refusal := start_refusal(j, s, person)):
            raise HTTPException(403, refusal)
        try:
            not_before = starting.resolve(body.when, body.at, rt.policy.window)
        except starting.BadStart as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            j = await rt.engine.start_at(
                job_id, s.user, not_before, body.fingerprint, in_person=person
            )
        except NeedsAPerson as exc:
            raise HTTPException(403, str(exc)) from exc
        except JobError as exc:
            raise HTTPException(409, str(exc)) from exc
        await rt.dispatch()
        return dump(j)

    def waits_for_computer(job: Job) -> bool:
        """Whether the job waits for other work on a computer, not for a time."""
        return job.state == JobState.SCHEDULED and computers.says(job)

    @app.get("/api/jobs/{job_id}")
    async def job(job_id: str, _: Session = Depends(viewer)) -> dict[str, Any]:
        """One job with its steps and audit events."""
        try:
            j = rt.engine.get(job_id)
        except JobError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {
            "job": dump(j),
            "events": rt.audit.entries(job_id=job_id),
            "waits_for_computer": waits_for_computer(j),
        }

    @app.post("/api/jobs/{job_id}/approve")
    async def approve(
        job_id: str, body: Approve, request: Request, s: Session = Depends(operator)
    ) -> Any:
        """Approve a previewed job; it runs on the cluster leader. Send the `fingerprint` of the
        preview you saw: if the facts changed since, approval is refused. Some jobs only a
        person signed in to the web app can approve (an update without a trial on a copy):
        with an API token they are refused. A step with `asks` needs a proof with the
        approval: your own `password`, the CA fingerprint you `compared` with `shown`, or the
        `key` of the service; only an administrator gives it.
        """
        decided_by_a_person(s)
        if s.role != Role.ADMIN:
            try:
                steps = rt.engine.get(job_id).steps
            except JobError as exc:
                raise HTTPException(404, str(exc)) from exc
            if actions.admin_only(steps):
                raise HTTPException(403, tr("Only administrators can approve this."))
        person = in_person(request, s)
        proven, keep = await proof.given(rt, sessions, s, job_id, body, in_person=person)
        try:
            j = await rt.engine.approve(
                job_id, s.user, body.fingerprint, in_person=person, proven=proven, keep=keep
            )
        except NeedsAPerson as exc:
            raise HTTPException(403, str(exc)) from exc
        except JobError as exc:
            raise HTTPException(409, str(exc)) from exc
        await rt.dispatch()
        return dump(j)

    @app.post("/api/jobs/{job_id}/reject")
    async def reject(job_id: str, body: Reject, s: Session = Depends(operator)) -> Any:
        """Reject a job that waits for approval."""
        decided_by_a_person(s)
        try:
            return dump(await rt.engine.reject(job_id, s.user, body.reason))
        except JobError as exc:
            raise HTTPException(409, str(exc)) from exc

    def may_decide(request: Request, s: Session, steps: list[Step]) -> None:
        decided_by_a_person(s)
        if not in_person(request, s):
            raise HTTPException(403, tr("Only a person signed in to OpsTend can end a job."))
        if s.role != Role.ADMIN and actions.admin_only(steps):
            raise HTTPException(403, tr("Only administrators can approve this."))

    def known_job(job_id: str) -> Job:
        try:
            return rt.engine.get(job_id)
        except JobError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/api/jobs/{job_id}/end")
    async def end_preview(job_id: str, _: Session = Depends(operator)) -> Any:
        """What ending a running job would leave behind: the step under way, what is taken
        back, what stays, and how long a command under way may still take."""
        known_job(job_id)
        try:
            said = rt.engine.end_preview(job_id)
            return dump({**said, "how": await rt.engine.how_it_ends(job_id)})
        except JobError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/jobs/{job_id}/end")
    async def end_job(
        job_id: str, body: EndJob, request: Request, s: Session = Depends(operator)
    ) -> Any:
        """End a running job, against the `fingerprint` of the preview you saw. Only a
        person signed in to the web app; asked again while it takes back, it stops that,
        and asked again while a command from before a restart holds it, it frees the target."""
        may_decide(request, s, known_job(job_id).steps)
        try:
            return dump(await rt.engine.end(job_id, s.user, body.fingerprint, release=True))
        except JobError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/jobs/{job_id}/update-anyway")
    async def update_anyway(job_id: str, s: Session = Depends(operator)) -> Any:
        """For an update of OpsTend that running jobs held up: prepare a job that ends
        exactly those and updates. A person signed in approves it."""
        failed = known_job(job_id)
        held = next((st for st in failed.steps if st.output.get("in_the_way")), None)
        if failed.state != JobState.FAILED or held is None:
            raise HTTPException(409, tr("No running job held up this one."))
        titles = set(held.output["in_the_way"])
        running = [
            j
            for j in rt.engine.list(open_only=True)
            if j.state in (JobState.RUNNING, JobState.VERIFYING)
            and str(j.title)[: selfupdate.TITLE_CUT] in titles
        ]
        if not running:
            raise HTTPException(
                409,
                tr(
                    "No running job is in the way. A copy of data between machines cannot be "
                    "ended: start the update again once it is done."
                ),
            )
        node = str(held.output["node"])
        params = {
            "node": node,
            "version": str(held.output["version"]),
            "interrupt": [j.id for j in running],
            "interrupt_titles": [str(j.title) for j in running],
            PERSON: True,
        }
        if any(actions.admin_only(j.steps) for j in running):
            params["ends_admin_jobs"] = True
        name = (rt.store.get("node", node) or {}).get("name", node)
        job = Job(
            title=tr("Update OpsTend on {node} and end the jobs in the way", node=name),
            category=failed.category,
            target=f"node/{node}",
            requested_by=s.user,
            steps=[Step(action="opstend.self_update", params=params)],
        )
        return dump(await rt.engine.preview(job))

    @app.post("/api/jobs/{job_id}/restart-anyway")
    async def restart_anyway(job_id: str, s: Session = Depends(operator)) -> Any:
        """For a restart that waits for other work on its computer, or that the computer
        refused: prepare one that does not wait and is not refused. A person signed in
        approves it, after seeing what it cuts off."""
        held = known_job(job_id)
        steps = [st for st in held.steps if st.action == "host.reboot"]
        waits = waits_for_computer(held)
        refused = held.state == JobState.FAILED and any(
            st.output.get("refused_by_computer") for st in steps
        )
        if len(steps) != 1 or len(held.steps) != 1 or not (waits or refused):
            raise HTTPException(409, tr("This job is not a restart that something holds up."))
        host = str(steps[0].params["host"])
        step = Step(action="host.reboot", params={"host": host, "anyway": True, PERSON: True})
        job = Job(
            title=tr("Restart without waiting"),
            category=held.category,
            target=held.target,
            requested_by=s.user,
            steps=[step],
        )
        return dump(await rt.engine.preview(job))

    @app.post("/api/jobs/{job_id}/start-anyway")
    async def start_anyway(job_id: str, s: Session = Depends(operator)) -> Any:
        """For a start offered after an end for lack of memory, which found too little:
        prepare the same start without that check. A person signed in approves it."""
        held = known_job(job_id)
        step = held.steps[0] if len(held.steps) == 1 else None
        if held.state != JobState.FAILED or step is None or "fits" not in step.params:
            raise HTTPException(409, tr("This job is not a start that memory holds up."))
        params = {k: v for k, v in step.params.items() if k != "fits"} | {PERSON: True}
        job = Job(
            title=held.stored_text("title"),
            reason=tr("Without the memory check, which found too little before."),
            category=held.category,
            target=held.target,
            requested_by=s.user,
            steps=[Step(action=step.action, params=params)],
        )
        return dump(await rt.engine.preview(job))

    @app.get("/api/events")
    async def events(
        target: str | None = None, limit: int = 100, _: Session = Depends(viewer)
    ) -> Any:
        """The audit log, newest first (at most 500), optionally for one `target`. Years
        moved out to a storage location are not in it (`/api/audit/archive`)."""
        return i18n.localize(rt.audit.entries(limit=min(limit, 500), target=target))

    @app.get("/api/audit/archive")
    async def audit_files(_: Session = Depends(viewer)) -> Any:
        """The finished years of the audit log that were moved out, and where they are."""
        return audit_archive.overview(rt)

    @app.get("/api/stream")
    async def stream(request: Request, _: Session = Depends(viewer)) -> StreamingResponse:
        """Live events as server-sent events (`job`, `onboarding`, `event`, `tick`)."""
        q = rt.subscribe()

        async def gen() -> AsyncIterator[str]:
            try:
                yield "retry: 3000\n\n"
                while not await request.is_disconnected():
                    try:
                        event = await asyncio.wait_for(q.get(), 15)
                        yield f"data: {json.dumps(event)}\n\n"
                    except TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                rt.unsubscribe(q)

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    # -- cluster and policy ---------------------------------------------

    @app.get("/api/cluster")
    async def cluster(_: Session = Depends(viewer)) -> dict[str, Any]:
        """Cluster state: Raft (with each voter's vote), nodes, what happens if each node
        fails, which node runs which role and why, and discovered systems."""
        f = rt.fleet()
        placement = json.loads(rt.store.meta("placement") or "{}")
        nodes = f.nodes()
        names = {n.id: n.name for n in nodes}
        return {
            "raft": rt.raft.status(),
            "nodes": dump(nodes),
            "if_fails": vote_notes.outcomes(rt.raft.votes, names, [n.id for n in nodes]),
            "placement": placement,
            "roles": [{"name": r.name, "description": r.description} for r in ROLES],
            "candidates": rt.store.list("candidate"),
        }

    def controller_view(node_id: str, may: bool) -> dict[str, Any]:
        if rt.store.get("node", node_id) is None:
            raise HTTPException(404, tr("Unknown node"))
        return controllers.view(rt, node_id, may)

    @app.post("/api/cluster/host-changes")
    async def change_host(body: host_changes.Request, s: Session = Depends(operator)) -> Any:
        """Prepare a typed add, edit or remove request. A scoped token under Full automation
        can run the request under policy. An SSH credential reference is needed for add.
        """
        if not s.api_token_id and (s.ai or s.role != Role.ADMIN):
            raise HTTPException(403, tr("Only administrators can approve this."))
        if (s.api_token_id or body.operation == "add") and (
            rt.raft.leader_id != rt.config.node.id or rt.island.active
        ):
            raise HTTPException(409, tr("Send the host change request to the cluster leader."))
        try:
            return dump(await rt.host_changes.prepare(body, s))
        except PermissionError as exc:
            raise HTTPException(
                403, tr("This access has no grant for this host operation.")
            ) from exc
        except ValueError as exc:
            raise HTTPException(422, tr("The host change request has conflicting fields.")) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/cluster/nodes/{node_id}/controller")
    async def controller_effects(
        node_id: str, may: bool, _: Session = Depends(admin)
    ) -> dict[str, Any]:
        """What allowing or excluding this node as a controller would mean."""
        return controller_view(node_id, may)

    @app.put("/api/cluster/nodes/{node_id}/controller")
    async def set_controller(
        node_id: str, body: ControllerChoice, request: Request, s: Session = Depends(admin)
    ) -> Any:
        """Allow or exclude a node as a controller. OpsTend changes who votes by itself,
        one node at a time. Prepares a job (`202`), which only an administrator signed in
        to the web app approves.
        """
        found = controller_view(node_id, body.may)
        return await settings_index_api.replace(
            rt, request, s, "controllers", {"may": body.may}, lambda: found, subject=node_id,
            read_at=f"{request.url.path}?may={str(body.may).lower()}",
        )  # fmt: skip

    @app.get("/api/cluster/nodes/{node_id}/port")
    async def node_port(node_id: str, _: Session = Depends(admin)) -> dict[str, Any]:
        """For a node in a virtual machine: whether the leader gets through to it, and why
        not. `open`: the one job opens the server's firewall."""
        found = guest_door.state(rt.store, node_id, rt.raft.leader_id or "")
        if found is None:
            return {"text": address_said(node_id), "open": False}
        said = {
            "leader": name_of_node(rt.raft.leader_id or ""),
            "node": name_of_node(node_id),
        }
        if not found["unreached"]:
            text = tr(
                "A firewall on {server} may keep your other nodes from {node}.",
                server=name_of_node(found["server"]),
                node=said["node"],
            )
            return {"text": text, "open": found["open"]}
        if not found["shut"]:
            return {"text": tr("{leader} does not get through to {node}.", **said), "open": False}
        text = tr(
            "{leader} does not get through to {node}: a firewall on {server} keeps the way shut.",
            server=name_of_node(found["server"]),
            **said,
        )
        return {"text": text, "open": found["open"]}

    def moved_said(node_id: str) -> str:
        """An ordinary node found at another address (#977), and what helps."""
        name = name_of_node(node_id)
        if node_id == rt.config.node.id and rt.moved_note:
            why, new = rt.moved_note["why"], rt.moved_note["new"]
        elif found := moved.said(rt, node_id):
            why, new = found
        else:
            return ""
        said = {"node": name, "address": new}
        if why in ("proposed", "open"):
            return tr("{node} now has the address {address}: approve the job to follow it.", **said)
        if why == "settling":
            return tr(
                "{node} now has the address {address}. OpsTend waits a few minutes before "
                "it follows.",
                **said,
            )
        if why in ("taken", "never"):
            return tr(
                "{node} now has the address {address}, which belongs to something else or "
                "to no machine. Give it a free address.",
                **said,
            )
        if why in ("too-old", "leader-too-old"):
            return tr(
                "{node} now has the address {address}; update OpsTend on your nodes first.", **said
            )
        if why == "unproven":
            return tr(
                "{node} now has the address {address}, but the others do not get through to "
                "it there. Check the firewall in front of it.",
                **said,
            )
        return tr(
            "{node} now has the address {address}, and no node that leads answers. Give it "
            "its former address in the router, or run opstend node-address on another node.",
            **said,
        )

    def address_said(node_id: str) -> str:
        """What stands in the way of following this node's address (#923), "" if nothing."""
        node = rt.store.get("node", node_id) or {}
        own = node_id == rt.config.node.id  # nobody sends the leader its own heartbeat
        note = rt.own_address_note if own else node.get("address_note") or {}
        if note.get("by_hand"):
            return tr(
                "The configuration file of {node} says {address}; the node is still reached "
                "at its recorded address.",
                node=name_of_node(node_id),
                address=note["by_hand"],
            )
        if note.get("failed"):
            return tr(
                "{node} could not write its new address into its configuration file.",
                node=name_of_node(node_id),
            )
        if said := moved_said(node_id):
            return said
        server = follow.too_old(rt, node_id)
        if server:
            return tr(
                "{node} may have a new address; update OpsTend on {server} first.",
                node=name_of_node(node_id),
                server=name_of_node(server),
            )
        return ""

    def name_of_node(node_id: str) -> str:
        return str((rt.store.get("node", node_id) or {}).get("name") or node_id)

    @app.post("/api/cluster/nodes/{node_id}/port")
    async def open_node_port(node_id: str, s: Session = Depends(admin)) -> Any:
        """One job that opens the server's firewall for a node in one of its machines."""
        found = guest_door.state(rt.store, node_id, rt.raft.leader_id or "")
        if not (found or {}).get("open"):
            raise HTTPException(409, tr("No firewall keeps the way to this node shut."))
        created = await rt.engine.preview(
            Job(
                title="",
                category="network",
                target=f"node/{node_id}",
                requested_by=s.user,
                steps=[Step(action="cluster.open_node_port", params={"node": node_id})],
            )
        )
        created.title = created.steps[0].effect
        await rt.engine._save(created)
        return dump(created)

    @app.get("/api/cluster/nodes/{node_id}/removal")
    async def removal(node_id: str, _: Session = Depends(admin)) -> dict[str, Any]:
        """What stands in the way of removing a node, and what removing it would do."""
        try:
            return dict(dump(rt.removal_plan(node_id)))
        except RuntimeError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/api/cluster/nodes/{node_id}/remove")
    async def remove_node(node_id: str, s: Session = Depends(admin)) -> Any:
        """Previews removing a node from the cluster. From then on its certificate is refused.
        Returns a job to approve.
        """
        try:
            found = rt.removal_plan(node_id)
        except RuntimeError as exc:
            raise HTTPException(404, str(exc)) from exc
        if found["blockers"]:
            raise HTTPException(409, " ".join(found["blockers"]))
        created = await rt.engine.preview(
            Job(
                title="",
                category="power",
                target=f"node/{node_id}",
                requested_by=s.user,
                reason=i18n.joined(
                    [found["effects"][0], *found.get("warnings", []), found["effects"][-1]], " "
                ),
                steps=[Step(action="cluster.remove_node", params={"node": node_id})],
            )
        )
        created.title = created.steps[0].effect
        await rt.engine._save(created)
        return dump(created)

    @app.post("/api/cluster/tokens")
    async def join_token(s: Session = Depends(tokens_allowed)) -> dict[str, Any]:
        """A one-time connection code for a new node, valid for 30 minutes. With an API
        token only when an administrator allowed it (`PUT /api/tokens/settings`)."""
        try:
            token = await rt.join_token()
        except RuntimeError as exc:
            log.warning("no join token: %s", exc)
            raise HTTPException(
                409,
                tr(
                    "The node that created the cluster is not reachable, so no code can be made now."
                ),
            ) from exc
        rt.audit.record(s.user, "cluster.token", "cluster")
        version, said = await rt.join_release()
        url = releases.install_url(version)
        return {
            "token": token,
            "valid_minutes": 30,
            "command": f"curl -fsSL {url} | $(command -v sudo || echo env) sh -s -- --join {token}"
            f" --version {version}",
            # What a second node changes about who decides, and which version it gets.
            "warnings": [
                *vote_notes.joining(rt.store, list(rt.raft.voters)),
                *([said] if said else []),
            ],
        }

    @app.get("/api/policy")
    async def get_policy(_: Session = Depends(viewer)) -> Any:
        """The automation policy: autonomy per category, budgets, maintenance window, kill
        switch, and when security updates install (`security_updates`: `timing` is
        `at_once`, `exploited_at_once` (default) or `in_window`; with `exploited_at_once`,
        `min_severity` (`high`, `critical`) and `min_epss` (0 to 1) also count as at once,
        both empty by default). A policy without `security_updates` keeps the default.
        """
        return dump(rt.policy)

    @app.put("/api/policy")
    async def put_policy(
        body: Policy, request: Request, s: Session = Depends(tokens_allowed)
    ) -> Any:
        """Replace the automation policy: prepares a job (`202`). Only the kill switch goes on
        at once when a person switches it on in the web app. With an API token only when an
        administrator allowed it (`PUT /api/tokens/settings`)."""
        return await settings_index_api.replace(
            rt, request, s, "automation", body.model_dump(mode="json"),
            lambda: dump(rt.policy), reviewed=("window", "automation"),
        )  # fmt: skip

    # -- zorec and deployment -------------------------------------------

    @app.post("/api/zorec")
    async def zorec(body: Ask, request: Request, s: Session = Depends(viewer)) -> Any:
        """Ask Zorec. `mode` `edit` lets it prepare jobs (operators). The answer can contain text,
        links, proposed jobs, actions in the app and commands. `page` is the page the person has
        open: `route`, `params`, `title` and its elements (`index`). Of these the language model
        gets names, states and closed values, never a secret, and of typed text only its length
        unless an administrator allowed more (`POST /api/zorec/share-typed`).

        With `Accept: application/x-ndjson` the answer comes as lines of JSON: what Zorec is
        doing (`{"type": "step", "n", "state", "text"}`), `{"type": "keepalive"}` while it is
        silent, then `{"type": "answer", ...}` or `{"type": "error", "detail"}`. Closing the
        connection stops the question; a tool call that began ends.
        """
        if s.ai:
            # AI programs ask at /api/zorec/agent, with its permission, limits and records.
            raise HTTPException(403, tr("This is for people. AI programs use ask_zorec."))
        mode = body.mode if RANK[s.role] >= RANK[Role.OPERATOR] else Mode.READ
        page, known = await zorec_api.seen_page(rt, body.page)

        async def answered(gone: Callable[[], Awaitable[bool]]) -> dict[str, Any]:
            # Results of commands come back in the question: keys never go to the model.
            answer = await rt.zorec().ask(
                redact(body.question, known),
                page=page,
                mode=mode,
                lang=s.lang,
                history=[
                    {**turn, "content": redact(turn.get("content", ""), known)}
                    for turn in body.history
                ],
                toolbox=Toolbox(
                    app,
                    s,
                    rt.audit.record,
                    in_person=in_person(request, s),
                    still=functools.partial(live_session, request.cookies.get(COOKIE)),
                ),
                results=[redact(r, known) for r in body.results],
                gone=gone,
                deeper=body.deeper,
            )
            from opstend import model_service

            try:  # how fast the model wrote, for the Inference page; never the answer's problem
                await model_service.remember_speed(rt)
            except Exception as exc:
                log.warning("could not keep how fast the model wrote: %s", exc)
            return dump(answer)

        if "application/x-ndjson" in request.headers.get("accept", ""):
            named = functools.partial(zorec_api.shown_name, rt.store)
            return zorec_api.streamed(answered, named, s.lang)
        async with zorec_api.leaving(request) as gone:
            try:
                return await answered(gone)
            except answering.Left:
                return Response(status_code=204)  # nobody reads it

    @app.post("/api/zorec/prepare")
    async def zorec_prepare(body: PrepareOffer, s: Session = Depends(operator)) -> Any:
        """The person pressed a button Zorec offered: prepare that tool's job, or the job
        of a free action, as the person. It waits for approval like any job.
        """
        decided_by_a_person(s)
        if body.job is not None:
            drafted = DRAFTED_BY.set("zorec")
            try:
                return await create_job(body.job, s)
            finally:
                DRAFTED_BY.reset(drafted)
        tool = tools_catalog.BY_NAME.get(body.tool)
        if tool is None or not tool.changes:
            raise HTTPException(422, "unknown tool")
        if tool.role == Role.ADMIN and s.role != Role.ADMIN:
            raise HTTPException(403, tr("Your role does not allow this. Ask an administrator."))
        drafted = DRAFTED_BY.set("zorec")  # the job says whose work it is (#760)
        try:
            return await bridge.call(app, s, tool, body.arguments, s.lang)
        except bridge.ToolError as exc:
            raise HTTPException(409, str(exc)) from exc
        finally:
            DRAFTED_BY.reset(drafted)

    @app.post("/api/deploy/analyze")
    async def analyze(body: Analyze, _: Session = Depends(operator)) -> dict[str, Any]:
        """Read a repository (or the given files) and draft how to run it as an isolated
        application.
        """
        revision = None
        if body.files is not None:
            files = body.files
        elif body.repo and body.repo.rstrip("/") in DEMO_REPOS:
            files, revision = DEMO_REPOS[body.repo.rstrip("/")], "demo"
        elif body.repo:
            files, revision = await fetch_repo(body.repo)
        else:
            raise HTTPException(422, tr("Give a repository URL"))
        name = body.name or (body.repo or "app").rstrip("/").rsplit("/", 1)[-1]
        spec = analyzer.analyze(files, name, body.repo, revision)
        f = rt.fleet()
        candidates = [h for h in f.hosts() if h.platform == "linux" and h.site != "External"]
        best = max(
            candidates, key=lambda h: h.capacity.memory_mb - (h.usage.memory_mb or 0), default=None
        )
        return {
            "spec": dump(spec),
            "violations": dump(validate(spec)),
            "files": sorted(files),
            "suggested_host": best.id if best else None,
            "hosts": [{"id": h.id, "name": h.name, "os": h.os} for h in candidates],
        }

    web_routes(app, rt)

    async def repo_files(url: str) -> tuple[dict[str, str], str | None]:
        if url.rstrip("/") in DEMO_REPOS:
            return DEMO_REPOS[url.rstrip("/")], "demo"
        return await fetch_repo(url)

    # Before the catalog's own routes: /api/catalog/{adapter_id} would take these paths.
    catalog_sources_api.routes(app, rt, viewer, operator, admin, dump)
    apps_api.routes(app, rt, viewer, operator)
    workloads_api.routes(app, rt, viewer, operator, admin, dump, repo_files, interactive)
    emergency_api.routes(app, rt, viewer, operator, admin, dump)
    panel_api.routes(app, rt, viewer, operator, admin, dump)
    builds_api.routes(
        app, rt, viewer, operator, dump, repo_files, demo_page if rt.demo else webdocs.fetch
    )
    notifications_api.routes(
        app, rt, admin, person, lambda key: sessions.allow_login(key, limit=30)
    )
    zorec_api.routes(app, rt, viewer, admin, dump, tokens_allowed)
    onboarding_api.routes(app, rt, viewer, admin, dump)
    network_sources_api.routes(app, rt, viewer, admin, dump)
    proxmox_api.routes(app, rt, viewer, operator, admin, dump)
    relocate_api.routes(app, rt, viewer, operator, admin, dump)
    settings_index_api.routes(app, rt, viewer, operator, admin, tokens_allowed)
    carrier_api.routes(app, rt)
    console_api.routes(app, rt, lambda ws: live_session(ws.cookies.get(COOKIE)))
    console_api.screen_routes(
        app, rt, lambda conn: live_session(conn.cookies.get(COOKIE)), interactive
    )

    # -- web app -----------------------------------------------------------

    # Serve only files that exist in the built web app, by exact name.
    def ai_access(request: Request, via: str = "mcp") -> Session:
        value = bearer_value(request)
        try:
            if value is None:
                raise HTTPException(
                    401, tr("MCP needs an AI access, not an API token. Create one under API.")
                )
            found = token_session(request, value, kind="ai")
        except HTTPException as exc:
            raise PermissionError(str(exc.detail)) from exc
        found.ai, found.user = True, f"ai:{found.name}"
        found.lang = i18n.pick(request.headers.get("accept-language"), "en")
        # Who the program says it is (MCP replaces this with its clientInfo when sent).
        found.agent = request.headers.get("user-agent", "")[:80]
        found.via = via
        found.origin = f"{request.url.scheme}://{request.headers.get('host', request.url.netloc)}"
        return found

    def no_ai_here(_request: Request) -> str | None:
        if not rt.restricted:
            return None
        return tr(
            "This machine only carries out what OpsTend decides. Open OpsTend at {addresses}.",
            addresses=", ".join(rt.controller_urls()),
        )

    mcp = mcp_http.Endpoint(app, ai_access, no_ai_here, mcp_server.audit_with(rt.audit.record))
    app.state.mcp = mcp
    app.router.routes.append(Route("/mcp", endpoint=mcp, methods=["GET", "POST", "DELETE"]))
    agent = a2a.Endpoint(app, lambda request: ai_access(request, "a2a"), no_ai_here)
    app.state.a2a = agent
    app.router.routes.append(Route(a2a.PATH, endpoint=agent, methods=["POST"]))
    app.router.routes.append(
        Route(a2a.CARD_PATH, endpoint=a2a.CardEndpoint(no_ai_here), methods=["GET"])
    )

    @app.get("/metrics", tags=["API tokens"], response_class=Response)
    async def metrics(_: Session = Depends(viewer)) -> Response:
        """The state of the fleet in the Prometheus text format. Read it with an API token
        (read only is enough): `authorization: Bearer ot_…`.
        """
        return Response(opstend_metrics.render(rt), media_type=opstend_metrics.CONTENT_TYPE)

    static_files = (
        {str(f.relative_to(STATIC)): f for f in STATIC.rglob("*") if f.is_file()}
        if STATIC.is_dir()
        else {}
    )

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> Response:
        if path.startswith("api/"):
            raise HTTPException(404)
        file = static_files.get(path)
        if file is not None:
            headers = (
                {"Cache-Control": "public, max-age=31536000, immutable"}
                if path.startswith("assets/")
                else {}
            )
            return FileResponse(file, headers=headers)
        if "index.html" in static_files:
            return FileResponse(static_files["index.html"], headers={"Cache-Control": "no-store"})
        return JSONResponse({"detail": "web app not built; run npm run build in web/"}, 404)

    deprecation.flag_in_openapi(app)
    # Outermost: behind a public entry, the person's own address for everything below.
    app.add_middleware(unchanged.Compressed, paths={"/api/security", "/api/jobs"})
    app.add_middleware(ForwardedFor, entries=lambda: entry_service.tunnel_addresses(rt.store))
    return app
