"""Turning the Proxmox firewall on without locking anybody out.

With the datacenter firewall on, a host drops everything it was not told to accept
(`policy_in` DROP): the web interface on port 8006, SSH, and OpsTend's own ports on a host
that runs OpsTend with them. So before the first enabling, the preview must prove that
everything OpsTend and the person need stays reachable. This module does the proof, and
nothing else; it writes nothing.

`Needs` names what has to stay open (addresses and ports). `prove` walks the rules in the
order Proxmox applies them - a node's own rules, then the datacenter's, then the policy -
for every flow and says which ones would be dropped. It is careful in both directions:
a rule it cannot read (an unknown macro, an alias it does not know) never counts as
allowing, and counts as possibly dropping when it drops. `management_change` is the
smallest change that makes the proof hold: an IP set `opstend-management` with the
addresses and rules at the top of the datacenter's rules.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from opstend.i18n import tr
from opstend.proxmox.firewall import Level
from opstend.proxmox.firewall_services import Service, open_ones, rules_for
from opstend.proxmox.firewall_write import Change

IPSET = "opstend-management"
COMMENT = "OpsTend: management access"
# What Proxmox itself leaves open for the `management` IP set (when there is one).
BUILTIN_SET = "management"
BUILTIN_PORTS = ((22, 22), (8006, 8006), (3128, 3128), (5900, 5999))
CLUSTER_TCP = (60000, 60050)  # live migration
CLUSTER_UDP = (5404, 5412)  # corosync
SERVICES = {"ssh": 22, "http": 80, "https": 443, "domain": 53, "ntp": 123, "smtp": 25}
MACROS = {"SSH": ("tcp", 22, 22), "HTTP": ("tcp", 80, 80), "HTTPS": ("tcp", 443, 443)}

Range = tuple[int, int]


class Needs(BaseModel):
    """Who must keep reaching a Proxmox host, and on which ports."""

    model_config = ConfigDict(extra="forbid")

    people: list[str] = Field(default_factory=list, max_length=100)  # addresses or networks
    # Why a network of `people` is there (`firewall_reach`): shown in the preview.
    why: dict[str, str] = Field(default_factory=dict, max_length=100)
    # Public addresses somebody came from: not kept open unless a person names them.
    left_out: list[str] = Field(default_factory=list, max_length=100)
    # OpsTend's nodes that did not say who signed in on them: said in the preview.
    unheard: list[str] = Field(default_factory=list, max_length=200)
    # Of `people`: what a person named in this job. Not of them: what the job takes out.
    named: list[str] = Field(default_factory=list, max_length=100)
    removed: list[str] = Field(default_factory=list, max_length=100)
    # Where the person works from now, also when that is a public address.
    asking: list[str] = Field(default_factory=list, max_length=10)
    nodes: list[str] = Field(default_factory=list, max_length=200)  # OpsTend's nodes
    members: list[str] = Field(default_factory=list, max_length=64)  # Proxmox cluster nodes
    web_ports: list[int] = Field(default_factory=list, max_length=10)  # OpsTend's web app here
    cluster_port: int | None = None  # OpsTend's cluster port
    vpn_port: int | None = None  # WireGuard (UDP), open to everyone: peers come from anywhere
    # What the hosts serve besides OpsTend (`firewall_services`), from where it is reachable.
    services: list[Service] = Field(default_factory=list, max_length=400)

    def sources(self) -> list[str]:
        return sorted({*self.people, *self.nodes, *self.members}, key=_sort)

    def tcp(self) -> list[Range]:
        found: list[Range] = [(22, 22), (8006, 8006), (3128, 3128), (5900, 5999)]
        found += [(p, p) for p in self.web_ports]
        if self.cluster_port:
            found.append((self.cluster_port, self.cluster_port))
        if len(self.members) > 1:
            found.append(CLUSTER_TCP)
        return sorted(set(found))

    def udp(self) -> list[Range]:
        return [CLUSTER_UDP] if len(self.members) > 1 else []

    def other_services(self, found: list[Service]) -> list[Service]:
        """`found` without what the rules for OpsTend and the person open already."""
        udp = [*self.udp(), *([(self.vpn_port, self.vpn_port)] if self.vpn_port else [])]
        spans = {"tcp": self.tcp(), "udp": udp}
        return [s for s in found if not any(a <= s.port <= b for a, b in spans[s.proto])]


def _sort(address: str) -> tuple[int, str]:
    return (0 if ":" not in address else 1, address)


def _net(value: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network | None:
    try:
        return ipaddress.ip_network(value.strip(), strict=False)
    except ValueError:
        return None


def ports_text(ranges: list[Range]) -> str:
    return ",".join(str(a) if a == b else f"{a}:{b}" for a, b in ranges)


# -- reading rules -----------------------------------------------------------------------


def _spans(spec: str) -> list[Range] | None:
    """The port ranges a `dport` names; None when it names something unknown."""
    out: list[Range] = []
    for part in spec.split(","):
        part = part.strip()
        if part.isdigit():
            out.append((int(part), int(part)))
        elif ":" in part and all(p.isdigit() for p in part.split(":", 1)):
            low, high = part.split(":", 1)
            out.append((int(low), int(high)))
        elif part in SERVICES:
            out.append((SERVICES[part], SERVICES[part]))
        else:
            return None
    return out


def _covers(spans: list[Range], low: int, high: int) -> bool:
    return any(a <= low and high <= b for a, b in spans)


def _overlaps(spans: list[Range], low: int, high: int) -> bool:
    return any(a <= high and low <= b for a, b in spans)


@dataclass
class Flow:
    source: str
    proto: str
    low: int
    high: int


@dataclass
class World:
    """What the rules refer to: the datacenter's aliases and IP sets and groups."""

    aliases: dict[str, str] = field(default_factory=dict)
    ipsets: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    groups: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


