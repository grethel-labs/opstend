"""Following a node in a machine whose address changed (#923). The leader looks only where
it misses such a node; what it finds becomes one job per node. That job runs by itself
only where every check passes and the owner's rule for following addresses allows it
(`Category.ADDRESS`); anything doubtful waits for a person, whatever the rule says."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import time
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from opstend.cluster import addresses, guest_probe
from opstend.cluster.own_address import FEATURE
from opstend.core.jobs import (
    PERSON,
    Job,
    JobError,
    JobState,
    Step,
    asks,
    needs_a_person,
)
from opstend.core.policy import Category, Verdict
from opstend.i18n import joined, tr
from opstend.logtext import one_line
from opstend.workloads import guest_door
from opstend.workloads.backends import traits_of

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.guests")

ACTION = "cluster.follow_address"
HISTORY = addresses.HISTORY
REBINDS = "address_rebinds"  # store meta: applications still to set up at a new address
TRIES = 3  # per application, before it is left to a person
RETRY = 600.0  # seconds between two of them
READY = ("running", "testing")  # listens, and can be set up again at once
BUSY = ("deploying", "moving", "backing-up", "restoring", "updating")  # waited for
_OVER = (JobState.SUCCEEDED, JobState.FAILED, JobState.ROLLED_BACK, JobState.REJECTED,
         JobState.CANCELLED)  # fmt: skip
FLAPS = 3  # follows within an hour after which a person says
SETTLED = 180.0  # seconds a fleet of one has to find the same before it acts on it


def _machines(rt: Runtime) -> list[tuple[str, dict[str, Any]]]:
    return [
        (str(doc["id"]), guest)
        for doc in rt.store.list("workload")
        if (guest := doc.get("guest") or {})
        and traits_of(guest.get("kind") or "").behind_server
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


def why_a_person(rt: Runtime, flapping: list[str], elsewhere: list[str]) -> str:
    """What a job for a person says about why it did not run by itself; "" for nothing
    of these two."""

    def names(ids: list[str]) -> str:
        return ", ".join(str((rt.store.get("node", n) or {}).get("name") or n) for n in ids)

    said = []
    if flapping:
        said.append(
            tr(
                "The address changed several times within the last hour: {nodes}.",
                nodes=names(flapping),
            )
        )
    if elsewhere:
        said.append(
            tr(
                "The new address is in another network than the old one: {nodes}.",
                nodes=names(elsewhere),
            )
        )
    return joined(said, " ") if said else ""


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
    params: dict[str, Any] = {"node": node_id, "workload": workload, "old": old, "new": new}
    if wish:
        params["wish"] = True  # written by hand: meant also while the old one answers
    then = []
    doc = rt.store.get("workload", workload) or {}
    # One that still listens on the old address only is set up again, by the same job.
    if doc.get("state") == "running" and not guest.get("every_address"):
        params["again"] = True
        redo = {"workload": workload, "host": doc.get("host_id")}
        then = [Step(action="workload.deploy", params=redo)]
    reason = why_a_person(
        rt, [node_id] if _flapping(rt, node_id) else [], [node_id] if usable[new] else []
    )
    await _propose(rt, node_id, params, safe=safe, then=then, reason=reason)


def _takes(rt: Runtime, node_id: str) -> bool:
    """Whether the node takes a followed address over: an earlier version would write the
    old one back once it leads."""
    return FEATURE in ((rt.store.get("node", node_id) or {}).get("features") or [])


def too_old(rt: Runtime, node_id: str) -> str:
    """The node to update first before a missed machine's node can be followed, "" if
    none: the machine's server cannot try addresses yet, or the node cannot take one."""
    for _, guest in _machines(rt):
        if guest["node"] == node_id and _missed(rt, node_id):
            server = rt.store.get("node", str(guest["server"])) or {}
            if guest_probe.FEATURE not in (server.get("features") or []):
                return str(guest["server"])
            if not _takes(rt, node_id):
                return node_id
    return ""


async def tick(rt: Runtime) -> None:
    """The leader's look at the machines' nodes it misses."""
    for workload, guest in _machines(rt):
        node_id = str(guest["node"])
        if not (_missed(rt, node_id) or _wish(rt, node_id, str(guest["address"]))):
            continue
        if _open(rt, node_id) or not _takes(rt, node_id):
            continue
        try:
            await _look(rt, workload, guest)
        except Exception as exc:
            log.info("looking for %s: %s", one_line(node_id), one_line(exc))


