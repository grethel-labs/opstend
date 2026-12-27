"""Following a node in a machine whose address changed (#923). The leader looks only where
it misses such a node; what it finds becomes one job per node. That job runs by itself
only where every check passes and the owner's rule for recovery allows it
(`Category.RESCHEDULE`); anything doubtful waits for a person, whatever the rule says."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from opstend.cluster import addresses, guest_probe
from opstend.core.jobs import PERSON, Job, JobError, Step
from opstend.core.policy import Category, Verdict
from opstend.i18n import tr
from opstend.logtext import one_line
from opstend.workloads import guest_door

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.guests")

ACTION = "cluster.follow_address"
HISTORY = "address_moves"  # node id -> [[time, old, new], …]
FLAPS = 3  # follows within an hour after which a person says


def _machines(rt: Runtime) -> list[tuple[str, dict[str, Any]]]:
    return [
        (str(doc["id"]), guest)
        for doc in rt.store.list("workload")
        if (guest := doc.get("guest") or {}).get("kind") == "libvirt-vm"
        and guest.get("node")
        and guest.get("address")
        and guest.get("mac")
    ]


def _missed(rt: Runtime, node_id: str) -> bool:
    node = rt.store.get("node", node_id)
    if node is None:
        return False
    return node.get("state") == "down" or bool(
        guest_door.record(rt.store, node_id).get("unreached")
    )


def _history(rt: Runtime) -> dict[str, list[list[str]]]:
    found: dict[str, list[list[str]]] = json.loads(rt.store.meta(HISTORY) or "{}")
    return found


def _flapping(rt: Runtime, node_id: str) -> bool:
    since = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    return sum(1 for at, *_ in _history(rt).get(node_id, []) if at > since) >= FLAPS


async def _remember(rt: Runtime, node_id: str, old: str, new: str) -> None:
    found = _history(rt)
    moves = [*found.get(node_id, []), [datetime.now(UTC).isoformat(), old, new]]
    found[node_id] = moves[-10:]
    await rt.write({"op": "meta", "key": HISTORY, "value": json.dumps(found)})


async def _seen(rt: Runtime, workload: str, guest: dict[str, Any]) -> dict[str, Any]:
    return await guest_door._ask(
        rt,
        str(guest["server"]),
        action="where",
        workload=workload,
        mac=str(guest["mac"]),
        target=str(guest["address"]),
    )


def _refusal(rt: Runtime, node_id: str, old: str, new: str, seen: dict[str, Any]) -> str:
    taken = addresses.taken(
        rt.store, node_id, gateway=seen.get("gateway", ""), dns=seen.get("dns", [])
    )
    return addresses.refusal(new, old, str(seen.get("network", "")), taken)


def _wish(rt: Runtime, node_id: str, address: str) -> str:
    """The address a person wrote into the node's configuration, "" without one."""
    note = (rt.store.get("node", node_id) or {}).get("address_note") or {}
    found = str(note.get("by_hand") or "")
    return found if found != address else ""


async def _look(rt: Runtime, workload: str, guest: dict[str, Any]) -> None:
    node_id, server, old = str(guest["node"]), str(guest["server"]), str(guest["address"])
    wish = _wish(rt, node_id, old)
    # None: the server cannot be asked (away, or older), which says nothing.
    if not wish and await guest_probe.ask(rt, server, node_id, old) is not False:
        return
    seen = await _seen(rt, workload, guest)
    usable = {
        new: why
        for new in seen.get("addresses", [])
        if new != old
        and wish in ("", new)
        and (why := _refusal(rt, node_id, old, new, seen)) in ("", "other-network")
    }
    answering = [a for a in usable if await guest_probe.ask(rt, server, node_id, a)]
    if not answering:
        return
    new = answering[0]
    safe = not wish and len(usable) == 1 and not usable[new] and not _flapping(rt, node_id)
    decision = rt.governor.decide(Category.RESCHEDULE, f"node/{node_id}", urgent=True)
    if decision.verdict == Verdict.RECORD_ONLY:
        log.info("%s now answers at %s", one_line(node_id), one_line(new))
        return
    auto = safe and decision.verdict == Verdict.RUN
    params: dict[str, Any] = {"node": node_id, "workload": workload, "old": old, "new": new}
    if wish:
        params["wish"] = True  # written by hand: meant also while the old one answers
    if not safe:
        params[PERSON] = True
    await rt.engine.preview(
        Job(
            title="",
            category=Category.RESCHEDULE.value,
            target=f"node/{node_id}",
            requested_by="opstend",
            steps=[Step(action=ACTION, params=params)],
        ),
        auto_approve=auto,
    )
    if auto:
        rt.governor.spend(Category.RESCHEDULE, f"node/{node_id}")


