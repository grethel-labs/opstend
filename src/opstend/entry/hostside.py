"""The part of the public entry that runs as root on a host: firewall rules, and
counting requests from the entry's access log (`opstend entry-requests`, at the end).

Two things an entry needs from the host firewall, and both are narrow:

* **Reach.** The entry's container network is closed off like every application's: it
  cannot reach this host or private networks. A publication whose application runs on
  another host needs exactly one way out: one address and one TCP port. So does a
  certificate authority in a private network, also when it listens on this host.
* **Guard.** A port an application offers to the public is published on its host so
  that the entry can reach it. While the entry serves it, only the entry's addresses
  may open that port; the local network may not. UDP ports like TCP ports.

The agent allows exactly `opstend entry-apply` with this state as JSON on stdin. Every
value is validated here; the state is kept in `/etc/opstend/entry.json` and becomes part
of the table `opstend isolate` builds (see `workloads.isolation`), also at boot.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
)

STATE = Path("/etc/opstend/entry.json")
# The ways of applications to the services they use (see `opstend.workloads.uses`): the
# same kind of rule, kept apart so that neither side rewrites the other's.
USES = Path("/etc/opstend/uses.json")
# In a node's feature list: it knows a guard's `protocol`.
UDP_GUARD = "udp-guard"
# In a node's feature list: it reads `HostRules.watch`.
WATCH_FEATURE = "watch-guarded"
# An application's network, or the one of its outbound proxy (`-out`).
NETWORK = re.compile(r"opstend-wl-[a-z0-9][a-z0-9-]{0,44}")


def _ipv4(value: str) -> str:
    return str(ipaddress.IPv4Address(value))


class Reach(BaseModel):
    """The entry's network may open TCP connections to this one address and port."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    network: str  # Podman's name of the entry's network
    address: str
    port: int = Field(ge=1, le=65535)

    _address = field_validator("address")(staticmethod(_ipv4))

    @field_validator("network")
    @classmethod
    def _network(cls, value: str) -> str:
        if not NETWORK.fullmatch(value):
            raise ValueError("the name of a workload network is expected")
        return value


