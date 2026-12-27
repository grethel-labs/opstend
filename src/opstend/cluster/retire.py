"""Remove a machine from the fleet, so that it cannot come back with what it holds.

From the moment it is removed, its certificate is refused by every node. What it
kept is no longer part of the fleet: applications on it are marked as failed,
backups on it are forgotten. What it could read stays read: it held a copy of the
cluster's data and the key to its stored secrets. If a machine was stolen or broken
into, change the passwords and keys OpsTend stored for you.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from opstend import i18n
from opstend.cluster import addresses, quorum, views, vote_notes
from opstend.cluster.peers import REVOKED, now, revocations
from opstend.core.models import NodeState
from opstend.core.store import Store
from opstend.i18n import tr, trn
from opstend.vpn.manager import DOC as VPN_DOC

Write = Callable[[dict[str, Any]], Awaitable[Any]]
GONE = ("removed", "expired", "draft")


def _node(store: Store, node_id: str) -> dict[str, Any]:
    doc = store.get("node", node_id)
    if doc is None:
        raise RuntimeError(tr("This node is not part of the cluster."))
    return dict(doc)


def _apps(store: Store, node: dict[str, Any], leaving: str = "") -> list[dict[str, Any]]:
    """The applications on the node, without `leaving`: that one is being removed."""
    return [
        w
        for w in store.list("workload")
        if node.get("host_id")
        and w.get("host_id") == node["host_id"]
        and w["state"] not in GONE
        and w["id"] != leaving
    ]


def plan(
    store: Store,
    node_id: str,
    voters: list[str],
    leader: str | None,
    weak: str | None = None,
    leaving: str = "",
) -> dict[str, list[str]]:
    """What stands in the way of removing a node, what removing it will do, and what to
    know about the votes afterwards."""
    node = _node(store, node_id)
    name = node["name"]
    down = node["state"] == NodeState.DOWN
    nodes = {d["id"]: d for d in store.list("node")}
    blockers: list[str] = []
    effects: list[str] = [tr("{name} can no longer connect to the cluster.", name=name)]
    if len(nodes) < 2:
        blockers.append(tr("It is the only node."))
    votes = quorum.Votes.of(voters, weak)
    others = [v for v in votes.voters if v != node_id]
    if node_id == leader and others and not votes.decides(others):
        # Nobody takes over by themselves: with two nodes, the older one decides alone.
        blockers.append(
            tr(
                "{name} leads the cluster, and the others cannot decide without it. If it is gone for good, stop OpsTend on {others} and run sudo opstend recovery quorum there; then remove it.",
                name=name,
                others=", ".join(str(nodes.get(v, {}).get("name") or v) for v in others),
            )
        )
    elif node_id == leader:
        blockers.append(
            tr(
                "{name} leads the cluster right now. Stop OpsTend on it; another node takes over within a minute. Then remove it.",
                name=name,
            )
        )
    stopping, warnings = vote_notes.removing(store, node_id, votes)
    blockers += stopping
    vpn = store.get("vpn", VPN_DOC)
    if vpn and vpn.get("hub_node") == node_id:
        blockers.append(tr("It runs the VPN service. Move the VPN to another node first."))
    apps = _apps(store, node, leaving)
    if apps and not down:
        blockers.append(
            tr(
                "Applications still run on it. Move or remove them first: {names}",
                names=", ".join(w["name"] for w in apps),
            )
        )
    elif apps:
        effects.append(
            tr(
                "These applications on it are marked as failed: {names}. Restore their backups on another host.",
                names=", ".join(w["name"] for w in apps),
            )
        )
    kept = [b for b in store.list("backup") if b.get("node_id") == node_id]
    if kept:
        effects.append(
            trn(
                "{count} backup kept on it is lost to the fleet.",
                "{count} backups kept on it are lost to the fleet.",
                count=len(kept),
            )
        )
    if vpn and any(p.get("node_id") == node_id for p in vpn.get("peers", [])):
        effects.append(tr("Its VPN access is removed."))
    if not down:
        effects.append(
            tr(
                "OpsTend keeps running on it, cut off. Uninstall it or reinstall the machine before you use it elsewhere."
            )
        )
    if views.lives_from_views(node, voters):
        effects.append(
            tr(
                "It kept no copy of the cluster's data. If it was stolen or broken into, change the passwords of the applications that ran on it."
            )
        )
    else:
        effects.append(
            tr(
                "It had a copy of the cluster's data and the key to its secrets. If it was stolen or broken into, replace the data key (Settings, OpsTend backup) and change the passwords and keys stored in OpsTend."
            )
        )
    return {"blockers": blockers, "effects": effects, "warnings": warnings}


async def revoke(store: Store, write: Write, node_id: str, at: datetime | None = None) -> None:
    value = {**revocations(store), node_id: (at or now()).isoformat()}
    await write({"op": "meta", "key": REVOKED, "value": json.dumps(value, sort_keys=True)})


async def forget(store: Store, write: Write, node_id: str, leaving: str = "") -> dict[str, Any]:
    """Take a removed node, and what lived only on it, out of the fleet."""
    node = _node(store, node_id)
    host_id = node.get("host_id")
    failed = []
    for doc in _apps(store, node, leaving):
        message = tr(
            "Its machine {name} was removed. Restore it from a backup on another host.",
            name=node["name"],
        )
        data = {**doc, "state": "failed", "message": str(message)}
        data["i18n"] = {**(doc.get("i18n") or {}), **i18n.capture({"message": message})}
        await write({"op": "put", "kind": "workload", "id": doc["id"], "data": data})
        failed.append(doc["id"])
    lost = 0
    for backup in store.list("backup"):
        if backup.get("node_id") == node_id:
            await write({"op": "delete", "kind": "backup", "id": backup["id"]})
            lost += 1
    if host_id and not any(
        n["id"] != node_id and n.get("host_id") == host_id for n in store.list("node")
    ):
        for kind in ("guest", "service", "bridge"):
            for doc in store.list(kind):
                if doc.get("host_id") == host_id:
                    key = doc.get("id") or f"{doc.get('host_id')}/{doc.get('name')}"
                    await write({"op": "delete", "kind": kind, "id": key})
        for kind in ("update", "finding"):
            for doc in store.list(kind):
                if doc.get("target") == host_id:
                    await write({"op": "delete", "kind": kind, "id": doc["id"]})
        await write({"op": "delete", "kind": "host", "id": host_id})
    peers = json.loads(store.meta("peers") or "{}")
    if peers.pop(node_id, None) is not None:
        await write({"op": "meta", "key": "peers", "value": json.dumps(peers)})
    for key, value in addresses.forgotten(store, node_id).items():
        await write({"op": "meta", "key": key, "value": value})
    await write({"op": "delete", "kind": "node", "id": node_id})
    return {"failed_applications": failed, "lost_backups": lost}
