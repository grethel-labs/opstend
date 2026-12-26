"""OpsTend's own core in a container of its own (issue #306, P6): the controller's side.

The controller (web app, data, keys) can run in a container on the Proxmox server it was
installed on, so that only the agent stays on the server. A person asks for the move; this
is one job with three steps, every one of them a preview first:

1. `core.move_prepare` - the server's agent makes the container (its data on Proxmox
   storage) and installs the same OpsTend version in it. Nothing changes for anybody.
2. `core.move_cutover` - the server's agent stops this controller, copies its data and
   settings into the container, starts it there and lets the old address forward to it.
   **The way back is the server's, not this controller's**: the server asks the new
   controller, every few seconds, for a proof that it is healthy and stays (below). If
   the proof does not come before the deadline, the server stops the container and starts
   the old controller again. The step is resumable: the job is part of the data that
   moved, so the new controller carries it on from here.
3. `core.move_settle` - the server joins the fleet as a managed node (it only carries
   out; the controller on it is gone), and the old copy waits for the hold time.

The new controller proves itself by `gate`: it leads, its data accept a write, its agent
runs, and its own record in the fleet carries its new name. Only then does it answer the
server's question (`GET /api/core/move/proof`) with an HMAC of the server's number under
a key the server put into its data. With `confirm: person`, a person has to say "keep it"
first. Afterwards `core.move_back` (the server takes everything back, whatever happened
since is lost) and `core.move_cleanup` (the old copy is deleted before the hold time
ends) are jobs of their own.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from opstend.cluster.consensus import Role
from opstend.core.jobs import PERSON, Context, Job, JobError, Kept, Step
from opstend.core.store import Store
from opstend.i18n import said, tr
from opstend.proxmox import core_guest as hostside

if TYPE_CHECKING:
    from opstend.runtime import Runtime

PREPARE = "core.move_prepare"
CUTOVER = "core.move_cutover"
SETTLE = "core.move_settle"
BACK = "core.move_back"
CLEANUP = "core.move_cleanup"
ACTIONS = (PREPARE, CUTOVER, SETTLE, BACK, CLEANUP)
TARGET = "system/core-guest"
OPSTEND = "/opt/opstend/current/bin/opstend"
COMMAND = "core-guest"
STATE_FILE = "core-move-state.json"  # written by this controller; the marker is the host's
JOIN_WAIT_S = 180.0
NONCE = re.compile(r"^[0-9a-f]{8,64}$")


class Settings(BaseModel):
    """What the person chooses (everything has a sensible default)."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["container", "vm"] = Field(
        default="container", description="`container` (the default) or `vm`."
    )
    name: str = Field(
        default="opstend-core", description="The container's name; also its name in the fleet."
    )
    bridge: str = Field(
        default="", description="The Proxmox bridge; empty: the one the server uses."
    )
    address: str = Field(default="auto", description="`auto`, or an address with its prefix.")
    gateway: str = ""
    storage: str = Field(default="", description="Proxmox storage for the disks; empty: chosen.")
    vmid: int | None = Field(
        default=None, ge=100, description="The container's number; empty: the next free one."
    )
    memory_mb: int = Field(default=1536, ge=512, le=65536)
    cores: int = Field(default=2, ge=1, le=32)
    disk_gb: int = Field(default=8, ge=4, le=512)
    data_gb: int = Field(
        default=0, ge=0, le=8192, description="0: three times what OpsTend holds, at least 8."
    )
    seconds: int = Field(
        default=600, ge=60, le=3600, description="How long the new OpsTend has to confirm."
    )
    hold_days: float = Field(
        default=14, ge=0, le=365, description="How long the old copy is kept; 0: not at all."
    )
    confirm: Literal["auto", "person"] = Field(
        default="auto", description="`person`: somebody has to say 'keep it' in the new OpsTend."
    )
    host_node: str = ""  # filled in when the job is made
    host_name: str = ""

    @field_validator("name", "bridge", "address", "gateway", "storage")
    @classmethod
    def _like_the_host(cls, v: Any, info: Any) -> Any:
        # The server checks again; refuse early what it would refuse.
        hostside.Request.model_validate({"action": "status", info.field_name: v})
        return v

    def request(self, action: str, **more: Any) -> dict[str, Any]:
        found = self.model_dump(exclude={"host_node", "host_name"}, exclude_defaults=False)
        return {"action": action, **found, **more}