class Guard(BaseModel):
    """A published port of an application on this host: only `sources` may open it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    address: str  # where the port is published on this host
    port: int = Field(ge=1, le=65535)
    protocol: Literal["tcp", "udp"] = "tcp"
    sources: tuple[str, ...] = Field(default=(), max_length=64)
    # Workload networks on this host that may open it as well.
    networks: tuple[str, ...] = Field(default=(), max_length=64)

    _address = field_validator("address")(staticmethod(_ipv4))

    @model_serializer(mode="wrap")
    def _leave_out_what_is_unused(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """An earlier version reads these rules strictly and knows neither `networks` nor
        `protocol`."""
        data: dict[str, Any] = handler(self)
        if not data.get("networks"):
            data.pop("networks", None)
        if data.get("protocol") == "tcp":
            data.pop("protocol")
        return data

    @field_validator("networks")
    @classmethod
    def _networks(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not all(NETWORK.fullmatch(v) for v in value):
            raise ValueError("the name of a workload network is expected")
        return tuple(sorted(set(value)))

    @field_validator("sources")
    @classmethod
    def _sources(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted({_ipv4(v) for v in value}))


class Watched(BaseModel):
    """A port that another server keeps for this one among others. What this server sends
    on under its own address (its containers, its virtual machines) would pass there as
    this server: only those named here may."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    address: str
    port: int = Field(ge=1, le=65535)
    protocol: Literal["tcp", "udp"] = "tcp"
    # Addresses as the sender used them before anything changed them.
    sources: tuple[str, ...] = Field(default=(), max_length=256)

    _address = field_validator("address")(staticmethod(_ipv4))

    @model_serializer(mode="wrap")
    def _leave_out_what_is_unused(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if data.get("protocol") == "tcp":
            data.pop("protocol")
        return data

    @field_validator("sources")
    @classmethod
    def _sources(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted({_ipv4(v) for v in value}))


class HostRules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reach: list[Reach] = Field(default_factory=list, max_length=256)
    guards: list[Guard] = Field(default_factory=list, max_length=256)
    watch: list[Watched] = Field(default_factory=list, max_length=1024)

    @model_serializer(mode="wrap")
    def _leave_out_watch(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """An earlier version reads these rules strictly and does not know `watch`."""
        data: dict[str, Any] = handler(self)
        if not data.get("watch"):
            data.pop("watch", None)
        return data

    def empty(self) -> bool:
        return not self.reach and not self.guards and not self.watch


def reach_lines(rules: HostRules, interfaces: dict[str, str], forwarded: bool = False) -> list[str]:
    """Rules for the forward chain, before private networks are dropped, and for the
    input chain, before the host is closed: an address may be this host's own (a
    certificate authority next to the entry). A network that is not on this host (the
    entry moved away) gets none.

    ``forwarded``: for the forward chain, by the destination the sender used. A published
    port of this host is forwarded on to a container, and the packet then names that.
    """
    out = []
    for r in sorted(set(rules.reach), key=lambda r: (r.network, r.address, r.port)):
        interface = interfaces.get(r.network)
        if interface:
            to = (
                f"meta l4proto tcp ct original ip daddr {r.address} ct original proto-dst {r.port}"
                if forwarded
                else f"ip daddr {r.address} tcp dport {r.port}"
            )
            out.append(f'iifname "{interface}" {to} accept')
    return out


def guard_lines(rules: HostRules, interfaces: dict[str, str] | None = None) -> list[str]:
    """Rules for a chain that sees packets as they arrive, before any port forwarding:
    the published address and port are still what the sender used.
    """
    out = []
    for g in sorted(set(rules.guards), key=lambda g: (g.address, g.port, g.protocol)):
        # Answers to connections this host opened itself pass: for TCP only new ones are
        # looked at. UDP has no handshake, so a stream that runs already would stay
        # new to nobody: there every packet toward the port is, in the direction it began.
        if g.protocol == "udp":
            port = f"ct direction original ip daddr {g.address} udp dport {g.port}"
        else:
            port = f"ip daddr {g.address} tcp dport {g.port} ct state new"
        # A network that is not on this host is simply not excepted.
        inside = sorted(i for n in g.networks if (i := (interfaces or {}).get(n)))
        if inside:
            port = "iifname != { " + ", ".join(f'"{i}"' for i in inside) + " } " + port
        if g.sources:
            out.append(f"{port} ip saddr != {{ {', '.join(g.sources)} }} drop")
        else:
            out.append(f"{port} drop")
    return out


def watch_lines(rules: HostRules, ways: dict[tuple[str, int], tuple[str, ...]]) -> list[str]:
    """Rules for a chain that runs after addresses were changed on the way out: a
    connection toward a watched port that now carries this host's address is dropped, unless
    the address it started from may use the port. `ways`: the subnets of this host's
    networks with an approved way to an address and port. What this host opens itself
    keeps its address and is not looked at. One rule per port, so that an exception and
    the rule it is an exception from are loaded together.
    """
    out = []
    for k in sorted(set(rules.watch), key=lambda k: (k.address, k.port, k.protocol)):
        allowed = {*k.sources, *ways.get((k.address, k.port), ())}
        match = (
            f"ct direction original ct status snat ct original ip daddr {k.address} "
            f"meta l4proto {k.protocol} ct original proto-dst {k.port}"
        )
        if allowed:
            listed = ", ".join(sorted(allowed, key=lambda a: ipaddress.IPv4Network(a)))
            match += f" ct original ip saddr != {{ {listed} }}"
        # Said in the kernel's log, so that whoever is refused can be found.
        out.append(f'{match} limit rate 6/minute log prefix "opstend-refused "')
        out.append(f"{match} counter drop")
    return out


def _read(path: Path) -> HostRules:
    try:
        text = path.read_text()
    except FileNotFoundError:
        return HostRules()
    return HostRules.model_validate_json(text)


def stored(path: Path = STATE) -> HostRules:
    """What was applied last. A file that cannot be read is an error, not "no rules":
    without its guards, ports would be open to the local network.
    """
    return _read(path)


def stored_uses() -> HostRules:
    """The ways of applications to the services they use, as applied last."""
    return _read(USES)


def apply(rules: HostRules, path: Path = STATE) -> str:
    """As root: keep the state, then rebuild the workload firewall with it. The ways of
    applications to their services (`USES`) are single ways out, and the guards of the
    ports of AI engines."""
    if os.geteuid() != 0:
        raise PermissionError("must run as root")
    from opstend.workloads import isolation

    with isolation.locked():
        try:
            previous = path.read_text()
        except FileNotFoundError:
            previous = None
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, rules.model_dump_json())
        try:
            done = isolation.apply_locked()
        except Exception:
            # The rules that were loaded before stay; the file says the same again.
            if previous is None:
                path.unlink(missing_ok=True)
            else:
                _write(path, previous)
            raise
    return (
        f"{len(rules.reach)} way(s) out for the entry, {len(rules.guards)} guarded port(s); {done}"
    )


def _write(path: Path, text: str) -> None:
    fd, part = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".part", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as file:
            os.fchmod(file.fileno(), 0o600)
            file.write(text)
        os.replace(part, path)
    finally:
        Path(part).unlink(missing_ok=True)


# --- forwarding TCP and UDP (layer 4) ---------------------------------------------------

FORWARDS = Path("/etc/opstend/entry-l4.json")
IP_FORWARD = Path("/proc/sys/net/ipv4/ip_forward")


def read_forwards() -> list[dict[str, Any]]:
    """The forwards the kernel holds now, read from OpsTend's own table."""
    from opstend.entry import forward

    res = subprocess.run(
        ["nft", "-j", "list", "table", "inet", forward.TABLE],  # noqa: S607
        capture_output=True,
        text=True,
    )
    return forward.read_back(res.stdout) if res.returncode == 0 else []


def _load_forwards(wanted: Any) -> None:
    from opstend.entry import forward

    if wanted.forwards:
        # The host passes the forwarded connections on.
        IP_FORWARD.write_text("1\n")
    subprocess.run(
        ["nft", "-f", "-"],  # noqa: S607
        input=forward.ruleset(wanted.forwards),
        check=True,
        capture_output=True,
        text=True,
    )


def apply_forwards(wanted: Any, path: Path = FORWARDS) -> list[dict[str, Any]]:
    """As root: replace OpsTend's table of forwards in one step (`nft -f`), keep what
    was given for the next boot, and return what the kernel holds afterwards. A table
    nftables refuses changes nothing: the one in use stays, and so does the file."""
    if os.geteuid() != 0:
        raise PermissionError("must run as root")
    if shutil.which("nft") is None:
        raise RuntimeError("nftables (nft) is not installed on this host")
    _load_forwards(wanted)
    if wanted.forwards:
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, wanted.model_dump_json())
        from opstend.vpn import system

        system._service(True)  # loads the table again at boot (`opstend vpn-up`)
    else:
        path.unlink(missing_ok=True)
    return read_forwards()


