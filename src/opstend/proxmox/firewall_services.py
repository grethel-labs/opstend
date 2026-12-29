"""What a Proxmox host serves, so that turning its firewall on does not cut it.

A node firewall that is on drops what no rule accepts (`policy_in` DROP) - also the
applications the host serves besides OpsTend: Podman's published ports, the Directory's
DNS, a VPN, a container bridge's DNS for the containers on it. The proof before the first
enabling (`firewall_safe`) must keep all of it reachable, from where it is reachable
today. This module finds it, read-only:

* the sockets the host listens on at non-loopback addresses (`ss`, the agent's fixed read),
  with the program that holds them;
* the ports OpsTend's own workloads publish on the host (they may not run at this moment);
* where a listener sits on a container or guest bridge's gateway address, only that
  bridge's network can reach it (traffic from a container to the host is INPUT).

Each is a `Service`. A person can narrow one to other networks or close it
(`ServiceChoice`); the rest stays open - a listener nobody knows is listed by port and
program and kept open by default, because safety must not cost a capability. After the
change OpsTend asks again (`probe`): a TCP connection per port, a real DNS query for port 53.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import struct
from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from opstend.i18n import tr
from opstend.workloads.ports import EVERY_ADDRESS, Listener, parse_listeners

log = logging.getLogger("opstend.proxmox.firewall.services")

Proto = Literal["tcp", "udp"]
INTERFACES = ["ip", "-j", "-4", "addr"]
DEFAULT_ROUTE = ["ip", "-j", "-4", "route", "show", "default"]
LISTENERS = ["ss", "-Htulnp"]
DNS_PORT = 53
COMMENT = "OpsTend: host services"
PORTS_PER_RULE = 10
MAX_NETWORKS = 12


class Service(BaseModel):
    """A port the host serves."""

    model_config = ConfigDict(extra="forbid")

    proto: Proto
    port: int = Field(ge=1, le=65535)
    program: str = Field(default="", max_length=80)  # the process, or the workload
    hosts: list[str] = Field(default_factory=list, max_length=8)  # where to ask it (probe)
    networks: list[str] = Field(default_factory=list, max_length=64)  # [] = from anywhere
    known: bool = False  # OpsTend's own workload (else: found listening)
    closed: bool = False  # the person closed it

    @property
    def key(self) -> str:
        return f"{self.proto}/{self.port}"


class ServiceChoice(BaseModel):
    """What a person decided about one service: narrow it to some networks, or close it."""

    model_config = ConfigDict(extra="forbid")

    proto: Proto = "tcp"
    port: int = Field(ge=1, le=65535)
    networks: list[str] = Field(default_factory=list, max_length=50)
    close: bool = False

    @field_validator("networks")
    @classmethod
    def _networks(cls, value: list[str]) -> list[str]:
        out = []
        for item in value:
            try:
                out.append(str(ipaddress.ip_network(item.strip(), strict=False)))
            except ValueError as exc:
                raise ValueError(
                    tr("{address} is not an address or network.", address=item)
                ) from exc
        return out


class Iface(BaseModel):
    name: str
    networks: list[str] = Field(default_factory=list)  # as `address/prefix`
    addresses: list[str] = Field(default_factory=list)


# -- reading the host --------------------------------------------------------------------------


def parse_interfaces(text: str) -> list[Iface]:
    """`ip -j -4 addr`: the interfaces with their addresses and networks."""
    try:
        data = json.loads(text or "[]")
    except ValueError:
        return []
    out = []
    for link in data if isinstance(data, list) else []:
        if not isinstance(link, dict) or not link.get("ifname"):
            continue
        addrs, nets = [], []
        for a in link.get("addr_info") or []:
            try:
                iface = ipaddress.ip_interface(f"{a['local']}/{a.get('prefixlen', 32)}")
            except (KeyError, ValueError):
                continue
            addrs.append(str(iface.ip))
            nets.append(str(iface.network))
        out.append(Iface(name=str(link["ifname"]), networks=nets, addresses=addrs))
    return out


def default_device(text: str) -> str:
    """The interface of the default route (`ip -j -4 route show default`)."""
    try:
        data = json.loads(text or "[]")
    except ValueError:
        return ""
    for route in data if isinstance(data, list) else []:
        if isinstance(route, dict) and route.get("dev"):
            return str(route["dev"])
    return ""


async def read_host(runner: Any, timeout: float = 20) -> tuple[list[Listener], list[Iface], str]:
    """What the machine behind `runner` listens on, its interfaces and the interface of
    its default route. Raises `OSError` when it cannot be asked (not "nothing")."""

    async def ask(argv: list[str]) -> str:
        seen = await asyncio.wait_for(runner.run(argv, check=False, timeout=timeout), timeout)
        if seen.code != 0:
            raise OSError(f"{argv[0]} failed")
        return str(seen.stdout)

    sockets, links, route = await asyncio.gather(
        ask(LISTENERS), ask(INTERFACES), ask(DEFAULT_ROUTE)
    )
    return parse_listeners(sockets), parse_interfaces(links), default_device(route)


# -- deriving the services ----------------------------------------------------------------------


def _collapse(networks: Iterable[str]) -> list[str]:
    nets = [ipaddress.IPv4Network(n) for n in networks if ":" not in n]
    out = list(ipaddress.collapse_addresses(nets))
    while len(out) > MAX_NETWORKS:  # widen to the /16 around: a gateway's network, no wider
        out = list(
            ipaddress.collapse_addresses(n.supernet(new_prefix=min(n.prefixlen, 16)) for n in out)
        )
        if all(n.prefixlen <= 16 for n in out):
            break
    return [str(n) for n in out]


def derive(
    listeners: list[Listener],
    interfaces: list[Iface],
    default_dev: str,
    address: str,
    *,
    workloads: Iterable[tuple[str, int, str]] = (),
) -> list[Service]:
    """The services of one host. `address`: the host's address OpsTend uses. `workloads`:
    (name, port, protocol) OpsTend's own applications publish here."""
    owner: dict[str, Iface] = {a: i for i in interfaces for a in i.addresses}
    found: dict[tuple[str, int, tuple[str, ...]], Service] = {}

    def add(
        protocol: str, port: int, program: str, host: str, networks: list[str], known: bool
    ) -> None:
        proto: Proto = "udp" if protocol == "udp" else "tcp"
        key = (proto, port, tuple(networks))
        have = found.get(key)
        if have is None:
            have = found[key] = Service(
                proto=proto,
                port=port,
                networks=networks,
            )
        if program and program not in have.program.split(", "):
            have.program = ", ".join(filter(None, [have.program, program]))[:80]
        if host and host not in have.hosts and not networks:
            have.hosts.append(host)
        have.known = have.known or known

    for item in listeners:
        addr = item.address
        if addr.startswith("127.") or addr in ("::1", "[::1]"):
            continue
        anywhere = addr in (EVERY_ADDRESS, "::", "*")
        iface = owner.get(addr)
        # A listener on a bridge's own address is reached only from that bridge.
        bridge = iface is not None and not anywhere and iface.name != default_dev
        networks = (
            [n for n in (iface.networks if iface else []) if _holds(n, addr)] if bridge else []
        )
        if ":" in addr and not anywhere:
            continue  # an IPv6 address: Proxmox rules without a source cover both
        add(item.protocol, item.port, item.program, address if anywhere else addr, networks, False)
    for name, port, proto in workloads:
        add(proto, port, name, address, [], True)

    # One service per port: the bridges it is reached from together.
    merged: dict[tuple[str, int], Service] = {}
    for svc in found.values():
        have = merged.get((svc.proto, svc.port))
        if have is None:
            merged[(svc.proto, svc.port)] = svc.model_copy(deep=True)
            continue
        if not svc.networks or not have.networks:
            have.networks = []  # reached from anywhere on one address at least
        else:
            have.networks = sorted({*have.networks, *svc.networks})
        have.hosts = sorted({*have.hosts, *svc.hosts})
        have.known = have.known or svc.known
        have.program = ", ".join(
            dict.fromkeys(filter(None, [*have.program.split(", "), *svc.program.split(", ")]))
        )[:80]
    out = list(merged.values())
    for svc in out:
        svc.networks = _collapse(svc.networks)
    return sorted(out, key=lambda s: (s.proto, s.port))