async def _ip(rt: Runtime, *args: str) -> list[dict[str, Any]]:
    # Through the agent: the service's own system call filter does not let `ip` run.
    found = await rt.runner_for(rt.config.node.id).run(["ip", "-j", "-4", *args])
    return list(json.loads(found.stdout or "[]"))


async def _interfaces(rt: Runtime) -> list[tuple[str, int, str]]:
    """The IPv4 addresses of this machine's interfaces, with prefix and card."""
    return [
        (str(a["local"]), int(a["prefixlen"]), str(link.get("ifname", "")))
        for link in await _ip(rt, "addr", "show", "scope", "global")
        for a in link.get("addr_info", [])
        if "local" in a
    ]


async def _route_card(rt: Runtime) -> str:
    """The card the default route leaves by, "" without one."""
    routes = await _ip(rt, "route", "show", "default")
    return str(routes[0].get("dev", "")) if routes else ""


async def own(rt: Runtime) -> None:
    """A fleet of one node: nobody else can say where it is reached now. It follows by
    itself only where its address is on none of its interfaces and exactly one other in the
    same network is, on the card the default route leaves by, and that stays so for
    `SETTLED` seconds. What the fleet knows as something else never counts: an
    application's own address may be on the same card."""
    nodes = rt.store.list("node")
    node_id = rt.config.node.id
    old = rt.my_address()
    if len(nodes) != 1 or nodes[0]["id"] != node_id or _open(rt, node_id):
        return
    try:
        ipaddress.IPv4Address(old)
    except ValueError:
        return  # a name: whatever it leads to is meant
    seen, rt.own_moved = rt.own_moved, ("", 0.0)
    shown = await _interfaces(rt)
    known = addresses.taken(rt.store, node_id)
    cards = {a: (n, card) for a, n, card in shown if a not in known}
    if wish := str(rt.own_address_note.get("by_hand") or ""):
        if wish != old and wish in cards:  # meant by a person, who also approves it
            params = {"node": node_id, "old": old, "new": wish, "wish": True}
            await _propose(rt, node_id, params, safe=False)
        return
    if not shown or any(a == old for a, _, _ in shown):
        return
    route = await _route_card(rt)
    out = [a for a, (_, card) in cards.items() if card == route] or list(cards)
    near = [a for a in out if ipaddress.ip_address(old) in _network(a, cards[a][0])]
    if len(near) > 1:
        log.warning("this node's address %s is gone; several could be meant", one_line(old))
        return
    if not near and len(out) != 1:
        if out:
            log.warning("this node's address %s is gone from its network", one_line(old))
        return
    new = near[0] if near else out[0]
    now = time.monotonic()
    rt.own_moved = seen if seen[0] == new else (new, now)
    if now - rt.own_moved[1] < SETTLED:
        return
    safe = bool(near) and cards[new][1] == route and not _flapping(rt, node_id)
    await _propose(rt, node_id, {"node": node_id, "old": old, "new": new}, safe=safe)


def _network(address: str, prefix: int) -> ipaddress.IPv4Network:
    return ipaddress.IPv4Network(f"{address}/{prefix}", strict=False)


def moves_of(params: dict[str, Any]) -> dict[str, str]:
    """The nodes a job points elsewhere, each with its new address."""
    if found := params.get("moves"):
        return {str(n): str(m[1]) for n, m in found.items()}
    return {str(params.get("node")): str(params.get("new"))}


def _open(rt: Runtime, node_id: str) -> bool:
    """One open job per node."""
    return any(
        job.steps[0].action == ACTION and node_id in moves_of(job.steps[0].params)
        for job in rt.engine.list(open_only=True)
    )


def _turned_down(rt: Runtime, node_id: str, new: str) -> bool:
    """Whether a person said no to exactly this within the last day."""
    since = datetime.now(UTC) - timedelta(days=1)
    return any(
        job.state == JobState.REJECTED
        and job.steps[0].action == ACTION
        and moves_of(job.steps[0].params).get(node_id) == new
        and job.updated_at > since
        for job in rt.engine.list()
    )


