"""A Linux machine that routes between networks, as a network source.

Read: its interfaces with their addresses and VLANs (`ip`), the clients its DHCP server
(dnsmasq) leased addresses to, and the rules OpsTend set. Write, as jobs: block traffic
from one network to another, and allow it again.

OpsTend's rules live in a table of their own, `inet opstend_router`, so a firewall you
run yourself stays as it is. A change is a whole new state, validated and applied by
the root command `opstend router-apply` with `nft -f` in one step; the state is kept in
`/etc/opstend/router.json` and restored at boot (`opstend vpn-up`).
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator

from opstend.core.models import (
    Client,
    Device,
    DeviceKind,
    FirewallRule,
    Health,
    Network,
    Port,
    RuleAction,
)
from opstend.network.sources import Action, Read, SourceSnapshot, Unsupported

TABLE = "opstend_router"
STATE = Path("/etc/opstend/router.json")
LEASES = "/var/lib/misc/dnsmasq.leases"
IFNAME = re.compile(r"[A-Za-z0-9_.@-]{1,15}")
COMMENT = re.compile(r'comment "opstend:block:([A-Za-z0-9_.@-]{1,15}):([A-Za-z0-9_.@-]{1,15})"')
SOURCE = "linux-router"


class Block(BaseModel):
    source: str
    target: str

    @field_validator("source", "target")
    @classmethod
    def _name(cls, value: str) -> str:
        if not IFNAME.fullmatch(value):
            raise ValueError("an interface name is expected")
        return value


class State(BaseModel):
    blocks: list[Block] = Field(default_factory=list, max_length=128)


def nft_rules(state: State) -> str:
    """The whole table, replaced in one step: nothing in between is open or closed."""
    lines = [
        f"table inet {TABLE}",
        f"delete table inet {TABLE}",
        f"table inet {TABLE} {{",
        "  chain forward {",
        "    type filter hook forward priority -5; policy accept;",
        # A block stops connections that start in one network; answers to those that
        # start in the other still pass.
        "    ct state established,related accept",
    ]
    for b in sorted({(b.source, b.target) for b in state.blocks}):
        lines.append(
            f'    iifname "{b[0]}" oifname "{b[1]}" drop comment "opstend:block:{b[0]}:{b[1]}"'
        )
    lines += ["  }", "}"]
    return "\n".join(lines) + "\n"


def apply(state: State, path: Path = STATE, check: bool = True) -> str:
    """As root: keep the state, then apply it. A change names only interfaces that exist
    (a typo stops it); at boot, interfaces may come up after the rules, which match by
    name anyway.
    """
    if os.geteuid() != 0:
        raise PermissionError("must run as root")
    known = set(os.listdir("/sys/class/net"))
    for b in state.blocks if check else []:
        for name in (b.source, b.target):
            if name not in known:
                raise ValueError(f"no interface {name} on this machine")
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text(state.model_dump_json())
    part.chmod(0o600)
    part.replace(path)
    subprocess.run(
        ["nft", "-f", "-"],  # noqa: S607 - root's own search path
        input=nft_rules(state),
        check=True,
        capture_output=True,
        text=True,
    )
    from opstend.vpn import system

    # `opstend vpn-up` brings OpsTend's rules back at boot; a router without VPN or
    # containers needs it too.
    system._service(True)
    return f"{len(state.blocks)} block(s) between networks"


def restore(path: Path = STATE) -> str:
    """At boot: the rules as they were."""
    if not path.exists():
        return "no router rules"
    return apply(State.model_validate_json(path.read_text()), path, check=False)


# --- reading ----------------------------------------------------------------------------


def networks_of(
    host_id: str, links: list[dict[str, Any]], addrs: list[dict[str, Any]]
) -> list[Network]:
    """Every interface with an IPv4 network that is not a container or VPN network."""
    vlan = {
        link["ifname"]: (link.get("linkinfo") or {}).get("info_data", {}).get("id")
        for link in links
        if (link.get("linkinfo") or {}).get("info_kind") == "vlan"
    }
    out = []
    for a in addrs:
        name = a.get("ifname", "")
        if name == "lo" or name.startswith(("podman", "veth", "docker", "cni", "wg", "opstend")):
            continue
        for info in a.get("addr_info", []):
            if info.get("family") != "inet":
                continue
            iface = ipaddress.IPv4Interface(f"{info['local']}/{info['prefixlen']}")
            out.append(
                Network(
                    id=f"router:{host_id}:{name}",
                    name=name,
                    vlan=vlan.get(name),
                    subnet=str(iface.network),
                    gateway=str(iface.ip),
                    source=SOURCE,
                )
            )
    return out


def device_of(
    host_id: str, name: str, address: str, links: list[dict[str, Any]], site: str
) -> Device:
    ports = [
        Port(index=i + 1, name=link["ifname"], up="UP" in link.get("flags", []))
        for i, link in enumerate(
            sorted(
                (x for x in links if x.get("link_type") == "ether"
                 and not (x.get("linkinfo") or {}).get("info_kind")),
                key=lambda x: x["ifname"],
            )
        )
    ]  # fmt: skip
    mac = next((x.get("address", "") for x in links if x.get("link_type") == "ether"), "")
    return Device(
        id=f"router:{host_id}",
        name=name,
        kind=DeviceKind.GATEWAY,
        mac=mac,
        model="Linux router",
        address=address,
        health=Health.OK,
        ports=ports,
        site=site,
    )


def clients_of(leases: str, networks: list[Network]) -> list[Client]:
    """dnsmasq's lease file: `expiry mac ip name client-id` per line."""
    out = []
    for line in leases.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        _expiry, mac, ip, name = parts[:4]
        try:
            addr = ipaddress.IPv4Address(ip)
        except ValueError:
            continue
        net = next(
            (n for n in networks if n.subnet and addr in ipaddress.IPv4Network(n.subnet)), None
        )
        out.append(
            Client(
                mac=mac.lower(),
                name=None if name == "*" else name,
                ip=ip,
                network_id=net.id if net else None,
                vlan=net.vlan if net else None,
            )
        )
    return out


