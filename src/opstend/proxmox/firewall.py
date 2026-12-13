"""The Proxmox VE firewall, read and turned into OpsTend's firewall rules. Read only.

Proxmox keeps rules on three levels: the datacenter (`/cluster/firewall`), each node
and each guest. Security groups, aliases and IP sets are defined for the datacenter. A
rule applies only if the rule, its level and the datacenter firewall are all on: with the
datacenter firewall off (the default), no rule of any level is applied, so every rule is
shown as off. A missing `enable` means off for the datacenter and the guests, and on for
a node (as `pve-firewall` does it); missing policies are DROP in and ACCEPT out.

A part that cannot be read (the account may not, or a guest's node does not answer) is
named in `gaps`; the rest is still read. Only the datacenter options are needed: without
them nothing is known.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import httpx

from opstend.adapters.proxmox import Proxmox, ProxmoxError, guest_id
from opstend.core.models import FirewallRule, RuleAction

SOURCE = "proxmox-firewall"
Kind = Literal["cluster", "node", "guest"]
_SKIPPED = (ProxmoxError, httpx.HTTPStatusError)


@dataclass
class Scope:
    """One level with its own rules: the datacenter (`name` ""), a node (its name) or a
    guest (its id in OpsTend)."""

    kind: Kind
    name: str
    enabled: bool
    policy_in: str
    policy_out: str
    rules: list[dict[str, Any]]


@dataclass
class FirewallView:
    cluster: str
    scopes: list[Scope]
    groups: dict[str, list[dict[str, Any]]]
    aliases: dict[str, str]
    ipsets: dict[str, list[str]]
    gaps: list[str]


def scope(kind: Kind, name: str, options: dict[str, Any], rules: list[Any] | None = None) -> Scope:
    default = 1 if kind == "node" else 0
    return Scope(
        kind=kind,
        name=name,
        enabled=_on(options.get("enable", default)),
        policy_in=str(options.get("policy_in") or "DROP"),
        policy_out=str(options.get("policy_out") or "ACCEPT"),
        rules=[dict(r) for r in rules or [] if isinstance(r, dict)],
    )


def _on(value: Any) -> bool:
    try:
        return int(value) == 1
    except (TypeError, ValueError):
        return False


def _list(value: Any) -> list[dict[str, Any]]:
    return [dict(v) for v in value or [] if isinstance(v, dict)]


async def read(pve: Proxmox) -> FirewallView:
    """Everything the firewall of this cluster holds. Raises only when the datacenter
    options cannot be read."""
    gaps: list[str] = []

    async def part(gap: str, path: str) -> Any:
        try:
            return await pve.get(path)
        except _SKIPPED:
            gaps.append(gap)
            return None

    options = await pve.get("/cluster/firewall/options")
    cluster_rules = await part("rules", "/cluster/firewall/rules")
    scopes = [scope("cluster", "", dict(options or {}), cluster_rules)]

    groups: dict[str, list[dict[str, Any]]] = {}
    for g in _list(await part("groups", "/cluster/firewall/groups")):
        name = str(g.get("group") or "")
        found = await part(f"group {name}", f"/cluster/firewall/groups/{name}") if name else None
        if found is not None:
            groups[name] = _list(found)
    aliases = {
        str(a["name"]): str(a.get("cidr") or "")
        for a in _list(await part("aliases", "/cluster/firewall/aliases"))
        if a.get("name")
    }
    ipsets: dict[str, list[str]] = {}
    for s in _list(await part("ipsets", "/cluster/firewall/ipset")):
        name = str(s.get("name") or "")
        found = await part(f"ipset {name}", f"/cluster/firewall/ipset/{name}") if name else None
        if found is not None:
            ipsets[name] = [str(e.get("cidr")) for e in _list(found) if e.get("cidr")]

    resources = _list(await part("resources", "/cluster/resources"))
    online = {
        str(r["node"]) for r in resources if r.get("type") == "node" and r.get("status") == "online"
    }
    for node in sorted({str(r["node"]) for r in resources if r.get("type") == "node"}):
        found = await _level(pve, f"/nodes/{node}/firewall", online, node)
        if found is None:
            gaps.append(f"node {node}")
        else:
            scopes.append(scope("node", node, *found))
    guests = [r for r in resources if r.get("type") in ("qemu", "lxc") and not r.get("template")]
    for r in sorted(guests, key=lambda r: int(r.get("vmid") or 0)):
        gid = guest_id(pve.cluster, r["vmid"])
        path = f"/nodes/{r.get('node')}/{r['type']}/{r['vmid']}/firewall"
        found = await _level(pve, path, online, str(r.get("node")))
        if found is None:
            gaps.append(f"guest {gid}")
        else:
            scopes.append(scope("guest", gid, *found))
    return FirewallView(pve.cluster, scopes, groups, aliases, ipsets, gaps)


async def _level(
    pve: Proxmox, path: str, online: set[str], node: str
) -> tuple[dict[str, Any], list[Any]] | None:
    """The options and rules of a node or guest; None when they cannot be read (its node
    is offline, or the account may not)."""
    if node not in online:
        return None
    try:
        options = await pve.get(f"{path}/options")
        rules = await pve.get(f"{path}/rules")
    except _SKIPPED:
        return None
    return dict(options or {}), list(rules or [])


def target_of(view: FirewallView, s: Scope) -> str:
    """What the rules of a level protect, as OpsTend names it."""
    if s.kind == "cluster":
        return f"pve:{view.cluster}"
    if s.kind == "node":
        return f"pve:{view.cluster}:node:{s.name}"
    return s.name


def _pos(rule: dict[str, Any]) -> int:
    try:
        return int(rule.get("pos", 0))
    except (TypeError, ValueError):
        return 0


def rules(view: FirewallView, source_id: str) -> tuple[list[FirewallRule], list[str]]:
    """OpsTend's rules, in the order Proxmox applies them: the datacenter's, then each
    node's, then each guest's; a security group's rules where the group is used. Also
    the groups that are used but not known (gaps)."""
    out: list[FirewallRule] = []
    gaps: list[str] = []
    cluster_on = bool(view.scopes) and view.scopes[0].kind == "cluster" and view.scopes[0].enabled
    for s in view.scopes:
        prefix = f"{source_id}:{s.kind}:{s.name}"
        target = target_of(view, s)
        for rule in sorted(s.rules, key=_pos):
            pos = _pos(rule)
            on = cluster_on and s.enabled and _on(rule.get("enable"))
            if rule.get("type") != "group":
                out.append(_rule(rule, f"{prefix}:{pos}", str(pos), target, len(out), on))
                continue
            group = str(rule.get("action") or "")
            members = view.groups.get(group)
            if members is None:
                if f"group {group}" not in view.gaps and f"group {group}" not in gaps:
                    gaps.append(f"group {group}")
                continue
            for member in sorted(members, key=_pos):
                at = f"{pos}:{_pos(member)}"
                enabled = on and _on(member.get("enable"))
                out.append(_rule(member, f"{prefix}:{at}", at, target, len(out), enabled))
    return out, gaps


def _rule(
    rule: dict[str, Any], rid: str, pos: str, target: str, order: int, enabled: bool
) -> FirewallRule:
    proto = str(rule.get("macro") or rule.get("proto") or "")
    dport = str(rule.get("dport") or "")
    # The level's own side is never "any": these rules protect the node or guest, they
    # do not decide traffic between networks (network.graph.firewall_decision).
    if rule.get("type") == "out":
        src, dst = str(rule.get("source") or target), str(rule.get("dest") or "any")
    else:
        src, dst = str(rule.get("source") or "any"), str(rule.get("dest") or target)
    action = str(rule.get("action") or "").upper()
    return FirewallRule(
        id=rid,
        name=str(rule.get("comment") or f"{proto or 'any'} {dport}".strip()),
        action=RuleAction.ALLOW if action == "ACCEPT" else RuleAction.DROP,
        src=src,
        dst=dst,
        protocol=proto or "any",
        ports=dport or None,
        enabled=enabled,
        order=order,
        source=SOURCE,
        source_id=pos,
    )
