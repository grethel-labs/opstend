"""Which voting nodes do not reach a node: any of them may lead, and a leader manages a
node only where it gets to its cluster port. Each is asked about a node of the fleet, at
the address the fleet knows it by, and says yes or no and nothing about the connection."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import httpx

from opstend.workloads import guest_door

if TYPE_CHECKING:
    from opstend.runtime import Runtime

FEATURE = "node-reaches"  # in a node's feature list: it tries a node for the leader
PATH = "/cluster/node-reaches"


def _peers(rt: Runtime) -> dict[str, str]:
    return dict(json.loads(rt.store.meta("peers") or "{}"))


async def answers(rt: Runtime, node_id: str) -> bool | None:
    """On the node that is asked. None: it knows no address for that node."""
    url = _peers(rt).get(node_id)
    return None if url is None else await guest_door._gets_through(rt, node_id, url)


async def _ask(rt: Runtime, voter: str, node_id: str) -> bool | None:
    """None: that voter cannot be asked (away, or of an earlier version)."""
    node = rt.store.get("node", voter) or {}
    url = _peers(rt).get(voter)
    if FEATURE not in (node.get("features") or []) or not url or rt.identity is None:
        return None
    try:
        async with httpx.AsyncClient(
            verify=rt.identity.client_context(voter), timeout=10
        ) as client:
            resp = await client.post(f"{url}{PATH}", json={"node": node_id})
        resp.raise_for_status()
        found = resp.json().get("is")
        return found if isinstance(found, bool) else None
    except (httpx.HTTPError, ValueError):
        return None


async def not_from(rt: Runtime, node_id: str) -> list[str]:
    """The other voting nodes that were seen not to reach `node_id`, by name."""
    voters = [v for v in rt.raft.voters if v not in (rt.config.node.id, node_id)]
    found = await asyncio.gather(*(_ask(rt, v, node_id) for v in voters))
    blind = [v for v, got in zip(voters, found, strict=True) if got is False]
    return [str((rt.store.get("node", v) or {}).get("name") or v) for v in blind]


async def only_through(rt: Runtime, node_id: str, server: str) -> bool:
    """Whether this node does not get to `node_id` while the server it runs on was seen to.
    False where either cannot be told: a machine that is off is not out of reach."""
    if server in ("", rt.config.node.id):
        return False
    url = _peers(rt).get(node_id)
    if url is None or await guest_door._gets_through(rt, node_id, url):
        return False
    return await _ask(rt, server, node_id) is True