def blocks_in(table: str) -> list[Block]:
    return [Block(source=a, target=b) for a, b in COMMENT.findall(table)]


def rules_of(host_id: str, blocks: list[Block]) -> list[FirewallRule]:
    return [
        FirewallRule(
            id=f"router:{host_id}:{b.source}:{b.target}",
            name=f"{b.source} → {b.target}",
            action=RuleAction.DROP,
            src=f"router:{host_id}:{b.source}",
            dst=f"router:{host_id}:{b.target}",
            order=i,
            source=SOURCE,
        )
        for i, b in enumerate(blocks)
    ]


class LinuxRouter:
    """The network source for one Linux machine OpsTend manages. Blocking traffic between
    its networks runs as the jobs `router.block` and `router.unblock`."""

    type = SOURCE
    reads = frozenset({Read.DEVICES, Read.PORTS, Read.NETWORKS, Read.DHCP_LEASES, Read.FIREWALL})
    actions = frozenset({Action.FIREWALL_BLOCK})

    def __init__(
        self, host_id: str, name: str, address: str, runner: Any, site: str = "default"
    ) -> None:
        self.host_id, self.name, self.address, self.runner, self.site = (
            host_id, name, address, runner, site,
        )  # fmt: skip
        self.id = f"{SOURCE}:{host_id}"

    async def act(
        self, action: Action, target: dict[str, Any], params: dict[str, Any]
    ) -> dict[str, Any]:
        # Blocks go through the jobs router.block and router.unblock, which know the
        # interfaces; see LiveBackend.
        raise Unsupported(f"use router.block for {action}")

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

    async def _out(self, argv: list[str]) -> str:
        res = await self.runner.run(argv, check=False)
        return str(res.stdout) if res.code == 0 else ""

    async def _blocks(self) -> list[Block]:
        return blocks_in(await self._out(["nft", "list", "table", "inet", TABLE]))

    async def snapshot(self) -> SourceSnapshot:
        links = json.loads(await self._out(["ip", "-j", "-d", "link", "show"]) or "[]")
        addrs = json.loads(await self._out(["ip", "-j", "addr", "show"]) or "[]")
        networks = networks_of(self.host_id, links, addrs)
        leases = await self._out(["cat", LEASES])
        return SourceSnapshot(
            devices=[device_of(self.host_id, self.name, self.address, links, self.site)],
            networks=networks,
            clients=clients_of(leases, networks),
            firewall=rules_of(self.host_id, await self._blocks()),
        )

    async def set_blocks(self, blocks: list[Block]) -> str:
        from opstend.workloads.plan import OPSTEND

        state = State(blocks=blocks)
        res = await self.runner.run(
            [OPSTEND, "router-apply"],
            input_data=state.model_dump_json().encode(),
            check=False,
            timeout=60,
        )
        if res.code != 0:
            raise RuntimeError((res.stderr or res.stdout).strip()[-300:] or "router-apply failed")
        return str(res.stdout).strip()

    async def block(self, source: str, target: str) -> list[Block]:
        """Block `source` → `target`; returns the blocks before, for the way back."""
        before = await self._blocks()
        if not any(b.source == source and b.target == target for b in before):
            await self.set_blocks([*before, Block(source=source, target=target)])
        return before

    async def unblock(self, source: str, target: str) -> list[Block]:
        before = await self._blocks()
        await self.set_blocks(
            [b for b in before if not (b.source == source and b.target == target)]
        )
        return before
