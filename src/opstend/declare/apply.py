"""Compare a file with a running OpsTend and make the missing changes.

Changes run through the same API as the web app, so they are previewed, checked,
recorded in the audit log and rolled back on failure like any other. Nothing that
is not in the file is ever removed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from opstend.client import ApiError, Client, normalize_fingerprint
from opstend.declare.schema import App, File, Host, NewNode, Proxmox, ProxmoxCluster


@dataclass
class Change:
    section: str
    name: str
    op: str  # create | move | unchanged | differs
    detail: str
    run: Callable[[Client], Any] | None = None

    @property
    def pending(self) -> bool:
        return self.run is not None


@dataclass
class State:
    nodes: list[dict[str, Any]]
    hosts: list[dict[str, Any]]
    integrations: list[dict[str, Any]]
    workloads: list[dict[str, Any]]


async def current(client: Client) -> State:
    cluster = await client.get("/api/cluster")
    return State(
        nodes=cluster["nodes"],
        hosts=await client.get("/api/hosts"),
        integrations=await client.get("/api/integrations"),
        workloads=await client.get("/api/workloads"),
    )


def _host_id(state: State, name: str) -> str:
    for h in state.hosts:
        if name in (h["name"], h["id"]):
            return str(h["id"])
    raise ApiError(404, f"there is no host called {name}")


def _node_change(wanted: NewNode, state: State, base: Path) -> Change:
    label = wanted.name or wanted.address
    # With a name, the name identifies the node; several can share an address (ports).
    if any(
        n["name"] == wanted.name if wanted.name else n["address"] == wanted.address
        for n in state.nodes
    ):
        return Change("nodes", label, "unchanged", "is part of the cluster")

    async def run(client: Client) -> None:
        task = await client.post(
            "/api/onboarding/connect",
            {
                "address": wanted.address,
                "port": wanted.port,
                "fingerprint": wanted.fingerprint,
                "setup_code": wanted.setup_code.read(base),
                "name": wanted.name,
            },
        )
        await client.wait_task(task)

    return Change("nodes", label, "create", f"connect the OpsTend at {wanted.address}", run)


def _host_change(wanted: Host, state: State, base: Path) -> Change:
    for n in state.nodes:
        if n["name"] == wanted.name:
            return Change("hosts", wanted.name, "unchanged", f"node at {n['address']}")
    for h in state.hosts:
        if h["address"] == wanted.address:
            return Change(
                "hosts", wanted.name, "differs", f"{wanted.address} is already added as {h['name']}"
            )

    async def run(client: Client) -> None:
        seen = await client.post(
            "/api/onboarding/fingerprint",
            {"kind": "ssh", "address": wanted.address, "port": wanted.port},
        )
        if seen["fingerprint"].strip() != wanted.fingerprint.strip():
            raise ApiError(
                495,
                f"{wanted.address} shows the host key {seen['fingerprint']}, not {wanted.fingerprint}",
            )
        login = wanted.login
        task = await client.post(
            "/api/onboarding/linux",
            {
                "address": wanted.address,
                "port": wanted.port,
                "host_key": seen["key"],
                "user": login.user,
                "password": login.password.read(base) if login.password else None,
                "private_key": login.key.read(base, strip=False) if login.key else None,
                "name": wanted.name,
                "external": wanted.external,
                "trust": wanted.trust,
                "direction": wanted.vpn.direction,
                "endpoint": wanted.vpn.endpoint,
                "access": wanted.vpn.access,
                "vpn": wanted.vpn.type,
                "wireguard_config": wanted.vpn.config.read(base, strip=False)
                if wanted.vpn.config
                else None,
                "vpn_address": wanted.vpn.address,
            },
        )
        await client.wait_task(task)

    where = "external, through the VPN" if wanted.external else "in your network"
    return Change("hosts", wanted.name, "create", f"install on {wanted.address} ({where})", run)


def _integration_for(state: State, wanted: Proxmox) -> dict[str, Any] | None:
    for item in state.integrations:
        if item.get("name") == wanted.name:
            return item
        if any(f"//{wanted.address}:" in url for url in item.get("urls", [])):
            return item
    return None


def _proxmox_change(wanted: Proxmox, state: State, base: Path) -> Change:
    found = _integration_for(state, wanted)
    if found or any(h["name"] == wanted.name and h["platform"] == "proxmox" for h in state.hosts):
        return Change("proxmox", wanted.name, "unchanged", "is connected")

    async def run(client: Client) -> None:
        seen = await client.post(
            "/api/onboarding/fingerprint",
            {"kind": "proxmox", "address": wanted.address, "port": wanted.port},
        )
        if normalize_fingerprint(seen["fingerprint"]) != normalize_fingerprint(wanted.fingerprint):
            raise ApiError(495, f"{wanted.address} shows the certificate {seen['fingerprint']}")
        task = await client.post(
            "/api/onboarding/proxmox",
            {
                "address": wanted.address,
                "port": wanted.port,
                "password": wanted.password.read(base),
                "fingerprint": seen["fingerprint"],
                "site": wanted.site,
            },
        )
        await client.wait_task(task)

    return Change("proxmox", wanted.name, "create", f"connect {wanted.address} with a token", run)


def _cluster_change(wanted: ProxmoxCluster, file: File, state: State, base: Path) -> Change:
    if any(i.get("cluster") == wanted.name for i in state.integrations):
        return Change("proxmox_clusters", wanted.name, "unchanged", "exists")
    nodes = {p.name: p for p in file.proxmox}

    async def run(client: Client) -> None:
        connected = (await current(client)).integrations
        ids: list[str] = []
        passwords: dict[str, str] = {}
        for name in wanted.nodes:
            found = _integration_for(State([], [], connected, []), nodes[name])
            if found is None:
                raise ApiError(404, f"the Proxmox node {name} is not connected")
            ids.append(found["id"])
            passwords[found["id"]] = nodes[name].password.read(base)
        body = {"name": wanted.name, "founder": ids[0], "members": ids[1:], "passwords": passwords}
        check = await client.post("/api/proxmox/preflight", body)
        if not check["ok"]:
            raise ApiError(
                409,
                "; ".join(c["text"] for c in check["checks"] if not c["ok"] and c["blocking"]),
            )
        await client.wait_task(await client.post("/api/proxmox/cluster", body))

    detail = f"join {', '.join(wanted.nodes)} into one HA cluster"
    return Change("proxmox_clusters", wanted.name, "create", detail, run)


def _app_change(wanted: App, file: File, state: State, base: Path) -> Change:
    found = next((w for w in state.workloads if w["id"] == wanted.id), None)
    if found:
        if (
            wanted.host
            and found.get("host_name") != wanted.host
            and found["host_id"] != wanted.host
        ):

            async def move(client: Client) -> None:
                target = _host_id(await current(client), wanted.host or "")
                job = await client.post(
                    f"/api/workloads/{wanted.id}/actions",
                    {"action": "move", "host": target, "address": wanted.address},
                )
                await client.run_job(job)

            detail = f"move from {found.get('host_name')} to {wanted.host}"
            return Change("apps", wanted.id, "move", detail, move)
        if found.get("adapter") != wanted.app:
            return Change(
                "apps", wanted.id, "differs", f"runs {found.get('adapter')}; not replaced"
            )
        changed = [k for k, v in wanted.settings.items() if found.get("settings", {}).get(k) != v]
        if changed:
            return Change(
                "apps",
                wanted.id,
                "differs",
                f"settings {', '.join(changed)} differ; change them in the web app",
            )
        return Change(
            "apps", wanted.id, "unchanged", f"{found['state']} on {found.get('host_name')}"
        )

    async def run(client: Client) -> None:
        now = await current(client)
        job = await client.post(
            "/api/workloads",
            {
                "adapter": wanted.app,
                "id": wanted.id,
                "name": wanted.name or wanted.id,
                "settings": wanted.settings,
                "secrets": {k: s.read(base) for k, s in wanted.secrets.items()},
                "environment": wanted.environment,
                "host": _host_id(now, wanted.host) if wanted.host else None,
                "address": wanted.address,
            },
        )
        await client.run_job(job)

    where = wanted.host or "a host OpsTend chooses"
    return Change("apps", wanted.id, "create", f"install {wanted.app} on {where}", run)


async def plan(client: Client, file: File, base: Path) -> list[Change]:
    """What `apply` would do, in the order it would do it."""
    state = await current(client)
    return [
        *(_node_change(n, state, base) for n in file.nodes),
        *(_host_change(h, state, base) for h in file.hosts),
        *(_proxmox_change(p, state, base) for p in file.proxmox),
        *(_cluster_change(c, file, state, base) for c in file.proxmox_clusters),
        *(_app_change(a, file, state, base) for a in file.apps),
    ]


async def apply(client: Client, changes: list[Change], say: Callable[[str], None]) -> int:
    """Run the pending changes one after the other; stop at the first failure."""
    done = 0
    for change in changes:
        if change.run is None:
            continue
        say(f"… {change.section}/{change.name}: {change.detail}")
        await change.run(client)
        say(f"✓ {change.section}/{change.name}")
        done += 1
    return done