# -- what is on this machine ------------------------------------------------------------------


def marker(data_dir: Path) -> dict[str, Any]:
    """What the server left for this controller: the move it is part of."""
    try:
        found = json.loads((data_dir / hostside.MARKER).read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def own_state(data_dir: Path) -> dict[str, Any]:
    try:
        found = json.loads((data_dir / STATE_FILE).read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _save_state(data_dir: Path, value: dict[str, Any]) -> None:
    path = data_dir / STATE_FILE
    temp = path.with_name(f".{STATE_FILE}.part")
    temp.write_text(json.dumps(value))
    temp.chmod(0o600)
    temp.replace(path)


def in_guest(data_dir: Path) -> bool:
    """Whether this controller was moved into its container."""
    return marker(data_dir).get("role") == "guest"


def proof(data_dir: Path, nonce: str) -> dict[str, Any]:
    """The answer to the server's question: only a confirmed controller can make the proof,
    because only it has the key (written by the server into this controller's data)."""
    found, mine = marker(data_dir), own_state(data_dir)
    if not NONCE.fullmatch(nonce) or found.get("role") != "guest" or not found.get("key"):
        return {"state": "none", "proof": None}
    if mine.get("id") != found.get("id") or mine.get("state") != "confirmed":
        return {"state": str(mine.get("state") or "waiting"), "proof": None}
    return {"state": "confirmed", "proof": hostside.digest(str(found["key"]), nonce)}


def overview(rt: Runtime) -> dict[str, Any]:
    found, mine = marker(rt.data_dir), own_state(rt.data_dir)
    where = "host"
    if found.get("role") == "guest":
        where = "guest"
    elif found.get("role") == "host" and found.get("state") == "rolled_back":
        where = "host"
    hold_until = None
    if where == "guest" and mine.get("confirmed_at") is not None:
        hold_until = float(mine["confirmed_at"]) + float(found.get("hold_days") or 0) * 86400
    return {
        "where": where,
        "move": found.get("id"),
        "state": mine.get("state") if where == "guest" else found.get("state"),
        "reason": found.get("reason"),
        "address": found.get("address"),
        "hold_until": datetime.fromtimestamp(hold_until, UTC).isoformat() if hold_until else None,
        "needs_person": where == "guest"
        and found.get("confirm") == "person"
        and mine.get("state") == "healthy",
        "checks": mine.get("checks") or [],
    }


# -- the new controller proves itself ---------------------------------------------------------


async def gate(rt: Runtime) -> list[str]:
    """The checks of a controller that was just moved; the names of those that failed."""
    failed: list[str] = []
    if rt.raft.role != Role.LEADER:
        failed.append(tr("It does not lead the fleet yet."))
        return failed
    try:
        await asyncio.wait_for(
            rt.write({"op": "meta", "key": "core-move.seen", "value": str(time.time())}), 15
        )
    except Exception:
        failed.append(tr("The data do not accept a change."))
    from opstend.agent import SOCKET

    with contextlib.suppress(OSError):
        if not SOCKET.exists():
            failed.append(tr("The agent of this machine does not run."))
    me = rt.store.get("node", rt.config.node.id)
    if me is None:
        failed.append(tr("This controller's own record is missing."))
    elif me.get("name") != rt.config.node.name or me.get("address") != rt.config.node.address:
        try:
            await rt.write(
                {
                    "op": "put",
                    "kind": "node",
                    "id": rt.config.node.id,
                    "data": {
                        **me,
                        "name": rt.config.node.name,
                        "address": rt.config.node.address,
                    },
                }
            )
        except Exception:
            failed.append(tr("This controller's own record could not be changed."))
    return failed


async def watch(rt: Runtime) -> None:
    """Every few seconds on a controller that was just moved, until it is confirmed."""
    found = marker(rt.data_dir)
    if found.get("role") != "guest" or rt.demo:
        return
    mine = own_state(rt.data_dir)
    if mine.get("id") == found.get("id") and mine.get("state") == "confirmed":
        return
    if mine.get("id") != found.get("id"):
        mine = {"id": found.get("id"), "state": "checking"}
    if mine.get("state") == "healthy":
        return  # waiting for a person
    failed = await gate(rt)
    mine["checks"] = failed
    if not failed:
        mine["state"] = "confirmed" if found.get("confirm") != "person" else "healthy"
        if mine["state"] == "confirmed":
            mine["confirmed_at"] = time.time()
        rt.audit.record("system", "core.move.healthy", TARGET)
    _save_state(rt.data_dir, mine)


async def confirm(rt: Runtime, user: str) -> dict[str, Any]:
    """A person says the new controller stays."""
    found, mine = marker(rt.data_dir), own_state(rt.data_dir)
    if found.get("role") != "guest" or mine.get("state") != "healthy":
        raise JobError(tr("There is nothing to confirm."))
    mine.update(state="confirmed", confirmed_at=time.time())
    _save_state(rt.data_dir, mine)
    rt.audit.record(user, "core.move.confirm", TARGET)
    return overview(rt)


# -- the actions ------------------------------------------------------------------------------


async def _root(
    rt: Runtime, node: str | None, request: dict[str, Any], timeout: float = 120
) -> dict[str, Any]:
    """The server's fixed command (`opstend core-guest`) through the agent of `node` (this
    machine when it is None)."""
    try:
        runner = rt.runner_for(node or rt.config.node.id)
    except ConnectionError as exc:
        raise JobError(
            tr("The Proxmox server cannot be reached: {reason}", reason=said(exc))
        ) from exc
    res = await runner.run(
        [OPSTEND, COMMAND], input_data=json.dumps(request).encode(), check=False, timeout=timeout
    )
    if res.code != 0:
        raise JobError(
            tr(
                "The Proxmox server refused: {reason}",
                reason=" ".join((res.stderr or res.stdout).split())[-300:] or "–",
            )
        )
    try:
        out = json.loads(res.stdout)
    except ValueError:
        out = {}
    return out if isinstance(out, dict) else {}


def _settings(params: dict[str, Any]) -> Settings:
    try:
        return Settings.model_validate(params["settings"])
    except (ValidationError, KeyError, ValueError) as exc:
        raise JobError(tr("The settings for the move are not valid.")) from exc


def _prepared(ctx: Context) -> dict[str, Any]:
    """What the first step made (its output)."""
    step = next((s for s in ctx.job.steps if s.action == PREPARE), None)
    if step is None or not step.output.get("id"):
        raise JobError(tr("The container was not made."))
    return dict(step.output)


class _Base:
    category = "system"
    name = ""

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, self.rt.config.node.id]

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return True

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        return None

    def _refuse_if_moved(self) -> None:
        if in_guest(self.rt.data_dir):
            raise JobError(tr("OpsTend already runs in its own container."))


class Prepare(_Base):
    name = PREPARE

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        self._refuse_if_moved()
        s = _settings(params)
        found = await _root(self.rt, None, s.request("probe"))
        if not found.get("pve"):
            raise JobError(tr("This machine is not a Proxmox VE server."))
        if not found.get("storage"):
            raise JobError(
                str(found.get("storage_problem") or tr("No storage can take the container."))
            )
        if not (found.get("old") or {}).get("running"):
            raise JobError(tr("OpsTend does not run on this server."))
        if any(
            n.get("name") == s.name and n.get("id") != self.rt.config.node.id
            for n in self.rt.store.list("node")
        ):
            raise JobError(
                tr("A node named {name} exists already. Choose another name.", name=s.name)
            )
        if s.kind == "vm":
            return tr(
                "Make the VM {name} on {node} (bridge {bridge}, {address}, {memory} MB memory, "
                "system disk and a second disk of {data} GB for OpsTend's data on {storage}) "
                "and install OpsTend {version} in it, the same version as here. Nothing "
                "changes for anybody yet.",
                name=s.name,
                node=found["node"],
                bridge=found["network"]["bridge"],
                address=s.address if s.address != "auto" else tr("a free address"),
                memory=s.memory_mb,
                storage=found["storage"],
                data=found["data_gb"],
                version=found["version"],
            )
        return tr(
            "Make the container {name} on {node} (bridge {bridge}, {address}, {memory} MB "
            "memory, disk on {storage}, {data} GB for OpsTend's data) and install OpsTend "
            "{version} in it, the same version as here. Nothing changes for anybody yet.",
            name=s.name,
            node=found["node"],
            bridge=found["network"]["bridge"],
            address=s.address if s.address != "auto" else tr("a free address"),
            memory=s.memory_mb,
            storage=found["storage"],
            data=found["data_gb"],
            version=found["version"],
        )

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        self._refuse_if_moved()
        s = _settings(params)
        made = await _root(self.rt, None, s.request("create", mode="move"), timeout=2400)
        return {k: made.get(k) for k in ("id", "vmid", "name", "address", "version", "storage")}

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        if in_guest(self.rt.data_dir):
            raise Kept  # this controller is the container's: it stays
        if result.get("id"):
            await _root(self.rt, None, {"action": "remove", "id": result["id"]}, timeout=600)


class Cutover(_Base):
    name = CUTOVER

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        self._refuse_if_moved()
        s = _settings(params)
        if s.kind == "vm":
            return tr(
                "Move OpsTend into the VM. OpsTend does not answer for a few minutes while its "
                "data are copied. Then the VM answers at this address too. If the new OpsTend "
                "does not confirm in time (minutes: {minutes}), this server stops the VM and "
                "starts the present OpsTend again, by itself. Everything done in the new "
                "OpsTend in the meantime is lost then.",
                minutes=max(1, s.seconds // 60),
            )
        return tr(
            "Move OpsTend into the container. OpsTend does not answer for a few minutes while "
            "its data are copied. Then the container answers at this address too. If the new "
            "OpsTend does not confirm in time (minutes: {minutes}), this server stops the "
            "container and starts the present OpsTend again, by itself. Everything done in the "
            "new OpsTend in the meantime is lost then.",
            minutes=max(1, s.seconds // 60),
        )

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        rt = self.rt
        s = _settings(params)
        found = marker(rt.data_dir)
        if found.get("role") == "guest":  # carried on by the new controller
            end = time.monotonic() + s.seconds
            while time.monotonic() < end:
                if own_state(rt.data_dir).get("state") == "confirmed":
                    return {"id": found.get("id"), "where": "guest"}
                await asyncio.sleep(2)
            raise JobError(tr("The new OpsTend did not confirm in time."))
        if found.get("role") == "host" and found.get("state") == "rolled_back":
            reason = str(found.get("reason") or "")
            (rt.data_dir / hostside.MARKER).unlink(missing_ok=True)
            raise JobError(tr("The move went back to this OpsTend: {reason}", reason=reason))
        prepared = _prepared(ctx)
        token = await rt.issue_join_token(trust="managed", ttl_minutes=s.seconds // 60 + 20)
        await _root(
            rt,
            None,
            s.request(
                "cutover",
                id=prepared["id"],
                host_token=token,
                host_node=s.host_node,
                host_name=s.host_name,
            ),
        )
        # From here the server moves this controller. It stops this process; the job goes on
        # in the new one. If it comes back instead, the step ends by the note above.
        end = time.monotonic() + s.seconds + 300
        while time.monotonic() < end:
            await asyncio.sleep(5)
        raise JobError(tr("The move did not finish in time."))

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return result.get("where") == "guest"

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        raise Kept  # the server took it back by itself, or it stays moved


class Settle(_Base):
    name = SETTLE

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        s = _settings(params)
        keep = (
            tr("The old copy is deleted at once.")
            if s.hold_days == 0
            else tr("The old copy is kept, then deleted (days: {days}).", days=f"{s.hold_days:g}")
        )
        return tr(
            "Add this server to the fleet as a managed node ({name}): it carries out and keeps no "
            "data of the fleet. {keep}",
            name=s.host_name,
            keep=keep,
        )

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        s = _settings(params)
        # The server confirms within seconds of the controller; it may take longer to be asked.
        end = time.monotonic() + s.seconds + JOIN_WAIT_S
        while time.monotonic() < end:
            node = self.rt.store.get("node", s.host_node)
            if node and node.get("state") == "healthy":
                return {"node": s.host_node, "name": node.get("name")}
            await asyncio.sleep(3)
        raise JobError(
            tr(
                "OpsTend runs in its container, but this server did not join as {name}. Add it "
                "under Hosts.",
                name=s.host_name,
            )
        )

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        node = self.rt.store.get("node", str(result.get("node")))
        return bool(node and node.get("state") == "healthy")

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        raise Kept


def _host_node(rt: Runtime) -> str:
    """The managed node of the server this controller was moved away from."""
    found = marker(rt.data_dir)
    name = str(found.get("host_name") or "")
    for node in rt.store.list("node"):
        if node.get("name") == name and node.get("id") != rt.config.node.id:
            return str(node["id"])
    raise JobError(tr("The server this OpsTend came from is not a node of the fleet."))


class Back(_Base):
    name = BACK

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        if not in_guest(self.rt.data_dir):
            raise JobError(tr("OpsTend does not run in its own container."))
        return tr(
            "Go back to the old OpsTend on the server: the container stops and the old OpsTend "
            "starts with the data it had before the move. Everything done since is lost. This "
            "works only while the old copy is kept."
        )

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        found = marker(self.rt.data_dir)
        await _root(self.rt, _host_node(self.rt), {"action": "back", "id": found["id"]})
        return {"id": found["id"]}

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        raise Kept


class Cleanup(_Base):
    name = CLEANUP

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        if not in_guest(self.rt.data_dir):
            raise JobError(tr("OpsTend does not run in its own container."))
        return tr(
            "Delete the old copy of OpsTend's data on the server now. Going back to it is not "
            "possible afterwards."
        )

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        found = marker(self.rt.data_dir)
        await _root(self.rt, _host_node(self.rt), {"action": "cleanup", "id": found["id"]})
        return {"id": found["id"]}

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        raise Kept


def register(rt: Runtime) -> None:
    for cls in (Prepare, Cutover, Settle, Back, Cleanup):
        rt.registry.register(cls(rt))


# -- making the jobs ----------------------------------------------------------------------------


def job(rt: Runtime, settings: Settings, user: str) -> Job:
    if in_guest(rt.data_dir):
        raise JobError(tr("OpsTend already runs in its own container."))
    name = rt.config.node.name
    settings = settings.model_copy(update={"host_name": name, "host_node": f"node-{name}-host"})
    params: dict[str, Any] = {"settings": settings.model_dump(mode="json"), PERSON: True}
    vm = settings.kind == "vm"
    return Job(
        title=tr("Run OpsTend in its own VM") if vm else tr("Run OpsTend in its own container"),
        category="system",
        target=TARGET,
        reason=(
            tr(
                "OpsTend's controller has full rights in your fleet. In its own VM it is "
                "separated from the server, and the server only keeps the agent."
            )
            if vm
            else tr(
                "OpsTend's controller has full rights in your fleet. In its own container it is "
                "separated from the server, and the server only keeps the agent."
            )
        ),
        steps=[Step(action=a, params=dict(params)) for a in (PREPARE, CUTOVER, SETTLE)],
        requested_by=user,
        idempotency_key=f"{TARGET}:move",
    )


def simple_job(action: str, title: str, user: str) -> Job:
    return Job(
        title=title,
        category="system",
        target=TARGET,
        requested_by=user,
        steps=[Step(action=action, params={PERSON: True})],
    )
