"""Add a Linux host over SSH: check it, install OpsTend from this node's own package
and join it to the cluster. External hosts get the site VPN first, so every later
step, including the cluster traffic, goes through the tunnel.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import re
import shlex
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any, Protocol

from opstend.core.models import Trust
from opstend.i18n import tr
from opstend.onboarding import wgconf
from opstend.onboarding.ssh import Session, SSHError
from opstend.onboarding.tasks import Progress
from opstend.vpn import manager, system


@dataclass
class LinuxRequest:
    address: str
    host_key: str  # confirmed by the person before anything is sent
    user: str = "root"
    password: str | None = None
    private_key: str | None = None
    port: int = 22
    external: bool = False
    direction: str = "auto"  # auto | peer_dials | hub_dials
    access: str = "cluster"  # external hosts: only OpsTend, or the whole network
    endpoint: str | None = None  # public host:port of the site, for peer_dials through a router
    hub_node: str | None = None  # only used when a VPN has to be created
    vip: str | None = None
    # External hosts: "opstend" (our VPN), "wireguard" (your own server, with the
    # client configuration it made for this host) or "connected" (any VPN already on it).
    vpn: str = "opstend"
    wireguard_config: str | None = None
    vpn_address: str | None = None  # connected: the host's address in your VPN
    # External hosts: "managed" only carries out; "member" may vote and take over apps.
    trust: str = "managed"
    name: str = ""
    # What the new node says about itself beyond the defaults ("voter=no", "role=…").
    labels: tuple[str, ...] = ()
    # Where its web app listens, "" for every address on 8443 (the installer's default).
    web: str = ""
    job: str = ""  # its connection code counts only while this job is under way


def external_labels(trust: str) -> list[str]:
    """What the new node says about itself; the join code decides what counts."""
    labels = ["external=yes", f"trust={trust}"]
    if trust != Trust.MEMBER:
        labels.append("voter=no")
    return [part for label in labels for part in ("--label", label)]


@dataclass
class HostFacts:
    arch: str
    os: str
    hostname: str
    init: str
    free_mb: int
    internet: bool
    member: bool


class Cluster(Protocol):
    """What onboarding needs from the running node."""

    async def join_token(
        self, external: bool = False, trust: str = "", *, job: str = ""
    ) -> str: ...
    def node_names(self) -> set[str]: ...
    def node_by_name(self, name: str) -> dict[str, Any] | None: ...
    def vpn(self) -> manager.SiteVpn: ...
    def vpn_defaults(self) -> Awaitable[dict[str, Any]]: ...
    def local_addresses(self) -> list[str]: ...

    def web_addresses(self) -> list[str]: ...


CHECK = r"""
echo "arch=$(uname -m)"
. /etc/os-release 2>/dev/null; echo "os=${PRETTY_NAME:-unknown}"
echo "hostname=$(hostname -s 2>/dev/null || cat /proc/sys/kernel/hostname)"
if [ -d /run/systemd/system ]; then echo init=systemd; elif command -v rc-service >/dev/null; then echo init=openrc; else echo init=none; fi
echo "free_mb=$(df -Pm /opt 2>/dev/null | awk 'NR==2{print $4}' || df -Pm / | awk 'NR==2{print $4}')"
if command -v curl >/dev/null; then curl -fsS -m 10 -o /dev/null https://pypi.org/simple/pip/ && echo net=yes || echo net=no
elif command -v wget >/dev/null; then wget -q -T 10 -O /dev/null https://pypi.org/simple/pip/ && echo net=yes || echo net=no
else echo net=unknown; fi
[ -f /var/lib/opstend/cluster/node.crt ] && echo member=yes || echo member=no
"""


def parse_facts(text: str) -> HostFacts:
    values = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    return HostFacts(
        arch=values.get("arch", "?"),
        os=values.get("os", "?").strip('"'),
        hostname=re.sub(r"[^a-zA-Z0-9-]", "-", values.get("hostname", "host"))[:63] or "host",
        init=values.get("init", "none"),
        free_mb=int(values.get("free_mb") or 0) if str(values.get("free_mb", "")).isdigit() else 0,
        internet=values.get("net") != "no",
        member=values.get("member") == "yes",
    )


def check_requirements(f: HostFacts) -> None:
    if f.member:
        raise RuntimeError(tr("This host already belongs to an OpsTend cluster."))
    if f.init == "none":
        raise RuntimeError(tr("Neither systemd nor OpenRC found; OpsTend needs one of them."))
    if f.free_mb and f.free_mb < 800:
        raise RuntimeError(
            tr("Only {mb} MB free in /opt; at least 800 MB are needed.", mb=f.free_mb)
        )
    if not f.internet:
        raise RuntimeError(
            tr("The host cannot reach the internet (needed to install Python packages).")
        )


def unique_name(hostname: str, taken: set[str]) -> str:
    taken = {name.casefold() for name in taken}
    hostname = re.sub(r"[^a-zA-Z0-9-]", "-", hostname).strip("-") or "host"
    name, n = hostname[:39], 2
    while name.casefold() in taken:
        suffix = f"-{n}"
        name, n = f"{hostname[: 39 - len(suffix)]}{suffix}", n + 1
    return name


def _inside(address: str, networks: list[str]) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in ipaddress.ip_network(n) for n in networks)


def choose_direction(address: str, wanted: str) -> manager.Direction:
    """A host with a public address can be dialled: no port forward on the router needed."""
    if wanted != "auto":
        return manager.Direction(wanted)
    try:
        public = ipaddress.ip_address(address).is_global
    except ValueError:
        public = True  # a DNS name, assumed to be reachable from the internet
    return manager.Direction.HUB_DIALS if public else manager.Direction.PEER_DIALS


# --- the package this node installs ------------------------------------------------


def installer() -> bytes:
    packaged = files("opstend") / "service/install.sh"
    if packaged.is_file():
        return packaged.read_bytes()
    checkout = Path(__file__).resolve().parents[3] / "packaging/install.sh"
    return checkout.read_bytes()


def own_wheel(prefix: Path | None = None) -> Path:
    """The wheel this node was installed from, so new hosts get exactly the same version."""
    folder = (prefix or Path(sys.prefix)) / "wheel"
    wheels = sorted(folder.glob("opstend-*.whl"))
    if not wheels:
        raise RuntimeError(
            tr(
                "This node has no copy of its installation package. Reinstall it with the current installer."
            )
        )
    return wheels[-1]


# --- steps -------------------------------------------------------------------------


def _present[T](value: T | None) -> T:
    if value is None:
        raise RuntimeError("internal error: a previous step did not run")
    return value


def own_package() -> tuple[str, bytes, bytes]:
    """(wheel name, wheel, installer) of the version this node runs."""
    wheel = own_wheel()
    return wheel.name, wheel.read_bytes(), installer()


def demo_package() -> tuple[str, bytes, bytes]:
    return "opstend-demo-py3-none-any.whl", b"demo", b"#!/bin/sh\n"


async def _upload_package(
    ssh: Session, package: Callable[[], tuple[str, bytes, bytes]]
) -> tuple[str, str]:
    name, data, script = package()
    work = (await ssh.run("mktemp -d /tmp/opstend-install.XXXXXX")).stdout.strip()
    if not work.startswith("/tmp/opstend-install."):  # noqa: S108 - the pattern passed to mktemp
        raise SSHError("could not create a temporary directory")
    await ssh.upload(script, f"{work}/install.sh", 0o700)
    await ssh.upload(data, f"{work}/{name}", 0o600)
    return work, name


async def _install(
    ssh: Session, work: str, wheel: str, *args: str, join: str | None = None
) -> None:
    """Run the installer; the join token travels on stdin, never on a command line."""
    options = " ".join(shlex.quote(a) for a in args)
    command = f"cd {shlex.quote(work)} && "
    if join is not None:
        command += "read -r OPSTEND_JOIN && export OPSTEND_JOIN && "
    # What a machine joining or added here stored before is replaced by the fleet's, so
    # there is nothing to ask when its own OpsTend was newer.
    command += f"sh install.sh --lose-newer-settings --wheel {shlex.quote(work + '/' + wheel)} {options} > install.log 2>&1 || {{ tail -n 15 install.log >&2; exit 1; }}"
    await ssh.run(command, root=True, stdin=f"{join}\n" if join is not None else None, timeout=1800)


async def _wait_for_record(cluster: Cluster, name: str, seconds: float = 180) -> dict[str, Any]:
    """The node as soon as it has joined, before its host has reported."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while loop.time() < deadline:
        if node := cluster.node_by_name(name):
            return node
        await asyncio.sleep(2)
    raise RuntimeError(tr("The new host did not report in. Check `journalctl -u opstend` on it."))


