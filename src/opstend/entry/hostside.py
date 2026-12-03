"""The part of the public entry that runs as root on a host: firewall rules.

Two things an entry needs from the host firewall, and both are narrow:

* **Reach.** The entry's container network is closed off like every application's: it
  cannot reach this host or private networks. A publication whose application runs on
  another host needs exactly one way out: one address and one TCP port.
* **Guard.** A port an application offers to the public is published on its host so
  that the entry can reach it. While the entry serves it, only the entry's addresses
  may open that port; the local network may not.

The agent allows exactly `opstend entry-apply` with this state as JSON on stdin. Every
value is validated here; the state is kept in `/etc/opstend/entry.json` and becomes part
of the table `opstend isolate` builds (see `workloads.isolation`), also at boot.
"""

from __future__ import annotations

import ipaddress
import os
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

STATE = Path("/etc/opstend/entry.json")
NETWORK = re.compile(r"opstend-wl-[a-z0-9][a-z0-9-]{0,40}")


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
    sources: tuple[str, ...] = Field(default=(), max_length=16)

    _address = field_validator("address")(staticmethod(_ipv4))

    @field_validator("sources")
    @classmethod
    def _sources(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted({_ipv4(v) for v in value}))


class HostRules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reach: list[Reach] = Field(default_factory=list, max_length=256)
    guards: list[Guard] = Field(default_factory=list, max_length=256)

    def empty(self) -> bool:
        return not self.reach and not self.guards


def reach_lines(rules: HostRules, interfaces: dict[str, str]) -> list[str]:
    """Rules for the forward chain, before private networks are dropped. A network that
    is not on this host (the entry moved away) gets none.
    """
    out = []
    for r in sorted(set(rules.reach), key=lambda r: (r.network, r.address, r.port)):
        interface = interfaces.get(r.network)
        if interface:
            out.append(f'iifname "{interface}" ip daddr {r.address} tcp dport {r.port} accept')
    return out


def guard_lines(rules: HostRules) -> list[str]:
    """Rules for a chain that sees packets as they arrive, before any port forwarding:
    the published address and port are still what the sender used.
    """
    out = []
    for g in sorted(set(rules.guards), key=lambda g: (g.address, g.port)):
        # New connections only: answers to connections this host opened itself pass.
        port = f"ip daddr {g.address} tcp dport {g.port} ct state new"
        if g.sources:
            out.append(f"{port} ip saddr != {{ {', '.join(g.sources)} }} drop")
        else:
            out.append(f"{port} drop")
    return out


def stored(path: Path = STATE) -> HostRules:
    """What was applied last. A file that cannot be read is an error, not "no rules":
    without its guards, ports would be open to the local network.
    """
    try:
        text = path.read_text()
    except FileNotFoundError:
        return HostRules()
    return HostRules.model_validate_json(text)


def apply(rules: HostRules, path: Path = STATE) -> str:
    """As root: keep the state, then rebuild the workload firewall with it."""
    if os.geteuid() != 0:
        raise PermissionError("must run as root")
    from opstend.workloads import isolation

    previous = path.read_text() if path.exists() else None
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text(rules.model_dump_json())
    part.chmod(0o600)
    part.replace(path)
    try:
        done = isolation.apply()
    except Exception:
        # The rules that were loaded before stay; the file says the same again.
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(previous)
        raise
    return (
        f"{len(rules.reach)} way(s) out for the entry, {len(rules.guards)} guarded port(s); {done}"
    )
