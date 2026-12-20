"""The root side of the OpsTend VPN: apply, run and report one WireGuard interface.

The agent allows exactly ``opstend vpn-apply`` (configuration as JSON on stdin),
``opstend vpn-status`` and ``opstend vpn-keygen``. Every value is validated and the
interface is configured with ``ip``, ``wg`` and ``nft`` directly: there are no
configuration files with hooks, so no input can become a command.

Roles:

* ``hub``: the site's VPN service; optionally holds a virtual address (VIP) that
  moves with it, forwards into the local networks and masquerades.
* ``peer``: an external host connected to the hub (or waiting for the hub to dial in).
* ``route``: a node in the local network that only routes the VPN subnet to the VIP.
* ``off``: remove everything.
"""

from __future__ import annotations

import base64
import contextlib
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from opstend.workloads import hostprep

IFACE = "opstend0"
CONFIG = Path("/etc/opstend/vpn.json")
KEYFILE = Path("/etc/opstend/vpn.key")
# Where `wg` reads the configuration from. Ubuntu's AppArmor profile for `wg` allows
# reading only below /etc/wireguard; a file anywhere else is denied, even to root.
WG_DIR = Path("/etc/wireguard")
TABLE = "opstend_vpn"
CLUSTER_PORTS = (8443, 47471)  # web app (joining) and mutual-TLS cluster traffic
UNIT = "opstend-vpn.service"
ENDPOINT = re.compile(r"^(\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]{1,253}):(\d{1,5})$")


class Role(StrEnum):
    HUB = "hub"
    PEER = "peer"
    ROUTE = "route"
    OFF = "off"


def _key(value: str) -> str:
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise ValueError("not a WireGuard key") from exc
    if len(raw) != 32:
        raise ValueError("not a WireGuard key")
    return value


def _private_net(value: str) -> str:
    net = ipaddress.ip_network(value, strict=False)
    if net.version != 4 or not net.is_private or net.prefixlen < 8:
        raise ValueError(f"{value} is not a private IPv4 network")
    return str(net)


class WgPeer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    public_key: str
    preshared_key: str | None = None
    allowed_ips: list[str] = Field(min_length=1, max_length=64)
    endpoint: str | None = None
    keepalive: int = Field(default=25, ge=0, le=300)

    _pk = field_validator("public_key")(staticmethod(_key))

    @field_validator("preshared_key")
    @classmethod
    def _psk(cls, v: str | None) -> str | None:
        return None if v is None else _key(v)

    @field_validator("allowed_ips")
    @classmethod
    def _ips(cls, v: list[str]) -> list[str]:
        return [_private_net(x) for x in v]

    @field_validator("endpoint")
    @classmethod
    def _endpoint(cls, v: str | None) -> str | None:
        if v is None:
            return None
        m = ENDPOINT.fullmatch(v)
        if not m or not 0 < int(m.group(2)) < 65536:
            raise ValueError("endpoint must be host:port")
        return v


class Route(BaseModel):
    model_config = ConfigDict(extra="forbid")

    to: str
    via: str

    _to = field_validator("to")(staticmethod(_private_net))

    @field_validator("via")
    @classmethod
    def _via(cls, v: str) -> str:
        return str(ipaddress.IPv4Address(v))