async def _wait_for_node(cluster: Cluster, name: str, seconds: float = 180) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while loop.time() < deadline:
        node = cluster.node_by_name(name)
        if node and node.get("state") == "healthy" and node.get("host_id"):
            return node
        await asyncio.sleep(2)
    raise RuntimeError(tr("The new host did not report in. Check `journalctl -u opstend` on it."))


async def add_linux_host(
    req: LinuxRequest,
    cluster: Cluster,
    progress: Progress,
    connect: Callable[..., Awaitable[Session]] = Session.connect,
    package: Callable[[], tuple[str, bytes, bytes]] = own_package,
) -> dict[str, Any]:
    titles = [tr("Connect over SSH"), tr("Check the host")]
    if req.external and req.vpn != "opstend":
        titles += [
            tr("Copy and install OpsTend"),
            tr("Connect through your VPN"),
            tr("Check both directions"),
            tr("Join the cluster through the VPN"),
        ]
    elif req.external:
        titles += [
            tr("Find or set up the VPN service"),
            tr("Copy and install OpsTend"),
            tr("Create the host's VPN key and connect it"),
            tr("Check the tunnel"),
            tr("Join the cluster through the VPN"),
        ]
    else:
        titles += [tr("Copy OpsTend to the host"), tr("Install and join the cluster")]
    titles.append(tr("Wait until the host reports in"))
    progress.plan(*titles)

    ssh: Session | None = None
    facts: HostFacts | None = None
    work = wheel = name = ""

    async def do_connect() -> str:
        nonlocal ssh
        ssh = await connect(
            req.address, req.host_key, req.user, req.password, req.private_key, req.port
        )
        return f"{req.user}@{req.address}"

    async def do_check() -> str:
        nonlocal facts, name
        session = _present(ssh)
        if req.user != "root":
            await session.run("true", root=True)
        facts = parse_facts((await session.run(CHECK, root=True, timeout=60)).stdout)
        check_requirements(facts)
        taken = cluster.node_names()
        name = req.name or unique_name(facts.hostname, taken)
        if name.casefold() in {item.casefold() for item in taken}:
            raise RuntimeError(tr("The node name {name} is already in use.", name=name))
        return f"{facts.os} · {facts.arch} · {facts.init}"

    try:
        await progress.step(0, do_connect)
        await progress.step(1, do_check)
        session = _present(ssh)
        if req.external and req.vpn != "opstend":
            address = await _own_vpn(req, cluster, progress, session, name, package)
        elif req.external:
            address = await _external(req, cluster, progress, session, name, package)
        else:

            async def do_copy() -> str:
                nonlocal work, wheel
                work, wheel = await _upload_package(session, package)
                return wheel

            async def do_install() -> None:
                token = await cluster.join_token(job=req.job)
                labels = [part for label in req.labels for part in ("--label", label)]
                await _install(
                    session,
                    work,
                    wheel,
                    "--name",
                    name,
                    "--address",
                    req.address,
                    *(["--web", req.web] if req.web else []),
                    *labels,
                    join=token,
                )

            await progress.step(2, do_copy)
            await progress.step(3, do_install)
            address = req.address

        node: dict[str, Any] = {}

        async def do_wait() -> str:
            nonlocal node
            node = await _wait_for_node(cluster, name)
            return str(node.get("host_id"))

        await progress.step(len(progress.task.steps) - 1, do_wait)
        return {
            "host_id": node.get("host_id"),
            "node_id": node.get("id"),
            "name": name,
            "address": address,
        }
    finally:
        if ssh is not None:
            if work:
                with contextlib.suppress(Exception):
                    await ssh.run(f"rm -rf {shlex.quote(work)}", root=True, check=False)
            await ssh.close()


