"""The site VPN: one WireGuard hub as a movable service, external hosts as peers.

The hub runs on one local node and holds a virtual address (VIP) in the local
network. External hosts connect to it (through a port forward on the router) or,
if they have a public address, the hub connects to them, which needs no change on
the router. Every other local node routes the VPN network to the VIP, so moving
the hub only moves the VIP and the interface; nothing else changes.

The hub key lives in the cluster vault, so any local node can take over. A move
hands the live peer endpoints to the new hub, which starts the handshake right
away. If a move cannot be verified it is rolled back.

**Preshared keys.** Every peer pair (hub and one external node) also shares a random
32-byte key that WireGuard mixes into each handshake, so a recording of the tunnel stays
closed even to somebody who can later break Curve25519. The leader makes it, keeps it
in the vault and hands it to both ends inside their configuration (to the hub through
its agent, to the external node over the cluster's mutual TLS, at onboarding over SSH).
It is never logged and never part of an API answer. It is replaced every day and after
a node was removed (`keep_keys`): first the hub, which stays reachable over the local
network whatever happens to the tunnel, then the external node through the tunnel,
whose current session keeps working for a while; if the node cannot be reached, the hub
goes back to the current key and the same new key is tried again later.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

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
# From this version on a node keeps the preshared keys when it applies a hub; keys are
# handed out once every node has it (an older leader would leave them out).
PSK_FEATURE = "wgpsk"
# From this version on a node reads UDP passages; until every node has it, a hub gets the
# TCP passages of `Vpn.reach` only.
REACH_FEATURE = "udp-passages"
PSK_EVERY = 24 * 3600.0  # a new preshared key every day
PSK_RETRY = 300.0  # after a failed attempt
PSK_LOCK = 120.0  # how long a replacement may hold off moves and the drift check


def psk_id(public_key: str, pending: bool = False) -> str:
    """The vault id of the preshared key of the peer with `public_key`."""
    digest = hashlib.sha256(public_key.encode()).hexdigest()[:16]
    return f"vpn-psk-{digest}{'-next' if pending else ''}"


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
    # When the current preshared key was set (None: none yet), and the last failed try.
    psk_at: str | None = None
    psk_tried_at: str | None = None


class Passage(Stored):
    """A single port that a peer limited to OpsTend may reach through the hub: where
    the public entry on that peer sends the requests of a publication.
    """

    peer: str  # tunnel address of the peer
    target: str
    port: int
    # UDP passages (a publication forwarded as UDP) reach a hub only once every node
    # reads them (`REACH_FEATURE`).
    protocol: Literal["tcp", "udp"] = "tcp"


class Reach(Stored):
    """A fleet service every node reaches, also an external one limited to OpsTend: its
    address and ports. The hub lets node peers through to exactly these ports, and those
    peers route the address into the tunnel.
    """

    name: str  # who wants it, e.g. "directory"
    target: str
    tcp: list[int] = Field(default_factory=list)
    udp: list[int] = Field(default_factory=list)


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
    reach: list[Reach] = Field(default_factory=list)
    # What the hub reaches itself besides the tunnel (the networks of its interfaces, such
    # as an internal bridge it is the gateway of, and its other routes), as it last said.
    # None: not known (a hub of an earlier version).
    hub_routes: list[str] | None = None
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    moved_at: str | None = None
    # Set while a move is running (replicated, so every leader sees it); the drift
    # check must not "repair" nodes in the middle of a move. Expires on its own.
    moving_until: float = 0
    # Preshared keys set before this time are replaced (a node was removed).
    psk_renew_before: str | None = None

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


def _ts(value: str) -> float:
    return datetime.fromisoformat(value).timestamp()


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
    psks: dict[str, str] | None = None,
    udp: bool = True,
) -> system.SystemConfig:
    """The hub's configuration.

    `standby` prepares a node before a move: keys and peers are loaded, but it has no
    endpoints and no keepalive, so it does not contact anyone before taking over.
    `psks` are the preshared keys by public key of the peer. `udp`: every node reads UDP
    passages (otherwise only the TCP ports of `vpn.reach` pass).
    """
    endpoints = endpoints or {}
    psks = psks or {}
    peers = [
        system.WgPeer(
            public_key=p.public_key,
            preshared_key=psks.get(p.public_key),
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
            system.Passage(source=p.peer, target=p.target, port=p.port, protocol=p.protocol)
            for p in vpn.passages
            if udp or p.protocol == "tcp"
        ]
        + reach_passages(vpn, udp=udp),
    )


def reach_passages(vpn: Vpn, udp: bool = True) -> list[system.Passage]:
    """The ways through the hub to the fleet services in `vpn.reach`, for every peer that
    is a node. Other external hosts (a NAS reached through the VPN) get none.
    """
    out: list[system.Passage] = []
    for peer in vpn.peers:
        if not peer.node_id:
            continue
        for r in vpn.reach:
            out += [
                system.Passage(source=peer.address, target=r.target, port=port) for port in r.tcp
            ]
            out += [
                system.Passage(source=peer.address, target=r.target, port=port, protocol="udp")
                for port in (r.udp if udp else [])
            ]
    return out


def routed(vpn: Vpn, peer: Peer) -> list[str]:
    """What an external node sends into the tunnel: the VPN, the local networks it may
    reach, and, for a node, the fleet services in `vpn.reach` not already among them. A
    peer limited to OpsTend also sends the single addresses its passages lead to outside
    those networks (a guest on a bridge of the hub): each alone, never its network. The
    hub lets it through only to the passage's port.
    """
    out = [vpn.subnet, *vpn.networks]
    nets = [ipaddress.IPv4Network(n) for n in out]
    targets = [r.target for r in vpn.reach] if peer.node_id else []
    if peer.access == Access.CLUSTER:
        targets += [p.target for p in vpn.passages if p.peer == peer.address]
    for target in targets:
        if not any(ipaddress.IPv4Address(target) in n for n in nets):
            out.append(f"{target}/32")
    return list(dict.fromkeys(out))


def dump(cfg: system.SystemConfig) -> str:
    """A configuration as a node reads it. A node of an earlier version refuses fields it
    does not know: passages are named only when there are any, and a passage's protocol
    only when it is UDP.
    """
    data = cfg.model_dump(mode="json")
    if not cfg.passages:
        data.pop("passages")
    for p in data.get("passages", []):
        if p["protocol"] == "tcp":
            del p["protocol"]
    return json.dumps(data)


def peer_config(vpn: Vpn, peer: Peer, psk: str | None = None) -> system.SystemConfig:
    """The configuration of an external node; `psk` is the key it shares with the hub."""
    return system.SystemConfig(
        role=system.Role.PEER,
        address=f"{peer.address}/32",
        listen_port=51820 if peer.direction == Direction.HUB_DIALS else None,
        peers=[
            system.WgPeer(
                public_key=vpn.public_key,
                preshared_key=psk,
                allowed_ips=routed(vpn, peer),
                endpoint=vpn.endpoint if peer.direction == Direction.PEER_DIALS else None,
            )
        ],
    )


def route_config(vpn: Vpn) -> system.SystemConfig:
    return system.SystemConfig(
        role=system.Role.ROUTE, routes=[system.Route(to=vpn.subnet, via=vpn.vip_ip)]
    )


async def apply_on(runner: Runner, cfg: system.SystemConfig) -> str:
    result = await runner.run([BIN, "vpn-apply"], input_data=dump(cfg).encode(), timeout=600)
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
        psk_verify_seconds: float = 150,
        psk_pause: float = 5,
    ) -> None:
        self.load, self.save, self.vault, self.write = load, save, vault, write
        self.runner_for, self.nodes = runner_for, nodes
        self.verify_seconds = verify_seconds
        # A new handshake comes at the latest two minutes after the last one.
        self.psk_verify_seconds = psk_verify_seconds
        self.psk_pause = psk_pause

    def private_key(self) -> str:
        return self.vault.reveal(KEY_SECRET)

    # -- preshared keys -------------------------------------------------------------

    def psk_ready(self) -> bool:
        """Whether every node keeps preshared keys when it configures a hub."""
        return all(
            PSK_FEATURE in n.features for n in self.nodes() if NodeState(n.state) != NodeState.LEFT
        )

    def psk(self, peer: Peer, pending: bool = False) -> str | None:
        """The current (or the pending) preshared key of a peer; None if it has none."""
        if not pending and peer.psk_at is None:
            return None
        try:
            return self.vault.reveal(psk_id(peer.public_key, pending))
        except KeyError:
            if pending:
                return None
            raise

    def psks(self, vpn: Vpn, override: dict[str, str] | None = None) -> dict[str, str]:
        """The preshared keys of all peers that have one. A key that cannot be read
        stops the caller: a hub without it would cut that peer off.
        """
        out = {}
        for p in vpn.peers:
            found = self.psk(p)
            if found is not None:
                out[p.public_key] = found
        return {**out, **(override or {})}

    async def _store_psk(self, public_key: str, value: str, pending: bool = False) -> None:
        secret_id = psk_id(public_key, pending)
        # OpsTend's own secret: always sealed in the cluster, never in OpenBao.
        doc = self.vault.inside(secret_id, value, label="VPN preshared key", owner="vpn/site")
        await self.write({"op": "put", "kind": "secret", "id": secret_id, "data": doc})

    async def _drop_psks(self, public_key: str) -> None:
        for pending in (False, True):
            await self.write({"op": "delete", "kind": "secret", "id": psk_id(public_key, pending)})

    def peer_config(self, vpn: Vpn, peer: Peer) -> system.SystemConfig:
        """The configuration of an external node, with its current preshared key."""
        return peer_config(vpn, peer, self.psk(peer))

    def targets(self) -> list[str]:
        """Where OpsTend listens: every node's address (IPv4)."""
        out = []
        for n in self.nodes():
            try:
                out.append(str(ipaddress.IPv4Address(n.address)))
            except ValueError:
                continue  # a host name: it must be reached through the whole-network access
        return out

    def reach_ready(self) -> bool:
        """Whether every node reads UDP passages."""
        return all(
            REACH_FEATURE in n.features
            for n in self.nodes()
            if NodeState(n.state) != NodeState.LEFT
        )

    def hub(self, vpn: Vpn, key: str, **kw: Any) -> system.SystemConfig:
        kw.setdefault("psks", self.psks(vpn))
        kw.setdefault("udp", self.reach_ready())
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
        if self.psk_ready():
            # A new peer gets its preshared key right away; its configuration
            # (`peer_config`) carries it.
            await self._drop_psks(public_key)
            await self._store_psk(public_key, system.new_preshared_key())
            peer.psk_at = datetime.now(UTC).isoformat()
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
        wanted = sorted(passages, key=lambda p: (p.peer, p.target, p.port, p.protocol))
        if vpn is None or vpn.passages == wanted:
            return False
        before = {p.address: routed(vpn, p) for p in vpn.peers}
        vpn.passages = wanted
        await apply_on(self.runner_for(vpn.hub_node), self.hub(vpn, self.private_key()))
        await self.save(vpn)
        # A passage to an address outside the VPN's networks is routed by its peer alone.
        healthy = {n.id for n in self.nodes() if NodeState(n.state) == NodeState.HEALTHY}
        for peer in vpn.peers:
            if not peer.node_id or routed(vpn, peer) == before.get(peer.address):
                continue
            try:
                if peer.node_id not in healthy:
                    raise ConnectionError(peer.node_id)
                await self._apply_retrying(
                    self.runner_for(peer.node_id), self.peer_config(vpn, peer)
                )
            except Exception as exc:
                # `check_reach` gives it the routes once it is back.
                log.warning("VPN routes for %s not set: %s; trying again later", peer.name, exc)
        return True

    async def set_reach(self, reach: list[Reach]) -> list[str]:
        """Let every node reach these fleet services: first the hub, then each node
        elsewhere through the tunnel. Returns the names of the node peers that could not
        be given the routes now; `check_reach` gives them later.
        """
        vpn = self._require()
        wanted = sorted(reach, key=lambda r: (r.name, r.target))
        if vpn.reach == wanted:
            return []
        if vpn.moving_until > time.time():
            raise RuntimeError(tr("The VPN is being changed. Try again in a few minutes."))
        vpn.reach = wanted
        hub_runner = self.runner_for(vpn.hub_node)
        state = await status_on(hub_runner)
        live = {p["public_key"]: p["endpoint"] for p in state.get("peers", []) if p.get("endpoint")}
        await apply_on(hub_runner, self.hub(vpn, self.private_key(), endpoints=live))
        await self.save(vpn)
        healthy = {n.id for n in self.nodes() if NodeState(n.state) == NodeState.HEALTHY}
        missed = []
        for peer in vpn.peers:
            if not peer.node_id:
                continue
            try:
                if peer.node_id not in healthy:
                    raise ConnectionError(peer.node_id)
                await self._apply_retrying(
                    self.runner_for(peer.node_id), self.peer_config(vpn, peer)
                )
            except Exception as exc:
                log.warning("VPN routes for %s not set: %s; trying again later", peer.name, exc)
                missed.append(peer.name)
        return missed

    async def repair_reach(self, routes: dict[str, str]) -> list[str]:
        """Give node peers the routes of `vpn.reach` they lack. `routes`: what each node
        sends into the tunnel now (node id: WireGuard's allowed IPs, comma separated).
        Returns the names of the peers that were given their configuration again.
        """
        vpn = self.load()
        if vpn is None or vpn.moving_until > time.time():
            return []
        fixed = []
        for peer in vpn.peers:
            if peer.node_id not in routes:
                continue
            has = {r.strip() for r in routes[peer.node_id].split(",") if r.strip()}
            if set(routed(vpn, peer)) <= has:
                continue
            try:
                await self._apply_retrying(
                    self.runner_for(peer.node_id), self.peer_config(vpn, peer)
                )
                fixed.append(peer.name)
            except Exception as exc:
                log.debug("VPN routes for %s: %s", peer.name, exc)
        return fixed

    async def check_reach(self) -> list[str]:
        """Read what each healthy node elsewhere routes into the tunnel, and repair it."""
        vpn = self.load()
        if vpn is None or not (vpn.reach or vpn.passages):
            return []
        healthy = {n.id for n in self.nodes() if NodeState(n.state) == NodeState.HEALTHY}
        routes: dict[str, str] = {}
        for peer in vpn.peers:
            if peer.node_id in healthy:
                try:
                    state = await status_on(self.runner_for(peer.node_id))
                except Exception as exc:
                    log.debug("VPN status of %s: %s", peer.name, exc)
                    continue
                hub = [p for p in state.get("peers", []) if p.get("public_key") == vpn.public_key]
                routes[peer.node_id] = str(hub[0].get("allowed_ips") or "") if hub else ""
        return await self.repair_reach(routes)

    async def remove_peer(self, name: str) -> Vpn:
        vpn = self._require()
        gone = [p for p in vpn.peers if p.name == name]
        vpn.peers = [p for p in vpn.peers if p.name != name]
        await apply_on(self.runner_for(vpn.hub_node), self.hub(vpn, self.private_key()))
        await self.save(vpn)
        for p in gone:
            await self._drop_psks(p.public_key)
        return vpn

    def psk_due(self, vpn: Vpn, peer: Peer, now: float) -> bool:
        """Whether a peer needs a (new) preshared key now."""
        if peer.psk_tried_at and now - _ts(peer.psk_tried_at) < PSK_RETRY:
            return False
        if peer.psk_at is None or self.psk(peer, pending=True) is not None:
            return True
        renew_before = _ts(vpn.psk_renew_before) if vpn.psk_renew_before else 0.0
        return now - _ts(peer.psk_at) >= PSK_EVERY or _ts(peer.psk_at) < renew_before

    async def link_nodes(self) -> list[str]:
        """Give a peer back the node it belongs to: a node elsewhere has the peer's tunnel
        address as its own. Without that link the peer's preshared key is never renewed,
        a public entry on it gets no passage and removing the node leaves the peer behind.
        Returns the nodes that were linked.
        """
        vpn = self.load()
        if vpn is None or vpn.moving_until > time.time():
            return []
        nodes = [n for n in self.nodes() if NodeState(n.state) != NodeState.LEFT]
        taken = {p.node_id for p in vpn.peers if p.node_id}
        linked = []
        for peer in vpn.peers:
            if peer.node_id:
                continue
            match = [n for n in nodes if n.address == peer.address and n.id not in taken]
            if len(match) == 1:
                peer.node_id = match[0].id
                taken.add(match[0].id)
                linked.append(match[0].id)
        if linked:
            await self.save(vpn)
        return linked

    async def keep_keys(self, now: float | None = None) -> dict[str, Any] | None:
        """On the leader: give one external node that needs it a (new) preshared key,
        or finish a replacement that was interrupted.
        """
        vpn = self.load()
        if vpn is None or vpn.moving_until > time.time() or not self.psk_ready():
            return None
        now = time.time() if now is None else now
        healthy = {n.id for n in self.nodes() if NodeState(n.state) == NodeState.HEALTHY}
        for peer in vpn.peers:
            # Only OpsTend's own nodes elsewhere: both ends must be reachable.
            if peer.node_id in healthy and self.psk_due(vpn, peer, now):
                return await self.replace_psk(peer.name)
        return None

    async def replace_psk(self, name: str) -> dict[str, Any]:
        """Give one peer pair a new preshared key; both ends switch together."""
        vpn = self._require()
        peer = next((p for p in vpn.peers if p.name == name), None)
        if peer is None or not peer.node_id:
            raise RuntimeError(f"there is no VPN node {name}")
        if vpn.moving_until > time.time():
            raise RuntimeError("the VPN is being changed; try again later")
        hub_runner = self.runner_for(vpn.hub_node)
        peer_runner = self.runner_for(peer.node_id)
        key = self.private_key()
        # A key from an interrupted attempt is used again: one of the two ends may
        # already have it.
        new = self.psk(peer, pending=True)
        if new is None:
            new = system.new_preshared_key()
            await self._store_psk(peer.public_key, new, pending=True)
        state = await status_on(hub_runner)
        live = {p["public_key"]: p["endpoint"] for p in state.get("peers", []) if p.get("endpoint")}
        await self.save(vpn.model_copy(update={"moving_until": time.time() + PSK_LOCK}))
        started = int(time.time())
        try:
            # 1. The hub, reachable over the local network whatever the tunnel does.
            await apply_on(
                hub_runner,
                self.hub(vpn, key, endpoints=live, psks=self.psks(vpn, {peer.public_key: new})),
            )
            # 2. The node elsewhere, through the tunnel: its session keeps running on the
            # keys of the last handshake until the next one (about two minutes).
            await self._apply_retrying(peer_runner, peer_config(vpn, peer, new))
        except Exception as exc:
            # Back to the current key on the hub, which the node still has.
            log.warning("new VPN key for %s not set: %s; trying again later", name, exc)
            try:
                await apply_on(hub_runner, self.hub(vpn, key, endpoints=live))
            finally:
                peer.psk_tried_at = datetime.now(UTC).isoformat()
                await self.save(vpn.model_copy(update={"moving_until": 0}))
            raise
        # 3. Both ends have it: it becomes the current key.
        await self._store_psk(peer.public_key, new)
        await self.write(
            {"op": "delete", "kind": "secret", "id": psk_id(peer.public_key, pending=True)}
        )
        fresh = self.load() or vpn
        for p in fresh.peers:
            if p.public_key == peer.public_key:
                p.psk_at, p.psk_tried_at = datetime.now(UTC).isoformat(), None
        fresh.moving_until = 0
        await self.save(fresh)
        # 4. The tunnel comes back with it: a handshake after the switch.
        handshake = await self._handshake_since(peer.public_key, started)
        if not handshake:
            log.warning("no VPN handshake with %s since its new key was set", name)
        return {"peer": name, "handshake": handshake}

    async def _apply_retrying(self, runner: Runner, cfg: system.SystemConfig) -> None:
        for attempt in range(3):
            try:
                await apply_on(runner, cfg)
                return
            except Exception:
                if attempt == 2:
                    raise
                await asyncio.sleep(self.psk_pause)

    async def _handshake_since(self, public_key: str, since: int) -> bool:
        deadline = time.time() + self.psk_verify_seconds
        while True:
            vpn = self.load()
            try:
                if vpn is not None:
                    status = await status_on(self.runner_for(vpn.hub_node))
                    for p in status.get("peers", []):
                        if p.get("public_key") == public_key:
                            if (p.get("latest_handshake") or 0) > since:
                                return True
            except Exception as exc:
                log.debug("VPN status: %s", exc)
            if time.time() >= deadline:
                return False
            await asyncio.sleep(min(2.0, self.psk_verify_seconds))

    async def renew_psks(self) -> None:
        """Replace every preshared key soon (after a node was removed: it could know them)."""
        vpn = self.load()
        if vpn is not None:
            vpn.psk_renew_before = datetime.now(UTC).isoformat()
            await self.save(vpn)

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
                "hub_routes": None,  # the new hub says what it reaches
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
                if want == system.Role.HUB and state.get("role") == want:
                    await self._note_hub_routes(state)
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

    async def _note_hub_routes(self, state: dict[str, Any]) -> None:
        """Keep what the hub says it reaches itself (`Vpn.hub_routes`); planning leads
        peers limited to OpsTend there through single passages."""
        said = state.get("routes")
        if not isinstance(said, list):
            return  # a hub of an earlier version: unknown
        nets = set()
        for n in said:
            with contextlib.suppress(ValueError, TypeError):
                nets.add(str(ipaddress.IPv4Network(str(n), strict=False)))
        vpn = self.load()
        if vpn is not None and vpn.hub_routes != sorted(nets):
            vpn.hub_routes = sorted(nets)
            await self.save(vpn)

    def _require(self) -> Vpn:
        vpn = self.load()
        if vpn is None:
            raise RuntimeError("there is no VPN yet")
        return vpn
