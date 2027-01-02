"""The Directory's own VM, made by OpsTend (part 8a of docs/design-directory-vm.md).

One job, **Run the Directory in its own VM**, asks a person first, then:

1. has the agent of a Proxmox VE server that is an OpsTend node create the VM
   (`opstend directory-vm`, `proxmox.directory_vm`), with an SSH host key and a one-off
   setup login made here, in memory;
2. waits for the first boot over SSH with that host key pinned, then has the server
   take the cloud-init snippet away again;
3. adds the VM as a node through the usual SSH installer, without a vote and marked
   `role=directory`, so no application is placed there;
4. removes the setup login from the VM.

Neither key is stored: the host key is pinned by the join like any other node's, and
the setup login is gone once the node runs. What is kept (`directory/vm`) holds only
where the VM runs and which node it is.

FreeIPA inside it is the job's second step, part 8b (`directory_realm`).
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from opstend import directory, directory_backup, directory_realm
from opstend.core.jobs import Context, Job, JobError, Step
from opstend.core.store import Store
from opstend.i18n import said, tr
from opstend.proxmox import directory_vm as hostside

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTION = "directory.vm"
TARGET = "system/directory-vm"
DOC = "vm"  # directory/vm: where the Directory's VM runs and which node it is
OPSTEND = "/opt/opstend/current/bin/opstend"
COMMAND = "directory-vm"
LABELS = ("voter=no", "role=directory")
# Where the web app of OpsTend's node in this VM listens: FreeIPA's certificate authority
# needs 8443 there, and nobody outside needs the web app of a node without a vote.
NODE_WEB = "127.0.0.1:18443"
FIRST_BOOT_S = 600.0


class Settings(BaseModel):
    """What the person chooses."""

    model_config = ConfigDict(extra="forbid")

    server: str = Field(min_length=1, max_length=64)  # node id of the Proxmox VE server
    bridge: str = Field(min_length=1, max_length=15, pattern=hostside.BRIDGE.pattern)
    address: str  # with its prefix
    gateway: str
    # "" for the Proxmox VE server's own name servers
    nameservers: list[str] = Field(default_factory=list, max_length=3)
    fqdn: str = "ipa01.ipa.home.arpa"
    storage: str = Field(default="", max_length=64)
    memory_mb: int = Field(default=6144, ge=4096, le=65536)
    # A copy of the Directory's whole state to restore instead of installing a new one
    # (`opstend.directory_restore`), and whether newer data is taken in after it.
    restore: str = Field(default="", max_length=64)
    newer_data: bool = True

    @field_validator("address", "gateway", "nameservers", "fqdn", "storage")
    @classmethod
    def _same_as_host(cls, v: Any, info: Any) -> Any:
        # The server checks again; refuse early what it would refuse.
        hostside.Request.model_validate({"action": "status", info.field_name: v})
        return v

    def checked(self) -> Settings:
        if "." not in self.fqdn:
            raise ValueError(tr("The Directory needs a full DNS name."))
        if ipaddress.IPv4Address(self.gateway) not in ipaddress.IPv4Interface(self.address).network:
            raise ValueError(tr("The gateway is not in the address's network."))
        return self


def current(rt: Runtime) -> dict[str, Any] | None:
    return rt.store.get(directory.KIND, DOC)


def standing(rt: Runtime) -> dict[str, Any] | None:
    """The VM while its node is listed. One removed from the cluster is lost: a new one
    may be made in its place, from the copies of the old one."""
    doc = current(rt)
    return doc if doc and rt.store.get("node", doc.get("node") or "") else None


def servers(rt: Runtime) -> list[dict[str, Any]]:
    """Proxmox VE servers that are OpsTend nodes, with their bridges, for the form."""
    out = []
    for node in rt.store.list("node"):
        host = rt.store.get("host", node.get("host_id") or "") or {}
        if not (host.get("facts") or {}).get("proxmox") or node.get("state") != "healthy":
            continue
        bridges = [
            {"name": b["name"], "address": b.get("address")}
            for b in rt.store.list("bridge")
            if b.get("host_id") == host["id"]
        ]
        out.append({"node": node["id"], "name": node.get("name"), "bridges": bridges})
    return sorted(out, key=lambda s: str(s["name"]))


def overview(rt: Runtime) -> dict[str, Any]:
    return {
        "vm": standing(rt),
        "servers": servers(rt),
        "admin_password": directory_realm.has_secret(rt, directory_realm.ADMIN_SECRET),
        "backups": directory_backup.records(rt),
        "outside": directory_backup.outside_state(rt),
        "whole": directory_backup.whole_copies(rt),
        "last_whole": directory_backup.last_whole(rt),
    }


def step(settings: Settings) -> Step:
    return Step(action=ACTION, params=settings.model_dump())


def job(rt: Runtime, settings: Settings, user: str) -> Job:
    settings = settings.checked()
    second = directory_realm.step(settings.fqdn)
    title = tr("Run the Directory in its own VM")
    if settings.restore:
        directory_realm.restorable(
            rt, settings.restore, settings.newer_data, settings.fqdn, settings.address,
            settings.server,
        )  # fmt: skip
        second = directory_realm.restore_step(settings.fqdn, settings.restore, settings.newer_data)
        title = tr("Restore the Directory in a new VM")
    return Job(
        title=title,
        category="system",
        target=TARGET,
        steps=[step(settings), second],
        requested_by=user,
        idempotency_key=f"{TARGET}:{settings.fqdn}",
    )


def keypair() -> tuple[str, str]:
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    ).decode()
    public = (
        key.public_key()
        .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        .decode()
    )
    return private, public


async def _on_server(
    rt: Runtime, server: str, request: dict[str, Any], timeout: float, command: str = COMMAND
) -> dict[str, Any]:
    try:
        runner = rt.runner_for(server)
    except ConnectionError as exc:
        raise JobError(
            tr("{node} cannot be reached: {reason}", node=server, reason=said(exc))
        ) from exc
    res = await runner.run(
        [OPSTEND, command], input_data=json.dumps(request).encode(), check=False, timeout=timeout
    )
    if res.code != 0:
        why = " ".join((res.stderr or res.stdout).split())[-300:] or "–"
        if command == "libvirt-vm":  # `backends.libvirt_vm.COMMAND`; the others: Proxmox VE
            raise JobError(tr("libvirt on {node} refused: {reason}", node=server, reason=why))
        raise JobError(
            tr("The Proxmox VE server {node} refused: {reason}", node=server, reason=why)
        )
    try:
        out = json.loads(res.stdout)
    except ValueError:
        out = {}
    return out if isinstance(out, dict) else {}


async def _first_boot(address: str, host_key: str, private: str) -> None:
    """Until the VM answers with the pinned host key and cloud-init has finished."""
    from opstend.onboarding.ssh import Session, SSHError

    loop = asyncio.get_running_loop()
    deadline = loop.time() + FIRST_BOOT_S
    last = ""
    while loop.time() < deadline:
        try:
            session = await Session.connect(
                address, host_key, hostside.SETUP_USER, private_key=private
            )
        except SSHError as exc:
            last = str(exc)
            await asyncio.sleep(5)
            continue
        try:
            await session.run("cloud-init status --wait >/dev/null 2>&1 || true", root=True,
                              timeout=FIRST_BOOT_S)  # fmt: skip
            return
        finally:
            await session.close()
    raise JobError(tr("The new VM did not answer over SSH: {reason}", reason=last or "–"))


async def _drop_setup_login(address: str, host_key: str, private: str) -> None:
    from opstend.onboarding.ssh import Session

    session = await Session.connect(address, host_key, hostside.SETUP_USER, private_key=private)
    try:
        user = hostside.SETUP_USER
        await session.run(
            f"rm -f /home/{user}/.ssh/authorized_keys /etc/sudoers.d/90-cloud-init-users"
            f" && usermod -L -e 1 {user}",
            root=True,
            timeout=60,
        )
    finally:
        await session.close()


# The same steps serve every VM OpsTend makes (`workloads.backends.proxmox_vm`).
on_server = _on_server
first_boot = _first_boot
drop_setup_login = _drop_setup_login


class MakeVm:
    name = ACTION
    category = "system"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.version(directory.KIND, DOC)]

    def _settings(self, params: dict[str, Any]) -> Settings:
        try:
            return Settings.model_validate(params).checked()
        except (ValidationError, ValueError) as exc:
            raise JobError(tr("The settings for the Directory's VM are not valid.")) from exc

    def _refusal(self, s: Settings) -> str | None:
        if standing(self.rt):
            return tr("OpsTend already runs a Directory VM.")
        name = s.fqdn.split(".", 1)[0]
        if self.rt.node_by_name(name):
            return tr(
                "A machine named {name} is still listed in the cluster. Remove it first "
                "(Cluster and roles), or give the Directory's VM another name.",
                name=name,
            )
        lost = current(self.rt)
        # The Directory of a lost VM of OpsTend's own is still selected: that one is replaced.
        ours = lost and (directory.managed(self.rt) or {}).get("vm") == lost.get("vmid")
        if not ours and directory.selected(self.rt) != "disabled" and directory.address(self.rt):
            return tr(
                "Another Directory is selected. OpsTend makes its own only while none is selected."
            )
        if s.server not in {item["node"] for item in servers(self.rt)}:
            return tr("{node} is not a Proxmox VE server OpsTend manages.", node=s.server)
        if s.restore:  # asked again when the job runs: before anything is created
            directory_realm.restorable(
                self.rt, s.restore, s.newer_data, s.fqdn, s.address, s.server
            )
        return None

    async def _really_lost(self, s: Settings) -> dict[str, Any] | None:
        """The VM that a new one replaces. Its node being removed says nothing about the
        VM: while it runs, or could be started again, a second Directory of the same name
        would follow, and both would take writes."""
        lost = current(self.rt)
        if not lost or standing(self.rt):
            return None
        asked = {"action": "alive", "vmid": lost["vmid"], "address": lost["network"]}
        others = [item["node"] for item in servers(self.rt)]
        for server in dict.fromkeys([s.server, lost["server"], *others]):
            try:
                found = await _on_server(self.rt, server, asked, 60)
            except (JobError, ConnectionError):
                if server == s.server:  # the VM would be made there
                    raise
                continue
            if found.get("answers"):
                raise JobError(
                    tr("The old Directory still runs. Shut down or delete its VM first.")
                )
            if found.get("exists"):
                raise JobError(
                    tr(
                        "The old Directory's VM (number {vmid}) still exists. Delete it "
                        "first: started again, it would be a second Directory.",
                        vmid=lost["vmid"],
                    )
                )
        return lost

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        s = self._settings(params)
        if refused := self._refusal(s):
            raise JobError(refused)
        lost = await self._really_lost(s)
        says = []
        if lost:
            says.append(
                tr(
                    "Replaces the lost Directory VM {vmid} ({name}).",
                    vmid=lost["vmid"],
                    name=lost["fqdn"],
                )
            )
        if s.restore:
            await directory_realm.confirm(self.rt, s.restore, s.newer_data)
            full, data = directory_realm.chosen(self.rt, s.restore, s.newer_data)
            says.append(
                tr(
                    "It gets back the Directory as the copy of {when:%Y-%m-%d %H:%M} holds it.",
                    when=(data or full).created_at,
                )
            )
        says.append(tr(
            "Create a VM {name} on {server} (bridge {bridge}, {address}, {memory} MB memory, "
            "Rocky Linux 9) and add it as a node without a vote that runs no applications.",
            name=s.fqdn,
            server=s.server,
            bridge=s.bridge,
            address=s.address,
            memory=s.memory_mb,
        ))  # fmt: skip
        return " ".join(says)

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        rt = self.rt
        s = self._settings(params)
        if refused := self._refusal(s):
            raise JobError(refused)
        await self._really_lost(s)  # again: it may have been started since the preview
        if s.restore:
            await directory_realm.confirm(rt, s.restore, s.newer_data)
        host_private, host_public = keypair()
        setup_private, setup_public = keypair()
        address = str(ipaddress.IPv4Interface(s.address).ip)
        made: dict[str, Any] = {}
        try:
            made = await _on_server(rt, s.server, {
                "action": "create", "fqdn": s.fqdn, "bridge": s.bridge, "address": s.address,
                "gateway": s.gateway, "nameservers": s.nameservers, "storage": s.storage,
                "memory_mb": s.memory_mb, "host_key": host_private,
                "host_key_public": host_public, "setup_key": setup_public,
            }, timeout=1800)  # fmt: skip
            del host_private
            await _first_boot(address, host_public, setup_private)
            await _on_server(rt, s.server, {"action": "finish", "vmid": made["vmid"]}, 120)
            joined = await self._join(s, address, host_public, setup_private, ctx)
            made.update(node=joined["node_id"], host=joined["host_id"])
            await _drop_setup_login(address, host_public, setup_private)
        except BaseException as exc:
            await self._undo(s, made)
            if isinstance(exc, JobError):
                raise
            if isinstance(exc, Exception):
                raise JobError(
                    tr("The Directory's VM could not be made: {reason}", reason=said(exc, 300))
                ) from exc
            raise
        doc = {
            "server": s.server, "vmid": made["vmid"], "storage": made.get("storage"),
            "node": made["node"], "host": made["host"], "fqdn": s.fqdn, "address": address,
            "network": s.address, "nameservers": made.get("nameservers") or s.nameservers,
            "made_at": datetime.now(UTC).isoformat(),
        }  # fmt: skip
        await rt.write({"op": "put", "kind": directory.KIND, "id": DOC, "data": doc})
        return {"vmid": made["vmid"], "node": made["node"]}

    async def _join(
        self, s: Settings, address: str, host_public: str, private: str, ctx: Context
    ) -> dict[str, Any]:
        from opstend.onboarding import linux
        from opstend.onboarding.tasks import Progress, Task

        request = linux.LinuxRequest(
            address=address, host_key=host_public, user=hostside.SETUP_USER,
            private_key=private, name=s.fqdn.split(".", 1)[0], labels=LABELS,
            web=NODE_WEB,  # FreeIPA needs 8443 in that VM
        )  # fmt: skip
        progress = Progress(
            Task(id=ctx.job.id, kind="linux", title=ctx.job.title), lambda _task: None
        )
        return await self.rt.host_changes.run_install(request, progress)

    async def _undo(self, s: Settings, made: dict[str, Any]) -> None:
        """Take away what this job made: the node first, then the VM."""
        if made.get("node"):
            with contextlib.suppress(Exception):
                await self.rt.remove_node(made["node"])
        if made.get("vmid"):
            with contextlib.suppress(Exception):
                await _on_server(self.rt, s.server, {"action": "remove", "vmid": made["vmid"]}, 300)
            # Those of a realm that is being restored are the only ones that open it.
            if not s.restore:
                await directory_realm.forget_passwords(self.rt)

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        doc = current(self.rt) or {}
        node = self.rt.store.get("node", doc.get("node") or "") or {}
        return (
            doc.get("vmid") == result.get("vmid")
            and (node.get("labels") or {}).get("role") == "directory"
        )

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        doc = current(self.rt) or {}
        if doc.get("vmid") != result.get("vmid"):
            return
        await self._undo(self._settings(params), {"node": doc.get("node"), "vmid": doc["vmid"]})
        await self.rt.write({"op": "delete", "kind": directory.KIND, "id": DOC})