def restore_forwards(path: Path = FORWARDS) -> str:
    """At boot: load the forwards that were given last."""
    from opstend.entry import forward

    try:
        wanted = forward.Forwards.model_validate_json(path.read_text())
    except FileNotFoundError:
        return "no forwards for the entry"
    if shutil.which("nft") is None:
        return "nftables is missing: no forwards for the entry"
    _load_forwards(wanted)
    return f"{len(wanted.forwards)} forward(s) for the entry"


def _route_device(address: str) -> str | None:
    done = subprocess.run(
        ["ip", "-j", "-4", "route", "get", address],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    try:
        return str(json.loads(done.stdout)[0]["dev"])
    except (ValueError, KeyError, IndexError, TypeError):
        return None


def _has_network_card(net: Path, bridge: str) -> bool:
    """Whether a port of this bridge leads to a network: a card, a bond or a VLAN on one.
    What only guests are plugged into does not."""
    ports = net / bridge / "brif"
    if not ports.is_dir():
        return False
    return any(
        (net / p.name / "device").exists()
        or (net / p.name / "bonding").exists()
        or any((net / p.name).glob("lower_*"))
        for p in ports.iterdir()
    )


def bridged(
    forwards: list[Any],
    net: Path = Path("/sys/class/net"),
    switch: Path = Path("/proc/sys/net/bridge/bridge-nf-call-iptables"),
    device: Any = _route_device,
) -> list[str]:
    """The forwards ("tcp 2301") whose packets the kernel loses when they come from the
    network the target is in: a bridge with a network card, bridged traffic filtered
    (br_netfilter, as the Proxmox firewall needs it). After the new target is set, the
    kernel bridges such a packet instead of routing it, and it cannot leave through the
    port it came in by."""

    def on(path: Path) -> bool:
        try:
            return path.read_text().strip() == "1"
        except OSError:
            return False

    out = []
    for f in sorted(forwards, key=lambda f: f.key()):
        dev = device(f.target)
        if (
            dev
            and (on(switch) or on(net / dev / "bridge" / "nf_call_iptables"))
            and _has_network_card(net, dev)
        ):
            out.append(f"{f.protocol} {f.public_port}")
    return out


# --- counting requests ------------------------------------------------------------------

LOG_FILE = "access.log"
MAX_READ = 64 * 1024 * 1024  # per call; the log rotates at 20 MB
MAX_LINE = 1024 * 1024


class Counting(BaseModel):
    """Count the requests in an entry's access log from where the last count stopped."""

    model_config = ConfigDict(extra="forbid")

    workload: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,40}$")
    inode: int = Field(default=0, ge=0)  # the file the last count read
    offset: int = Field(default=0, ge=0)  # and how far
    names: list[str] = Field(default_factory=list, max_length=512)