def too_old(rt: Runtime, node_id: str) -> str:
    """The server of a machine whose node is missed, where it cannot try addresses yet."""
    for _, guest in _machines(rt):
        if guest["node"] == node_id and _missed(rt, node_id):
            server = rt.store.get("node", str(guest["server"])) or {}
            if guest_probe.FEATURE not in (server.get("features") or []):
                return str(guest["server"])
    return ""


async def tick(rt: Runtime) -> None:
    """The leader's look at the machines' nodes it misses."""
    for workload, guest in _machines(rt):
        node_id = str(guest["node"])
        if not (_missed(rt, node_id) or _wish(rt, node_id, str(guest["address"]))):
            continue
        if any(
            job.target == f"node/{node_id}" and job.steps[0].action == ACTION
            for job in rt.engine.list(open_only=True)
        ):
            continue
        try:
            await _look(rt, workload, guest)
        except Exception as exc:
            log.info("looking for %s: %s", one_line(node_id), one_line(exc))


async def _reach(rt: Runtime, workload: str) -> None:
    """The server passes the application's ports on to the machine's new address."""
    from opstend.workloads import guest_reach
    from opstend.workloads.models import Workload

    w = Workload.model_validate(rt.store.get("workload", workload))
    await guest_reach.reach(rt, w)
    await rt.write({"op": "put", "kind": "workload", "id": w.id, "data": w.model_dump(mode="json")})


async def apply(rt: Runtime, params: dict[str, Any], approved_by: str) -> None:
    """The job's one step; safe to run again, so that the next leader finishes it."""
    node_id, workload = str(params["node"]), str(params["workload"])
    old, new = str(params["old"]), str(params["new"])
    doc = rt.store.get("workload", workload) or {}
    guest = dict(doc.get("guest") or {})
    if guest.get("node") != node_id or guest.get("address") not in (old, new):
        raise JobError(tr("The machine changed since this was proposed."))
    server = str(guest["server"])
    if guest["address"] == old:  # nothing applied yet: everything is checked again
        wish = params.get("wish") is True and approved_by != "policy"
        if not wish and await guest_probe.ask(rt, server, node_id, old):
            raise JobError(tr("The node answers at its old address again; nothing changed."))
        seen = await _seen(rt, workload, guest)
        why = _refusal(rt, node_id, old, new, seen)
        if why in ("never", "taken") or new not in seen.get("addresses", []):
            raise JobError(tr("The new address may not be taken over; nothing changed."))
        if why and approved_by == "policy":
            raise JobError(tr("A person has to approve this change of address."))
        if not await guest_probe.ask(rt, server, node_id, new):
            raise JobError(tr("The node does not answer at the new address; nothing changed."))
        await _remember(rt, node_id, old, new)
    found = json.loads(rt.store.meta(addresses.META) or "{}") | {node_id: new}
    await rt.write({"op": "meta", "key": addresses.META, "value": json.dumps(found)})
    if node := rt.store.get("node", node_id):
        await rt.write(
            {"op": "put", "kind": "node", "id": node_id, "data": {**node, "address": new}}
        )
    doc = rt.store.get("workload", workload) or doc
    moved = {**(doc.get("guest") or {}), "address": new}
    await rt.write(
        {"op": "put", "kind": "workload", "id": workload, "data": {**doc, "guest": moved}}
    )
    await _reach(rt, workload)
    rt.audit.record(
        approved_by, "cluster.address_followed", f"node/{node_id}", detail={"old": old, "new": new}
    )
