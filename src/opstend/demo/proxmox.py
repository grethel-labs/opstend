"""Proxmox clusters in the demo: the example cluster and joining the demo nodes."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from opstend.core.models import Guest
from opstend.i18n import tr, trn
from opstend.onboarding.tasks import Progress, inventory_summary


def overview(rt: Any) -> list[dict[str, Any]]:
    out = [
        {
            "id": "proxmox-home",
            "name": "home",
            "cluster": "home",
            "urls": ["https://10.20.10.11:8006"],
            "corosync": "home",
            "quorate": True,
            "votes": 3,
            "nodes": [
                {"name": n, "ip": f"10.20.10.{i}", "online": True}
                for i, n in ((11, "nuc-a"), (12, "nuc-b"), (14, "nuc-d"))
            ],
            "resources": [
                {
                    "sid": f"vm:{g['native_id']}",
                    "requested": "started",
                    "state": "started",
                    "node": g["host_id"].rsplit(":", 1)[-1],
                }
                for g in rt.store.list("guest")
                if "opstend.ha" in g.get("tags", [])
            ],
            "manager": "nuc-a (active)",
            "guests": sum(
                1 for g in rt.store.list("guest") if g["host_id"].startswith("pve:home:")
            ),
        }
    ]
    for doc in rt.store.list("integration"):
        joined = doc.get("members")
        out.append(
            {
                "id": doc["id"],
                "name": doc["name"],
                "cluster": doc["cluster"],
                "urls": doc["urls"],
                "corosync": doc.get("corosync"),
                "quorate": True if joined else None,
                "votes": len(joined) if joined else 0,
                "nodes": [{"name": n, "ip": None, "online": True} for n in joined or [doc["name"]]],
                "resources": [],
                "manager": None,
                "guests": 0,
            }
        )
    return out


def preflight(name: str, ids: list[str]) -> dict[str, Any]:
    from opstend.proxmox import cluster

    checks = [
        cluster.Check(
            bool(cluster.CLUSTER_NAME.fullmatch(name)),
            tr("Cluster name {name}: letters, digits and '-', at most 15 characters.", name=name),
        ),
        cluster.Check(True, tr("None of the nodes is in a cluster yet.")),
        cluster.Check(
            True, tr("Only the first node may have VMs or containers; joining nodes must be empty.")
        ),
        cluster.Check(
            len(ids) >= 3,
            tr("High availability needs 3 votes: use 3 nodes, or add a QDevice later for 2."),
            blocking=False,
        ),
    ]
    return {
        "ok": all(c.ok or not c.blocking for c in checks),
        "checks": [c.__dict__ for c in checks],
    }


def _later(rt: Any, text: str) -> Callable[[], Awaitable[str]]:
    async def run() -> str:
        await asyncio.sleep(rt.demo_delay * 2)
        return text

    return run


async def form_cluster(rt: Any, name: str, ids: list[str], progress: Progress) -> dict[str, Any]:
    docs = [rt.store.get("integration", i) or {"id": i, "name": i} for i in ids]

    async def wait(text: str) -> str:
        await asyncio.sleep(rt.demo_delay * 2)
        return text

    await progress.step(0, lambda: wait(trn("{n} check passed", "{n} checks passed", n=7, by="n")))
    await progress.step(1, lambda: wait(tr("{node} is quorate", node=docs[0]["name"])))
    for i, d in enumerate(docs[1:]):
        online = tr("{node} is online in the cluster", node=d["name"])
        await progress.step(2 + i, _later(rt, online))
    await progress.step(
        len(docs) + 1,
        lambda: wait(
            trn(
                "{n} node behind one connection: {summary}",
                "{n} nodes behind one connection: {summary}",
                n=len(docs),
                summary=inventory_summary(len(docs), 0),
                by="n",
            )
        ),
    )
    for d in docs:
        await rt.write({"op": "delete", "kind": "integration", "id": d["id"]})
    new_id = f"proxmox-{name}"
    await rt.write(
        {
            "op": "put",
            "kind": "integration",
            "id": new_id,
            "data": {
                "id": new_id,
                "type": "proxmox",
                "name": name,
                "cluster": name,
                "corosync": name,
                "urls": [u for d in docs for u in d.get("urls", [])],
                "members": [d["name"] for d in docs],
                "site": "Workshop",
            },
        }
    )
    return {"integration": new_id, "cluster": name}


def guest_ha(rt: Any, guest: Guest) -> dict[str, Any]:
    if not guest.host_id.startswith("pve:home:"):
        return {
            "available": False,
            "reason": tr("Only Proxmox VMs and containers can be made highly available."),
        }
    protected = "opstend.ha" in guest.tags
    shared = guest.kind == "vm"
    checks = [
        {
            "ok": shared,
            "text": tr("All disks are on shared storage.")
            if shared
            else tr(
                "These disks exist only on this node: {disks}. Move them to shared storage, or use ZFS with replication.",
                disks="rootfs (local-lvm)",
            ),
            "blocking": True,
        },
        {
            "ok": True,
            "text": trn(
                "The cluster has {n} vote (3 are needed).",
                "The cluster has {n} votes (3 are needed).",
                n=3,
                by="n",
            ),
            "blocking": True,
        },
    ]
    return {
        "available": True,
        "protected": protected,
        "state": "started" if protected else None,
        "ready": all(c["ok"] for c in checks),
        "checks": checks,
    }
