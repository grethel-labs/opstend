"""What a publication points at, and the sign-in in front of it.

A publication leads to one **endpoint**: a port of an application OpsTend runs
(`workload`, as before), of a virtual machine or container of a hypervisor (`guest`), of a
host (`host`), or of a private address a node reaches (`address`). Publications stored
before endpoints existed name only their application (`workload_id`, `service`, `port`);
they are read as `kind: workload` unchanged (`endpoint_of`).
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from opstend.core.host_names import name_of
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.core.store import Store

GROUP = r"^[a-z0-9][a-z0-9._-]{0,63}$"
# Addresses a publication may lead to: private networks (RFC 1918) and shared address
# space (RFC 6598, used by carrier-grade NAT and overlay networks).
PRIVATE = tuple(ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
SHARED = ipaddress.IPv4Network("100.64.0.0/10")
# The networks container engines give their default bridge inside a machine: an address
# there is the machine's own bridge, not where others reach it.
BRIDGES = tuple(ipaddress.IPv4Network(n) for n in ("172.17.0.0/16", "10.88.0.0/16"))
GONE = ("removed", "expired", "draft")


# A path as a rule names it: plain segments, so that one spelling means one place.
PATH = r"/[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*"


def path_of(value: str) -> str:
    """A path as it is kept, without a slash at its end; ValueError for any other text."""
    import re

    path = value.strip().rstrip("/")
    if (
        len(path) > 200
        or not re.fullmatch(PATH, path)
        or any(s in (".", "..") for s in path.split("/"))
    ):
        raise ValueError(
            tr(
                "{path} is not a path: it starts with a slash and has letters, digits, dots, "
                "dashes and underscores, such as /admin.",
                path=value[:80],
            )
        )
    return path


class PathRule(BaseModel):
    """What a published name does with a path and everything below it: `blocked`,
    `sign_in` (people sign in first) or `open` (chosen knowingly)."""

    model_config = ConfigDict(extra="ignore")

    path: str
    mode: Literal["blocked", "sign_in", "open"] = "blocked"

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        return path_of(value)


class SignIn(BaseModel):
    """Whether people must sign in through the identity slot before the entry lets them
    through, and which groups may. Empty `groups`: anyone who can sign in."""

    model_config = ConfigDict(extra="ignore")

    mode: Literal["none", "required"] = "none"
    groups: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("groups")
    @classmethod
    def _groups(cls, value: list[str]) -> list[str]:
        import re

        for group in value:
            if not re.fullmatch(GROUP, group):
                raise ValueError(
                    "a group is written in lowercase letters, digits, dots, dashes and "
                    "underscores, such as family or ops-team"
                )
        return value


class Endpoint(BaseModel):
    """Where a publication leads. Only the fields of its kind count."""

    model_config = ConfigDict(extra="ignore")

    kind: Literal["workload", "guest", "host", "address"]
    port: int = Field(ge=1, le=65535)  # the port at the target
    workload: str | None = Field(default=None, max_length=100)  # kind=workload
    service: str | None = Field(default=None, max_length=60)  # kind=workload
    guest: str | None = Field(default=None, max_length=200)  # kind=guest, e.g. pve:<cluster>:<vmid>
    host: str | None = Field(default=None, max_length=200)  # kind=host, a host id
    address: str | None = None  # kind=address, a private IPv4 address
    via: str | None = Field(default=None, max_length=100)  # kind=address: node id; None: the hub

    @field_validator("address")
    @classmethod
    def _address(cls, value: str | None) -> str | None:
        return None if value is None else str(ipaddress.IPv4Address(value.strip()))

    @model_validator(mode="after")
    def _fields_of_its_kind(self) -> Endpoint:
        needed = {
            "workload": ("workload", "service"),
            "guest": ("guest",),
            "host": ("host",),
            "address": ("address",),
        }[self.kind]
        # An application's service may be unnamed in very old publications: only its
        # absence counts there.
        missing = [
            name
            for name in needed
            if getattr(self, name) is None or (name != "service" and not getattr(self, name))
        ]
        if missing:
            raise ValueError(f"an endpoint of kind {self.kind} needs {', '.join(missing)}")
        return self


def endpoint_of(doc: dict[str, Any]) -> Endpoint:
    """The endpoint of a stored publication; one stored before endpoints existed leads to
    its application."""
    if doc.get("endpoint"):
        return Endpoint.model_validate(doc["endpoint"])
    workload = doc.get("workload_id") or str(doc.get("service_id") or "").removeprefix("wl-")
    port = doc.get("port")
    if not port:
        tail = str(doc.get("target") or "").rpartition(":")[2]
        port = int(tail) if tail.isdigit() and 0 < int(tail) < 65536 else 80
    return Endpoint(
        kind="workload", workload=workload or "?", service=str(doc.get("service") or ""), port=port
    )


# --- where a target is ---------------------------------------------------------------------


@dataclass(frozen=True)
class Resolved:
    """Where the entry sends a publication's traffic."""

    address: str
    port: int
    node_host: str | None  # the host whose network the address is in (for VPN passages)
    name: str  # for people, e.g. "office-pc (VM 4242), port 8080"


