"""Proxmox VE through its native REST API.

Authentication uses an API token: OpsTend's own (the role `OpsTend` with every
privilege, as the owner decided; `onboarding.proxmox`) or one a person made for the
configuration file with the privileges the features they use need. Proxmox stays the authority for its resources; every action is
a native task that OpsTend follows until it finishes and then reads back.
"""

from __future__ import annotations

import asyncio
import re
import ssl
from typing import Any
from urllib.parse import quote, urlencode, urlparse

import httpx

from opstend.adapters.base import (
    Bridge,
    Capability,
    GuestAction,
    Inventory,
    Unsupported,
    pinned_context,
)
from opstend.core.models import (
    Guest,
    GuestKind,
    GuestState,
    Health,
    Host,
    Nic,
    Observed,
    Platform,
    Resources,
    Snapshot,
    Update,
    Usage,
)

MB = 1024 * 1024
GB = 1024 * MB


def agent_addresses(interfaces: Any) -> dict[str, list[str]]:
    """IPv4 addresses (address/prefix) by MAC in lower case, from what a VM's guest agent
    answers to `network-get-interfaces` (its `result`)."""
    found: dict[str, list[str]] = {}
    for iface in interfaces or []:
        mac = str(iface.get("hardware-address") or "").lower()
        for a in iface.get("ip-addresses") or []:
            if a.get("ip-address-type") != "ipv4" or not a.get("ip-address"):
                continue
            if a["ip-address"].startswith("127."):
                continue
            found.setdefault(mac, []).append(f"{a['ip-address']}/{a.get('prefix', 32)}")
    return found


def held_mb(kind: GuestKind, config: dict[str, Any], memory_mb: int) -> int:
    """What a guest is held at least. `balloon: 0` or none: the whole of its memory."""
    if kind != GuestKind.VM:
        return 0
    least = str(config.get("balloon", ""))
    return int(least) if least.isdigit() and 0 < int(least) < memory_mb else memory_mb


class ProxmoxError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status  # the HTTP status of the answer, when there was one


def parse_net(value: str) -> dict[str, str]:
    """Parse `virtio=AA:BB:..,bridge=vmbr0,tag=20,firewall=1` into a dict."""
    out: dict[str, str] = {}
    for part in value.split(","):
        key, _, val = part.partition("=")
        out[key.strip()] = val.strip()
    for model in ("virtio", "e1000", "e1000e", "rtl8139", "vmxnet3"):
        if model in out:
            out["hwaddr"] = out[model]
    return out


def guest_id(cluster: str, vmid: int | str) -> str:
    return f"pve:{cluster}:{vmid}"


