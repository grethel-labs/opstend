"""Place OpsTend roles on the available nodes.

Not every node runs everything. The planner picks voters for the control
state, spreads replicas across sites and zones, reserves resources, keeps
existing assignments where they still fit (to avoid churn) and explains every
decision so the UI can show why a role runs where it does.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field

from opstend.cluster import quorum
from opstend.core.models import Node, NodeState, Trust, trust_of


@dataclass(frozen=True)
class RoleSpec:
    name: str
    replicas: int | str  # a number, "voters" or "per-site"
    cpu: float = 0.1
    memory_mb: int = 128
    needs_label: str | None = None  # e.g. "gpu" or "storage"
    prefer_label: str | None = None
    spread: bool = True  # no two replicas on one node
    description: str = ""


ROLES: tuple[RoleSpec, ...] = (
    RoleSpec("controller", "voters", 0.2, 256, description="Replicated control state (Raft voter)"),
    RoleSpec("web", 2, 0.2, 256, description="Web app and API"),
    RoleSpec(
        "collector",
        "per-site",
        0.2,
        192,
        description="Reads Proxmox, Linux and network-source inventory of one site",
    ),
    RoleSpec("discovery", "per-site", 0.05, 64, description="Finds new nodes and devices"),
    RoleSpec("scanner", 1, 1.0, 1024, description="Security scans and threat feeds"),
    RoleSpec(
        "backup", 1, 0.5, 512, prefer_label="storage", description="Backup runs and restore tests"
    ),
    RoleSpec(
        "zorec",
        1,
        2.0,
        6144,
        prefer_label="gpu",
        description="Zorec assistant with optional local model",
    ),
)


def inputs(
    nodes: list[Node], leader: str = "", lent: set[str] | None = None, away: set[str] | None = None
) -> str:
    """A fingerprint of everything a plan depends on. A plan is made again when this
    differs, whoever noticed the change first.
    """
    facts = [
        [n.id, str(n.state), n.site, sorted(n.labels.items()), n.capacity.cpu_cores,
         n.capacity.memory_mb, n.capacity.gpu]
        + ([True] if quorum.FEATURE in n.features else [])
        for n in sorted(nodes, key=lambda n: n.id)
    ]  # fmt: skip
    votes = [sorted(lent or ()), sorted(away or ())]
    return hashlib.sha256(json.dumps([leader, facts, *votes]).encode()).hexdigest()


def may_vote(node: Node) -> bool:
    """Whether the planner may give this node the cluster's control state. A managed
    node never gets it; a node at another site only if a person said it is trusted.
    """
    return (
        node.labels.get("voter", "yes") != "no"
        and node.labels.get("lost") != "yes"  # given up in a recovery and not back yet
        and trust_of(node.labels) == Trust.MEMBER
    )


def voter_count(nodes: int, half_votes: bool = False) -> int:
    """1, 3 or 5 voters; more only slow down commits. Two nodes both vote when they can
    count half votes: the newer one has half a vote (see cluster.quorum), so the older
    one decides alone, and the newer one holds what it needs to carry on once a person
    confirms that the older one is gone.
    """
    if nodes >= 5:
        return 5
    if nodes >= 3:
        return 3
    if nodes == 2 and half_votes:
        return 2
    return 1


@dataclass
class Placement:
    assignments: dict[str, list[str]] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)
    unplaced: dict[str, str] = field(default_factory=dict)
    moves: list[tuple[str, str | None, str]] = field(default_factory=list)
    # Controllers that lent their vote for a while (see `cluster.lent_votes`) keep their
    # place; these nodes vote for them meanwhile where that is possible.
    stand_ins: list[str] = field(default_factory=list)

    def roles_on(self, node_id: str) -> list[str]:
        return sorted(r for r, ns in self.assignments.items() if node_id in ns)

    def as_dict(self) -> dict[str, object]:
        return {
            "assignments": self.assignments,
            "reasons": self.reasons,
            "unplaced": self.unplaced,
            "moves": [{"role": r, "from": a, "to": b} for r, a, b in self.moves],
            "stand_ins": self.stand_ins,
        }


class Planner:
    def __init__(self, roles: tuple[RoleSpec, ...] = ROLES, headroom: float = 0.8) -> None:
        self.roles = roles
        self.headroom = headroom

    def plan(
        self,
        nodes: list[Node],
        current: dict[str, list[str]] | None = None,
        leader: str = "",
        lent: set[str] | None = None,
        away: set[str] | None = None,
    ) -> Placement:
        """`leader` keeps its vote as long as it may have one: handing the lead over is
        never a matter of which machine has a little more room just now.

        `lent`: controllers that lent their vote while their machine is updated. They
        keep their place, before anyone else, so that they get the vote back afterwards.
        `away`: those of them without their vote right now; for each, another node that
        may vote stands in where one is there (`Placement.stand_ins`).
        """
        current = current or {}
        lent, away = set(lent or ()), set(away or ())
        eligible = [
            n for n in nodes if NodeState(n.state) in (NodeState.HEALTHY, NodeState.JOINING)
        ]
        eligible.sort(key=lambda n: n.id)
        free_cpu = {
            n.id: n.capacity.cpu_cores * self.headroom
            - (n.usage.cpu_pct or 0) / 100 * n.capacity.cpu_cores
            for n in eligible
        }
        free_mem = {
            n.id: n.capacity.memory_mb * self.headroom - (n.usage.memory_mb or 0) for n in eligible
        }
        by_id = {n.id: n for n in eligible}
        out = Placement()

        def fits(node: Node, role: RoleSpec) -> bool:
            if role.needs_label and role.needs_label not in node.labels:
                return False
            return free_cpu[node.id] >= role.cpu and free_mem[node.id] >= role.memory_mb

        def big_enough(node: Node, role: RoleSpec) -> bool:
            """Whether the machine could hold the role at all, whatever it does now."""
            return node.capacity.cpu_cores >= role.cpu and node.capacity.memory_mb >= role.memory_mb

        def take(node: Node, role: RoleSpec) -> None:
            free_cpu[node.id] -= role.cpu
            free_mem[node.id] -= role.memory_mb

        def score(node: Node, role: RoleSpec, chosen: list[str]) -> tuple[float, ...]:
            sites = {by_id[c].site for c in chosen}
            zones = {by_id[c].labels.get("zone") for c in chosen}
            return (
                0 if role.replicas == "voters" and node.id == leader else 1,
                0 if node.id in current.get(role.name, []) else 1,  # stickiness
                1 if node.site in sites else 0,  # spread across sites
                1 if node.labels.get("zone") in zones and node.labels.get("zone") else 0,
                0 if role.prefer_label and role.prefer_label in node.labels else 1,
                -free_mem[node.id],
                -free_cpu[node.id],
            )

        def pick(
            role: RoleSpec,
            count: int,
            pool: list[Node],
            can: Callable[[Node, RoleSpec], bool] = fits,
        ) -> list[str]:
            chosen: list[str] = []
            for _ in range(count):
                candidates = [
                    n for n in pool if can(n, role) and (not role.spread or n.id not in chosen)
                ]
                if not candidates:
                    break
                best = min(candidates, key=lambda n: score(n, role, chosen))
                chosen.append(best.id)
                take(best, role)
            return chosen

        # Roles with special needs choose first, then the largest ones.
        ordered = sorted(
            self.roles, key=lambda r: (not (r.needs_label or r.prefer_label), -r.memory_mb)
        )
        for role in ordered:
            if role.replicas == "voters":
                # The count follows all members, not only the healthy ones: shrinking
                # the voter set during a failure would lower fault tolerance exactly
                # when it is needed. A failed voter is replaced only by a healthy node.
                members = [n for n in nodes if NodeState(n.state) != NodeState.LEFT and may_vote(n)]
                want = voter_count(len(members), all(quorum.FEATURE in n.features for n in members))
                pool = [n for n in eligible if may_vote(n)]
                # A vote is small, and a plan is not made again when load drops: a busy
                # moment must not leave the cluster without failover. Among equals the
                # machines with more room still come first.
                member_ids = {n.id for n in members}
                # A controller that lent its vote keeps its place, also while its machine
                # reboots: it gets the vote back afterwards.
                seats = [n for n in sorted(lent) if n in member_ids][:want]
                rest = [n for n in pool if n.id not in seats]
                chosen = seats + pick(role, want - len(seats), rest, big_enough)
                for kept in current.get(role.name, []):
                    if len(chosen) >= want:
                        break
                    if kept in member_ids and kept not in chosen:
                        chosen.append(kept)
                without = [n for n in chosen if n in away]
                if without:
                    others = [n for n in pool if n.id not in chosen and n.id not in away]
                    out.stand_ins = pick(role, len(without), others, big_enough)
                why = f"{want} voters for {len(members)} nodes, spread across sites"
            elif role.replicas == "per-site":
                chosen = []
                for site in sorted({n.site for n in eligible}):
                    chosen += pick(role, 1, [n for n in eligible if n.site == site])
                why = "one per site, close to the systems it reads"
            else:
                want = min(int(role.replicas), len(eligible))
                chosen = pick(role, want, eligible)
                why = (
                    f"{want} replica(s); prefers nodes labeled {role.prefer_label}"
                    if role.prefer_label
                    else f"{want} replica(s) on the least loaded nodes"
                )
            out.assignments[role.name] = chosen
            out.reasons[role.name] = why
            if not chosen:
                out.unplaced[role.name] = "no healthy node has enough free CPU and memory"
            before = set(current.get(role.name, []))
            for gone in sorted(before - set(chosen)):
                out.moves.append((role.name, gone, next(iter(set(chosen) - before), "")))
            for new in sorted(set(chosen) - before):
                if not any(m[0] == role.name and m[2] == new for m in out.moves):
                    out.moves.append((role.name, None, new))
        out.assignments = {r.name: out.assignments[r.name] for r in self.roles}
        return out