class Passage(BaseModel):
    """One way through the hub for a peer that may otherwise reach only OpsTend: the
    public entry on that peer reaches an application's published port.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str  # the peer's tunnel address
    target: str
    port: int = Field(ge=1, le=65535)
    # A node of an earlier version knows only TCP passages; the field is sent only for UDP.
    protocol: Literal["tcp", "udp"] = "tcp"

    @field_validator("source", "target")
    @classmethod
    def _address(cls, v: str) -> str:
        return str(ipaddress.IPv4Address(v))


class SystemConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role
    address: str | None = None  # tunnel address with prefix, e.g. 10.213.0.1/24
    private_key: str | None = None  # None: use the key generated on this host
    listen_port: int | None = Field(default=None, ge=1, le=65535)
    peers: list[WgPeer] = Field(default_factory=list, max_length=256)
    vip: str | None = None  # e.g. 192.168.1.250/24, held by the hub
    forward: bool = False  # hub: forward and masquerade into the local networks
    # Hub: peers (tunnel addresses) that may only talk to OpsTend, and where it listens.
    restricted: list[str] = Field(default_factory=list, max_length=256)
    cluster_targets: list[str] = Field(default_factory=list, max_length=256)
    # Hub: single ports that restricted peers may reach besides OpsTend.
    passages: list[Passage] = Field(default_factory=list, max_length=256)
    routes: list[Route] = Field(default_factory=list, max_length=64)

    @field_validator("private_key")
    @classmethod
    def _pk(cls, v: str | None) -> str | None:
        return None if v is None else _key(v)

    @field_validator("restricted", "cluster_targets")
    @classmethod
    def _addresses(cls, v: list[str]) -> list[str]:
        return sorted({str(ipaddress.IPv4Address(x)) for x in v})

    @field_validator("address", "vip")
    @classmethod
    def _iface(cls, v: str | None) -> str | None:
        if v is None:
            return None
        iface = ipaddress.IPv4Interface(v)
        if not iface.ip.is_private:
            raise ValueError(f"{v} is not a private address")
        return str(iface)


def public_key(private_b64: str) -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    key = X25519PrivateKey.from_private_bytes(base64.b64decode(private_b64))
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def new_private_key() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    raw = X25519PrivateKey.generate().private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
    )
    return base64.b64encode(raw).decode()


def new_preshared_key() -> str:
    """A random 32-byte key shared by two peers. WireGuard mixes it into every handshake,
    so a recording of the tunnel stays closed even to somebody who can later break
    Curve25519 (WireGuard's own post-quantum hardening).
    """
    return base64.b64encode(os.urandom(32)).decode()


def wg_setconf(cfg: SystemConfig, private_key: str) -> str:
    lines = ["[Interface]", f"PrivateKey = {private_key}"]
    if cfg.listen_port:
        lines.append(f"ListenPort = {cfg.listen_port}")
    for p in cfg.peers:
        lines += [
            "",
            "[Peer]",
            f"PublicKey = {p.public_key}",
            f"AllowedIPs = {', '.join(p.allowed_ips)}",
        ]
        if p.preshared_key:
            lines.append(f"PresharedKey = {p.preshared_key}")
        if p.endpoint:
            lines.append(f"Endpoint = {p.endpoint}")
        if p.keepalive:
            lines.append(f"PersistentKeepalive = {p.keepalive}")
    return "\n".join(lines) + "\n"


def _restrictions(cfg: SystemConfig, chain: str) -> str:
    """Rules for peers that may only reach OpsTend (the web app and the cluster port)."""
    if not cfg.restricted:
        return ""
    peers = f'iifname "{IFACE}" ip saddr {{ {", ".join(cfg.restricted)} }}'
    ports = f"tcp dport {{ {', '.join(str(p) for p in CLUSTER_PORTS)} }}"
    lines = [f"{peers} ct state established,related accept"]
    if chain == "input":  # to the hub itself
        lines += [f"{peers} icmp type echo-request accept", f"{peers} {ports} accept"]
    elif cfg.cluster_targets:  # through the hub: only to OpsTend nodes
        targets = ", ".join(cfg.cluster_targets)
        lines.append(f"{peers} ip daddr {{ {targets} }} {ports} accept")
    # And where a passage leads. In both chains: a passage to an address of the hub itself
    # (its web interface) arrives in `input`, one to anywhere else in `forward`; in the
    # other chain the rule never matches. Which addresses the hub has may change after
    # this was loaded (DHCP, a virtual address), so it is not decided here.
    for p in sorted(set(cfg.passages), key=lambda p: (p.source, p.target, p.port, p.protocol)):
        if p.source in cfg.restricted:
            # The address the peer used, also when the port is forwarded to a container
            # on this very host.
            lines.append(
                f'iifname "{IFACE}" ip saddr {p.source} '
                f"ct original ip daddr {p.target} {p.protocol} dport {p.port} accept"
            )
    lines.append(f"{peers} drop")
    return "".join(f"\n    {line}" for line in lines)


def nft_rules(cfg: SystemConfig) -> str:
    """The hub's firewall: restricted peers reach only OpsTend; traffic into the local
    networks is masqueraded."""
    if cfg.role != Role.HUB or not cfg.forward or not cfg.address:
        return ""
    tunnel = ipaddress.IPv4Interface(cfg.address).network
    return f"""table ip {TABLE} {{
  chain input {{
    type filter hook input priority -5; policy accept;{_restrictions(cfg, "input")}
  }}
  chain forward {{
    type filter hook forward priority -5; policy accept;{_restrictions(cfg, "forward")}
    iifname "{IFACE}" accept
    oifname "{IFACE}" accept
  }}
  chain postrouting {{
    type nat hook postrouting priority 90;
    ip saddr {tunnel} oifname != "{IFACE}" masquerade
  }}
}}
"""


# --- applying ---------------------------------------------------------------------------


# A WireGuard key (32 bytes, base64): never repeated in an error.
_KEY_TEXT = re.compile(r"[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=")


class CommandFailed(subprocess.CalledProcessError):
    """A command failed; its message says what the command printed, so the onboarding
    task shows WireGuard's own words (e.g. "fopen: Permission denied") instead of only an
    exit status. Keys in that output are hidden.
    """

    def __str__(self) -> str:
        said = _KEY_TEXT.sub("(key hidden)", str(self.stderr or self.stdout or "").strip())
        command = " ".join(str(a) for a in self.cmd)
        return f"{command}: {said[-600:] or f'exit status {self.returncode}'}"


def _run(
    argv: list[str], check: bool = True, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(argv, input=stdin, capture_output=True, text=True, check=False)
    if check and res.returncode != 0:
        raise CommandFailed(res.returncode, argv, res.stdout, res.stderr)
    return res


def _set_wireguard(cfg: SystemConfig, private_key: str, sync: bool) -> None:
    """Give `wg` the interface configuration through a root-only file that exists only
    while `wg` reads it. It lies in /etc/wireguard, the one place AppArmor lets `wg` read
    (Ubuntu); the name is hidden and random, so wg-quick never takes it for one of its
    own configurations and none of those is touched.
    """
    WG_DIR.mkdir(mode=0o700, exist_ok=True)
    # mkstemp: mode 0600, created new (O_EXCL), so it never follows a symlink.
    fd, name = tempfile.mkstemp(prefix=f".{IFACE}-", suffix=".tmp", dir=WG_DIR)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(wg_setconf(cfg, private_key))
        # syncconf keeps the sessions of unchanged peers; setconf would drop them.
        _run(["wg", "syncconf" if sync else "setconf", IFACE, name])
    finally:
        os.unlink(name)


def _lan_interface(address: str) -> str:
    """The interface whose network contains `address`."""
    ip = ipaddress.IPv4Interface(address).ip
    links = json.loads(_run(["ip", "-j", "-4", "addr", "show"]).stdout)
    for link in links:
        if link.get("ifname") in (IFACE, "lo"):
            continue
        for a in link.get("addr_info", []):
            if ip in ipaddress.IPv4Network(f"{a['local']}/{a['prefixlen']}", strict=False):
                return str(link["ifname"])
    raise RuntimeError(f"no interface is in the network of {address}")


def _connected_networks() -> list[ipaddress.IPv4Network]:
    links = json.loads(_run(["ip", "-j", "-4", "addr", "show"]).stdout)
    return [
        ipaddress.IPv4Network(f"{a['local']}/{a['prefixlen']}", strict=False)
        for link in links
        if link.get("ifname") not in (IFACE, "lo")
        and not str(link.get("ifname")).startswith(("podman", "veth", "docker", "cni"))
        for a in link.get("addr_info", [])
    ]


def _check_overlap(networks: list[str]) -> None:
    """A network this host is directly on cannot also be reached through the tunnel."""
    mine = _connected_networks()
    for net in networks:
        other = ipaddress.IPv4Network(net)
        clash = next((m for m in mine if m.overlaps(other)), None)
        if clash is not None:
            raise RuntimeError(
                f"this host is already in {clash}, which overlaps {net} behind the VPN"
            )


def _keep_outside_tunnel(endpoint: str) -> None:
    """Pin the route to the VPN server itself to the current path."""
    host = endpoint.rsplit(":", 1)[0].strip("[]")
    try:
        ip = str(ipaddress.IPv4Address(socket.gethostbyname(host)))
    except (OSError, ValueError):
        return
    current = json.loads(_run(["ip", "-j", "route", "get", ip]).stdout or "[]")
    if current and current[0].get("dev") != IFACE:
        argv = ["ip", "route", "replace", f"{ip}/32", "dev", current[0]["dev"]]
        if current[0].get("gateway"):
            argv += ["via", current[0]["gateway"]]
        _run(argv, check=False)


def _endpoint_ips(cfg: SystemConfig | None) -> set[str]:
    """Addresses of the servers a peer dials; routes to them are pinned outside the tunnel."""
    if cfg is None or cfg.role != Role.PEER:
        return set()
    out = set()
    for p in cfg.peers:
        if p.endpoint:
            with contextlib.suppress(OSError, ValueError):
                host = p.endpoint.rsplit(":", 1)[0].strip("[]")
                out.add(str(ipaddress.IPv4Address(socket.gethostbyname(host))))
    return out


def _unpin(previous: SystemConfig | None, new: SystemConfig | None) -> None:
    """Remove pinned routes to servers that are no longer used; otherwise a former
    server's address stays unreachable through the tunnel."""
    for ip in _endpoint_ips(previous) - _endpoint_ips(new):
        _run(["ip", "route", "del", f"{ip}/32"], check=False)


def _held_elsewhere(iface: str, ip: str) -> bool:
    """Duplicate address detection (RFC 5227) with arping; False when arping is missing."""
    links = json.loads(_run(["ip", "-j", "-4", "addr", "show", "dev", iface]).stdout)
    if any(a.get("local") == ip for link in links for a in link.get("addr_info", [])):
        return False  # already ours
    if not shutil.which("arping"):
        return False
    return (
        _run(["arping", "-D", "-q", "-c", "2", "-w", "2", "-I", iface, ip], check=False).returncode
        == 1
    )


def _remove_vip(vip: str) -> None:
    ip = str(ipaddress.IPv4Interface(vip).ip)
    links = json.loads(_run(["ip", "-j", "-4", "addr", "show"]).stdout)
    for link in links:
        for a in link.get("addr_info", []):
            if a.get("local") == ip:
                _run(
                    ["ip", "addr", "del", f"{ip}/{a['prefixlen']}", "dev", link["ifname"]],
                    check=False,
                )


def down(previous: SystemConfig | None) -> None:
    if previous and previous.vip:
        _remove_vip(previous.vip)
    if previous:
        for r in previous.routes:
            _run(["ip", "route", "del", r.to, "via", r.via], check=False)
    _run(["ip", "link", "del", IFACE], check=False)
    _unpin(previous, None)
    if shutil.which("nft"):
        _run(["nft", "delete", "table", "ip", TABLE], check=False)


def up(cfg: SystemConfig) -> list[str]:
    done: list[str] = []
    if cfg.role in (Role.HUB, Role.PEER):
        key = cfg.private_key or KEYFILE.read_text().strip()
        exists = _run(["ip", "link", "show", IFACE], check=False).returncode == 0
        if not exists:
            _run(["ip", "link", "add", IFACE, "type", "wireguard"])
        _set_wireguard(cfg, key, sync=exists)
        if cfg.address:
            _run(["ip", "addr", "replace", cfg.address, "dev", IFACE])
        _run(["ip", "link", "set", IFACE, "mtu", "1420", "up"])
        # Route every allowed network of the peers through the tunnel.
        own = ipaddress.IPv4Interface(cfg.address).network if cfg.address else None
        wanted = [
            net
            for p in cfg.peers
            for net in p.allowed_ips
            if own is None or not ipaddress.IPv4Network(net).subnet_of(own)
        ]
        if cfg.role == Role.PEER and wanted:
            _check_overlap(wanted)
            for p in cfg.peers:
                if p.endpoint:
                    _keep_outside_tunnel(p.endpoint)
        for net in wanted:
            _run(["ip", "route", "replace", net, "dev", IFACE])
        done.append(f"interface {IFACE} up with {len(cfg.peers)} peer(s)")
    if cfg.role == Role.HUB and cfg.forward:
        Path("/proc/sys/net/ipv4/ip_forward").write_text("1\n")
        _run(["nft", "delete", "table", "ip", TABLE], check=False)
        _run(["nft", "-f", "-"], stdin=nft_rules(cfg))
        done.append("forwarding into the local network")
    if cfg.vip:
        iface = _lan_interface(cfg.vip)
        ip = str(ipaddress.IPv4Interface(cfg.vip).ip)
        if _held_elsewhere(iface, ip):
            # E.g. a failed hub that boots after another node took over: never claim
            # an address someone else answers for. The cluster then re-applies roles.
            done.append(f"virtual address {ip} is held by another node; not claimed")
        else:
            _run(["ip", "addr", "replace", f"{ip}/32", "dev", iface])
            if shutil.which("arping"):
                _run(["arping", "-U", "-c", "3", "-I", iface, ip], check=False)
            done.append(f"virtual address {ip} on {iface}")
    for r in cfg.routes:
        _run(["ip", "route", "replace", r.to, "via", r.via])
        done.append(f"route {r.to} via {r.via}")
    return done


def read_config() -> SystemConfig | None:
    try:
        return SystemConfig.model_validate_json(CONFIG.read_text())
    except (OSError, ValueError):
        return None


def _write_private(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(data)


def ensure_tools() -> None:
    if shutil.which("wg") and shutil.which("nft"):
        return
    for tool, argv in hostprep.INSTALL:
        if shutil.which(tool):
            base = argv[:-1]
            if tool == "apt-get":
                hostprep._run(["apt-get", "update", "-q"])
                packages = ["wireguard-tools", "nftables", "iputils-arping"]
            else:
                packages = ["wireguard-tools", "nftables"]
            hostprep._run([*base, *packages])
            return
    raise RuntimeError("no supported package manager found to install WireGuard")


def _service(enable: bool) -> None:
    """Bring the VPN back after reboots."""
    from importlib.resources import files

    if Path("/run/systemd/system").exists():
        unit = Path("/etc/systemd/system") / UNIT
        if enable:
            unit.write_text((files("opstend") / "service/systemd" / UNIT).read_text())
            _run(["systemctl", "daemon-reload"])
            _run(["systemctl", "enable", UNIT])
        elif unit.exists():
            _run(["systemctl", "disable", UNIT], check=False)
            unit.unlink()
            _run(["systemctl", "daemon-reload"])
    elif Path("/etc/init.d").is_dir() and shutil.which("rc-update"):
        script = Path("/etc/init.d/opstend-vpn")
        if enable:
            script.write_text((files("opstend") / "service/openrc/opstend-vpn").read_text())
            script.chmod(0o755)
            _run(["rc-update", "add", "opstend-vpn", "default"], check=False)
        elif script.exists():
            _run(["rc-update", "del", "opstend-vpn", "default"], check=False)
            script.unlink()


def dropped_routes(previous: SystemConfig, cfg: SystemConfig) -> list[str]:
    """What the tunnel carried before and no longer does (a passage's single address
    that went away): its route goes, so the address is reached as without the VPN."""
    wanted = {net for p in cfg.peers for net in p.allowed_ips}
    before = {net for p in previous.peers for net in p.allowed_ips}
    return sorted(before - wanted)


def apply(cfg: SystemConfig) -> list[str]:
    if os.geteuid() != 0:
        raise PermissionError("must run as root")
    previous = read_config()
    if cfg.role == Role.OFF:
        down(previous)
        CONFIG.unlink(missing_ok=True)
        # The boot unit stays: it also restores fixed addresses and the workload firewall.
        return ["VPN removed"]
    ensure_tools()
    if previous:
        # Remove what the new configuration no longer has before bringing it up.
        if previous.vip and previous.vip != cfg.vip:
            _remove_vip(previous.vip)
        for r in previous.routes:
            if r not in cfg.routes:
                _run(["ip", "route", "del", r.to, "via", r.via], check=False)
        for net in dropped_routes(previous, cfg):
            _run(["ip", "route", "del", net, "dev", IFACE], check=False)
        _unpin(previous, cfg)
        if cfg.role == Role.ROUTE or previous.role == Role.ROUTE:
            _run(["ip", "link", "del", IFACE], check=False)
        if cfg.role != Role.HUB and shutil.which("nft"):
            _run(["nft", "delete", "table", "ip", TABLE], check=False)
    done = up(cfg)
    _write_private(CONFIG, cfg.model_dump_json())
    _service(True)
    return done


def keygen() -> str:
    """The key pair of this host (kept here); returns the public key."""
    if KEYFILE.exists():
        return public_key(KEYFILE.read_text().strip())
    key = new_private_key()
    _write_private(KEYFILE, key + "\n")
    return public_key(key)


class Watchdog:
    """On a peer: fall back to the configured endpoint when the VPN goes quiet.

    WireGuard follows the last address a peer sent from. After a hub failed or moved,
    that can be a dead address (for example a router's old NAT mapping), so the peer
    would keep sending into nothing. The hub sends keepalives every 25 s; if nothing
    arrives for `quiet` seconds, the configured endpoint (the router or the virtual
    address) is set again, which starts a fresh handshake.
    """

    def __init__(self, quiet: float = 35) -> None:  # keepalives arrive every 25 s
        self.quiet = quiet
        self.received: dict[str, tuple[int, float]] = {}

    def stale(self, peers: list[dict[str, str | int | None]], now: float) -> list[str]:
        out = []
        for p in peers:
            key, rx = str(p["public_key"]), int(p.get("received") or 0)
            last = self.received.get(key)
            if last is None or rx != last[0]:
                self.received[key] = (rx, now)
            elif now - last[1] >= self.quiet:
                out.append(key)
                self.received[key] = (rx, now)  # wait again before the next reset
        return out

    def check(self, now: float) -> list[str]:
        cfg = read_config()
        if cfg is None or cfg.role != Role.PEER or not shutil.which("wg"):
            return []
        res = _run(["wg", "show", IFACE, "dump"], check=False)
        if res.returncode != 0:
            return []
        configured = {p.public_key: p for p in cfg.peers if p.endpoint}
        reset = []
        for key in self.stale(parse_dump(res.stdout), now):
            peer = configured.get(key)
            if peer is None or peer.endpoint is None:
                continue
            _keep_outside_tunnel(peer.endpoint)
            _run(
                [
                    "wg",
                    "set",
                    IFACE,
                    "peer",
                    key,
                    "endpoint",
                    peer.endpoint,
                    "persistent-keepalive",
                    "0",
                ],
                check=False,
            )
            _run(
                [
                    "wg",
                    "set",
                    IFACE,
                    "peer",
                    key,
                    "persistent-keepalive",
                    str(peer.keepalive or 25),
                ],
                check=False,
            )
            reset.append(key)
        return reset


def parse_dump(dump: str) -> list[dict[str, str | int | None]]:
    """`wg show <iface> dump` without the interface line, which contains the private key,
    and without the preshared key of each peer (the second field).
    """
    peers: list[dict[str, str | int | None]] = []
    for line in dump.splitlines()[1:]:
        f = line.split("\t")
        if len(f) < 8:
            continue
        peers.append(
            {
                "public_key": f[0],
                "endpoint": None if f[2] == "(none)" else f[2],
                "allowed_ips": f[3],
                "latest_handshake": int(f[4]),
                "received": int(f[5]),
                "sent": int(f[6]),
            }
        )
    return peers


def access_of(cfg: SystemConfig) -> dict[str, object]:
    """What a hub lets restricted peers reach, as its status reports it. Passages are
    named only when there are any, so a hub of an earlier version compares equal.
    """
    out: dict[str, object] = {
        "restricted": cfg.restricted,
        "cluster_targets": cfg.cluster_targets,
    }
    if cfg.passages:
        out["passages"] = sorted(
            f"{p.source}>{p.target}:{p.port}{'/udp' if p.protocol == 'udp' else ''}"
            for p in set(cfg.passages)
        )
    return out


def routed_here(routes_json: str) -> list[str]:
    """What a host reaches without the tunnel, from `ip -j -4 route show`: the networks
    of its interfaces (an internal bridge it is the gateway of) and its other routes,
    without the default route, the tunnel's and the loopback's."""
    try:
        rows = json.loads(routes_json or "[]")
    except ValueError:
        return []
    out = set()
    for r in rows if isinstance(rows, list) else []:
        dst, dev = str(r.get("dst") or ""), r.get("dev")
        if not dst or dst == "default" or dev in (IFACE, "lo"):
            continue
        if r.get("type") not in (None, "unicast"):
            continue
        with contextlib.suppress(ValueError):
            out.add(str(ipaddress.IPv4Network(dst, strict=False)))
    return sorted(out)


def status() -> dict[str, object]:
    cfg = read_config()
    out: dict[str, object] = {"role": cfg.role if cfg else "off", "peers": []}
    if cfg and cfg.role == Role.HUB:
        out["access"] = access_of(cfg)
        res = _run(["ip", "-j", "-4", "route", "show"], check=False)
        if res.returncode == 0:
            out["routes"] = routed_here(res.stdout)
    if shutil.which("wg"):
        res = _run(["wg", "show", IFACE, "dump"], check=False)
        if res.returncode == 0:
            out["peers"] = parse_dump(res.stdout)
    return out
