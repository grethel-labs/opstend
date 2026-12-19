"""Host management requests and one-time onboarding credentials on the leader."""

from __future__ import annotations

import asyncio
import secrets
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from opstend import i18n
from opstend.api.auth import Role, Session
from opstend.cluster import vote_notes
from opstend.core.jobs import Context, FunctionAction, Job, Step
from opstend.core.policy import PRESETS, Category, Verdict
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.onboarding import linux
from opstend.onboarding.tasks import Progress, Task

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ADD = "cluster.add_node"
EDIT = "cluster.edit_node"
REMOVE = "cluster.remove_node"
HOST_OPERATIONS = {ADD: "add", EDIT: "edit", REMOVE: "remove"}
NAME = r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$"
TTL = 1800


class Grant(BaseModel):
    operation: Literal["add", "edit", "remove"]
    target: str = Field(min_length=1, max_length=253, pattern=r"^[a-zA-Z0-9.:-]+$")


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["add", "edit", "remove"]
    target: str = Field(min_length=1, max_length=253, pattern=r"^[a-zA-Z0-9.:-]+$")
    name: Annotated[str, Field(pattern=NAME)] | None = None
    controller: bool | None = None
    credential: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")] | None = None


class HostChanges:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self.credentials: dict[str, tuple[float, int, str, linux.LinuxRequest]] = {}
        self.lock = asyncio.Lock()
        for action, run, verify in (
            (ADD, self.install, self.verify_install),
            (EDIT, self.edit, self.verify_edit),
        ):
            rt.registry.register(
                FunctionAction(
                    action,
                    Category.POWER,
                    describe=self.describe,
                    execute=run,
                    check=verify,
                    undo=self.undo_edit if action == EDIT else None,
                    facts=self.facts,
                )
            )

    @property
    def full_automation(self) -> bool:
        return self.rt.policy.autonomy == PRESETS["full"]

    def granted(self, token: str, operation: str, target: str) -> bool:
        record = self.rt.store.get("api_token", token)
        if not record or record["role"] not in (Role.OPERATOR, Role.ADMIN):
            return False
        owner = self.rt.store.get("user", record["created_by"])
        role = owner.get("role") if owner else Role.ADMIN if self.rt.demo else None
        expires = record.get("expires")
        return (
            role == Role.ADMIN
            and (expires is None or time.time() < expires)
            and {"operation": operation, "target": target} in record.get("host_grants", [])
        )

    def purge(self) -> None:
        now = time.monotonic()
        for ref, (until, term, _token, _request) in list(self.credentials.items()):
            if now >= until or self.rt.raft.term != term:
                self.credentials.pop(ref, None)

    def stage(self, request: linux.LinuxRequest, token: str) -> str:
        self.purge()
        if len(self.credentials) >= 50:
            raise RuntimeError(tr("Too many onboarding requests. Try again later."))
        ref = secrets.token_hex(16)
        self.credentials[ref] = (time.monotonic() + TTL, self.rt.raft.term, token, request)
        asyncio.get_running_loop().call_later(TTL, self.credentials.pop, ref, None)
        return ref

    def staged(self, ref: str, token: str, address: str) -> linux.LinuxRequest:
        self.purge()
        found = self.credentials.get(ref)
        if not found or found[2] != token or found[3].address != address:
            raise RuntimeError(tr("The one-time SSH credentials have expired or do not match."))
        return found[3]

    def validate_edit(self, p: dict[str, Any]) -> dict[str, Any]:
        node = self.rt.store.get("node", p["node"])
        if node is None:
            raise RuntimeError(tr("Unknown node"))
        if p.get("name"):
            taken = self.rt.node_names(exclude=p["node"])
            if p["name"].casefold() in {name.casefold() for name in taken}:
                raise RuntimeError(tr("The node name {name} is already in use.", name=p["name"]))
        if p.get("controller") is not None:
            blockers = self.rt.controller_choice(p["node"], p["controller"])
            if blockers:
                raise RuntimeError(" ".join(blockers))
        return node

    def describe(self, p: dict[str, Any]) -> str:
        if "address" in p:
            return tr("Install OpsTend on {address} and join the cluster", address=p["address"])
        node = self.validate_edit(p)
        name = p.get("name")
        controller = p.get("controller")
        if name and controller is not None:
            return (
                tr(
                    "Rename {name} to {new_name} and allow it to be a controller",
                    name=node["name"],
                    new_name=name,
                )
                if controller
                else tr(
                    "Rename {name} to {new_name} and exclude it as a controller",
                    name=node["name"],
                    new_name=name,
                )
            )
        if name:
            return tr("Rename {name} to {new_name}", name=node["name"], new_name=name)
        if controller:
            return tr("Let {name} be a controller", name=node["name"])
        return tr("Never let {name} be a controller", name=node["name"])

    def facts(self, p: dict[str, Any], store: Store) -> Any:
        if "address" in p:
            return sorted(n["id"] for n in store.list("node") if n["address"] == p["address"])
        node = store.get("node", p["node"]) or {}
        return [
            node.get("name"),
            node.get("labels"),
            sorted(self.rt.node_names(exclude=p["node"])),
            self.rt.controller_choice(p["node"], p["controller"])
            if node and p.get("controller") is not None
            else [],
        ]

    async def prepare(self, request: Request, session: Session) -> Job:
        operation, target = request.operation, request.target
        if session.api_token_id and not self.granted(session.api_token_id, operation, target):
            raise PermissionError
        async with self.lock:
            params: dict[str, Any] = {"node": target}
            notes: list[str] = []
            if request.credential:
                for existing in self.rt.engine.list(open_only=True):
                    if existing.idempotency_key == f"host-add:{request.credential}":
                        if (
                            operation == "add"
                            and existing.requested_by == session.user
                            and existing.target == f"address/{target}"
                        ):
                            return existing
                        raise ValueError
            if operation == "add":
                if request.credential is None or request.controller is not None:
                    raise ValueError
                source = self.staged(request.credential, session.api_token_id, target)
                if request.name and request.name != source.name:
                    raise ValueError
                if any(n.address == target for n in self.rt.fleet().nodes()):
                    raise RuntimeError(tr("This host has already joined the cluster."))
                params = {"address": target, "credential": request.credential}
                title = self.describe(params)
                action = ADD
                # What a second node changes about who decides.
                notes = vote_notes.joining(self.rt.store, list(self.rt.raft.voters))
            elif operation == "edit":
                if request.credential is not None or (
                    request.name is None and request.controller is None
                ):
                    raise ValueError
                params.update(name=request.name, controller=request.controller)
                title = self.describe(params)
                action = EDIT
            else:
                if (
                    request.name is not None
                    or request.controller is not None
                    or request.credential is not None
                ):
                    raise ValueError
                plan = self.rt.removal_plan(target)
                if plan["blockers"]:
                    raise RuntimeError(" ".join(plan["blockers"]))
                notes = plan.get("warnings", [])
                title = tr(
                    "Remove {name} from the cluster and refuse its certificate",
                    name=(self.rt.store.get("node", target) or {}).get("name", target),
                )
                action = REMOVE
            if session.api_token_id:
                params["request_token"] = session.api_token_id
            policy = self.rt.policy
            automatic = bool(session.api_token_id) and self.full_automation
            start = None
            if automatic:
                now = datetime.now(UTC)
                verdict = self.rt.governor.decide(Category.POWER, f"host/{target}", now=now).verdict
                automatic = verdict in (Verdict.RUN, Verdict.WAIT_WINDOW)
                if verdict == Verdict.WAIT_WINDOW:
                    start = policy.window.next_open(now)[0]
                    if action == ADD and request.credential:
                        if (
                            time.monotonic() + (start - now).total_seconds()
                            >= self.credentials[request.credential][0]
                        ):
                            raise RuntimeError(
                                tr("Stage the SSH credentials closer to the maintenance window.")
                            )
            job = await self.rt.engine.preview(
                Job(
                    title=title,
                    category=Category.POWER,
                    target=f"address/{target}" if action == ADD else f"node/{target}",
                    requested_by=session.user,
                    reason=i18n.joined(notes, " ") if notes else "",
                    idempotency_key=f"host-add:{request.credential}" if action == ADD else None,
                    steps=[Step(action=action, params=params)],
                    not_before=start,
                ),
                auto_approve=automatic,
            )
            if automatic:
                self.rt.governor.spend(Category.POWER, f"host/{target}")
                await self.rt.dispatch()
            return job

    async def install(self, p: dict[str, Any], ctx: Context) -> dict[str, Any]:
        ref, target = p["credential"], p["address"]
        request = self.staged(ref, p.get("request_token", ""), target)
        self.credentials.pop(ref)
        if self.facts(p, self.rt.store):
            raise RuntimeError(tr("This host has already joined the cluster."))
        progress = Progress(
            Task(id=ctx.job.id, kind="linux", title=ctx.job.title), lambda _task: None
        )
        return await self.run_install(request, progress)

    async def run_install(self, request: linux.LinuxRequest, progress: Progress) -> dict[str, Any]:
        """Run the same SSH installer for the web wizard and host management jobs."""
        if self.rt.demo:
            from opstend.demo.onboarding import DemoSession

            async def connect(*_args: Any) -> Any:
                return DemoSession(self.rt, request.address, self.rt.demo_delay)

            return await linux.add_linux_host(
                request, self.rt, progress, connect=connect, package=linux.demo_package
            )
        return await linux.add_linux_host(request, self.rt, progress)

    async def verify_install(self, p: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        node = self.rt.store.get("node", result["node_id"])
        return bool(node and node.get("host_id") == result["host_id"])

    async def edit(self, p: dict[str, Any], ctx: Context) -> dict[str, Any]:
        node = self.validate_edit(p)
        before = {"name": node["name"], "controller": node.get("labels", {}).get("voter") != "no"}
        await self.rt.edit_node(p["node"], p.get("name"), p.get("controller"))
        return before

    async def verify_edit(self, p: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        node = self.rt.store.get("node", p["node"])
        return bool(
            node
            and (p.get("name") is None or node["name"] == p["name"])
            and (
                p.get("controller") is None
                or (node.get("labels", {}).get("voter") != "no") == p["controller"]
            )
        )

    async def undo_edit(self, p: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        await self.rt.edit_node(
            p["node"],
            result["name"] if p.get("name") else None,
            result["controller"] if p.get("controller") is not None else None,
        )
