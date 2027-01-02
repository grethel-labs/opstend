"""API for adding hosts, managing integrations and the site VPN."""

from __future__ import annotations

import ipaddress
import json
import logging
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field, SecretStr

from opstend.core.jobs import Job, Step
from opstend.i18n import tr, trn
from opstend.onboarding import connect, linux, scan, wgconf
from opstend.onboarding import ssh as ssh_module
from opstend.onboarding.proxmox import Admin, ProxmoxAdminError, integration_name, member_urls
from opstend.onboarding.ssh import SSHError
from opstend.onboarding.tasks import Progress, inventory_summary
from opstend.updates import releases

log = logging.getLogger("opstend.onboarding")

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class ScanRequest(BaseModel):
    networks: list[str] = Field(default_factory=list, max_length=16)


class ConnectNode(BaseModel):
    address: str = Field(max_length=253, pattern=r"^[A-Za-z0-9.:-]+$")
    fingerprint: str = Field(
        min_length=60, max_length=100, description="SHA-256 of the new node's web certificate"
    )
    setup_code: SecretStr = Field(description="Shown when the new node was installed")
    port: int = Field(default=8443, ge=1, le=65535, description="Web port of the new node")
    name: str = Field(default="", max_length=39, pattern=r"^([A-Za-z0-9][A-Za-z0-9-]*)?$")


class Probe(BaseModel):
    kind: str = Field(pattern="^(ssh|proxmox|opstend)$")
    address: str = Field(max_length=253, pattern=r"^[A-Za-z0-9.:\[\]-]+$")
    port: int | None = Field(default=None, ge=1, le=65535)


class LinuxHost(BaseModel):
    name: str = Field(default="", max_length=39, pattern=r"^([A-Za-z0-9][A-Za-z0-9-]*)?$")
    address: str = Field(max_length=253, pattern=r"^[A-Za-z0-9.:-]+$")
    host_key: str = Field(min_length=20, max_length=2000)
    user: str = Field(default="root", pattern=r"^[a-z_][a-z0-9_-]{0,31}$")
    password: SecretStr | None = None
    private_key: SecretStr | None = None
    port: int = Field(default=22, ge=1, le=65535)
    external: bool = False
    trust: str = Field(
        default="managed",
        pattern="^(managed|member)$",
        description="External hosts: `managed` only carries out; `member` may get a vote and "
        "take over applications. Choose it only for machines you trust like those at home.",
    )
    direction: str = Field(default="auto", pattern="^(auto|peer_dials|hub_dials)$")
    endpoint: str | None = Field(default=None, pattern=r"^[A-Za-z0-9.-]{1,253}:\d{1,5}$")
    hub_node: str | None = None
    vip: str | None = None
    access: str = Field(
        default="cluster",
        pattern="^(cluster|network)$",
        description="External hosts: only OpsTend, or your whole network through the VPN",
    )
    vpn: str = Field(
        default="opstend",
        pattern="^(opstend|wireguard|connected)$",
        description="External hosts: OpsTend's VPN, your own WireGuard server, or already connected",
    )
    wireguard_config: SecretStr | None = Field(
        default=None,
        description="`wireguard`: the client configuration your server made for this host",
    )
    vpn_address: str | None = Field(
        default=None,
        pattern=r"^\d{1,3}(\.\d{1,3}){3}$",
        description="`connected`: the host's address in your VPN, if not `address`",
    )


class Bootstrap(BaseModel):
    address: str = Field(max_length=253, pattern=r"^[A-Za-z0-9.:-]+$")
    fingerprint: str = Field(pattern=r"^SHA256:[A-Za-z0-9+/]{43}$")
    token_id: str = Field(min_length=1, max_length=100)
    user: str = Field(default="root", pattern=r"^[a-z_][a-z0-9_-]{0,31}$")
    name: str = Field(default="", max_length=39, pattern=r"^([A-Za-z0-9][A-Za-z0-9-]*)?$")
    port: int = Field(default=22, ge=1, le=65535)
    password: SecretStr | None = None
    private_key: SecretStr | None = None