async def _propose(
    rt: Runtime,
    node_id: str,
    params: dict[str, Any],
    *,
    safe: bool,
    then: list[Step] | None = None,
    reason: str = "",
) -> None:
    """The one job; by itself only where it is `safe` and the owner's rule says so."""
    if _turned_down(rt, node_id, str(params["new"])):
        return
    if not params.get("workload"):  # named now, so that the approval covers exactly these
        apps = sorted(
            str(w["id"])
            for w in listening(rt.store, moves_of(params))
            if w.get("state") != "failed"
        )
        if apps:
            params["apps"] = apps
            # As they are now: the approval holds for this and nothing stored later.
            params["definitions"] = {a: _definition(rt.store.get("workload", a)) for a in apps}
    decision = rt.governor.decide(Category.ADDRESS, f"node/{node_id}", urgent=True)
    if decision.verdict == Verdict.RECORD_ONLY:
        log.info("%s now answers at %s", one_line(node_id), one_line(params["new"]))
        return
    auto = safe and decision.verdict == Verdict.RUN
    if not safe:
        params[PERSON] = True
    if not auto:  # found on the machine too, when the old address leads nowhere
        log.warning(
            "%s now answers at %s; approve the job to follow it",
            one_line(node_id),
            one_line(params["new"]),
        )
    names = [(rt.store.get("node", n) or {}).get("name") or n for n in moves_of(params)]
    title = (
        tr("Follow the new addresses of {nodes}", nodes=", ".join(names))
        if len(names) > 1
        else tr("Follow the new address of {node}", node=names[0])
    )
    await rt.engine.preview(
        Job(
            title=title,
            reason=reason,
            category=Category.ADDRESS.value,
            target=f"node/{node_id}",
            requested_by="opstend",
            steps=[Step(action=ACTION, params=params), *(then or [])],
        ),
        auto_approve=auto,
    )
    if auto:
        rt.governor.spend(Category.ADDRESS, f"node/{node_id}")


# What OpsTend notes about an application on its own, or changes by following it.
_NOTED = ("state", "message", "tests", "i18n", "started_at", "cut_off",
          "recovery_failed", "abandoned_on")  # fmt: skip
_FOLLOWED = ("address", "every_address", "forwarded")  # of its machine's record


def _definition(doc: dict[str, Any] | None) -> str:
    """A checksum of what setting an application up again would take from its record."""
    found = {k: v for k, v in (doc or {}).items() if k not in _NOTED}
    if guest := found.get("guest"):
        found["guest"] = {k: v for k, v in guest.items() if k not in _FOLLOWED}
    return hashlib.sha256(json.dumps(found, sort_keys=True).encode()).hexdigest()


def listening(store: Any, node_ids: Iterable[str]) -> list[dict[str, Any]]:
    """The applications on those nodes' machines that listen on the machine's address and
    not on every one: their ports stay at the old address until they are set up again. One
    that was stopped on purpose is not among them; one that is being worked on or has
    failed is."""
    hosts = {(store.get("node", n) or {}).get("host_id") for n in node_ids} - {None, ""}
    return [
        w
        for w in store.list("workload")
        if w.get("host_id") in hosts
        and w.get("state") in (*READY, *BUSY, "failed")
        and not w.get("address")
        and not w.get("listen_all")
        and any(s.get("ports") for s in w.get("services") or [])
    ]


def _rebinds(rt: Runtime) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = json.loads(rt.store.meta(REBINDS) or "{}")
    return found


async def moved_machines(
    rt: Runtime, moves: dict[str, tuple[str, str]], params: dict[str, Any], approved_by: str
) -> None:
    """What follows nodes to their new addresses on their own machines: the machine's
    record says it before its next report, and its applications are due to be set up
    again, each by a job of its own (`rebind`). Those the approved job named run with its
    approval."""
    for node_id, (old, new) in moves.items():
        host_id = (rt.store.get("node", node_id) or {}).get("host_id")
        host = rt.store.get("host", host_id) if host_id else None
        if host and host.get("address") == old:
            data = {**host, "address": new}
            await rt.write({"op": "put", "kind": "host", "id": host_id, "data": data})
    due = listening(rt.store, moves)
    if not due:
        return
    named = params.get("apps") or []
    definitions = params.get("definitions") or {}
    async with rt.rebinding:
        pending = _rebinds(rt)
        for w in due:
            before = pending.get(str(w["id"])) or {}
            pending[str(w["id"])] = {
                "job": "",
                "tries": 0,
                "after": 0.0,
                "listed": w["id"] in named,
                "definition": definitions.get(w["id"], ""),
                # Failed by itself, before any job of ours: a person looks, and it stays so.
                "broken": w.get("state") == "failed",
                "by": approved_by,
                "follow": str(params.get("job") or ""),
                # A job still open set it up for the address before; this one comes after.
                "wait": before.get("job") or before.get("wait") or "",
            }
        await rt.write({"op": "meta", "key": REBINDS, "value": json.dumps(pending)})