def _holds(network: str, address: str) -> bool:
    try:
        return ipaddress.ip_address(address) in ipaddress.ip_network(network, strict=False)
    except ValueError:
        return False


def union(per_host: Iterable[list[Service]]) -> list[Service]:
    """The services of several hosts as one list (a datacenter rule covers every node)."""
    merged: dict[str, Service] = {}
    for services in per_host:
        for svc in services:
            have = merged.get(svc.key)
            if have is None:
                merged[svc.key] = svc.model_copy(deep=True)
                continue
            have.networks = (
                []
                if not svc.networks or not have.networks
                else _collapse([*have.networks, *svc.networks])
            )
            have.hosts = sorted({*have.hosts, *svc.hosts})
            have.known = have.known or svc.known
            have.program = ", ".join(
                dict.fromkeys(filter(None, [*have.program.split(", "), *svc.program.split(", ")]))
            )[:80]
    return sorted(merged.values(), key=lambda s: (s.proto, s.port))


def choose(services: list[Service], choices: list[ServiceChoice]) -> list[Service]:
    """The services with the person's decisions made: closed, or narrowed to networks."""
    by = {f"{c.proto}/{c.port}": c for c in choices}
    out = []
    for svc in services:
        choice = by.get(svc.key)
        if choice is None:
            out.append(svc)
        elif choice.close:
            out.append(svc.model_copy(update={"closed": True}))
        elif choice.networks:
            out.append(svc.model_copy(update={"networks": choice.networks, "hosts": []}))
        else:
            out.append(svc)
    return out