class Proxmox:
    name = "proxmox"

    def __init__(
        self,
        url: str,
        token_id: str,
        token_secret: str,
        *,
        cluster: str = "pve",
        cert_pem: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        task_poll: float = 1.0,
        task_timeout: float = 900.0,
        fallback_urls: list[str] | None = None,
    ) -> None:
        if not re.fullmatch(r"[\w.\-]+@[\w.\-]+![\w.\-]+", token_id):
            raise ValueError("token id must look like user@realm!name")
        self.url = url.rstrip("/")
        # Other members of the same cluster, used when the current node stops answering.
        self.urls = [self.url, *(u.rstrip("/") for u in fallback_urls or [])]
        self.cluster = cluster
        self.token_id = token_id  # user@realm!name, never the secret
        self.task_poll = task_poll
        self.task_timeout = task_timeout
        self._auth = f"PVEAPIToken={token_id}={token_secret}"
        self._secret = token_secret
        self._cert_pem = cert_pem
        self._transport = transport
        self._tls = pinned_context(cert_pem)
        self._client = httpx.AsyncClient(
            base_url=f"{self.url}/api2/json",
            headers={"Authorization": self._auth},
            verify=self._tls,
            transport=transport,
            timeout=20.0,
        )

    async def close(self) -> None:
        await self._client.aclose()

    def fresh(self, url: str | None = None) -> Proxmox:
        """A new client for the same system, with the same token and its own connections:
        a way to see whether new connections still get through (an open one would carry
        on through a firewall that drops new ones). Close it when done."""
        return Proxmox(
            url or self.url,
            self.token_id,
            self._secret,
            cluster=self.cluster,
            cert_pem=self._cert_pem,
            transport=self._transport,
            task_poll=self.task_poll,
            task_timeout=self.task_timeout,
        )

    async def _send(self, method: str, path: str, **kw: Any) -> httpx.Response:
        # Requests that never reached a node are safe to repeat on another member. Reads
        # are also safe when a node accepts the connection but does not answer.
        retry: tuple[type[Exception], ...] = (httpx.ConnectError, httpx.ConnectTimeout)
        if method == "GET" and len(self.urls) > 1:
            retry = (*retry, httpx.ReadTimeout, httpx.RemoteProtocolError)
            kw.setdefault("timeout", httpx.Timeout(8.0, connect=4.0))
        for attempt in range(len(self.urls)):
            try:
                return await self._client.request(method, path, **kw)
            except retry:
                if attempt == len(self.urls) - 1:
                    raise
                self.url = self.urls[(self.urls.index(self.url) + 1) % len(self.urls)]
                self._client.base_url = httpx.URL(f"{self.url}/api2/json")
        raise AssertionError("unreachable")  # pragma: no cover

    async def _req(self, method: str, path: str, **kw: Any) -> Any:
        resp = await self._send(method, path, **kw)
        if resp.status_code >= 400:
            reason = (
                resp.json().get("errors")
                if resp.headers.get("content-type", "").startswith("application/json")
                else resp.text[:200]
            )
            raise ProxmoxError(
                f"{method} {path}: {resp.status_code} {reason or resp.reason_phrase}",
                status=resp.status_code,
            )
        return resp.json().get("data")

    async def get(self, path: str, **params: Any) -> Any:
        return await self._req("GET", path, params=params or None)

    async def post(self, path: str, **data: Any) -> Any:
        return await self._req("POST", path, data=data)

    async def put(self, path: str, **data: Any) -> Any:
        return await self._req("PUT", path, data=data)

    async def delete(self, path: str, **params: Any) -> Any:
        return await self._req("DELETE", path, params=params or None)

    async def wait_task(self, node: str, upid: str) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.task_timeout
        while True:
            status = await self.get(f"/nodes/{node}/tasks/{quote(upid, safe='')}/status")
            if status.get("status") == "stopped":
                exit_status = status.get("exitstatus", "")
                if exit_status == "OK" or exit_status.startswith("WARNINGS"):
                    return
                raise ProxmoxError(f"task {upid} failed: {exit_status}")
            if loop.time() > deadline:
                raise ProxmoxError(f"task {upid} did not finish in time")
            await asyncio.sleep(self.task_poll)

    # -- inventory -------------------------------------------------------

    async def _node_addresses(self) -> dict[str, str]:
        """Each node's own address; the one OpsTend talks to answers for all of them."""
        try:
            status = await self.get("/cluster/status")
        except (ProxmoxError, httpx.HTTPError):
            return {}
        return {s["name"]: s["ip"] for s in status if s.get("type") == "node" and s.get("ip")}

    async def inventory(self) -> Inventory:
        inv = Inventory()
        resources = await self.get("/cluster/resources")
        nodes = [r for r in resources if r.get("type") == "node"]
        storages = [r for r in resources if r.get("type") == "storage"]
        addresses = await self._node_addresses()
        for n in nodes:
            node = n["node"]
            disk_total = sum(
                s.get("maxdisk", 0)
                for s in storages
                if s.get("node") == node and s.get("shared", 0) == 0
            )
            disk_used = sum(
                s.get("disk", 0)
                for s in storages
                if s.get("node") == node and s.get("shared", 0) == 0
            )
            online = n.get("status") == "online"
            inv.hosts.append(
                Host(
                    id=f"pve:{self.cluster}:node:{node}",
                    name=node,
                    platform=Platform.PROXMOX,
                    address=addresses.get(node) or urlparse(self.url).hostname or self.url,
                    cluster=self.cluster,
                    health=Health.OK if online else Health.CRITICAL,
                    capacity=Resources(
                        cpu_cores=n.get("maxcpu", 0),
                        memory_mb=n.get("maxmem", 0) // MB,
                        disk_gb=disk_total // GB,
                    ),
                    usage=Usage(
                        cpu_pct=round(n.get("cpu", 0) * 100, 1),
                        memory_mb=n.get("mem", 0) // MB,
                        disk_gb=disk_used // GB,
                    ),
                    observed=Observed(source="proxmox-api"),
                )
            )
            if not online:
                inv.errors.append(f"node {node} is offline")
                continue
            try:
                for net in await self.get(f"/nodes/{node}/network"):
                    if net.get("type") in ("bridge", "OVSBridge"):
                        inv.bridges.append(
                            Bridge(
                                host_id=f"pve:{self.cluster}:node:{node}",
                                name=net["iface"],
                                ports=(net.get("bridge_ports") or "").split(),
                                vlan_aware=bool(net.get("bridge_vlan_aware")),
                                address=net.get("cidr") or net.get("address"),
                            )
                        )
                for upd in await self.get(f"/nodes/{node}/apt/update"):
                    inv.updates.append(
                        Update(
                            id=f"pve:{self.cluster}:node:{node}:{upd['Package']}",
                            target=f"pve:{self.cluster}:node:{node}",
                            kind="package",
                            current=upd.get("OldVersion", ""),
                            available=upd.get("Version", ""),
                            security="security"
                            in (upd.get("Origin", "") + upd.get("Section", "")).lower()
                            or "-security" in upd.get("Origin", ""),
                            notes=upd.get("Title", ""),
                        )
                    )
            except ProxmoxError as exc:
                inv.errors.append(str(exc))
        for r in resources:
            if r.get("type") not in ("qemu", "lxc"):
                continue
            try:
                inv.guests.append(await self._guest(r))
            except (ProxmoxError, httpx.HTTPError) as exc:
                # Typically its node is down (HA may be moving it): keep it visible.
                inv.errors.append(str(exc))
                inv.guests.append(self._unreachable_guest(r))
        return inv

    def _unreachable_guest(self, r: dict[str, Any]) -> Guest:
        return Guest(
            id=guest_id(self.cluster, r["vmid"]),
            host_id=f"pve:{self.cluster}:node:{r.get('node', '?')}",
            kind=GuestKind.VM if r["type"] == "qemu" else GuestKind.LXC,
            native_id=str(r["vmid"]),
            name=r.get("name") or str(r["vmid"]),
            state=GuestState.UNKNOWN,
            capacity=Resources(cpu_cores=r.get("maxcpu", 0), memory_mb=r.get("maxmem", 0) // MB),
            observed=Observed(source="proxmox-api"),
        )

    async def _agent_addresses(
        self, node: str, vmid: int, config: dict[str, Any]
    ) -> dict[str, list[str]]:
        """IPv4 addresses (address/prefix) a running VM's guest agent reports, by MAC in
        lower case. Empty when the agent is off in the VM's options or does not answer."""
        if not {"1", "enabled=1"} & set(str(config.get("agent", "0")).split(",")):
            return {}
        try:
            resp = await self._send(
                "GET",
                f"/nodes/{node}/qemu/{vmid}/agent/network-get-interfaces",
                timeout=httpx.Timeout(5.0, connect=4.0),
            )
        except httpx.HTTPError:
            return {}
        if resp.status_code >= 400:
            return {}
        return agent_addresses((resp.json().get("data") or {}).get("result"))

    async def _guest(self, r: dict[str, Any]) -> Guest:
        kind = GuestKind.VM if r["type"] == "qemu" else GuestKind.LXC
        node, vmid = r["node"], r["vmid"]
        config = await self.get(f"/nodes/{node}/{r['type']}/{vmid}/config")
        running = r.get("status") == "running"
        seen = await self._agent_addresses(node, vmid, config) if kind == GuestKind.VM else {}
        nics = []
        for key, value in sorted(config.items()):
            if not re.fullmatch(r"net\d+", key):
                continue
            parsed = parse_net(value)
            mac = parsed.get("hwaddr")
            ip = parsed.get("ip")
            if kind == GuestKind.VM:
                # A VM's address is what its guest agent reports for that card; without
                # an answer, the fixed address cloud-init gave it. None while stopped.
                ip = parse_net(config.get(f"ipconfig{key[3:]}", "")).get("ip")
                ips = seen.get((mac or "").lower()) or ([ip] if ip else [])
                ips = ips if running else []
            else:
                ips = [ip] if ip else []
            nics.append(
                Nic(
                    name=parsed.get("name", key),
                    mac=mac,
                    bridge=parsed.get("bridge"),
                    vlan=int(parsed["tag"]) if parsed.get("tag", "").isdigit() else None,
                    ips=[i for i in ips if i not in ("dhcp", "manual")],
                    firewall=parsed.get("firewall") == "1",
                )
            )
        snaps: list[Snapshot] = []
        try:
            for s in await self.get(f"/nodes/{node}/{r['type']}/{vmid}/snapshot"):
                if s.get("name") != "current":
                    snaps.append(Snapshot(name=s["name"], description=s.get("description", "")))
        except ProxmoxError:
            pass
        status = r.get("status", "unknown")
        state = {
            "running": GuestState.RUNNING,
            "stopped": GuestState.STOPPED,
            "paused": GuestState.PAUSED,
        }.get(status, GuestState.UNKNOWN)
        return Guest(
            id=guest_id(self.cluster, vmid),
            host_id=f"pve:{self.cluster}:node:{node}",
            kind=kind,
            native_id=str(vmid),
            name=r.get("name") or f"{kind}-{vmid}",
            state=state,
            capacity=Resources(
                cpu_cores=r.get("maxcpu", 0),
                memory_mb=r.get("maxmem", 0) // MB,
                disk_gb=r.get("maxdisk", 0) // GB,
            ),
            usage=Usage(cpu_pct=round(r.get("cpu", 0) * 100, 1), memory_mb=r.get("mem", 0) // MB),
            memory_min_mb=held_mb(kind, config, r.get("maxmem", 0) // MB),
            onboot=str(config.get("onboot", "")) == "1",
            nics=nics,
            snapshots=snaps,
            template=bool(r.get("template")),
            tags=[t for t in (r.get("tags") or "").split(";") if t],
            uptime_s=r.get("uptime"),
            observed=Observed(source="proxmox-api"),
        )

    # -- actions ---------------------------------------------------------

    def _path(self, guest: Guest) -> tuple[str, str]:
        node = guest.host_id.rsplit(":", 1)[-1]
        kind = "qemu" if guest.kind == GuestKind.VM else "lxc"
        return node, f"/nodes/{node}/{kind}/{guest.native_id}"

    def capabilities(self, guest: Guest) -> set[Capability]:
        caps = {
            Capability.POWER,
            Capability.SNAPSHOT,
            Capability.BACKUP,
            Capability.CLONE,
            Capability.MIGRATE,
            Capability.CONSOLE,
            Capability.RESIZE,
            Capability.TEMPLATE,
        }
        return caps

    async def power(self, guest: Guest, action: GuestAction) -> None:
        if guest.kind == GuestKind.LXC and action in (GuestAction.SUSPEND, GuestAction.RESUME):
            raise Unsupported("Proxmox LXC", action)
        node, path = self._path(guest)
        upid = await self.post(f"{path}/status/{action}")
        await self.wait_task(node, upid)

    async def vnc(self, guest: Guest) -> dict[str, Any]:
        """Open a VNC proxy for the guest's screen; the ticket is also the VNC password."""
        _, path = self._path(guest)
        data = await self.post(f"{path}/vncproxy", websocket=1)
        query = urlencode({"port": data["port"], "vncticket": data["ticket"]})
        url = f"{self.url}/api2/json{path}/vncwebsocket?{query}".replace("https://", "wss://", 1)
        ctx = self._tls if isinstance(self._tls, ssl.SSLContext) else ssl.create_default_context()
        return {
            "url": url,
            "ticket": data["ticket"],
            "headers": {"Authorization": self._auth},
            "ssl": ctx,
        }

    async def state(self, guest: Guest) -> GuestState:
        _, path = self._path(guest)
        cur = await self.get(f"{path}/status/current")
        return (
            GuestState(cur.get("status", "unknown"))
            if cur.get("status") in ("running", "stopped", "paused")
            else GuestState.UNKNOWN
        )

    async def snapshot(self, guest: Guest, name: str, description: str = "") -> None:
        node, path = self._path(guest)
        upid = await self.post(f"{path}/snapshot", snapname=name, description=description)
        await self.wait_task(node, upid)

    async def delete_snapshot(self, guest: Guest, name: str) -> None:
        node, path = self._path(guest)
        await self.wait_task(node, await self.delete(f"{path}/snapshot/{quote(name)}"))

    async def rollback_snapshot(self, guest: Guest, name: str) -> None:
        node, path = self._path(guest)
        await self.wait_task(node, await self.post(f"{path}/snapshot/{quote(name)}/rollback"))

    async def backup(self, guest: Guest, destination: str) -> str:
        node, _ = self._path(guest)
        upid = await self.post(
            f"/nodes/{node}/vzdump",
            vmid=guest.native_id,
            storage=destination,
            mode="snapshot",
            compress="zstd",
        )
        await self.wait_task(node, upid)
        return upid

    async def clone(self, template: Guest, name: str, target_host: str | None = None) -> str:
        node, path = self._path(template)
        newid = str(await self.get("/cluster/nextid"))
        params: dict[str, Any] = {"newid": newid, "full": 1}
        params["hostname" if template.kind == GuestKind.LXC else "name"] = name
        if target_host:
            params["target"] = target_host
        await self.wait_task(node, await self.post(f"{path}/clone", **params))
        return newid

    async def migrate(self, guest: Guest, target_host: str, online: bool = True) -> None:
        node, path = self._path(guest)
        params: dict[str, Any] = {"target": target_host}
        if guest.kind == GuestKind.VM:
            params["online"] = int(online)
            params["with-local-disks"] = 1  # also moves disks on local storage while running
        else:
            params["restart"] = 1
        await self.wait_task(node, await self.post(f"{path}/migrate", **params))

    def console_url(self, guest: Guest) -> str | None:
        node, _ = self._path(guest)
        console = "kvm" if guest.kind == GuestKind.VM else "lxc"
        return f"{self.url}/?console={console}&novnc=1&vmid={guest.native_id}&node={quote(node)}"

    async def refresh_updates(self, node: str) -> None:
        await self.wait_task(node, await self.post(f"/nodes/{node}/apt/update"))

    # -- high availability -------------------------------------------------

    async def cluster_overview(self) -> dict[str, Any]:
        """Quorum, nodes, votes and HA resources of this node's cluster (if any)."""
        status = await self.get("/cluster/status")
        info = next((s for s in status if s.get("type") == "cluster"), None)
        nodes = [
            {"name": s["name"], "ip": s.get("ip"), "online": bool(s.get("online"))}
            for s in status
            if s.get("type") == "node"
        ]
        nodes.sort(key=lambda n: str(n["name"]))
        out: dict[str, Any] = {
            "corosync": info.get("name") if info else None,
            "quorate": bool(info.get("quorate")) if info else None,
            "nodes": nodes,
            "votes": 0,
            "resources": [],
            "manager": None,
        }
        if not info:
            return out
        from opstend.proxmox.cluster import votes

        out["votes"] = await votes(self)
        resources = await self.get("/cluster/ha/resources")
        current = await self.get("/cluster/ha/status/current")
        live = {c.get("sid"): c for c in current if c.get("type") == "service"}
        out["resources"] = [
            {
                "sid": r["sid"],
                "requested": r.get("state", "started"),
                "state": live.get(r["sid"], {}).get("crm_state")
                or live.get(r["sid"], {}).get("state"),
                "node": live.get(r["sid"], {}).get("node"),
            }
            for r in resources
        ]
        master = next((c for c in current if c.get("type") == "master"), None)
        out["manager"] = master.get("status") if master else None
        return out

    @staticmethod
    def ha_sid(guest: Guest) -> str:
        return f"{'vm' if guest.kind == GuestKind.VM else 'ct'}:{guest.native_id}"

    async def guest_failover_facts(self, guest: Guest) -> dict[str, Any]:
        """What decides whether another node could start the guest."""
        node, path = self._path(guest)
        config = await self.get(f"{path}/config")
        storages = {s["storage"]: s for s in await self.get("/storage")}
        jobs = await self.get("/cluster/replication")
        replicated = sorted(
            j["target"]
            for j in jobs
            if str(j.get("guest")) == str(guest.native_id) and not j.get("disable")
        )
        resources = {r["sid"] for r in await self.get("/cluster/ha/resources")}
        return {
            "config": config,
            "storages": storages,
            "replicated_to": replicated,
            "protected": self.ha_sid(guest) in resources,
            "node": node,
        }

    async def ha_add(self, guest: Guest) -> None:
        await self.post(
            "/cluster/ha/resources",
            sid=self.ha_sid(guest),
            state="started",
            max_restart=2,
            max_relocate=1,
        )

    async def ha_remove(self, guest: Guest) -> None:
        await self.delete(f"/cluster/ha/resources/{quote(self.ha_sid(guest), safe='')}")

    async def ha_state(self, guest: Guest) -> str | None:
        current = await self.get("/cluster/ha/status/current")
        found = next((c for c in current if c.get("sid") == self.ha_sid(guest)), None)
        return None if found is None else str(found.get("crm_state") or found.get("state"))
