"""What people are told about votes: what happens when a node fails, and what joining a
second node or removing a controller changes (see cluster.quorum)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from opstend.cluster import placement, quorum
from opstend.core.models import Node, NodeState
from opstend.i18n import tr


def outcomes(
    votes: quorum.Votes, names: dict[str, str], members: Iterable[str]
) -> list[dict[str, str]]:
    """For each node: what happens when it fails while all others run."""
    out = []
    for node in members:
        name = names.get(node, node)
        others = [v for v in votes.voters if v != node]
        listed = ", ".join(names.get(v, v) for v in others)
        if node not in votes.voters:
            text = tr("If {name} fails, the cluster keeps working: it does not vote.", name=name)
        elif not others:
            text = tr("If {name} fails, the cluster stops until it is back.", name=name)
        elif votes.decides(others) and len(others) == 1:
            text = tr("If {name} fails, {others} keeps working.", name=name, others=listed)
        elif votes.decides(others):
            text = tr("If {name} fails, {others} keep working.", name=name, others=listed)
        else:
            text = tr(
                "If {name} fails, the cluster stops until it is back, or until you confirm that {others} may continue without it.",
                name=name,
                others=listed,
            )
        out.append({"node": node, "text": str(text)})
    return out


def _deciding(store: Any) -> list[Node]:
    nodes = [Node.model_validate(d) for d in store.list("node")]
    return [n for n in nodes if NodeState(n.state) != NodeState.LEFT and placement.may_vote(n)]


def joining(store: Any, voters: list[str]) -> list[str]:
    """Joining a second node that may decide: the newer one gets half a vote."""
    members = _deciding(store)
    if len(members) != 1 or voters != [members[0].id]:
        return []
    if quorum.FEATURE not in members[0].features:
        return []
    return [
        tr(
            "The new node becomes the second controller, with half a vote. If it fails, {name} keeps working. If {name} fails, the cluster stops until it is back, or until you confirm that the new node may continue without it.",
            name=members[0].name,
        )
    ]


def removing(store: Any, node_id: str, votes: quorum.Votes) -> tuple[list[str], list[str]]:
    """(blockers, warnings) about the votes when `node_id` is removed: every step on the
    way must find enough healthy voters, and afterwards people learn who decides."""
    if node_id not in votes.voters:
        return [], []
    docs = {d["id"]: d for d in store.list("node")}
    names = {k: str(d.get("name") or k) for k, d in docs.items()}
    healthy = {k for k, d in docs.items() if d.get("state") == NodeState.HEALTHY}
    rest = [v for v in votes.voters if v != node_id]
    now, path = votes, []
    for _ in range(4):
        step = quorum.next_step(
            now, rest, may_add=(), keep_last="", newest=quorum.newest_by_arrival(store),
            weighted=quorum.understood_by(store),
        )  # fmt: skip
        if step is None:
            break
        path.append(step)
        now = step
    if not rest or any(not step.decides(healthy & set(step.voters)) for step in path):
        return [tr("Without it too few voting nodes would be healthy to decide anything.")], []
    stops = [
        o["text"]
        for o in outcomes(now, names, now.voters)
        if not now.decides([v for v in now.voters if v != o["node"]])
    ]
    if not stops:
        return [], []
    return [], [tr("After {name} is removed:", name=names.get(node_id, node_id)), *stops]