YES, NO, MAYBE = "yes", "no", "maybe"


def _side(spec: str, source: str, world: World, depth: int = 0) -> str:
    """Whether the address(es) `source` are all named by a rule's source `spec`."""
    if not spec:
        return YES
    flow = _net(source)
    if flow is None or depth > 4:
        return MAYBE
    verdict = NO
    for item in (p.strip() for p in spec.split(",") if p.strip()):
        found = NO
        if item.startswith("!"):
            found = MAYBE
        elif item.startswith("+"):
            members = world.ipsets.get(item.removeprefix("+").removeprefix("dc/"))
            if members is None:
                found = MAYBE
            else:
                inside = _any(
                    _side(m["cidr"], source, world, depth + 1) for m in members if not m["nomatch"]
                )
                # An entry marked "nomatch" takes addresses out of the set: where one may
                # cover the address, it is uncertain.
                out = _any(
                    _side(m["cidr"], source, world, depth + 1) for m in members if m["nomatch"]
                )
                found = MAYBE if inside != NO and out != NO else inside
        elif "-" in item and _net(item) is None:
            low_text, _, high_text = item.partition("-")
            try:
                low, high = ipaddress.ip_address(low_text), ipaddress.ip_address(high_text)
            except ValueError:
                found = MAYBE
            else:
                a, b = int(low), int(high)
                x, y = int(flow.network_address), int(flow.broadcast_address)
                same = low.version == flow.version
                found = (
                    NO
                    if not same
                    else YES
                    if a <= x and y <= b
                    else MAYBE
                    if a <= y and x <= b
                    else NO
                )
        elif (net := _net(item)) is not None:
            if net.version != flow.version:
                found = NO
            else:
                a, b = int(net.network_address), int(net.broadcast_address)
                x, y = int(flow.network_address), int(flow.broadcast_address)
                found = YES if a <= x and y <= b else MAYBE if a <= y and x <= b else NO
        else:
            cidr = world.aliases.get(item.removeprefix("dc/"))
            found = MAYBE if cidr is None else _side(cidr, source, world, depth + 1)
        if found == YES:
            return YES
        if found == MAYBE:
            verdict = MAYBE
    return verdict


def _any(verdicts: Any) -> str:
    seen = set(verdicts)
    return YES if YES in seen else MAYBE if MAYBE in seen else NO


def _match(rule: dict[str, Any], flow: Flow, world: World) -> str:
    """Whether an inbound rule applies to the flow: yes, no, or maybe (it cannot be
    told)."""
    verdict = _side(str(rule.get("source") or ""), flow.source, world)
    if verdict == NO:
        return NO
    proto, low, high = str(rule.get("proto") or "").lower(), flow.low, flow.high
    spans: list[Range] | None = None
    if macro := str(rule.get("macro") or ""):
        if macro not in MACROS:
            return MAYBE
        proto, a, b = MACROS[macro]
        spans = [(a, b)]
    if proto and proto != flow.proto:
        return NO
    if spec := str(rule.get("dport") or ""):
        spans = _spans(spec)
        if spans is None:
            return MAYBE
    if str(rule.get("sport") or "") or rule.get("iface") or str(rule.get("dest") or ""):
        # Narrowed by something that is not part of the flow: it may apply.
        verdict = MAYBE
    if spans is not None:
        if _covers(spans, low, high):
            return verdict
        return MAYBE if _overlaps(spans, low, high) else NO
    return verdict


def _expand(rules: list[dict[str, Any]], world: World) -> list[dict[str, Any]]:
    """The inbound rules that are on, in order, with security groups opened up."""
    out: list[dict[str, Any]] = []
    for rule in rules:
        if not rule.get("enable", 1):
            continue
        if rule.get("type") == "group":
            for member in world.groups.get(str(rule.get("action")), []):
                if member.get("enable", 1) and member.get("type") == "in":
                    out.append(member)
        elif rule.get("type") == "in":
            out.append(rule)
    return out