class VpnAccess(BaseModel):
    peer: str = Field(max_length=64)
    access: str = Field(pattern="^(cluster|network)$")


class ProxmoxHost(BaseModel):
    address: str = Field(max_length=253, pattern=r"^[A-Za-z0-9.-]+$")
    port: int = Field(default=8006, ge=1, le=65535)
    password: SecretStr
    fingerprint: str = Field(min_length=64, max_length=100)
    site: str = Field(default="default", max_length=64)


class VpnMove(BaseModel):
    target: str


# Software that serves a VPN, recognised by the name or image of a guest or container.
VPN_SOFTWARE = (
    "wg-easy",
    "wireguard",
    "netbird",
    "headscale",
    "tailscale",
    "openvpn",
    "zerotier",
    "firezone",
    "pritunl",
)


def vpn_services(guests: list[Any], hosts: list[Any]) -> list[dict[str, str]]:
    """VPN servers already running in your network, to use instead of a new one."""
    names = {h.id: h.name for h in hosts}
    found = []
    for g in guests:
        text = f"{g.name} {getattr(g, 'image', None) or ''}".lower()
        software = next((s for s in VPN_SOFTWARE if s in text), None)
        if software and not g.template:
            found.append(
                {"name": g.name, "software": software, "host": names.get(g.host_id, g.host_id)}
            )
    return found[:10]


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    admin: Callable[..., Any],
    dump: Callable[[Any], Any],
) -> None:
    def managed() -> dict[str, str]:
        out: dict[str, str] = {}
        for h in rt.fleet().hosts():
            out[h.address] = h.name
        for n in rt.fleet().nodes():
            out[n.address] = n.name
        for d in rt.fleet().devices():
            if d.address:
                out[d.address] = d.name
        # Addresses OpsTend itself placed on a host are not new hosts either.
        for w in rt.store.list("workload"):
            if w.get("address") and w.get("state") != "removed":
                out[w["address"].split("/")[0]] = w["name"]
        vpn = rt.load_vpn()
        if vpn and vpn.vip:
            out[vpn.vip.split("/")[0]] = "VPN"
        return out

    def networks() -> list[str]:
        local = [n.address for n in rt.fleet().nodes() if n.labels.get("external") != "yes"]
        extra = list(rt.config.discovery_subnets)
        extra += [n.subnet for n in rt.fleet().networks() if n.subnet and rt.demo]
        return scan.suggested_networks(local, extra)

    @app.get("/api/onboarding")
    async def overview(_: Any = Depends(admin)) -> dict[str, Any]:
        """What the add-host assistant needs: the networks to search and the site VPN."""
        vpn = rt.load_vpn()
        return {
            "networks": networks(),
            "vpn": dump(vpn) if vpn else None,
        }

    @app.get("/api/onboarding/vpn-plan")
    async def vpn_plan(_: Any = Depends(admin)) -> Any:
        """Which node would run a new VPN, why, and with which virtual address."""
        vpn = rt.load_vpn()
        try:
            defaults = await rt.vpn_defaults(ping_used=vpn is None)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return dump(
            {k: v for k, v in defaults.items() if k != "in_use"}
            | {"existing": vpn, "found": vpn_services(rt.fleet().guests(), rt.fleet().hosts())}
        )

    @app.post("/api/onboarding/scan", status_code=202)
    async def start_scan(body: ScanRequest, _: Any = Depends(admin)) -> Any:
        """Search private networks for hosts. Returns a task; its result lists the candidates.
        Reads only public greetings.
        """
        wanted = body.networks or networks()
        if not wanted:
            raise HTTPException(
                422, tr("No local network known yet; enter one like 192.168.1.0/24.")
            )
        try:
            if not rt.demo:
                scan.scan_targets(wanted)  # refuses public or oversized ranges
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

        async def work(progress: Progress) -> dict[str, Any]:
            progress.plan(tr("Search {networks}", networks=", ".join(wanted)))
            found: list[dict[str, Any]] = []

            async def run() -> str:
                nonlocal found
                if rt.demo:
                    import asyncio

                    from opstend.demo.onboarding import SCAN

                    await asyncio.sleep(rt.demo_delay * 2)
                    found = SCAN
                else:
                    found = await scan.scan(wanted, managed())
                return trn("{n} system found", "{n} systems found", n=len(found), by="n")

            await progress.step(0, run)
            return {"candidates": found, "networks": wanted}

        return dump(rt.tasks.start("scan", tr("Search the network"), work))

    @app.get("/api/onboarding/tasks/{task_id}")
    async def task(task_id: str, _: Any = Depends(admin)) -> Any:
        """Progress and result of an onboarding task (scan, add, connect). Tasks live on the node
        that started them.
        """
        found = rt.tasks.get(task_id)
        if found is None:
            raise HTTPException(404, tr("This task is not known on this node."))
        return dump(found)

    @app.post("/api/onboarding/fingerprint")
    async def fingerprint(body: Probe, _: Any = Depends(admin)) -> dict[str, str]:
        """The identity of the host, for the person to compare before a password is sent."""
        try:
            if rt.demo:
                from opstend.demo.onboarding import FINGERPRINT

                if body.kind in ("proxmox", "opstend"):
                    return {"fingerprint": "7C:1E:" + ":".join(["A4"] * 30)}
                return {
                    "fingerprint": FINGERPRINT,
                    "key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDemoDemoDemoDemoDemoDemoDemoDemoDemoDemo",
                    "algorithm": "ssh-ed25519",
                }
            if body.kind == "ssh":
                return await ssh_module.host_key(body.address, body.port or 22)
            default = 8443 if body.kind == "opstend" else 8006
            fp, _pem = await scan.certificate_fingerprint(body.address, body.port or default)
            return {"fingerprint": fp}
        except (SSHError, OSError, TimeoutError) as exc:
            raise HTTPException(409, str(exc) or tr("The host does not answer.")) from exc

    @app.post("/api/onboarding/connect", status_code=202, tags=["Adding hosts"])
    async def connect_node(body: ConnectNode, s: Any = Depends(admin)) -> Any:
        """Connect a freshly installed OpsTend to this cluster.

        The new node shows its setup code at the end of the installation
        (`sudo opstend setup-code`); the fingerprint is the one of its web certificate.
        """

        async def work(progress: Progress) -> dict[str, Any]:
            if rt.demo:
                from opstend.demo.onboarding import connect_node as demo_connect

                result = await demo_connect(rt, body.address, body.name, progress)
            else:
                result = await connect.connect_fresh_node(rt, body, progress)
            rt.audit.record(s.user, "node.connect", f"node/{result.get('node_id')}")
            return result

        return dump(
            rt.tasks.start(
                "connect", tr("Connect the OpsTend at {address}", address=body.address), work
            )
        )

    @app.post("/api/onboarding/bootstrap", status_code=201)
    async def bootstrap(body: Bootstrap, _: Any = Depends(admin)) -> dict[str, str]:
        """Accept one-time SSH credentials for a scoped API or AI token. An administrator
        submits them to the leader over HTTPS with the independently verified SSH
        fingerprint. The credential reference expires in 30 minutes or at first use.
        """
        if rt.raft.leader_id != rt.config.node.id or rt.island.active:
            raise HTTPException(409, tr("Send the host change request to the cluster leader."))
        if not rt.host_changes.granted(body.token_id, "add", body.address):
            raise HTTPException(403, tr("This access has no grant for this host operation."))
        if bool(body.password) == bool(body.private_key):
            raise HTTPException(422, tr("Enter a password or a private key."))
        try:
            if rt.demo:
                from opstend.demo.onboarding import FINGERPRINT

                identity = {"fingerprint": FINGERPRINT, "key": "demo"}
            else:
                identity = await ssh_module.host_key(body.address, body.port)
            if not secrets.compare_digest(identity["fingerprint"], body.fingerprint):
                raise RuntimeError(tr("The SSH fingerprint does not match."))
            request = linux.LinuxRequest(
                address=body.address,
                host_key=identity["key"],
                user=body.user,
                port=body.port,
                name=body.name,
                password=body.password.get_secret_value() if body.password else None,
                private_key=body.private_key.get_secret_value() if body.private_key else None,
            )
            return {"credential": rt.host_changes.stage(request, body.token_id)}
        except (SSHError, RuntimeError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/onboarding/linux/name")
    async def linux_name(body: LinuxHost, _: Any = Depends(admin)) -> dict[str, str]:
        """Read the short hostname over SSH after pinning the verified key and suggest
        an available OpsTend node name. No changes are made on the remote host.
        """
        if not body.password and not body.private_key:
            raise HTTPException(422, tr("Enter a password or a private key."))
        try:
            if rt.demo:
                from opstend.demo.onboarding import DemoSession

                session: ssh_module.Session | DemoSession = DemoSession(
                    rt, body.address, rt.demo_delay
                )
            else:
                session = await ssh_module.Session.connect(
                    body.address,
                    body.host_key,
                    body.user,
                    body.password.get_secret_value() if body.password else None,
                    body.private_key.get_secret_value() if body.private_key else None,
                    body.port,
                )
            try:
                hostname = (await session.run("hostname -s")).stdout.strip()
            finally:
                await session.close()
        except SSHError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"name": linux.unique_name(hostname, rt.node_names())}

    @app.post("/api/onboarding/linux", status_code=202)
    async def add_linux(body: LinuxHost, s: Any = Depends(admin)) -> Any:
        """Add a Linux host: install OpsTend over SSH with a one-time login and join it. `external`
        connects it through the site VPN first. `host_key` is the key from
        `/api/onboarding/fingerprint` that you confirmed.
        """
        if not body.password and not body.private_key:
            raise HTTPException(422, tr("Enter a password or a private key."))
        config = body.wireguard_config.get_secret_value() if body.wireguard_config else None
        if body.external and body.vpn == "wireguard":
            if len(config or "") > wgconf.MAX_SIZE:
                raise HTTPException(422, tr("The configuration is too large."))
            try:  # say what is wrong before anything touches the host
                wgconf.parse(config or "", ["192.168.0.0/16"])
            except wgconf.ConfigError as exc:
                raise HTTPException(422, exc.reason) from exc
        request = linux.LinuxRequest(
            address=body.address,
            host_key=body.host_key,
            name=body.name,
            user=body.user,
            password=body.password.get_secret_value() if body.password else None,
            private_key=body.private_key.get_secret_value() if body.private_key else None,
            port=body.port,
            external=body.external,
            trust=body.trust,
            direction=body.direction,
            access=body.access,
            vpn=body.vpn,
            wireguard_config=config,
            vpn_address=body.vpn_address,
            endpoint=body.endpoint,
            hub_node=body.hub_node,
            vip=body.vip,
        )

        async def work(progress: Progress) -> dict[str, Any]:
            result = await rt.host_changes.run_install(request, progress)
            rt.audit.record(
                s.user,
                "host.add",
                str(result.get("host_id")),
                detail={"address": request.address, "external": request.external},
            )
            return result

        title = (
            tr("Add the external host {address}", address=body.address)
            if body.external
            else tr("Add {address}", address=body.address)
        )
        return dump(rt.tasks.start("linux", title, work))

    @app.post("/api/onboarding/proxmox", status_code=202)
    async def add_proxmox(body: ProxmoxHost, s: Any = Depends(admin)) -> Any:
        """Add a Proxmox VE node or cluster with one root login; only OpsTend's own API token
        is stored (user `opstend@pve`, role `OpsTend` with every privilege). `fingerprint`
        is the certificate you confirmed.
        """
        password = body.password.get_secret_value()

        async def work(progress: Progress) -> dict[str, Any]:
            progress.plan(
                tr("Check the certificate"),
                tr("Sign in once as root"),
                tr("Create the OpsTend role and API token"),
                tr("Read the inventory with the new token"),
            )
            if rt.demo:
                result = await _demo_proxmox(rt, body, progress)
            else:
                result = await _adopt(rt, body, password, progress)
            rt.audit.record(
                s.user,
                "integration.add",
                f"integration/{result['integration']}",
                detail={"address": body.address},
            )
            return result

        return dump(
            rt.tasks.start("proxmox", tr("Add Proxmox {address}", address=body.address), work)
        )

    @app.post("/api/onboarding/command")
    async def join_command(s: Any = Depends(admin)) -> dict[str, Any]:
        """A one-line install command with a one-time connection code, to run on a new Linux
        machine.
        """
        try:
            token = await rt.join_token()
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        rt.audit.record(s.user, "cluster.token", "cluster")
        version, said = await rt.join_release()
        return {
            "command": f"curl -fsSL {releases.install_url(version)} | "
            f"$(command -v sudo || echo env) OPSTEND_JOIN={token} sh -s -- --version {version}",
            "valid_minutes": 30,
            "note": said,
        }

    # -- integrations --------------------------------------------------------

    @app.get("/api/integrations")
    async def list_integrations(_: Any = Depends(viewer)) -> list[dict[str, Any]]:
        """Connected Proxmox systems (without tokens). Network sources are listed under
        `/api/network/sources`."""
        stored = [
            {k: v for k, v in d.items() if k not in ("secret_id", "cert_pem", "token_id")}
            | {"source": "ui"}
            for d in rt.store.list("integration")
        ]
        # From the configuration files of all nodes, not only the one answering.
        names = {n["id"]: n.get("name", n["id"]) for n in rt.store.list("node")}
        found: dict[str, dict[str, Any]] = {}
        for node_id in sorted(names):
            raw = rt.store.meta(rt.CONFIGURED + node_id) or "{}"
            for entry in json.loads(raw).values():
                item = found.setdefault(
                    entry["cluster"],
                    {
                        "id": f"config-{entry['name']}",
                        "type": "proxmox",
                        "name": entry["name"],
                        "cluster": entry["cluster"],
                        "urls": [entry["url"]],
                        "source": "config",
                        "nodes": [],
                    },
                )
                item["nodes"].append(names[node_id])
        for p in rt.config.integrations.proxmox:
            found.setdefault(
                p.cluster,
                {
                    "id": f"config-{p.name}",
                    "type": "proxmox",
                    "name": p.name,
                    "cluster": p.cluster,
                    "urls": [p.url],
                    "source": "config",
                    "nodes": [rt.config.node.name],
                },
            )
        return stored + list(found.values())

    @app.delete("/api/integrations/{integration_id}")
    async def remove_integration(integration_id: str, s: Any = Depends(admin)) -> dict[str, bool]:
        """Disconnect a system added in the web app; its inventory disappears."""
        doc = rt.store.get("integration", integration_id)
        if doc is None:
            raise HTTPException(
                404,
                tr(
                    "Integration not found (entries from the configuration file are removed there)."
                ),
            )
        await rt.write({"op": "delete", "kind": "integration", "id": integration_id})
        if doc.get("secret_id"):
            await rt.write({"op": "delete", "kind": "secret", "id": doc["secret_id"]})
        for kind in ("host", "guest", "bridge", "update"):
            await rt.write(
                {"op": "replace", "kind": kind, "docs": {}, "scope": [f"pve:{doc['cluster']}"]}
            )
        rt.refresh_integrations()
        rt.audit.record(s.user, "integration.remove", f"integration/{integration_id}")
        return {"removed": True}

    # -- site VPN ----------------------------------------------------------------

    @app.get("/api/vpn")
    async def vpn_state(_: Any = Depends(viewer)) -> dict[str, Any]:
        """The site VPN: hub, virtual address, peers and their live handshakes."""
        vpn = rt.load_vpn()
        if vpn is None:
            return {"vpn": None}
        peers: list[dict[str, Any]] = []
        error = None
        try:
            status = await rt.vpn_status()
            peers = status.get("peers", [])
        except Exception as exc:
            log.warning("VPN status failed: %s", exc)
            error = tr(
                "The VPN service did not report its state ({kind}). Details are in the server log.",
                kind=type(exc).__name__,
            )
        data = dump(vpn)
        data.pop("secret_id", None)
        live = {p["public_key"]: p for p in peers}
        for p in data["peers"]:
            p["live"] = live.get(p["public_key"])
        names = {n.id: n.name for n in rt.fleet().nodes()}
        return {
            "vpn": data,
            "hub_name": names.get(vpn.hub_node, vpn.hub_node),
            "error": error,
            "now": int(datetime.now(UTC).timestamp()),
        }

    @app.post("/api/vpn/access")
    async def vpn_access(body: VpnAccess, s: Any = Depends(admin)) -> Any:
        """Preview changing what an external host may reach through the VPN: only OpsTend
        (`cluster`, the default) or your local networks (`network`)."""
        vpn = rt.load_vpn()
        if vpn is None or not any(p.name == body.peer for p in vpn.peers):
            raise HTTPException(404, tr("There is no VPN host with this name."))
        created = await rt.engine.preview(
            Job(
                title="",
                category="network",
                target="vpn/site",
                requested_by=s.user,
                steps=[
                    Step(action="vpn.access", params={"peer": body.peer, "access": body.access})
                ],
            )
        )
        created.title = created.steps[0].effect
        await rt.engine._save(created)
        return dump(created)

    @app.post("/api/vpn/move")
    async def move_vpn(body: VpnMove, s: Any = Depends(admin)) -> Any:
        """Preview moving the VPN service to another node."""
        vpn = rt.load_vpn()
        if vpn is None:
            raise HTTPException(
                404, tr("There is no VPN yet. It is set up when you add a machine at another site.")
            )
        if body.target == vpn.hub_node:
            raise HTTPException(409, tr("The VPN already runs there."))
        created = await rt.engine.preview(
            Job(
                title="",
                category="network",
                target="vpn/site",
                requested_by=s.user,
                steps=[Step(action="vpn.move", params={"target": body.target})],
            )
        )
        created.title = created.steps[0].effect
        await rt.engine._save(created)
        return dump(created)