async def _external(
    req: LinuxRequest,
    cluster: Cluster,
    progress: Progress,
    ssh: Session,
    name: str,
    package: Callable[[], tuple[str, bytes, bytes]],
) -> str:
    site = cluster.vpn()
    direction = choose_direction(req.address, req.direction)
    work = wheel = ""
    public = ""

    async def find_vpn() -> str:
        existing = site.load()
        seen_from = (await ssh.run("echo ${SSH_CLIENT%% *}", check=False)).stdout.strip()
        networks = existing.networks if existing else (await cluster.vpn_defaults())["networks"]
        if _inside(seen_from, networks):
            raise RuntimeError(
                tr(
                    "This host reaches your network directly (it sees {address}). Add it as a host in your network instead.",
                    address=seen_from,
                )
            )
        if existing is not None:
            return tr("Using the VPN service on {node}.", node=existing.hub_node)
        defaults = await cluster.vpn_defaults()
        hub = req.hub_node or defaults["hub"]["node_id"]
        vip = req.vip or defaults["vip"]
        endpoint = req.endpoint or None
        created = await site.create(hub, vip, endpoint, defaults["networks"], defaults["in_use"])
        return tr(
            "Set up a WireGuard service on {node} with the address {vip}.",
            node=defaults["names"].get(hub, hub),
            vip=created.vip_ip,
        )

    async def install() -> str:
        nonlocal work, wheel
        work, wheel = await _upload_package(ssh, package)
        await _install(ssh, work, wheel, "--no-service")
        return wheel

    async def connect_vpn() -> str:
        nonlocal public
        current = _present(site.load())
        if req.endpoint and current.endpoint != req.endpoint:
            current.endpoint = req.endpoint
            await site.save(current)
        public = (await ssh.run(f"{manager.BIN} vpn-keygen", root=True, timeout=600)).stdout.strip()
        system.WgPeer(public_key=public, allowed_ips=["10.0.0.0/32"])  # validates the key
        endpoint = f"{req.address}:51820" if direction == manager.Direction.HUB_DIALS else None
        vpn, peer = await site.add_peer(
            name, public, direction, endpoint, manager.Access(req.access)
        )
        cfg = site.peer_config(vpn, peer)  # with the preshared key it shares with the hub
        await ssh.run(
            f"{manager.BIN} vpn-apply", root=True, stdin=cfg.model_dump_json(), timeout=600
        )
        if direction == manager.Direction.HUB_DIALS:
            return tr(
                "The VPN connects to {address} (no router change needed).",
                address=f"{req.address}:51820",
            )
        return tr("The host connects to {endpoint}.", endpoint=vpn.endpoint)

    async def check_tunnel() -> str:
        vpn = _present(site.load())
        for _ in range(20):
            res = await ssh.run(
                f"ping -c 1 -W 2 {vpn.hub_address}", root=True, check=False, timeout=15
            )
            if res.code == 0:
                match = re.search(r"time=([\d.]+) ms", res.stdout)
                return tr("Tunnel works ({ms} ms).", ms=match.group(1) if match else "?")
            await asyncio.sleep(1)
        hint = (
            tr(
                "Forward UDP port 51820 on your router to {vip} (or allow it to this host).",
                vip=vpn.vip_ip,
            )
            if direction == manager.Direction.PEER_DIALS
            else tr("Allow incoming UDP port 51820 on the new host.")
        )
        raise RuntimeError(tr("No answer through the VPN. {hint}", hint=hint))

    async def join() -> None:
        vpn = _present(site.load())
        peer = next(p for p in vpn.peers if p.name == name)
        token = await cluster.join_token(external=True, trust=req.trust)
        await _install(
            ssh,
            work,
            wheel,
            "--name",
            name,
            "--address",
            peer.address,
            "--site",
            "external",
            *external_labels(req.trust),
            join=token,
        )
        site_after = _present(site.load())
        for p in site_after.peers:
            if p.name == name:
                p.node_id = f"node-{name}"
        await site.save(site_after)

    await progress.step(2, find_vpn)
    try:
        await progress.step(3, install)
        await progress.step(4, connect_vpn)
        await progress.step(5, check_tunnel)
        await progress.step(6, join)
    finally:
        if work:
            with contextlib.suppress(Exception):
                await ssh.run(f"rm -rf {shlex.quote(work)}", root=True, check=False)
    vpn = _present(site.load())
    return next(p.address for p in vpn.peers if p.name == name)