async def rebind(rt: Runtime) -> None:
    """The leader's look at the applications still to set up again. One that fails holds up
    no other; it is tried again, and after `TRIES` left to a person on its page."""
    async with rt.rebinding:
        pending = _rebinds(rt)
        if not pending:
            return
        before = json.dumps(pending, sort_keys=True)
        jobs = {job.id: job for job in rt.engine.list()}
        open_ids = {job.id for job in rt.engine.list(open_only=True)}
        for workload, entry in list(pending.items()):
            if not await _next_step(rt, workload, entry, jobs, open_ids):
                del pending[workload]
        if json.dumps(pending, sort_keys=True) != before:
            await rt.write({"op": "meta", "key": REBINDS, "value": json.dumps(pending)})


async def _next_step(
    rt: Runtime,
    workload: str,
    entry: dict[str, Any],
    jobs: dict[str, Job],
    open_ids: set[str],
) -> bool:
    """One application's turn; False once nothing is left to do for it."""
    doc = rt.store.get("workload", workload)
    state = str((doc or {}).get("state") or "")
    if not doc or not doc.get("host_id") or state not in (*READY, *BUSY, "failed"):
        return False
    if entry["job"] in open_ids or entry["wait"] in open_ids:
        return True
    if job := jobs.get(entry["job"]):
        if job.state in (JobState.SUCCEEDED, JobState.REJECTED):
            return False
        entry.update(job="", after=time.time() + RETRY)  # it failed
        return bool(entry["tries"] < TRIES)
    if state == "failed" and not entry.get("ran"):
        entry["broken"] = True
    if state in BUSY or time.time() < entry["after"]:
        return True
    entry["tries"] += 1
    try:
        entry["job"] = await _set_up_again(rt, doc, entry)
        entry["ran"] = True
    except Exception as exc:  # another job holds it, say
        log.warning("cannot set up %s again: %s", one_line(workload), one_line(exc))
        entry["after"] = time.time() + RETRY
        return bool(entry["tries"] < TRIES)
    return True


def _may_still_approve(rt: Runtime, user_id: str, job: Job) -> bool:
    """Whether the person who approved the following job could approve this one now."""
    from opstend import actions

    role = str((rt.store.get("user", user_id) or {}).get("role") or "")
    allowed = ("admin",) if actions.admin_only(job.steps) else ("admin", "operator")
    return role in allowed and not needs_a_person(job) and not asks(job)


async def _set_up_again(rt: Runtime, doc: dict[str, Any], entry: dict[str, Any]) -> str:
    """The job for one application. It runs with the approval of the job that followed the
    address only where that job named it; else a person decides."""
    by, follow = str(entry["by"]), str(entry["follow"])
    broken = bool(entry.get("broken"))
    listed = bool(entry["listed"]) and not broken
    # A later change has no approval of its own yet: a person looks at it.
    changed = listed and entry.get("definition") != _definition(doc)
    listed = listed and not changed
    # The same try keeps its job, also for a leader that did not get to note it.
    key = f"set-up-again:{follow}:{doc['id']}:{entry['tries']}" if follow else None
    for known in rt.engine.list(key=key) if key else []:
        if known.state in _OVER:
            return str(known.id)
    target = f"workload/{doc['id']}"
    job = Job(
        title=tr(
            "Set up {name} again at its machine's new address",
            name=doc.get("name") or doc["id"],
        ),
        category=Category.ADDRESS.value,
        target=target,
        requested_by="opstend",
        idempotency_key=key,
        steps=[
            Step(action="workload.deploy", params={"workload": doc["id"], "host": doc["host_id"]})
        ],
    )
    may = listed and by != "policy" and _may_still_approve(rt, by, job)
    if broken:
        job.reason = tr("It has failed, so it waits for you.")
    elif changed:
        job.reason = tr(
            "Its settings changed since job {job} was approved, so it waits for you.", job=follow
        )
    elif not listed:
        job.reason = tr(
            "Job {job} did not name it when it was approved, so it waits for you.", job=follow
        )
    elif by == "policy":
        job.reason = tr("It belongs to job {job}, which ran by your rule.", job=follow)
    elif may:
        job.reason = tr("Approved with job {job} by {name}.", job=follow, name=by)
    else:
        job.reason = tr(
            "{name} approved job {job} but may no longer approve this one, so it waits for you.",
            name=by,
            job=follow,
        )
    job = await rt.engine.preview(job, auto_approve=listed and by == "policy")
    if not listed:
        return str(job.id)
    said = {"follow": follow}
    if by == "policy":
        rt.audit.record(by, "cluster.set_up_again", target, detail=said)
    elif may and job.state in (JobState.PREVIEWED, JobState.AWAITING_APPROVAL):
        try:
            await rt.engine.approve(job.id, by, detail=said)
            rt.audit.record(by, "cluster.set_up_again", target, detail=said)
        except Exception as exc:  # it waits for a person
            log.warning("%s waits for a person: %s", one_line(doc["id"]), one_line(exc))
    return str(job.id)