@dataclass
class Blocked:
    node: str
    source: str
    proto: str
    ports: str
    reason: str


def decide(flow: Flow, ordered: list[dict[str, Any]], policy: str, world: World) -> str | None:
    """None when the flow is accepted, else why it is not."""
    management = world.ipsets.get(BUILTIN_SET)
    if (
        management is not None
        and flow.proto == "tcp"
        and any(a <= flow.low and flow.high <= b for a, b in BUILTIN_PORTS)
        and _side(f"+{BUILTIN_SET}", flow.source, world) == YES
    ):
        return None
    for rule in ordered:
        found = _match(rule, flow, world)
        if found == NO:
            continue
        action = str(rule.get("action"))
        if action == "ACCEPT":
            if found == YES:
                return None
            continue  # an accept that may not apply is no proof
        if found == YES:
            return tr("a rule drops it ({rule})", rule=_short(rule))
        return tr("a rule may drop it ({rule})", rule=_short(rule))
    return None if policy == "ACCEPT" else tr("the policy drops what no rule accepts")


def _short(rule: dict[str, Any]) -> str:
    return " ".join(
        str(rule[k]) for k in ("action", "source", "proto", "dport", "comment") if rule.get(k)
    )


def prove(
    needs: Needs,
    nodes: dict[str, list[dict[str, Any]]],
    datacenter: Level,
    *,
    only: set[str] | None = None,
) -> list[Blocked]:
    """What would be dropped once the firewall is on: for each node (`nodes`: its rules),
    every source of `needs` on every port it needs. `only`: the nodes to check. A node's
    own rules come first, then the datacenter's, then `policy_in`."""
    world = World(
        {k: v["cidr"] for k, v in datacenter.aliases.items()},
        datacenter.ipsets,
        datacenter.groups,
    )
    policy = datacenter.options.get("policy_in", "DROP")
    blocked: list[Blocked] = []
    flows: list[Flow] = []
    for source in needs.sources():
        flows += [Flow(source, "tcp", a, b) for a, b in needs.tcp()]
        flows += [Flow(source, "udp", a, b) for a, b in needs.udp()]
    if needs.vpn_port:
        flows.append(Flow("0.0.0.0/0", "udp", needs.vpn_port, needs.vpn_port))
    for svc in open_ones(needs.services):
        flows += [Flow(n, svc.proto, svc.port, svc.port) for n in svc.networks or ["0.0.0.0/0"]]
    for node, own in sorted(nodes.items()):
        if only is not None and node not in only:
            continue
        ordered = _expand(own, world) + _expand(datacenter.rules, world)
        for flow in flows:
            if (why := decide(flow, ordered, policy, world)) is not None:
                ports = f"{flow.low}" if flow.low == flow.high else f"{flow.low}:{flow.high}"
                blocked.append(Blocked(node, flow.source, flow.proto, ports, why))
    return blocked


def management_change(needs: Needs, current: Level) -> Change:
    """The datacenter change that opens what `needs` names: the IP set with every address
    (those already in it stay) and rules at the top. A rule that is there already is not
    added again (`firewall_write.target_of`)."""
    have = [("!" if m["nomatch"] else "") + m["cidr"] for m in current.ipsets.get(IPSET, [])]
    members = have + [s for s in needs.sources() if s not in have]
    rules: list[dict[str, Any]] = [
        {
            "type": "in", "action": "ACCEPT", "proto": "tcp", "source": f"+{IPSET}",
            "dport": ports_text(needs.tcp()), "comment": COMMENT, "first": True,
        }
    ]  # fmt: skip
    if needs.udp():
        rules.append({
            "type": "in", "action": "ACCEPT", "proto": "udp", "source": f"+{IPSET}",
            "dport": ports_text(needs.udp()), "comment": COMMENT, "first": True,
        })  # fmt: skip
    if needs.vpn_port:
        rules.append({
            "type": "in", "action": "ACCEPT", "proto": "udp", "dport": str(needs.vpn_port),
            "comment": "OpsTend: VPN", "first": True,
        })  # fmt: skip
    rules += rules_for(open_ones(needs.services))
    return Change(scope="cluster", ipsets={IPSET: members}, add_rules=rules)


def blocked_text(blocked: list[Blocked]) -> str:
    """The first few things that would be cut off, in a sentence."""
    shown = [f"{b.source} {b.proto} {b.ports} on {b.node}: {b.reason}" for b in blocked[:5]]
    more = len(blocked) - len(shown)
    return "; ".join(shown) + (f"; +{more}" if more > 0 else "")
