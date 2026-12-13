"""Add a Proxmox VE node or cluster with one root login.

The root password is used once, for one session: OpsTend creates its own role,
user ``opstend@pve`` and an API token; the role has every privilege
(`FULL_PRIVILEGES`), as the owner decided. Only the token is stored (encrypted in the
cluster vault); the password is discarded. The server certificate the person confirmed is pinned; for clusters the
cluster CA is pinned, so every member is trusted and nothing else.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from opstend.adapters.base import pinned_context

ROLE = "OpsTend"
USER = "opstend@pve"
TOKEN_NAME = "opstend"  # noqa: S105 - a name, not a secret


# OpsTend's token names: `opstend`, and `opstend-<UTC yyyymmddhhmmss>` for a token the
# fixed root command made while an earlier one still worked (`proxmox.hostside`).
TOKEN_NAMES = re.compile(r"opstend(-[0-9]{14})?")


def own_token(token_id: str) -> bool:
    """Whether an API token id is one of OpsTend's own (`opstend@pve!opstend…`)."""
    user, _, name = token_id.partition("!")
    return user == USER and TOKEN_NAMES.fullmatch(name) is not None


# Every privilege of Proxmox VE 9.2 (the built-in role Administrator has the same), as the
# owner decided for OpsTend's role (#306): OpsTend manages Proxmox as a whole - templates
# from registries, pools, SDN, users of its own. `proxmox.role.missing` finds a role made
# with fewer, and self-management brings it up to date (`proxmox.on_node`).
FULL_PRIVILEGES = frozenset({
    "Datastore.Allocate", "Datastore.AllocateSpace", "Datastore.AllocateTemplate",
    "Datastore.Audit", "Group.Allocate", "Mapping.Audit", "Mapping.Modify", "Mapping.Use",
    "Permissions.Modify", "Pool.Allocate", "Pool.Audit", "Realm.Allocate",
    "Realm.AllocateUser", "SDN.Allocate", "SDN.Audit", "SDN.Use", "Sys.AccessNetwork",
    "Sys.Audit", "Sys.Console", "Sys.Incoming", "Sys.Modify", "Sys.PowerMgmt", "Sys.Syslog",
    "User.Modify", "VM.Allocate", "VM.Audit", "VM.Backup", "VM.Clone", "VM.Config.CDROM",
    "VM.Config.CPU", "VM.Config.Cloudinit", "VM.Config.Disk", "VM.Config.HWType",
    "VM.Config.Memory", "VM.Config.Network", "VM.Config.Options", "VM.Console",
    "VM.GuestAgent.Audit", "VM.GuestAgent.FileRead", "VM.GuestAgent.FileSystemMgmt",
    "VM.GuestAgent.FileWrite", "VM.GuestAgent.Unrestricted", "VM.Migrate", "VM.PowerMgmt",
    "VM.Replicate", "VM.Snapshot", "VM.Snapshot.Rollback",
})  # fmt: skip
PRIVILEGES = ",".join(sorted(FULL_PRIVILEGES))


class ProxmoxAdminError(RuntimeError):
    pass


@dataclass
class Facts:
    version: str
    node: str
    cluster: str | None  # corosync cluster name, None for a standalone node
    members: list[dict[str, Any]] = field(default_factory=list)  # name, ip, online


