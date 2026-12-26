"""Who named a network that keeps management access, and when (#736).

The list itself is in Proxmox (`firewall_access`). Why a network is in it is kept in OpsTend's
own state, so it goes to every node and into the copy for emergencies: the person, the time and
the job, and for an address of the internet that somebody signed in from there. It is written
once the job worked, and goes when the network leaves the list - also when somebody takes it
out in Proxmox, or the Proxmox system leaves OpsTend.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

from opstend.i18n import joined, tr
from opstend.proxmox import firewall, firewall_access, firewall_reach
from opstend.proxmox.firewall import Place
from opstend.proxmox.firewall_write import bare

log = logging.getLogger("opstend.proxmox.firewall.named")
KIND = "firewall_named"
SWEEP_EVERY = 300.0
SWEEP_SECONDS = 15.0


def sign_ins_of(reach: Iterable[firewall_reach.Reach]) -> dict[str, str]:
    """The addresses of the internet somebody signed in from: network -> when, if known."""
    return {r.network: r.seen or "" for r in reach if r.signed and firewall_reach.public(r.network)}


def _id(cluster: str, network: str) -> str:
    return f"{cluster}:{bare(network)}"


def records(store: Any, cluster: str) -> dict[str, dict[str, Any]]:
    """What is kept about the networks of `cluster`, by network (without a host's /32)."""
    return {bare(d["network"]): d for d in store.list(KIND) if d.get("cluster") == cluster}


def reason(
    network: str,
    now: str,
    record: dict[str, Any] | None,
    signed: str | None,
    named_now: bool,
) -> str:
    """Why `network` is in the list. `now`: what OpsTend sees of it at present; `record`:
    what was kept; `signed`: when somebody signed in from there (address of the internet);
    `named_now`: a person names it in the job at hand, which `now` says already."""
    record = record or {}
    parts = []
    if record.get("at") and not named_now:
        day = str(record["at"])[:10]
        parts.append(
            tr("named by {person} on {date}", person=record["person"], date=day)
            if record.get("person")
            else tr("named in a job on {date}", date=day)
        )
    if now:
        parts.append(now)
    else:
        when = signed if signed is not None else record.get("signed")
        if when is not None and firewall_reach.public(network):
            parts.append(
                tr("somebody signed in from there, last on {date}", date=str(when)[:10])
                if when
                else tr("somebody signed in from there")
            )
    return joined(parts) if parts else tr("reason not known, was there already")


async def _listed(rt: Any, cluster: str) -> set[str] | None:
    """The management set of the datacenter; None when it could not be read."""
    pve = rt.proxmox_adapter(cluster)
    if pve is None:
        return None
    try:
        level = await firewall.read_level(pve, Place("cluster"))
    except Exception as exc:
        log.info("could not read who keeps access to %s: %s", cluster, exc)
        return None
    return {bare(net) for net in firewall_access.members(level)}


async def _drop_gone(rt: Any, cluster: str) -> set[str] | None:
    """Drop what is kept about networks that left the list; returns the list."""
    # Taken before the read: a record written while Proxmox answers is not dropped by it.
    before = records(rt.store, cluster)
    listed = await _listed(rt, cluster)
    if listed is None:
        return None
    for net, record in before.items():
        if net not in listed and rt.store.get(KIND, record["id"]) == record:
            await rt.write({"op": "delete", "kind": KIND, "id": record["id"]})
    return listed


def _removed(rt: Any, cluster: str) -> bool:
    """The system is no longer part of OpsTend. One that only does not answer keeps its hosts
    in the inventory; removing it takes them out."""
    if rt.proxmox_adapter(cluster) is not None:
        return False
    return not any(str(h["id"]).startswith(f"pve:{cluster}:") for h in rt.store.list("host"))


async def settle(
    rt: Any,
    cluster: str,
    job_id: str,
    named: list[str],
    person: str,
    signed: dict[str, str],
) -> None:
    """A job worked: keep what it said about the networks that are in the list now."""
    listed = await _drop_gone(rt, cluster)
    if listed is None:
        return
    at = datetime.now(UTC).isoformat(timespec="seconds")
    for net in {*named, *signed}:
        if bare(net) not in listed:
            continue
        old = rt.store.get(KIND, _id(cluster, net))
        new = dict(old or {"id": _id(cluster, net), "cluster": cluster, "network": net})
        new.setdefault("job", job_id)
        if net in named and not new.get("at"):
            new |= {"person": person, "at": at, "job": job_id}
        if net in signed:
            new["signed"] = signed[net] or new.get("signed", "")
        if new != old:
            await rt.write({"op": "put", "kind": KIND, "id": new["id"], "data": new})


async def forget(rt: Any, job_id: str) -> None:
    """A job was taken back: nothing it wrote stays."""
    for record in rt.store.list(KIND):
        if record.get("job") == job_id:
            await rt.write({"op": "delete", "kind": KIND, "id": record["id"]})


class Keeper:
    """Looks now and then whether somebody took a network out in Proxmox itself."""

    def __init__(self, rt: Any, clock: Callable[[], float] = time.monotonic) -> None:
        self.rt = rt
        self.clock = clock
        self.due = 0.0

    async def sweep(self) -> None:
        if self.clock() < self.due:
            return
        clusters = {str(d.get("cluster")) for d in self.rt.store.list(KIND)}
        self.due = self.clock() + SWEEP_EVERY
        try:
            async with asyncio.timeout(SWEEP_SECONDS):
                for cluster in sorted(clusters):
                    if not _removed(self.rt, cluster):
                        await _drop_gone(self.rt, cluster)
                        continue
                    for record in records(self.rt.store, cluster).values():
                        await self.rt.write({"op": "delete", "kind": KIND, "id": record["id"]})
        except Exception as exc:
            log.info("could not look after the reasons of the networks: %s", exc)