def _check_fingerprint(seen: str, confirmed: str) -> None:
    if not secrets.compare_digest(
        seen.replace(":", "").upper(), confirmed.replace(":", "").upper()
    ):
        raise ProxmoxAdminError("the certificate changed since you confirmed it; nothing was sent")


async def _adopt(
    rt: Runtime, body: ProxmoxHost, password: str, progress: Progress
) -> dict[str, Any]:
    url = f"https://{body.address}:{body.port}"
    admin_client: Admin | None = None
    pem = ""
    facts = None
    token: tuple[str, str] = ("", "")

    async def check() -> str:
        nonlocal pem
        seen, pem = await scan.certificate_fingerprint(body.address, body.port)
        _check_fingerprint(seen, body.fingerprint)
        return seen[:47] + "…"

    async def login() -> str:
        nonlocal admin_client, facts
        admin_client = Admin(url, pem)
        await admin_client.login(password)
        facts = await admin_client.facts()
        where = (
            trn(
                "cluster {name} with {n} node",
                "cluster {name} with {n} nodes",
                name=facts.cluster,
                n=len(facts.members),
                by="n",
            )
            if facts.cluster
            else tr("single node {name}", name=facts.node)
        )
        return tr("Proxmox VE {version}, {where}", version=facts.version, where=where)

    async def create() -> str:
        nonlocal token, pem
        if admin_client is None or facts is None:
            raise RuntimeError("not signed in")
        if facts.cluster:
            pem = await admin_client.cluster_ca(facts.node)  # trust every member of this cluster
        token = await admin_client.ensure_token()
        return token[0]

    try:
        await progress.step(0, check)
        await progress.step(1, login)
        await progress.step(2, create)
        if facts is None:
            raise RuntimeError("no facts read")
        result: dict[str, Any] = {}

        async def verify() -> str:
            nonlocal result
            result, summary = await save_proxmox(rt, facts, url, pem, token, body.site)
            return summary

        await progress.step(3, verify)
        return result
    finally:
        if admin_client is not None:
            await admin_client.close()