class Admin:
    """A short-lived root session on one Proxmox node (ticket authentication)."""

    def __init__(
        self,
        url: str,
        cert_pem: str | None,
        transport: httpx.AsyncBaseTransport | None = None,
        poll: float = 1.0,
    ) -> None:
        self.url = url.rstrip("/")
        self.poll = poll
        self.cert_pem = cert_pem
        self._client = httpx.AsyncClient(
            base_url=f"{self.url}/api2/json",
            verify=pinned_context(cert_pem),
            transport=transport,
            timeout=30.0,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def login(self, password: str, user: str = "root@pam") -> None:
        data = await self.request(
            "POST", "/access/ticket", data={"username": user, "password": password}, login=True
        )
        self._client.cookies.set("PVEAuthCookie", data["ticket"])
        self._client.headers["CSRFPreventionToken"] = data["CSRFPreventionToken"]

    async def request(self, method: str, path: str, login: bool = False, **kw: Any) -> Any:
        try:
            resp = await self._client.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise ProxmoxAdminError(f"{self.url} is not reachable: {type(exc).__name__}") from exc
        if resp.status_code == 401 and login:
            raise ProxmoxAdminError("the root password was not accepted")
        if resp.status_code >= 400:
            detail = ""
            if resp.headers.get("content-type", "").startswith("application/json"):
                body = resp.json()
                detail = str(body.get("errors") or body.get("message") or "")
            raise ProxmoxAdminError(
                f"{method} {path}: {resp.status_code} {(detail or resp.reason_phrase).strip()}"
            )
        return resp.json().get("data")

    async def get(self, path: str, **params: Any) -> Any:
        return await self.request("GET", path, params=params or None)

    async def post(self, path: str, **data: Any) -> Any:
        return await self.request("POST", path, data=data)

    async def put(self, path: str, **data: Any) -> Any:
        return await self.request("PUT", path, data=data)

    async def delete(self, path: str) -> Any:
        return await self.request("DELETE", path)

    async def wait_task(self, upid: str, timeout: float = 600) -> None:
        node = upid.split(":")[1]
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            status = await self.get(f"/nodes/{node}/tasks/{upid}/status")
            if status.get("status") == "stopped":
                if status.get("exitstatus") != "OK":
                    raise ProxmoxAdminError(f"task failed: {status.get('exitstatus')}")
                return
            await asyncio.sleep(self.poll)
        raise ProxmoxAdminError("the Proxmox task did not finish in time")

    # -- reading ---------------------------------------------------------

    async def facts(self) -> Facts:
        version = (await self.get("/version"))["version"]
        status = await self.get("/cluster/status")
        cluster = next((s["name"] for s in status if s.get("type") == "cluster"), None)
        members = [
            {
                "name": s["name"],
                "ip": s.get("ip", ""),
                "online": bool(s.get("online")),
                "local": bool(s.get("local")),
            }
            for s in status
            if s.get("type") == "node"
        ]
        local = next(
            (m["name"] for m in members if m["local"]), members[0]["name"] if members else ""
        )
        return Facts(version, local, cluster, members)

    async def cluster_ca(self, node: str) -> str:
        for cert in await self.get(f"/nodes/{node}/certificates/info"):
            if cert.get("filename") == "pve-root-ca.pem" and cert.get("pem"):
                return str(cert["pem"])
        raise ProxmoxAdminError("the cluster CA certificate is not readable")

    # -- adoption --------------------------------------------------------

    async def ensure_token(self, token_name: str = TOKEN_NAME) -> tuple[str, str]:
        """Role, user, ACL and a fresh token with the privileges of `FULL_PRIVILEGES`."""
        roles = {r["roleid"] for r in await self.get("/access/roles")}
        if ROLE in roles:
            await self.put(f"/access/roles/{ROLE}", privs=PRIVILEGES)
        else:
            await self.post("/access/roles", roleid=ROLE, privs=PRIVILEGES)
        users = {u["userid"] for u in await self.get("/access/users")}
        if USER not in users:
            await self.post("/access/users", userid=USER, comment="OpsTend")
        await self.request(
            "PUT", "/access/acl", data={"path": "/", "users": USER, "roles": ROLE, "propagate": 1}
        )
        # OpsTend's earlier tokens go, also those its agent made; a person's stay.
        for t in await self.get(f"/access/users/{USER}/token"):
            name = str(t.get("tokenid") or "")
            if name == token_name or TOKEN_NAMES.fullmatch(name):
                await self.delete(f"/access/users/{USER}/token/{name}")
        created = await self.post(
            f"/access/users/{USER}/token/{token_name}", privsep=0, comment="OpsTend"
        )
        return str(created["full-tokenid"]), str(created["value"])


def integration_name(facts: Facts) -> str:
    name = facts.cluster or facts.node
    return re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:32] or "pve"


def member_urls(facts: Facts, url: str) -> list[str]:
    """The confirmed address first, then every other cluster member (for failover)."""
    port = url.rsplit(":", 1)[-1] if url.count(":") > 1 else "8006"
    urls = [url]
    for m in facts.members:
        candidate = f"https://{m['ip']}:{port}"
        if m.get("ip") and not m.get("local") and candidate not in urls:
            urls.append(candidate)
    return urls