def open_ones(services: list[Service]) -> list[Service]:
    """The services that stay open (the person did not close them)."""
    return [s for s in services if not s.closed]


# -- the rules ----------------------------------------------------------------------------------


def rules_for(services: list[Service]) -> list[dict[str, Any]]:
    """Datacenter rules that accept each service from where it is reachable: ports with
    the same protocol and networks go together."""
    groups: dict[tuple[str, tuple[str, ...]], list[int]] = {}
    for svc in services:
        groups.setdefault((svc.proto, tuple(svc.networks)), []).append(svc.port)
    rules: list[dict[str, Any]] = []
    for (proto, networks), ports in sorted(groups.items()):
        ports.sort()
        for i in range(0, len(ports), PORTS_PER_RULE):
            rule: dict[str, Any] = {
                "type": "in", "action": "ACCEPT", "proto": proto,
                "dport": ",".join(str(p) for p in ports[i : i + PORTS_PER_RULE]),
                "comment": COMMENT, "first": True,
            }  # fmt: skip
            if networks:
                rule["source"] = ",".join(networks)
            rules.append(rule)
    return rules


def describe(services: list[Service]) -> list[str]:
    """The preview lines: what stays open and from where, what was found and not known,
    what was closed."""
    if not services:
        return []
    lines = [
        tr(
            "The host serves more than OpsTend. These ports stay reachable from where they are "
            "reachable today; ask Zorec to narrow one to some networks or to close it:"
        )
    ]
    for svc in services:
        where = ", ".join(svc.networks) if svc.networks else tr("anywhere")
        what = svc.program or tr("unknown program")
        if svc.closed:
            lines.append(tr("  {line}", line=tr("closed: {port} {what}", port=svc.key, what=what)))
        elif not svc.known and not svc.program:
            kept = tr("{port} from {where} (unknown, kept open)", port=svc.key, where=where)
            lines.append(tr("  {line}", line=kept))
        else:
            served = tr("{port} {what} from {where}", port=svc.key, what=what, where=where)
            lines.append(tr("  {line}", line=served))
    return lines


# -- asking after the change -------------------------------------------------------------------


def dns_query(ident: int) -> bytes:
    """A DNS question for the root's name servers: any answer shows a DNS server there."""
    return struct.pack(">HHHHHH", ident, 0x0100, 1, 0, 0, 0) + b"\x00" + struct.pack(">HH", 2, 1)


def dns_answer(data: bytes, ident: int) -> bool:
    return len(data) >= 12 and struct.unpack(">H", data[:2])[0] == ident and bool(data[2] & 0x80)


class _Dns(asyncio.DatagramProtocol):
    def __init__(self, ident: int, done: asyncio.Future[bool]) -> None:
        self.ident, self.done = ident, done

    def datagram_received(self, data: bytes, addr: Any) -> None:
        if dns_answer(data, self.ident) and not self.done.done():
            self.done.set_result(True)


async def ask_dns(host: str, port: int, timeout: float) -> bool:
    loop = asyncio.get_running_loop()
    ident = int.from_bytes(os.urandom(2), "big")
    done: asyncio.Future[bool] = loop.create_future()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: _Dns(ident, done), remote_addr=(host, port)
    )
    try:
        transport.sendto(dns_query(ident))
        async with asyncio.timeout(timeout):
            return await done
    finally:
        transport.close()


async def ask_tcp(host: str, port: int, timeout: float) -> bool:
    try:
        async with asyncio.timeout(timeout):
            _, writer = await asyncio.open_connection(host, port)
    except (OSError, TimeoutError):
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except OSError as exc:
        log.debug("closing the probe connection: %s", exc)
    return True


def probes_of(services: list[Service]) -> list[tuple[str, str, int, str]]:
    """What OpsTend can ask from outside: (label, host, port, how) for every open service
    that is reached from anywhere - TCP by connecting, port 53 over UDP by a DNS query.
    A service only a bridge reaches, and other UDP, cannot be asked from OpsTend."""
    out = []
    for svc in services:
        if svc.closed or svc.networks:
            continue
        how = "tcp" if svc.proto == "tcp" else "dns" if svc.port == DNS_PORT else ""
        if not how:
            continue
        for host in svc.hosts:
            out.append((f"{svc.proto} {host}:{svc.port}", host, svc.port, how))
    return out


async def probe(services: list[Service], timeout: float) -> set[str]:
    """The labels of the services that answer now."""
    checks = probes_of(services)

    async def one(label: str, host: str, port: int, how: str) -> str | None:
        try:
            ok = await (ask_tcp if how == "tcp" else ask_dns)(host, port, timeout)
        except (OSError, TimeoutError) as exc:
            log.info("no answer from %s: %s", label, type(exc).__name__)
            return None
        return label if ok else None

    found = await asyncio.gather(*(one(*c) for c in checks))
    return {f for f in found if f}