def count(req: Counting, folder: str | None = None) -> dict[str, Any]:
    """Requests per host name in the lines written since the last count. Only names
    that were asked for are counted, so what a stranger sends as a name fills nothing.
    A file that was rotated away in between is not read to its end: a count may miss
    the requests of the minutes before a rotation.
    """
    if folder is None:
        if os.geteuid() != 0:
            raise PermissionError("must run as root")
        from opstend.workloads import transfer

        folder = transfer.volume_path(f"opstend-{req.workload}-logs")
    try:
        # The log is written by the container: never follow where a link in it points.
        fd = os.open(os.path.join(folder, LOG_FILE), os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return {"inode": 0, "offset": 0, "counts": {}}
    names = {n.lower() for n in req.names}
    counts: dict[str, int] = {}
    with os.fdopen(fd, "rb") as log:
        seen = os.fstat(log.fileno())
        if not stat.S_ISREG(seen.st_mode):
            raise ValueError("the access log is not a file")
        start = req.offset if seen.st_ino == req.inode and req.offset <= seen.st_size else 0
        log.seek(start)
        position = start
        while position - start < MAX_READ:
            line = log.readline(MAX_LINE)
            if not line.endswith(b"\n"):
                if len(line) < MAX_LINE:
                    break  # not written to its end: next time
                # Longer than any request Caddy accepts: passed over, not counted.
                position += len(line)
                while (rest := log.readline(MAX_LINE)) and not rest.endswith(b"\n"):
                    position += len(rest)
                position += len(rest)
                continue
            position += len(line)
            try:
                host = json.loads(line)["request"]["host"]
            except (ValueError, KeyError, TypeError):
                continue
            if not isinstance(host, str):
                continue
            name = host.lower().partition(":")[0]
            if name in names:
                counts[name] = counts.get(name, 0) + 1
    return {"inode": seen.st_ino, "offset": position, "counts": counts}