async def _reach(rt: Runtime, workload: str) -> None:
    """The server passes the application's ports on to the machine's new address."""
    from opstend.workloads import guest_reach
    from opstend.workloads.models import Workload

    w = Workload.model_validate(rt.store.get("workload", workload))
    if not guest_reach.server_passes_on(w):
        return  # nothing was opened on the server: a new address is no reason to start
    await guest_reach.reach(rt, w)
    await rt.write({"op": "put", "kind": "workload", "id": w.id, "data": w.model_dump(mode="json")})


async def _record(rt: Runtime, node_id: str, new: str) -> None:
    """The cluster's word on where the node is reached."""
    found = json.loads(rt.store.meta(addresses.META) or "{}") | {node_id: new}
    await rt.write({"op": "meta", "key": addresses.META, "value": json.dumps(found)})
    if node := rt.store.get("node", node_id):
        await rt.write(
            {"op": "put", "kind": "node", "id": node_id, "data": {**node, "address": new}}
        )


async def links_follow(rt: Runtime, moves: dict[str, tuple[str, str]]) -> None:
    """Push messages of browsers subscribed at a moved node's address lead to its new one.
    Called once all of `moves` (node -> old, new) are recorded."""
    held = [str(n.get("address") or "") for n in rt.store.list("node")]
    changed = addresses.repointed(rt.store.list(addresses.PUSH), dict(moves.values()), held)
    for doc in changed:
        await rt.write({"op": "put", "kind": addresses.PUSH, "id": doc["id"], "data": doc})


async def _apply_own(rt: Runtime, params: dict[str, Any], approved_by: str) -> None:
    node_id, old, new = str(params["node"]), str(params["old"]), str(params["new"])
    if rt.my_address() == old:
        here = {a for a, _, _ in await _interfaces(rt)}
        wish = params.get("wish") is True and approved_by != "policy"
        taken = new in addresses.taken(rt.store, node_id)
        if new not in here or taken or (old in here and not wish):
            raise JobError(tr("The machine changed since this was proposed."))
        await _remember(rt, node_id, old, new)
    await _record(rt, node_id, new)
    await links_follow(rt, {node_id: (old, new)})
    await moved_machines(rt, {node_id: (old, new)}, params, approved_by)
    rt.audit.record(
        approved_by, "cluster.address_followed", f"node/{node_id}", detail={"old": old, "new": new}
    )


async def apply(rt: Runtime, params: dict[str, Any], approved_by: str) -> None:
    """The job's one step; safe to run again, so that the next leader finishes it."""
    if params.get("moves"):
        from opstend.cluster import moved as reported

        await reported.apply(rt, params, approved_by)
        return
    if not params.get("workload"):
        await _apply_own(rt, params, approved_by)
        return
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
    await _record(rt, node_id, new)
    await links_follow(rt, {node_id: (old, new)})
    doc = rt.store.get("workload", workload) or doc
    moved = {**(doc.get("guest") or {}), "address": new}
    await rt.write(
        {"op": "put", "kind": "workload", "id": workload, "data": {**doc, "guest": moved}}
    )
    if not params.get("again"):  # else the deployment that follows passes the ports on
        await _reach(rt, workload)
    rt.audit.record(
        approved_by, "cluster.address_followed", f"node/{node_id}", detail={"old": old, "new": new}
    )
