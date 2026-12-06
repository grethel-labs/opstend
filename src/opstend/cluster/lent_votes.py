"""A controller lends its vote while its machine is updated with a way back.

Going back to a Proxmox snapshot turns the whole machine back, the OpsTend node on it
included: its copy of the cluster's log is then older than what it already confirmed.
A voter must never come back like that. A majority counted its confirmation, and if
it forgets entries, a later election could lose decisions the cluster already took.
So a controller gives up its vote before the snapshot is taken and gets it back once
the update proved good:

1. The update job writes a loan (`lend`). From then on the planner keeps the node's
   place among the controllers but leaves it without a vote. Where another node may
   vote, it stands in, so the cluster keeps as many voters as before. A cluster with
   a single controller hands the vote to the stand-in, and the lead with it.
2. The voter set changes one member at a time, as always (`Runtime._adjust_voters`).
   A leader that gives up its own vote steps down. Another controller takes over the
   lead and carries the update job on.
3. Only then is the snapshot taken. Going back to it brings a node that is not a voter
   in its own copy either, and the cluster does not count it. It catches up from the
   leader, like any node without a vote.
4. The job gives the vote back (`give_back`) once the update proved good, or when the
   job ends however it ended. The node becomes a voter again once it is healthy, and
   the stand-in gives up its vote.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from opstend.cluster import placement
from opstend.core.jobs import TERMINAL
from opstend.core.models import Node, NodeState

KIND = "lent_vote"  # node id -> the loan
LENT = "lent"
RETURNING = "returning"


def loans(store: Any) -> dict[str, dict[str, Any]]:
    return {doc["id"]: doc for doc in store.list(KIND)}


def lend(node_id: str, job_id: str, host_id: str, at: datetime | None = None) -> dict[str, Any]:
    return {
        "id": node_id,
        "job": job_id,
        "host": host_id,
        "state": LENT,
        "at": (at or datetime.now(UTC)).isoformat(),
    }


def _open_jobs(store: Any) -> set[str]:
    return {doc["id"] for doc in store.list("job") if doc.get("state") not in TERMINAL}


def _healthy(store: Any, node_id: str) -> bool:
    doc = store.get("node", node_id) or {}
    return doc.get("state") == NodeState.HEALTHY


def state(store: Any) -> tuple[set[str], set[str]]:
    """The controllers that lent their vote (they keep their place), and those of them
    that are without it right now: the loan is still needed (its job runs), or the node
    is not healthy yet to take its vote back."""
    jobs = _open_jobs(store)
    lent, away = set(), set()
    for node_id, loan in loans(store).items():
        if store.get("node", node_id) is None:
            continue  # the node was removed; `ended` lets the loan go
        lent.add(node_id)
        needed = loan.get("state") == LENT and loan.get("job") in jobs
        if needed or not _healthy(store, node_id):
            away.add(node_id)
    return lent, away


def voters(plan: placement.Placement, away: set[str]) -> list[str]:
    """Who should vote: the planned controllers, without those whose vote is lent, and
    their stand-ins."""
    planned = plan.assignments.get("controller", [])
    if not any(n in away for n in planned):
        return list(planned)
    return [n for n in planned if n not in away] + plan.stand_ins


def ended(store: Any, voters_now: list[str]) -> list[str]:
    """Loans that are over: the node votes again, or it is gone."""
    jobs = _open_jobs(store)
    done = []
    for node_id, loan in loans(store).items():
        needed = loan.get("state") == LENT and loan.get("job") in jobs
        if store.get("node", node_id) is None or (not needed and node_id in voters_now):
            done.append(node_id)
    return done


def why_not(store: Any, node_id: str) -> str:
    """Why this voter cannot lend its vote now, or "". It can when another voter remains,
    or when another node may take the vote over."""
    nodes = [Node.model_validate(doc) for doc in store.list("node")]
    me = next((n for n in nodes if n.id == node_id), None)
    if me is None or not me.voter:
        return ""
    others = [n for n in nodes if n.id != node_id and n.voter]
    if others:
        return ""
    stand_in = [
        n
        for n in nodes
        if n.id != node_id
        and n.host_id != me.host_id
        and NodeState(n.state) == NodeState.HEALTHY
        and placement.may_vote(n)
    ]
    return "" if stand_in else "only"