@dataclass(frozen=True)
class Problem:
    """Why a publication cannot lead anywhere now; the text is shown as it is."""

    text: str


def private(address: str) -> bool:
    """Whether a publication may lead to this IPv4 address."""
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return False
    return any(ip in n for n in PRIVATE) or ip in SHARED


def guest_address(nics: list[dict[str, Any]], networks: list[str] | None = None) -> str | None:
    """The address others reach a guest at: one in a network the VPN knows first, then a
    private one, then shared address space, then a container bridge inside it, then any
    other. IPv6, loopback and link-local addresses are left out."""
    known = []
    for n in networks or []:
        try:
            known.append(ipaddress.IPv4Network(n, strict=False))
        except ValueError:
            continue
    found: list[tuple[int, int, str]] = []
    for nic in nics:
        for raw in nic.get("ips") or []:
            try:
                ip = ipaddress.ip_interface(str(raw)).ip
            except ValueError:
                continue
            if not isinstance(ip, ipaddress.IPv4Address):
                continue
            if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
                continue
            if any(ip in n for n in known):
                rank = 0
            elif any(ip in n for n in BRIDGES):
                rank = 3
            elif any(ip in n for n in PRIVATE):
                rank = 1
            elif ip in SHARED:
                rank = 2
            else:
                rank = 4
            found.append((rank, len(found), str(ip)))
    return min(found)[2] if found else None


def entry_addresses(store: Store) -> set[str]:
    """The addresses of the hosts the public entry runs on, also inside the VPN: a
    publication never leads back into the entry itself."""
    hosts = {
        str(w.get("host_id"))
        for w in store.list("workload")
        if w.get("adapter") == "caddy" and w.get("host_id") and w.get("state") not in GONE
    }
    out = {str((store.get("host", h) or {}).get("address") or "") for h in hosts}
    nodes = {str(n["id"]) for n in store.list("node") if n.get("host_id") in hosts}
    vpn = store.get("vpn", "site") or {}
    out |= {str(p.get("address")) for p in vpn.get("peers", []) if p.get("node_id") in nodes}
    out |= {
        str(n.get("address"))
        for n in store.list("node")
        if n.get("host_id") in hosts and n.get("address")
    }
    return out - {""}


def address_problem(store: Store, address: str) -> str | None:
    """Why a publication may not lead to this address, or None."""
    if not private(address):
        return str(
            tr(
                "{address} is not a private address. A publication leads into your networks "
                "only: 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 or 100.64.0.0/10.",
                address=address,
            )
        )
    if address in entry_addresses(store):
        return str(
            tr(
                "{address} is the public entry's own address; publish an application "
                "or a port behind it instead.",
                address=address,
            )
        )
    return None


