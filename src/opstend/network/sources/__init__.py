"""Network sources: the one contract through which OpsTend reads networks.

A network source is anything that knows part of a network: a controller (UniFi), a
firewall (OPNsense), a router (OpenWrt, MikroTik RouterOS, a Linux machine OpsTend
manages) or a switch read over SNMP. Each source gives a `SourceSnapshot` in OpsTend's
own models and says what it can do:

- `reads`: which parts of the snapshot it fills (`Read`). What a source does not read
  stays empty, and OpsTend says so instead of guessing.
- `actions`: the changes it can make (`Action`), each carried out as a job. A source
  without an action is read-only.

Several sources can describe the same network at once, for example an OPNsense
firewall, a UniFi switch and an old switch over SNMP. `merge` joins what they report
into one picture: devices by MAC address, LLDP chassis id and management address,
clients by MAC address, networks by subnet or VLAN. Everything in OpsTend (the network
pages, the graph, insights, Zorec, rollouts) reads the merged result.

The contract is written down in docs/reference/interfaces.md ("network-source").
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from opstend.core.models import Client, Device, FirewallRule, Network, PortForward, Tunnel

_MAC = re.compile(
    r"(?<![0-9a-f])(?:[0-9a-f]{2}(?:[:-][0-9a-f]{2}){5}|[0-9a-f]{4}(?:\.[0-9a-f]{4}){2}|[0-9a-f]{12})(?![0-9a-f])"
)


class Read(StrEnum):
    """What a source can report."""

    DEVICES = "devices"  # gateways, switches, access points with model and firmware
    PORTS = "ports"  # the ports of those devices: state, speed, VLANs, PoE, errors
    LINKS = "links"  # neighbours on ports (LLDP) and uplinks between devices
    CLIENTS = "clients"  # machines seen in the network: MAC, address, where attached
    NETWORKS = "networks"  # subnets and VLANs
    FIREWALL = "firewall"  # firewall rules between networks
    PORT_FORWARDS = "port_forwards"  # traffic sent from the gateway to machines inside
    DHCP_LEASES = "dhcp_leases"  # addresses a DHCP server handed out
    TUNNELS = "tunnels"  # site-to-site VPNs from this site to others


class Action(StrEnum):
    """Changes a source can make. Each is the job action `network.<value>`."""

    DEVICE_RESTART = "device_restart"
    DEVICE_UPGRADE = "device_upgrade"
    POE_CYCLE = "poe_cycle"
    PORT_PROFILE = "port_profile"
    PORT_VLANS = "port_vlans"
    CLIENT_BLOCK = "client_block"
    FIREWALL_BLOCK = "firewall_block"


@dataclass
class Lease:
    """An address a DHCP server handed out."""

    mac: str
    ip: str
    hostname: str | None = None
    expires: datetime | None = None


@dataclass
class SourceSnapshot:
    """Everything one source reports, in OpsTend's models.

    Ids must be unique across sources: devices are `<type>:<mac>` (the Linux router keeps
    `router:<host>`), networks, rules and forwards start with the source's id.
    """

    devices: list[Device] = field(default_factory=list)
    networks: list[Network] = field(default_factory=list)
    clients: list[Client] = field(default_factory=list)
    leases: list[Lease] = field(default_factory=list)
    firewall: list[FirewallRule] = field(default_factory=list)
    forwards: list[PortForward] = field(default_factory=list)
    tunnels: list[Tunnel] = field(default_factory=list)  # site-to-site VPNs
    # Parts the source offers but could not be read this time (values of `Read`), for
    # example DHCP leases the account may not see. The rest of the snapshot is valid.
    gaps: list[str] = field(default_factory=list)


class Unsupported(RuntimeError):
    """The source cannot make this change."""


class Problem(StrEnum):
    """Why a source could not be read; shown to people in their language."""

    UNREACHABLE = "unreachable"  # no answer, refused, timed out
    SIGN_IN = "sign_in"  # the credentials were refused
    PERMISSION = "permission"  # signed in, but the account may not read this
    CERTIFICATE = "certificate"  # the certificate is not the pinned one
    ANSWER = "answer"  # it answered with something OpsTend does not understand


class SourceError(RuntimeError):
    def __init__(self, problem: Problem, detail: str = "") -> None:
        super().__init__(detail or problem.value)
        self.problem = problem


def problem_of(exc: BaseException) -> Problem:
    """What went wrong, as one of the known problems (never the exception's own text)."""
    import ssl

    import httpx

    if isinstance(exc, SourceError):
        return exc.problem
    if isinstance(exc, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(exc):
        return Problem.CERTIFICATE
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return (
            Problem.SIGN_IN
            if code == 401
            else Problem.PERMISSION
            if code == 403
            else Problem.ANSWER
        )
    if isinstance(exc, (httpx.TransportError, OSError, TimeoutError)):
        return Problem.UNREACHABLE
    text = str(exc).lower()
    if "timeout" in text or "no snmp response" in text:
        return Problem.UNREACHABLE
    if "digest" in text or "unknown user" in text or "authorization" in text:
        return Problem.SIGN_IN
    return Problem.ANSWER


@runtime_checkable
class NetworkSource(Protocol):
    """What every network source offers. Read the class docstring of a source for the
    standard or interface it uses."""

    id: str  # unique among sources, stable across restarts
    type: str  # unifi | snmp | opnsense | openwrt | mikrotik | linux-router
    name: str
    site: str
    reads: frozenset[Read]
    actions: frozenset[Action]

    async def snapshot(self) -> SourceSnapshot: ...

    async def act(
        self, action: Action, target: dict[str, Any], params: dict[str, Any]
    ) -> dict[str, Any]:
        """Make one change. `target` is the stored device or client; the result is kept
        with the job and handed to `undo`. Raises `Unsupported` for undeclared actions."""
        ...

    async def undo(
        self,
        action: Action,
        target: dict[str, Any],
        params: dict[str, Any],
        result: dict[str, Any],
    ) -> None: ...

    async def close(self) -> None: ...


class ReadOnly:
    """Mixin for sources that make no changes."""

    actions: frozenset[Action] = frozenset()

    async def act(
        self, action: Action, target: dict[str, Any], params: dict[str, Any]
    ) -> dict[str, Any]:
        raise Unsupported(f"{getattr(self, 'type', 'this source')} cannot {action}")

    async def undo(
        self,
        action: Action,
        target: dict[str, Any],
        params: dict[str, Any],
        result: dict[str, Any],
    ) -> None:
        return None

    async def close(self) -> None:
        return None


def norm_mac(mac: str | bytes | None) -> str | None:
    """`aa:bb:cc:dd:ee:ff` from the forms sources use (dashes, dots, upper case, 6 bytes).

    None for an address no machine has: `00:00:00:00:00:00`, which loopback and other
    virtual interfaces report (two devices would otherwise look like one), and the
    broadcast address."""
    if mac is None:
        return None
    if isinstance(mac, bytes):
        text = ":".join(f"{b:02x}" for b in mac) if len(mac) == 6 else None
    else:
        found = _MAC.search(mac.lower())
        if found is None:
            return None
        digits = "".join(c for c in found.group(0) if c not in ":-.")
        text = ":".join(digits[i : i + 2] for i in range(0, 12, 2))
    return None if text in (None, "00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff") else text