# Run on the new host with the Python the installer brought along; no other tools needed.
REACH = (
    "/opt/opstend/current/bin/python -c "
    "'import socket,sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 6).close()'"
)
CLUSTER_PORT = 47471
WEB_PORT = 8443  # joining goes through the web app of a node


async def reachable(address: str, port: int, timeout: float = 6) -> bool:
    """Can this node open a connection to `address`?"""
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_connection(address, port), timeout)
    except (OSError, TimeoutError):
        return False
    writer.close()
    return True


async def _own_vpn(
    req: LinuxRequest,
    cluster: Cluster,
    progress: Progress,
    ssh: Session,
    name: str,
    package: Callable[[], tuple[str, bytes, bytes]],
    probe: Callable[[str, int], Awaitable[bool]] | None = None,
) -> str:
    """An external host that uses a VPN you run yourself."""
    probe = probe or getattr(ssh, "probe_back", None) or reachable
    nodes = cluster.local_addresses()
    work = wheel = address = ""

    async def install() -> str:
        nonlocal work, wheel
        work, wheel = await _upload_package(ssh, package)
        await _install(ssh, work, wheel, "--no-service")
        return wheel

    async def connect() -> str:
        nonlocal address
        if req.vpn == "wireguard":
            networks = sorted({manager.lan_of(a) for a in nodes})
            client = wgconf.parse(req.wireguard_config or "", networks)
            routed = [ipaddress.ip_network(n) for p in client.config.peers for n in p.allowed_ips]
            missing = [a for a in nodes if not any(ipaddress.ip_address(a) in n for n in routed)]
            if missing:
                raise RuntimeError(
                    tr(
                        "The configuration does not send {addresses} through the VPN. Add your network to the allowed IPs of this client on your WireGuard server.",
                        addresses=", ".join(missing),
                    )
                )
            # The way to the VPN server stays outside the tunnel, so a node with the same
            # address could never be reached through it.
            servers = {p.endpoint.rsplit(":", 1)[0] for p in client.config.peers if p.endpoint}
            clash = sorted(servers & set(nodes))
            if clash:
                raise RuntimeError(
                    tr(
                        "The VPN server's address {address} is also a node of OpsTend. The host reaches the server outside the tunnel and could never reach that node through it. Use another address of the server as endpoint, for example its public one.",
                        address=", ".join(clash),
                    )
                )
            await ssh.run(
                f"{manager.BIN} vpn-apply",
                root=True,
                stdin=client.config.model_dump_json(),
                timeout=600,
            )
            address = client.address
            done = tr("WireGuard is up with the address {address}.", address=address)
            for note in client.notes:  # nested, so every part stays translatable
                done = tr("{first} {second}", first=done, second=note)
            return done
        address = req.vpn_address or req.address
        own = (await ssh.run("ip -4 -o addr show", root=True)).stdout
        if not re.search(rf"inet {re.escape(address)}/", own):
            raise RuntimeError(
                tr(
                    "{address} is not an address of this host. Enter the address it has in your VPN.",
                    address=address,
                )
            )
        return tr("The host has the address {address} in your VPN.", address=address)

    async def check() -> str:
        # Right after a tunnel comes up the first packets may be lost.
        blocked: list[str] = []
        web = set(cluster.web_addresses())
        for target in nodes:
            for port in (CLUSTER_PORT, WEB_PORT) if target in web else (CLUSTER_PORT,):
                for _attempt in range(5):
                    result = await ssh.run(
                        f"{REACH} {shlex.quote(target)} {port}", check=False, timeout=20
                    )
                    if result.code == 0:
                        break
                    await asyncio.sleep(2)
                else:
                    blocked.append(f"{target}:{port}")
        if blocked:
            raise RuntimeError(
                tr(
                    "From the new host, these cannot be reached: {addresses}. Two usual reasons: your VPN's rules do not allow it, or the replies do not find back – your router needs a route to the VPN network via your VPN server.",
                    addresses=", ".join(blocked),
                )
            )
        for _attempt in range(5):
            if await probe(address, req.port):
                break
            await asyncio.sleep(2)
        else:
            raise RuntimeError(
                tr(
                    "Your network cannot reach {address}. Your router or VPN server must route traffic to the VPN network, for example with a static route to it via your VPN server.",
                    address=address,
                )
            )
        return tr("Both directions work.")

    async def join() -> None:
        token = await cluster.join_token(external=True, trust=req.trust)
        await _install(
            ssh,
            work,
            wheel,
            "--name",
            name,
            "--address",
            address,
            "--site",
            "external",
            *external_labels(req.trust),
            join=token,
        )

    try:
        await progress.step(2, install)
        await progress.step(3, connect)
        await progress.step(4, check)
        await progress.step(5, join)
    finally:
        if work:
            with contextlib.suppress(Exception):
                await ssh.run(f"rm -rf {shlex.quote(work)}", root=True, check=False)
    return address
