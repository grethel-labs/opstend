"""The Proxmox VE firewall, read and turned into OpsTend's firewall rules. Read only.

Proxmox keeps rules on three levels: the datacenter (`/cluster/firewall`), each node
and each guest. Security groups, aliases and IP sets are defined for the datacenter. A
rule applies only if the rule, its level and the datacenter firewall are all on: with the
datacenter firewall off (the default), no rule of any level is applied, so every rule is
shown as off. A missing `enable` means off for the datacenter and the guests, and on for
a node (as `pve-firewall` does it); missing policies are DROP in and ACCEPT out.

The datacenter's rules protect the nodes, not the guests: `pve-firewall` puts each node's
own rules first and the datacenter's after them ("add host rules first, so that cluster
wide rules can be overwritten"), and only on a node whose firewall is on. A guest's rules
apply only through a network card with `firewall=1` (its configuration). Rules of the
type `forward` decide traffic routed through a node, which OpsTend does not model here:
they are named as a gap, not read as inbound rules.

A part that cannot be read (the account may not, or a guest's node does not answer) is
named in `gaps`; the rest is still read. Only the datacenter options are needed: without
them nothing is known.
"""

from __future__ import annotations

from dataclasses import dataclass, field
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
    # A guest: whether at least one of its network cards uses the firewall.
    nic: bool = True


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


def nic_firewall(config: dict[str, Any]) -> bool:
    """Whether a guest configuration has a network card with `firewall=1`."""
    for key, value in config.items():
        if key.startswith("net") and key[3:].isdigit():
            options = dict(p.split("=", 1) for p in str(value).split(",") if "=" in p)
            if _on(options.get("firewall")):
                return True
    return False


def _list(value: Any) -> list[dict[str, Any]]:
    return [dict(v) for v in value or [] if isinstance(v, dict)]


async def read(pve: Proxmox, resources: list[dict[str, Any]] | None = None) -> FirewallView:
    """Everything the firewall of this cluster holds. Raises only when the datacenter
    options cannot be read. `resources`: `/cluster/resources` as the caller read it, so
    that the guests checked are the guests it knows."""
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

    if resources is None:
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
        base = f"/nodes/{r.get('node')}/{r['type']}/{r['vmid']}"
        found = await _level(pve, f"{base}/firewall", online, str(r.get("node")))
        config = await _config(pve, base) if found is not None else None
        if found is None or config is None:
            gaps.append(f"guest {gid}")
        else:
            guest = scope("guest", gid, *found)
            guest.nic = nic_firewall(config)
            scopes.append(guest)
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


async def _config(pve: Proxmox, base: str) -> dict[str, Any] | None:
    try:
        found = await pve.get(f"{base}/config")
    except _SKIPPED:
        return None
    return dict(found) if isinstance(found, dict) else None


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
    """OpsTend's rules, in the order Proxmox applies them: for each node its own rules,
    then the datacenter's (on that node); then each guest's. A security group's rules
    stand where the group is used. Also what could not be shown (gaps): groups that are
    used but not known, and rules of the type `forward`."""
    out: list[FirewallRule] = []
    gaps: list[str] = []
    cluster = view.scopes[0] if view.scopes and view.scopes[0].kind == "cluster" else None
    cluster_on = cluster is not None and cluster.enabled

    def emit(s: Scope, prefix: str, target: str, level_on: bool) -> None:
        for rule in sorted(s.rules, key=_pos):
            pos = _pos(rule)
            on = level_on and _on(rule.get("enable"))
            if rule.get("type") == "forward":
                if (gap := f"forward rules {target}") not in gaps:
                    gaps.append(gap)
                continue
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

    nodes = [s for s in view.scopes if s.kind == "node"]
    for node in nodes:
        target = target_of(view, node)
        emit(node, f"{source_id}:node:{node.name}", target, cluster_on and node.enabled)
        if cluster is not None:
            emit(cluster, f"{source_id}:cluster:{node.name}", target, cluster_on and node.enabled)
    if cluster is not None and not nodes:
        # No node could be read: the datacenter's rules, for the cluster as a whole.
        emit(cluster, f"{source_id}:cluster:", target_of(view, cluster), cluster_on)
    for guest in (s for s in view.scopes if s.kind == "guest"):
        on = cluster_on and guest.enabled and guest.nic
        emit(guest, f"{source_id}:guest:{guest.name}", target_of(view, guest), on)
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


