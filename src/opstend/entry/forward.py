"""Layer 4: TCP and UDP ports the entry's host forwards to a target as they are.

A publication with protocol `tcp` or `udp` gets no certificate and no sign-in: the entry's
host takes connections on a public port and forwards them (DNAT) to the target's address
and port, through OpsTend's VPN where the target is at another site. The target sees the
entry's host as the sender (masquerade), so that its answers go back the same way.

Everything here is pure: `ruleset` turns the forwards of one host into nftables text for
the table OpsTend owns there alone, `problem` checks a new public port. The root side
(`hostside.apply_forwards`, `opstend entry-forward-apply`) loads the table atomically with
`nft -f` and reads back what the kernel holds.
"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from opstend.i18n import tr

TABLE = "opstend_entry_l4"
COMMENT = "opstend-l4"
FEATURE = "entry-l4"  # a node of this version forwards TCP and UDP for the entry
# ... and says which of them the local network cannot reach (`hostside.bridged`).
LOOK_FEATURE = "entry-l4-look"
# Ports of the entry's host that are never forwarded: SSH, the entry's own HTTP and HTTPS,
# OpsTend's web app and cluster port, and WireGuard.
RESERVED = frozenset({22, 80, 443, 8443, 51820})


def _target(value: str) -> str:
    ip = ipaddress.IPv4Address(value)
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        raise ValueError("a target outside this host is expected")
    if ip == ipaddress.IPv4Address("255.255.255.255"):
        raise ValueError("a target outside this host is expected")
    return str(ip)


class Forward(BaseModel):
    """One public port of the entry's host, forwarded to one address and port."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    protocol: Literal["tcp", "udp"]
    public_port: int = Field(ge=1, le=65535)
    target: str
    port: int = Field(ge=1, le=65535)
    # IPv4 ranges that may open it; empty: everyone.
    sources: tuple[str, ...] = Field(default=(), max_length=32)

    _target = field_validator("target")(staticmethod(_target))

    @field_validator("sources")
    @classmethod
    def _sources(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted({str(ipaddress.IPv4Network(v, strict=False)) for v in value}))

    def key(self) -> tuple[str, int]:
        return (self.protocol, self.public_port)

    def applied(self) -> dict[str, object]:
        """What the table says about it when read back."""
        return {
            "protocol": self.protocol,
            "public_port": self.public_port,
            "target": self.target,
            "port": self.port,
        }


class Forwards(BaseModel):
    """What `opstend entry-forward-apply` gets on stdin: every forward of this host."""

    model_config = ConfigDict(extra="forbid")

    forwards: list[Forward] = Field(default_factory=list, max_length=256)
    # Say what is known about these, and change nothing.
    look: bool = False

    @model_validator(mode="after")
    def _one_target_per_port(self) -> Forwards:
        keys = [f.key() for f in self.forwards]
        if len(set(keys)) != len(keys):
            raise ValueError("a public port is forwarded to one target only")
        return self


def given(forwards: list[Forward], look: bool = False) -> str:
    """What the command is sent. An earlier version reads it strictly and does not know
    `look`: it is named only where it is meant."""
    return Forwards(forwards=forwards, look=look).model_dump_json(
        exclude=None if look else {"look"}
    )


def ruleset(forwards: list[Forward]) -> str:
    """The complete table for these forwards, replacing what was there in one step. No
    forwards: the table goes."""
    head = f"table inet {TABLE} {{\n}}\n"
    if not forwards:
        return head + f"delete table inet {TABLE}\n"
    ordered = sorted(forwards, key=Forward.key)
    dnat, through, masquerade = [], [], []
    for f in ordered:
        sources = f"ip saddr {{ {', '.join(f.sources)} }} " if f.sources else ""
        match = f"meta l4proto {f.protocol} th dport"
        dnat.append(
            f"fib daddr type local {sources}{match} {f.public_port} "
            f'dnat ip to {f.target}:{f.port} comment "{COMMENT} {f.protocol} {f.public_port} '
            f'{f.target} {f.port}"'
        )
        through.append(f"ct status dnat ip daddr {f.target} {match} {f.port} accept")
        masquerade.append(f"ct status dnat ip daddr {f.target} {match} {f.port} masquerade")

    def chain(name: str, kind: str, lines: list[str]) -> str:
        body = "".join(f"    {line}\n" for line in lines)
        return f"  chain {name} {{\n    {kind}\n{body}  }}\n"

    return (
        head
        + f"flush table inet {TABLE}\n"
        + f"table inet {TABLE} {{\n"
        + chain("prerouting", "type nat hook prerouting priority dstnat; policy accept;", dnat)
        + chain("forward", "type filter hook forward priority filter; policy accept;", through)
        + chain(
            "postrouting", "type nat hook postrouting priority srcnat; policy accept;", masquerade
        )
        + "}\n"
    )


def read_back(listed: str) -> list[dict[str, object]]:
    """The forwards the kernel holds, from `nft -j list table inet opstend_entry_l4`."""
    if not listed.strip():
        return []
    out = []
    for item in json.loads(listed).get("nftables", []):
        rule = item.get("rule") if isinstance(item, dict) else None
        if not isinstance(rule, dict) or rule.get("chain") != "prerouting":
            continue
        words = str(rule.get("comment") or "").split()
        if len(words) != 5 or words[0] != COMMENT:
            continue
        _, protocol, public_port, target, port = words
        out.append(
            {
                "protocol": protocol,
                "public_port": int(public_port),
                "target": target,
                "port": int(port),
            }
        )
    return sorted(out, key=lambda f: (str(f["protocol"]), int(str(f["public_port"]))))


Port = tuple[str, int]  # protocol, public port


def problem(
    new: Forward | Port, taken: Iterable[Forward | Port], reserved: set[int] | frozenset[int]
) -> str | None:
    """Why the entry's host cannot forward this public port, or None."""
    protocol, public_port = new if isinstance(new, tuple) else new.key()
    if public_port in reserved:
        return tr(
            "Port {port} of the entry's host is taken by the entry, OpsTend or its VPN. "
            "Choose another public port.",
            port=public_port,
        )
    if any((t if isinstance(t, tuple) else t.key()) == (protocol, public_port) for t in taken):
        return tr(
            "{protocol} port {port} of the entry is forwarded for another public entry "
            "already. Choose another public port.",
            protocol=protocol.upper(),
            port=public_port,
        )
    return None
