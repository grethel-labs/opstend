"""The site VPN: one WireGuard hub as a movable service, external hosts as peers.

The hub runs on one local node and holds a virtual address (VIP) in the local
network. External hosts connect to it (through a port forward on the router) or,
if they have a public address, the hub connects to them, which needs no change on
the router. Every other local node routes the VPN network to the VIP, so moving
the hub only moves the VIP and the interface; nothing else changes.

The hub key lives in the cluster vault, so any local node can take over. A move
hands the live peer endpoints to the new hub, which starts the handshake right
away. If a move cannot be verified it is rolled back.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import Field

from opstend.adapters.runner import Runner
from opstend.core.models import Node, NodeState, Stored
from opstend.i18n import tr, trn
from opstend.secrets import Vault
from opstend.vpn import system

log = logging.getLogger("opstend.vpn")

DOC = "site"
KEY_SECRET = "vpn-hub-key"  # noqa: S105 - the id of the secret, not the secret
BIN = "/opt/opstend/current/bin/opstend"
SUBNETS = ("10.213.0.0/24", "10.214.0.0/24", "10.215.0.0/24", "172.30.213.0/24")


class Direction(StrEnum):
    PEER_DIALS = "peer_dials"  # the external host connects to the hub (needs a port forward)
    HUB_DIALS = "hub_dials"  # the hub connects to the external host (needs a public address there)


class Access(StrEnum):
    CLUSTER = "cluster"  # only OpsTend: nothing else in your network
    NETWORK = "network"  # everything in your local networks


class Peer(Stored):
    name: str
    public_key: str
    address: str  # tunnel address without prefix
    direction: Direction
    endpoint: str | None = None  # for hub_dials: the external host's host:port
    node_id: str | None = None
    access: Access = Access.CLUSTER


class Passage(Stored):
    """A single port that a peer limited to OpsTend may reach through the hub: where
    the public entry on that peer sends the requests of a publication.
    """

    peer: str  # tunnel address of the peer
    target: str
    port: int


class Vpn(Stored):
    id: str = DOC
    subnet: str
    hub_node: str
    vip: str  # with prefix, in the hub's local network
    listen_port: int = 51820
    endpoint: str  # what peers dial: host:port (the VIP, or the router's public address)
    public_key: str
    networks: list[str] = Field(default_factory=list)  # local networks peers may reach
    peers: list[Peer] = Field(default_factory=list)
    passages: list[Passage] = Field(default_factory=list)
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    moved_at: str | None = None
    # Set while a move is running (replicated, so every leader sees it); the drift
    # check must not "repair" nodes in the middle of a move. Expires on its own.
    moving_until: float = 0

    @property
    def hub_address(self) -> str:
        return str(ipaddress.IPv4Network(self.subnet)[1])

    @property
    def vip_ip(self) -> str:
        return str(ipaddress.IPv4Interface(self.vip).ip)

    def next_address(self) -> str:
        net = ipaddress.IPv4Network(self.subnet)
        used = {p.address for p in self.peers} | {self.hub_address}
        for host in net.hosts():
            if str(host) not in used:
                return str(host)
        raise RuntimeError("the VPN network is full")


def free_subnet(in_use: list[str]) -> str:
    taken = [ipaddress.ip_network(n, strict=False) for n in in_use if n]
    for candidate in SUBNETS:
        net = ipaddress.ip_network(candidate)
        if not any(net.overlaps(t) for t in taken if t.version == 4):
            return candidate
    raise RuntimeError("no free private network for the VPN")


def local_nodes(nodes: list[Node]) -> list[Node]:
    return [
        n
        for n in nodes
        if n.labels.get("external") != "yes" and NodeState(n.state) != NodeState.LEFT
    ]


def lan_of(address: str, prefix: int = 24) -> str:
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False))


# --- system configurations ----------------------------------------------------------


def hub_config(
    vpn: Vpn,
    private_key: str,
    endpoints: dict[str, str] | None = None,
    vip: bool = True,
    standby: bool = False,
    targets: list[str] | None = None,
) -> system.SystemConfig:
    """The hub's configuration.

    `standby` prepares a node before a move: keys and peers are loaded, but it has no
    endpoints and no keepalive, so it does not contact anyone before taking over.
    """
    endpoints = endpoints or {}
    peers = [
        system.WgPeer(
            public_key=p.public_key,
            allowed_ips=[f"{p.address}/32"],
            endpoint=None
            if standby
            else endpoints.get(p.public_key)
            or (p.endpoint if p.direction == Direction.HUB_DIALS else None),
            keepalive=0 if standby else 25,
        )
        for p in vpn.peers
    ]
    prefix = ipaddress.IPv4Network(vpn.subnet).prefixlen
    return system.SystemConfig(
        role=system.Role.HUB,
        address=f"{vpn.hub_address}/{prefix}",
        private_key=private_key,
        listen_port=vpn.listen_port,
        peers=peers,
        vip=vpn.vip if vip else None,
        forward=True,
        restricted=[p.address for p in vpn.peers if p.access == Access.CLUSTER],
        cluster_targets=[vpn.hub_address, *(targets or [])],
        passages=[
            system.Passage(source=p.peer, target=p.target, port=p.port) for p in vpn.passages
        ],
    )


def peer_config(vpn: Vpn, peer: Peer) -> system.SystemConfig:
    return system.SystemConfig(
        role=system.Role.PEER,
        address=f"{peer.address}/32",
        listen_port=51820 if peer.direction == Direction.HUB_DIALS else None,
        peers=[
            system.WgPeer(
                public_key=vpn.public_key,
                allowed_ips=[vpn.subnet, *vpn.networks],
                endpoint=vpn.endpoint if peer.direction == Direction.PEER_DIALS else None,
            )
        ],
    )


def route_config(vpn: Vpn) -> system.SystemConfig:
    return system.SystemConfig(
        role=system.Role.ROUTE, routes=[system.Route(to=vpn.subnet, via=vpn.vip_ip)]
    )


async def apply_on(runner: Runner, cfg: system.SystemConfig) -> str:
    # A node of an earlier version refuses fields it does not know: name passages only
    # when there are any.
    text = cfg.model_dump_json(exclude=None if cfg.passages else {"passages"})
    result = await runner.run([BIN, "vpn-apply"], input_data=text.encode(), timeout=600)
    return result.stdout.strip()


async def status_on(runner: Runner) -> dict[str, Any]:
    result = await runner.run([BIN, "vpn-status"], timeout=30)
    data: dict[str, Any] = json.loads(result.stdout or "{}")
    return data


# --- choosing a hub -------------------------------------------------------------------


def rank_hubs(
    nodes: list[Node], facts: dict[str, dict[str, Any]], voters: list[str]
) -> list[dict[str, Any]]:
    """Local nodes ordered by how well they would serve as the VPN hub, with reasons."""
    out = []
    for n in local_nodes(nodes):
        f = facts.get(n.id, {})
        reasons: list[str] = []
        score = 0.0
        healthy = NodeState(n.state) == NodeState.HEALTHY
        if not healthy:
            reasons.append(tr("not healthy"))
            score -= 1000
        free_mem = n.capacity.memory_mb - (n.usage.memory_mb or 0)
        free_cpu = n.capacity.cpu_cores * (1 - (n.usage.cpu_pct or 0) / 100)
        score += min(free_mem / 1024, 16) + min(free_cpu, 16)
        reasons.append(
            trn(
                "{mem} GB memory and {cpu} core free",
                "{mem} GB memory and {cpu} cores free",
                mem=round(free_mem / 1024, 1),
                cpu=round(free_cpu, 1),
                by="cpu",
            )
        )
        if f.get("wireless"):
            reasons.append(tr("connected over Wi-Fi"))
            score -= 40
        elif f.get("wireless") is False:
            reasons.append(tr("wired"))
        if f.get("speed"):
            score += min(f["speed"] / 1000, 10) * 3
            reasons.append(tr("{speed} Mbit/s network link", speed=f["speed"]))
        if n.id in voters:
            score += 3
            reasons.append(tr("stable cluster member"))
        out.append(
            {
                "node_id": n.id,
                "name": n.name,
                "address": n.address,
                "score": round(score, 1),
                "reasons": reasons,
                "usable": healthy,
            }
        )
    return sorted(out, key=lambda c: -c["score"])


async def link_facts(runner: Runner) -> dict[str, Any]:
    """Speed and kind of the interface with the default route."""
    route = await runner.run(["ip", "-j", "route", "show", "default"], check=False)
    try:
        dev = json.loads(route.stdout)[0]["dev"]
    except (ValueError, IndexError, KeyError):
        return {}
    out: dict[str, Any] = {"interface": dev, "wireless": dev.startswith(("wl", "ww"))}
    speed = await runner.run(["cat", f"/sys/class/net/{dev}/speed"], check=False)
    if speed.code == 0 and speed.stdout.strip().lstrip("-").isdigit() and int(speed.stdout) > 0:
        out["speed"] = int(speed.stdout)
    return out


async def free_address(network: str, used: set[str], ping: Callable[[str], Awaitable[bool]]) -> str:
    """A free address near the top of `network` for the virtual address."""
    hosts = list(ipaddress.ip_network(network, strict=False).hosts())
    for host in reversed(hosts[-30:-3]):
        address = str(host)
        if address not in used and not await ping(address):
            return address
    raise RuntimeError(f"no free address found in {network}; enter one yourself")


async def ping(address: str) -> bool:
    proc = await asyncio.create_subprocess_exec(
        "ping",
        "-c",
        "1",
        "-W",
        "1",
        address,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    return await proc.wait() == 0


# --- operations -----------------------------------------------------------------------


class SiteVpn:
    """Operations on the site VPN. `runner_for(node_id)` reaches a node's agent."""

    def __init__(
        self,
        load: Callable[[], Vpn | None],
        save: Callable[[Vpn], Awaitable[None]],
        vault: Vault,
        write: Callable[[dict[str, Any]], Awaitable[Any]],
        runner_for: Callable[[str], Runner],
        nodes: Callable[[], list[Node]],
        verify_seconds: float = 45,
    ) -> None:
        self.load, self.save, self.vault, self.write = load, save, vault, write
        self.runner_for, self.nodes = runner_for, nodes
        self.verify_seconds = verify_seconds

    def private_key(self) -> str:
        return self.vault.reveal(KEY_SECRET)

    def targets(self) -> list[str]:
        """Where OpsTend listens: every node's address (IPv4)."""
        out = []
        for n in self.nodes():
            try:
                out.append(str(ipaddress.IPv4Address(n.address)))
            except ValueError:
                continue  # a host name: it must be reached through the whole-network access
        return out

    def hub(self, vpn: Vpn, key: str, **kw: Any) -> system.SystemConfig:
        return hub_config(vpn, key, targets=self.targets(), **kw)

    async def create(
        self, hub_node: str, vip: str, endpoint: str | None, networks: list[str], in_use: list[str]
    ) -> Vpn:
        if self.load() is not None:
            raise RuntimeError("a VPN already exists")
        key = system.new_private_key()
        doc = self.vault.seal(KEY_SECRET, key, label="VPN hub key", owner="vpn/site")
        await self.write({"op": "put", "kind": "secret", "id": KEY_SECRET, "data": doc})
        vip_ip = str(ipaddress.IPv4Interface(vip).ip)
        vpn = Vpn(
            subnet=free_subnet([*in_use, *networks]),
            hub_node=hub_node,
            vip=vip,
            endpoint=endpoint or f"{vip_ip}:51820",
            public_key=system.public_key(key),
            networks=networks,
        )
        await apply_on(self.runner_for(hub_node), self.hub(vpn, key))
        await self.save(vpn)
        await self.sync_routes(vpn)
        return vpn

    async def sync_routes(self, vpn: Vpn) -> list[str]:
        """Every other local node routes the VPN network to the virtual address."""
        failed = []
        for n in local_nodes(self.nodes()):
            if n.id == vpn.hub_node or NodeState(n.state) == NodeState.DOWN:
                continue  # the drift check catches nodes that come back
            try:
                await apply_on(self.runner_for(n.id), route_config(vpn))
            except Exception as exc:  # one unreachable node must not stop the others
                log.warning("VPN route on %s failed: %s", n.id, exc)
                failed.append(n.id)
        return failed

    async def add_peer(
        self,
        name: str,
        public_key: str,
        direction: Direction,
        endpoint: str | None,
        access: Access = Access.CLUSTER,
    ) -> tuple[Vpn, Peer]:
        vpn = self._require()
        vpn.peers = [p for p in vpn.peers if p.name != name and p.public_key != public_key]
        peer = Peer(
            name=name,
            public_key=public_key,
            address=vpn.next_address(),
            direction=direction,
            endpoint=endpoint,
            access=access,
        )
        vpn.peers.append(peer)
        await apply_on(self.runner_for(vpn.hub_node), self.hub(vpn, self.private_key()))
        await self.save(vpn)
        return vpn, peer

    async def set_access(self, name: str, access: Access) -> Access:
        """Change what a peer may reach; returns what it could reach before."""
        vpn = self._require()
        peer = next((p for p in vpn.peers if p.name == name), None)
        if peer is None:
            raise RuntimeError(f"there is no VPN host {name}")
        before = Access(peer.access)
        peer.access = access
        await apply_on(self.runner_for(vpn.hub_node), self.hub(vpn, self.private_key()))
        await self.save(vpn)
        return before

    async def set_passages(self, passages: list[Passage]) -> bool:
        """The single ports restricted peers may reach; True when something changed."""
        vpn = self.load()
        wanted = sorted(passages, key=lambda p: (p.peer, p.target, p.port))
        if vpn is None or vpn.passages == wanted:
            return False
        vpn.passages = wanted
        await apply_on(self.runner_for(vpn.hub_node), self.hub(vpn, self.private_key()))
        await self.save(vpn)
        return True

    async def remove_peer(self, name: str) -> Vpn:
        vpn = self._require()
        vpn.peers = [p for p in vpn.peers if p.name != name]
        await apply_on(self.runner_for(vpn.hub_node), self.hub(vpn, self.private_key()))
        await self.save(vpn)
        return vpn

    async def move(
        self,
        target: str,
        step: Callable[[int, str], None] | None = None,
        old_reachable: bool = True,
    ) -> dict[str, Any]:
        """Move the hub to `target`; roll back if peers do not come back."""
        vpn = self._require()
        old = vpn.hub_node
        if target == old:
            raise RuntimeError("the VPN already runs there")
        say = step or (lambda _i, _t: None)
        key = self.private_key()
        endpoints: dict[str, str] = {}
        connected: set[str] = set()
        if old_reachable:
            say(0, "read the live connections")
            try:
                status = await status_on(self.runner_for(old))
                for p in status.get("peers", []):
                    if p.get("endpoint"):
                        endpoints[p["public_key"]] = p["endpoint"]
                    if time.time() - (p.get("latest_handshake") or 0) < 180:
                        connected.add(p["public_key"])
            except Exception as exc:
                log.warning("old VPN hub %s not readable: %s", old, exc)
                old_reachable = False
        if vpn.moving_until > time.time():
            raise RuntimeError("another move is already running")
        await self.save(
            vpn.model_copy(update={"moving_until": time.time() + self.verify_seconds + 600})
        )
        say(1, "prepare the new hub")
        # Prepare everything on the new node except the virtual address; it stays silent.
        await apply_on(self.runner_for(target), self.hub(vpn, key, vip=False, standby=True))
        started = time.time()
        say(2, "switch the virtual address")
        moved = vpn.model_copy(
            update={
                "hub_node": target,
                "moved_at": datetime.now(UTC).isoformat(),
                "moving_until": 0,
            }
        )
        try:
            if old_reachable:
                await apply_on(self.runner_for(old), route_config(moved))
            await apply_on(self.runner_for(target), self.hub(moved, key, endpoints=endpoints))
            say(3, "verify the connections")
            downtime = await self._verify(target, connected, started)
        except Exception:
            log.warning("moving the VPN to %s failed; rolling back to %s", target, old)
            if old_reachable:
                await apply_on(self.runner_for(target), route_config(vpn))
                await apply_on(self.runner_for(old), self.hub(vpn, key, endpoints=endpoints))
            await self.save(vpn)  # clears the move marker
            raise
        await self.save(moved)
        await self.sync_routes(moved)
        return {"from": old, "to": target, "downtime_s": downtime, "peers": len(moved.peers)}

    async def _verify(self, target: str, expected: set[str], since: float) -> float | None:
        """Wait for a fresh handshake from every peer that was connected before."""
        if not expected:
            return None
        deadline = time.time() + self.verify_seconds
        while time.time() < deadline:
            status = await status_on(self.runner_for(target))
            fresh = {
                p["public_key"]
                for p in status.get("peers", [])
                if (p.get("latest_handshake") or 0) >= int(since)
            }
            if expected <= fresh:
                return round(time.time() - since, 1)
            await asyncio.sleep(1)
        raise RuntimeError(
            tr("The peers did not reconnect within {seconds} s.", seconds=int(self.verify_seconds))
        )

    async def enforce(self) -> list[str]:
        """Re-apply the right role on nodes that drifted (e.g. an old hub that returned)."""
        vpn = self.load()
        if vpn is None or vpn.moving_until > time.time():
            return []
        fixed = []
        for n in local_nodes(self.nodes()):
            if NodeState(n.state) != NodeState.HEALTHY:
                continue
            want = system.Role.HUB if n.id == vpn.hub_node else system.Role.ROUTE
            try:
                state = await status_on(self.runner_for(n.id))
                cfg = (
                    self.hub(vpn, self.private_key())
                    if want == system.Role.HUB
                    else route_config(vpn)
                )
                # A hub also drifts when nodes or a peer's access changed.
                stale = want == system.Role.HUB and state.get("access") != system.access_of(cfg)
                if state.get("role") != want or stale:
                    if want == system.Role.HUB:  # keep the live endpoints of the peers
                        live = {
                            p["public_key"]: p["endpoint"]
                            for p in state.get("peers", [])
                            if p.get("endpoint")
                        }
                        cfg = self.hub(vpn, self.private_key(), endpoints=live)
                    await apply_on(self.runner_for(n.id), cfg)
                    fixed.append(n.id)
            except Exception as exc:
                log.debug("VPN enforce on %s: %s", n.id, exc)
        return fixed

    def _require(self) -> Vpn:
        vpn = self.load()
        if vpn is None:
            raise RuntimeError("there is no VPN yet")
        return vpn