async def save_proxmox(
    rt: Runtime, facts: Any, url: str, pem: str, token: tuple[str, str], site: str
) -> tuple[dict[str, Any], str]:
    """Check the new token, then store the integration and its first inventory."""
    from opstend.adapters.proxmox import Proxmox

    name = integration_name(facts)
    taken = {d["cluster"] for d in rt.store.list("integration") if d["id"] != f"proxmox-{name}"}
    cluster = name
    n = 2
    while cluster in taken:
        cluster, n = f"{name}-{n}", n + 1
    integration_id = f"proxmox-{cluster}"
    secret_id = f"pve-token-{cluster}"

    client = Proxmox(url, token[0], token[1], cluster=cluster, cert_pem=pem)
    try:
        inventory = await client.inventory()
    finally:
        await client.close()
    summary = inventory_summary(len(inventory.hosts), len(inventory.guests))
    sealed = rt.vault.seal(
        secret_id, token[1], label=f"Proxmox {cluster}", owner=f"integration/{integration_id}"
    )
    await rt.write({"op": "put", "kind": "secret", "id": secret_id, "data": sealed})
    await rt.write(
        {
            "op": "put",
            "kind": "integration",
            "id": integration_id,
            "data": {
                "id": integration_id,
                "type": "proxmox",
                "name": facts.cluster or facts.node,
                "cluster": cluster,
                "corosync": facts.cluster,
                "urls": member_urls(facts, url),
                "token_id": token[0],
                "secret_id": secret_id,
                "cert_pem": pem,
                "site": site,
                "added_at": datetime.now(UTC).isoformat(),
            },
        }
    )
    rt.refresh_integrations()
    for kind, docs in {
        "host": {h.id: h.model_dump(mode="json") for h in inventory.hosts},
        "guest": {g.id: g.model_dump(mode="json") for g in inventory.guests},
    }.items():
        await rt.write({"op": "replace", "kind": kind, "docs": docs, "scope": [f"pve:{cluster}"]})
    rt.publish({"type": "tick"})
    host_id = inventory.hosts[0].id if inventory.hosts else None
    return {"integration": integration_id, "cluster": cluster, "host_id": host_id}, summary


