"""Join standalone Proxmox nodes into one cluster, and make guests highly available.

Forming a cluster uses root sessions (Proxmox only allows root@pam for it): the
first node creates the cluster, every other node joins it. Proxmox requires that
joining nodes have no guests yet, so those are checked first, along with versions
and clocks, before anything changes.

High availability needs three votes (three nodes, or two plus a QDevice) and guest
disks that another node can start: on shared storage, or replicated with ZFS.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Any

from opstend.i18n import tr
from opstend.onboarding.proxmox import Admin, Facts, ProxmoxAdminError

CLUSTER_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,14}$")
SHARED_TYPES = {"nfs", "cifs", "cephfs", "rbd", "iscsi", "iscsidirect", "pbs", "glusterfs"}
DISK_KEY = re.compile(r"^(scsi|virtio|sata|ide|efidisk|tpmstate|mp)\d+$|^rootfs$")


@dataclass
class Member:
    """A standalone node that is to become part of the cluster."""

    id: str  # integration id
    name: str
    address: str
    admin: Admin
    password: str
    facts: Facts | None = None
    guests: int = 0
    clock_offset: float = 0.0


@dataclass
class Check:
    ok: bool
    text: str
    blocking: bool = True


@dataclass
class Preflight:
    checks: list[Check] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c.ok or not c.blocking for c in self.checks)

    def add(self, ok: bool, text: str, blocking: bool = True) -> None:
        self.checks.append(Check(ok, text, blocking))


async def inspect(member: Member) -> None:
    await member.admin.login(member.password)
    member.facts = await member.admin.facts()
    resources = await member.admin.get("/cluster/resources", type="vm")
    member.guests = len(resources)
    node_time = await member.admin.get(f"/nodes/{member.facts.node}/time")
    member.clock_offset = node_time["time"] - time.time()


def preflight(founder: Member, others: list[Member], name: str) -> Preflight:
    out = Preflight()
    members = [founder, *others]
    out.add(
        bool(CLUSTER_NAME.fullmatch(name)),
        tr("Cluster name {name}: letters, digits and '-', at most 15 characters.", name=name),
    )
    standalone = [m for m in members if m.facts and not m.facts.cluster]
    out.add(len(standalone) == len(members), tr("None of the nodes is in a cluster yet."))
    majors = {m.facts.version.split(".")[0] for m in members if m.facts}
    out.add(
        len(majors) == 1,
        tr(
            "All nodes run the same major Proxmox VE version ({versions}).",
            versions=", ".join(sorted(m.facts.version for m in members if m.facts)),
        ),
    )
    names = [m.facts.node for m in members if m.facts]
    out.add(
        len(set(names)) == len(names),
        tr("Every node has its own host name ({names}).", names=", ".join(names)),
    )
    busy = [m for m in others if m.guests]
    out.add(
        not busy,
        tr("Only the first node may have VMs or containers; joining nodes must be empty.")
        if not busy
        else tr(
            "These joining nodes still have VMs or containers: {names}. Move or back them up first, or make one of them the first node.",
            names=", ".join(f"{m.name} ({m.guests})" for m in busy),
        ),
    )
    offsets = [m.clock_offset for m in members]
    out.add(
        max(offsets) - min(offsets) < 5,
        tr("The clocks agree (difference {s} s).", s=round(max(offsets) - min(offsets), 1)),
    )
    out.add(
        len(members) >= 3,
        tr("High availability needs 3 votes: use 3 nodes, or add a QDevice later for 2."),
        blocking=False,
    )
    return out


async def wait_for(check: Any, what: str, seconds: float = 240, poll: float = 3) -> None:
    deadline = time.monotonic() + seconds
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            if await check():
                return
        except ProxmoxAdminError as exc:
            last = exc
        await asyncio.sleep(poll)
    raise ProxmoxAdminError(
        f"{what} did not happen within {int(seconds)} s" + (f" ({last})" if last else "")
    )


async def quorum(admin: Admin) -> tuple[bool, dict[str, bool]]:
    status = await admin.get("/cluster/status")
    info = next((s for s in status if s.get("type") == "cluster"), None)
    nodes = {s["name"]: bool(s.get("online")) for s in status if s.get("type") == "node"}
    return bool(info and info.get("quorate")), nodes


async def create(founder: Member, name: str) -> str:
    """Create the cluster on the first node; returns the task id."""
    upid = await founder.admin.post("/cluster/config", clustername=name, link0=founder.address)
    await founder.admin.wait_task(upid)

    async def ready() -> bool:
        ok, nodes = await quorum(founder.admin)
        return ok and len(nodes) == 1

    await wait_for(ready, "the new cluster")
    return str(upid)


async def join_info(founder: Member) -> str:
    """The certificate fingerprint a joining node must see on the first node."""
    info = await founder.admin.get("/cluster/config/join")
    if founder.facts is None:
        raise ProxmoxAdminError("the first node was not checked")
    node = next((n for n in info["nodelist"] if n["name"] == founder.facts.node), None)
    if node is None:
        raise ProxmoxAdminError("the first node is missing from its own join information")
    return str(node["pve_fp"])


async def join(founder: Member, member: Member, fingerprint: str) -> None:
    await member.admin.post(
        "/cluster/config/join",
        hostname=founder.address,
        fingerprint=fingerprint,
        password=founder.password,
        link0=member.address,
    )
    # The joining node restarts its API; the founder's view is what counts.
    if member.facts is None:
        raise ProxmoxAdminError("the joining node was not checked")
    joined = member.facts.node

    async def online() -> bool:
        await founder.admin.login(founder.password)
        ok, nodes = await quorum(founder.admin)
        return ok and nodes.get(joined, False)

    await wait_for(online, f"{joined} joining", seconds=300)


# --- high availability ------------------------------------------------------------------


async def votes(client: Any) -> int:
    """Quorum votes of all nodes plus a QDevice."""
    nodes = await client.get("/cluster/config/nodes")
    total = sum(int(n.get("quorum_votes", 1)) for n in nodes)
    try:
        qdevice = await client.get("/cluster/config/qdevice")
        if qdevice:
            total += 1
    except Exception:  # not configured, or not readable
        return total
    return total


def disk_storages(config: dict[str, Any]) -> list[tuple[str, str]]:
    """(disk key, storage) of every disk a guest needs to start elsewhere."""
    out = []
    for key, value in config.items():
        if not DISK_KEY.match(key) or not isinstance(value, str):
            continue
        first = value.split(",", 1)[0]
        if first in ("none", "cdrom") or "media=cdrom" in value:
            continue
        if ":" in first:
            out.append((key, first.split(":", 1)[0]))
        elif first.startswith("/"):
            out.append((key, ""))  # a path on this node only
    return out


def failover_check(
    disks: list[tuple[str, str]], storages: dict[str, dict[str, Any]], replicated_to: list[str]
) -> Preflight:
    out = Preflight()
    local = []
    for key, storage in disks:
        info = storages.get(storage, {})
        if storage and (int(info.get("shared", 0) or 0) or info.get("type") in SHARED_TYPES):
            continue
        if storage and info.get("type") == "zfspool" and replicated_to:
            continue
        local.append(tr("{text} ({detail})", text=key, detail=storage or tr("local path")))
    if not local:
        text = (
            tr("Disks are replicated with ZFS to {nodes}.", nodes=", ".join(replicated_to))
            if replicated_to and any(storages.get(s, {}).get("type") == "zfspool" for _, s in disks)
            else tr("All disks are on shared storage.")
        )
        out.add(True, text)
    else:
        out.add(
            False,
            tr(
                "These disks exist only on this node: {disks}. Move them to shared storage, or use ZFS with replication.",
                disks=", ".join(local),
            ),
        )
    return out