def _hub_host(store: Store) -> str | None:
    vpn = store.get("vpn", "site") or {}
    node = store.get("node", str(vpn.get("hub_node") or "")) or {}
    return node.get("host_id")


def _gone(target: str) -> Problem:
    return Problem(
        str(
            tr(
                "The target of this publication is gone: {target}. Remove this public "
                "entry, or publish what took its place.",
                target=target,
            )
        )
    )


def resolve(store: Store, endpoint: Endpoint, protocol: str = "tcp") -> Resolved | Problem:
    """Where an endpoint is now, from what the cluster stores. A guest's address comes
    from its facts and follows it when it changes; a guest that is not running, or whose
    address is not known, leads nowhere (its old address may belong to another machine
    by now)."""
    port = endpoint.port
    if endpoint.kind == "workload":
        from opstend.workloads.models import Workload

        doc = store.get("workload", endpoint.workload or "")
        w = Workload.model_validate(doc) if doc else None
        host = store.get("host", (w.host_id if w else None) or "")
        offered = w is not None and any(
            s.name == endpoint.service and p.container == port and p.protocol == protocol
            for s in w.services
            for p in s.ports
        )
        if w is None or host is None or not offered or w.state in GONE:
            return Problem(str(tr("The application or its port no longer exists.")))
        return Resolved(
            address=w.bind(str(host.get("address") or "")),
            port=w.host_port(port, protocol),  # beside the entry, not always its own port
            node_host=w.host_id,
            name=str(tr("{name}, port {port}", name=w.name, port=port)),
        )
    if endpoint.kind == "guest":
        g = store.get("guest", endpoint.guest or "")
        if g is None:
            return _gone(str(endpoint.guest))
        label = (
            tr("{name} (VM {id})", name=g.get("name"), id=g.get("native_id"))
            if g.get("kind") == "vm"
            else tr("{name} (container {id})", name=g.get("name"), id=g.get("native_id"))
        )
        if g.get("state") in ("stopped", "paused"):
            return Problem(
                str(tr("{target} is not running, so it has no address now.", target=label))
            )
        vpn = store.get("vpn", "site") or {}
        address = guest_address(g.get("nics") or [], vpn.get("networks") or [])
        if address is None:
            return Problem(
                str(
                    tr(
                        "{target} has no address that OpsTend knows. Start it, or install "
                        "its guest agent so that its address can be seen.",
                        target=label,
                    )
                )
            )
        return Resolved(
            address=address,
            port=port,
            node_host=g.get("host_id"),
            name=str(tr("{name}, port {port}", name=label, port=port)),
        )
    if endpoint.kind == "host":
        h = store.get("host", endpoint.host or "")
        if h is None:
            return _gone(str(endpoint.host))
        name = name_of(store, str(endpoint.host))
        try:
            ip = ipaddress.IPv4Address(str(h.get("address") or ""))
        except ValueError:
            ip = None
        if ip is None or ip.is_loopback or ip.is_link_local or ip.is_unspecified:
            return Problem(
                str(tr("{target} has no IPv4 address the entry can reach.", target=name))
            )
        return Resolved(
            address=str(ip),
            port=port,
            node_host=str(h["id"]),
            name=str(tr("{name}, port {port}", name=name, port=port)),
        )
    address = str(endpoint.address)
    if problem := address_problem(store, address):
        return Problem(problem)
    if endpoint.via:
        node = store.get("node", endpoint.via)
        if node is None:
            return _gone(endpoint.via)
        node_host = node.get("host_id")
        name = tr(
            "{address}, port {port}, reached by {node}",
            address=address,
            port=port,
            node=node.get("name") or node["id"],
        )
    else:
        node_host = _hub_host(store)
        name = tr("{address}, port {port}", address=address, port=port)
    return Resolved(address=address, port=port, node_host=node_host, name=str(name))