async def _demo_proxmox(rt: Runtime, body: ProxmoxHost, progress: Progress) -> dict[str, Any]:
    import asyncio

    from opstend.core.models import Health, Host, Platform, Resources, Usage
    from opstend.demo.onboarding import SCAN

    name = next(
        (c["name"] for c in SCAN if c["address"] == body.address),
        f"pve-{body.address.rsplit('.', 1)[-1]}",
    )

    async def wait(text: str) -> str:
        await asyncio.sleep(rt.demo_delay * 2)
        return text

    await progress.step(0, lambda: wait(body.fingerprint[:47] + "…"))
    await progress.step(1, lambda: wait(tr("Proxmox VE {version}, {where}", version="9.3.1",
                                        where=tr("single node {name}", name=name))))  # fmt: skip
    await progress.step(2, lambda: wait("opstend@pve!opstend"))
    await progress.step(3, lambda: wait(inventory_summary(1, 0)))
    host = Host(
        id=f"pve:{name}:node:{name}",
        name=name,
        platform=Platform.PROXMOX,
        address=body.address,
        cluster=name,
        site="Workshop",
        os="Proxmox VE 9.3.1",
        health=Health.OK,
        capacity=Resources(cpu_cores=8, memory_mb=32768, disk_gb=900),
        usage=Usage(cpu_pct=2, memory_mb=1900),
    )
    await rt.write(
        {"op": "put", "kind": "host", "id": host.id, "data": host.model_dump(mode="json")}
    )
    await rt.write(
        {
            "op": "put",
            "kind": "integration",
            "id": f"proxmox-{name}",
            "data": {
                "id": f"proxmox-{name}",
                "type": "proxmox",
                "name": name,
                "cluster": name,
                "corosync": None,
                "urls": [f"https://{body.address}:{body.port}"],
                "token_id": "opstend@pve!opstend",
                "secret_id": "",
                "site": "Workshop",
                "added_at": datetime.now(UTC).isoformat(),
            },
        }
    )
    ipaddress.ip_address(body.address)
    return {"integration": f"proxmox-{name}", "cluster": name, "host_id": host.id}