# -- reading one level for writing (`firewall_write`) -----------------------------------
#
# The writing code compares what a person wants with what Proxmox holds. What Proxmox
# holds is read here, next to the code that reads it for the network model, so that both
# understand the answers the same way.

# What a rule may say. `pos`, `digest`, `ipversion` and `ipv6` are Proxmox's own notes.
RULE_KEYS = (
    "type", "action", "enable", "source", "dest", "proto", "dport", "sport", "macro",
    "iface", "log", "comment", "icmp-type",
)  # fmt: skip
RULE_TYPES = ("in", "out", "group", "forward")


@dataclass(frozen=True)
class Place:
    """One level of the firewall: the datacenter, a node or a guest."""

    kind: Kind
    node: str = ""
    vmid: int = 0
    guest_type: str = ""  # "qemu" or "lxc"

    @property
    def base(self) -> str:
        if self.kind == "cluster":
            return "/cluster/firewall"
        if self.kind == "node":
            return f"/nodes/{self.node}/firewall"
        return f"/nodes/{self.node}/{self.guest_type}/{self.vmid}/firewall"

    @property
    def has_sets(self) -> bool:
        """Aliases and IP sets exist for the datacenter and for guests, not for nodes."""
        return self.kind != "node"


@dataclass
class Level:
    """What one level holds, normalised: options as text, rules in order."""

    options: dict[str, str]
    rules: list[dict[str, Any]]
    aliases: dict[str, dict[str, str]] = field(default_factory=dict)
    ipsets: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    groups: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


def text(value: Any) -> str:
    """A value the way it is compared and sent: 1/True as "1", 0/False as "0"."""
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value).strip()


def normal_options(options: dict[str, Any]) -> dict[str, str]:
    return {str(k): text(v) for k, v in options.items() if k != "digest" and v is not None}


def normal_rule(rule: dict[str, Any]) -> dict[str, Any]:
    """A rule reduced to what it says, so that a rule read and a rule asked for compare
    equal: no notes of Proxmox, no empty values, `enable` always there (default on), no
    `log` when it is `nolog`."""
    out: dict[str, Any] = {}
    for key in RULE_KEYS:
        value = rule.get(key)
        if value is None or value == "":
            continue
        out[key] = text(value) if key != "enable" else (1 if _on(value) else 0)
    out.setdefault("enable", 1 if _on(rule.get("enable", 1)) else 0)
    if out.get("log") == "nolog":
        del out["log"]
    if "type" in out:
        out["type"] = out["type"].lower()
    return out


def place_of(resources: list[dict[str, Any]], name: str, cluster: str) -> Place | None:
    """The place of a guest (its id in OpsTend) or of a node (its name), from
    `/cluster/resources`; None when it is not there."""
    for r in resources:
        if r.get("type") in ("qemu", "lxc") and guest_id(cluster, r.get("vmid", 0)) == name:
            return Place("guest", str(r["node"]), int(r["vmid"]), str(r["type"]))
        if r.get("type") == "node" and name in (
            r.get("node"),
            f"pve:{cluster}:node:{r.get('node')}",
        ):
            return Place("node", str(r["node"]))
    return None


async def read_level(pve: Proxmox, place: Place) -> Level:
    """Everything one level holds. Raises when the options or rules cannot be read: a
    change is never planned on a guess."""
    base = place.base
    options = normal_options(dict(await pve.get(f"{base}/options") or {}))
    rules = [normal_rule(r) for r in sorted(_list(await pve.get(f"{base}/rules")), key=_pos)]
    level = Level(options, rules)
    if not place.has_sets:
        return level
    for a in _list(await pve.get(f"{base}/aliases")):
        if a.get("name"):
            level.aliases[str(a["name"])] = {
                "cidr": str(a.get("cidr") or ""),
                "comment": str(a.get("comment") or ""),
            }
    for s in _list(await pve.get(f"{base}/ipset")):
        name = str(s.get("name") or "")
        if name:
            members = _list(await pve.get(f"{base}/ipset/{name}"))
            level.ipsets[name] = [
                {
                    "cidr": str(m.get("cidr")),
                    "nomatch": _on(m.get("nomatch")),
                    "comment": str(m.get("comment") or ""),
                }
                for m in members
                if m.get("cidr")
            ]
    if place.kind == "cluster":
        for g in _list(await pve.get(f"{base}/groups")):
            name = str(g.get("group") or "")
            if name:
                found = _list(await pve.get(f"{base}/groups/{name}"))
                level.groups[name] = [normal_rule(r) for r in sorted(found, key=_pos)]
    return level
