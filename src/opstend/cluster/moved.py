"""Following an ordinary node whose address changed, after a router change for example
(#977). Such a node reaches the others while they look for it at the old place, so it says
so itself. What it says is only where to look: an address counts once a connection there
answers with the node's own certificate, and the change is one job (`cluster.follow`).

Where so many moved that nobody leads, a node needs to know where to dial before anything
can be recorded. That is a hint: kept on this node only, for a limited time, taken from a
proven report, from a search of this node's own private network, or from a person
(`opstend node-address`). A hint is never a source for rules or records."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import sqlite3
import sys
import time
from collections.abc import Collection, Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

from opstend.cluster import addresses, follow
from opstend.core.jobs import JobError, Step
from opstend.i18n import tr
from opstend.logtext import one_line
from opstend.workloads import guest_door
from opstend.workloads.host_forward import CLUSTER_PORT

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.cluster")

PATH = "/cluster/moved"
EVERY = 20.0  # seconds between two looks of a node at itself
HINTS = "address-hints.json"  # in the data directory, never replicated
HINT_FOR = 1800.0  # seconds a hint lasts without being confirmed again
STALE = 90.0  # seconds after which a report no longer counts
LOST = 120.0  # seconds without a leader before a node searches
PAUSE = 300.0  # seconds between two searches
WIDEST = 22  # the largest network searched, as a prefix
AT_ONCE = 64
_PRIVATE = tuple(
    ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_RESOLV = ("/run/systemd/resolve/resolv.conf", "/etc/resolv.conf")


def _ipv4(text: str) -> bool:
    try:
        ipaddress.IPv4Address(text)
    except ValueError:
        return False
    return True


def _url(rt: Runtime, node_id: str, address: str) -> str:
    known = json.loads(rt.store.meta("peers") or "{}").get(node_id) or ""
    return f"https://{address}:{urlsplit(known).port or CLUSTER_PORT}"


async def _proven(rt: Runtime, node_id: str, address: str) -> bool:
    """Whether that node, and no other, answers at this address."""
    return await guest_door._gets_through(rt, node_id, _url(rt, node_id, address))


# -- hints ----------------------------------------------------------------


def hints(data_dir: Path | str) -> dict[str, dict[str, Any]]:
    """What still holds of the hints."""
    try:
        found = json.loads((Path(data_dir) / HINTS).read_text(encoding="utf-8"))
        now = time.time()
        return {
            str(n): h for n, h in found.items() if float(h["until"]) > now and _ipv4(h["address"])
        }
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def keep_hint(data_dir: Path | str, node_id: str, address: str, lasts: float = HINT_FOR) -> Path:
    found = hints(data_dir)
    found[node_id] = {"address": address, "until": time.time() + lasts}
    path = Path(data_dir) / HINTS
    part = path.with_name(HINTS + ".part")
    part.unlink(missing_ok=True)
    # Root writes into a folder of the service's: nothing planted there is followed.
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(json.dumps(found))
        if os.geteuid() == 0:
            owner = os.stat(data_dir)
            os.fchown(out.fileno(), owner.st_uid, owner.st_gid)
    part.replace(path)
    return path


def peers(rt: Runtime) -> dict[str, str]:
    """Where this node dials the others: what the fleet recorded (a followed address before
    the configuration file's), with the hints over it."""
    recorded: dict[str, str] = json.loads(rt.store.meta("peers") or "{}")
    found = {**recorded, **rt.config.cluster.peers}
    for node_id in json.loads(rt.store.meta(addresses.META) or "{}"):
        if node_id in recorded:
            found[node_id] = recorded[node_id]
    for node_id, hint in hints(rt.config.data_dir).items():
        if node_id in found:
            found[node_id] = _url(rt, node_id, hint["address"])
    return found


def _hint(rt: Runtime, node_id: str, address: str) -> None:
    keep_hint(rt.config.data_dir, node_id, address)
    if (dialled := getattr(rt.raft.transport, "peers", None)) is not None:
        dialled[node_id] = _url(rt, node_id, address)


# -- the node that moved ----------------------------------------------------


async def tick(rt: Runtime) -> None:
    """On every node, with or without a leader."""
    if rt.identity is None or len(rt.store.list("node")) < 2:
        rt.moved_note = {}
        return
    shown = await follow._interfaces(rt)
    mine = rt.my_address()
    if _ipv4(mine) and shown and all(a != mine for a, _, _ in shown):
        await _report(rt, shown)
    else:
        rt.moved_note = {}
    if rt.config.cluster.search_moved_nodes:
        await _search_when_lost(rt, shown)


async def _report(rt: Runtime, shown: list[tuple[str, int, str]]) -> None:
    me = rt.config.node.id
    # Another node's recorded address may well be this one's now (two that swapped): the
    # leader sees to that. An application's own address on the card never is.
    known = addresses.taken(rt.store, me, gone={n["id"] for n in rt.store.list("node")})
    route = await follow._route_card(rt)
    every = sorted((card != route, a) for a, _, card in shown)
    # With nothing else on its cards it reports what it has, so that somebody says why not.
    cards = [a for _, a in every if a not in known] or [a for _, a in every]
    if not cards:
        return
    body = {"node": me, "addresses": cards}
    others = {n: url for n, url in peers(rt).items() if n != me}
    # A leader that moved tells them too: they dial it at the old address until they hear.
    told = (_tell(rt, n, url, body) for n, url in others.items())
    replies: list[dict[str, str] | None] = list(await asyncio.gather(*told))
    if rt.raft.has_quorum and rt.raft.leader_id == me:
        replies = [await receive(rt, me, cards[0], body)]
    said = [r for r in replies if r]
    # The leader's word counts; without one, whatever says most.
    order = ("open", "proposed", "settling", "taken", "never", "too-old", "leader-too-old")
    said.sort(key=lambda r: order.index(r["state"]) if r["state"] in order else len(order))
    why = said[0]["state"] if said else "unreachable"
    if why in ("same", "old-answers"):  # reached where it always was
        rt.moved_note = {}
        return
    rt.moved_note = {"new": cards[0], "why": why}


async def _tell(rt: Runtime, peer: str, url: str, body: dict[str, Any]) -> dict[str, str] | None:
    if rt.identity is None:
        return None
    try:
        context = rt.identity.client_context(peer)
        async with httpx.AsyncClient(verify=context, timeout=15) as client:
            resp = await client.post(f"{url}{PATH}", json=body)
        if resp.status_code == 404:  # an earlier version
            return {"state": "leader-too-old"} if peer == rt.raft.leader_id else None
        resp.raise_for_status()
        return {"state": str(resp.json().get("state", ""))}
    except (httpx.HTTPError, ValueError) as exc:
        log.debug("cannot tell %s where this node is: %s", one_line(peer), one_line(exc))
        return None


# -- who hears of it --------------------------------------------------------


async def receive(rt: Runtime, sender: str, source: str, body: dict[str, Any]) -> dict[str, str]:
    """A report: from the node itself, over a connection from `source`, or passed on to
    the leader by a voter."""
    node_id = str(body.get("node", ""))
    if sender == node_id:
        cards = body.get("addresses")
        if not isinstance(cards, list) or source not in cards[:16]:
            return {"state": "not-a-card"}
        address = source
    else:
        if sender not in rt.raft.voters:
            raise PermissionError("a node speaks only for itself")
        address = str(body.get("address", ""))
    nodes = {n["id"] for n in rt.store.list("node")}
    if node_id not in nodes or (node_id == rt.config.node.id and sender != node_id):
        return {"state": "unknown"}
    old = _recorded(rt, node_id)
    if not _ipv4(old):
        return {"state": "name"}  # a name is meant, wherever it leads
    if not _ipv4(address):
        return {"state": "not-a-card"}
    if address == old:
        return {"state": "same"}
    leads = rt.raft.has_quorum and rt.raft.leader_id == rt.config.node.id
    # Something else's (an application's, a device's): said as that, not as unreachable.
    if address in addresses.taken(rt.store, node_id, gone=nodes):
        return _refuse(rt, node_id, "taken", address)
    if node_id != rt.config.node.id:
        if not await _proven(rt, node_id, address):
            return {"state": "unproven"}
        _hint(rt, node_id, address)
    if leads:
        return await _consider(rt, node_id, old, address)
    leader = rt.raft.leader_id
    if leader and leader not in (node_id, rt.config.node.id) and sender == node_id:
        passed = {"node": node_id, "address": address}
        if reply := await _tell(rt, leader, peers(rt).get(leader, ""), passed):
            return reply
    return {"state": "no-leader"}


def _refuse(rt: Runtime, node_id: str, why: str, address: str) -> dict[str, str]:
    """Kept for the node's page while the node keeps saying it."""
    rt.moved_why[node_id] = (why, address, time.monotonic())
    return {"state": why}


def said(rt: Runtime, node_id: str) -> tuple[str, str] | None:
    """Why the node is not followed yet and where it is, as last reported; None where
    nothing was reported lately."""
    if found := rt.moved_why.get(node_id):
        if time.monotonic() - found[2] < STALE:
            return found[0], found[1]
    if report := rt.moved_reports.get(node_id):
        if time.monotonic() - report[2] < STALE:
            return "settling", report[0]
    return None


def _recorded(rt: Runtime, node_id: str) -> str:
    """Where the fleet's records have a node."""
    url = json.loads(rt.store.meta("peers") or "{}").get(node_id) or ""
    node = rt.store.get("node", node_id) or {}
    found = urlsplit(url).hostname or str(node.get("address") or "")
    return addresses.of(rt.store, node_id, found)


def _machine(rt: Runtime, node_id: str) -> bool:
    """A libvirt machine's node is followed through its server (`cluster.follow.tick`)."""
    return any(
        (doc.get("guest") or {}).get("node") == node_id
        and (doc.get("guest") or {}).get("kind") == "libvirt-vm"
        for doc in rt.store.list("workload")
    )


# -- the leader -------------------------------------------------------------


async def _consider(rt: Runtime, node_id: str, old: str, new: str) -> dict[str, str]:
    if _machine(rt, node_id):
        return {"state": "machine"}
    if await _proven(rt, node_id, old):
        rt.moved_reports.pop(node_id, None)
        return {"state": "old-answers"}
    now = time.monotonic()
    found = rt.moved_reports.get(node_id)
    since = found[1] if found and found[0] == new else now
    rt.moved_reports[node_id] = (new, since, now)
    if follow._open(rt, node_id):
        return {"state": "open"}
    if not follow._takes(rt, node_id):
        return _refuse(rt, node_id, "too-old", new)
    async with rt.moved_deciding:
        return {"state": await _decide(rt, node_id)}


async def _dns() -> list[str]:
    for name in _RESOLV:
        try:
            text = await asyncio.to_thread(Path(name).read_text, encoding="utf-8")
        except OSError:
            continue
        return [w[1] for line in text.splitlines() if (w := line.split())[:1] == ["nameserver"]]
    return []


class _Seen:
    """What the leader sees of its own networks."""

    def __init__(self, shown: list[tuple[str, int, str]], gateway: str, dns: list[str]) -> None:
        self.networks = [ipaddress.IPv4Network(f"{a}/{n}", strict=False) for a, n, _ in shown]
        self.gateway, self.dns = gateway, dns

    def why_not(self, rt: Runtime, node_id: str, old: str, new: str, gone: Collection[str]) -> str:
        """`addresses.refusal`, with "the same network" read from the leader's own cards."""
        old_ip = ipaddress.IPv4Address(old)
        network = next((str(n) for n in self.networks if old_ip in n), "0.0.0.0/32")
        taken = addresses.taken(rt.store, node_id, gateway=self.gateway, dns=self.dns, gone=gone)
        return addresses.refusal(new, old, network, taken)


async def _look_around(rt: Runtime) -> _Seen:
    routes = await follow._ip(rt, "route", "show", "default")
    gateway = str(routes[0].get("gateway", "")) if routes else ""
    return _Seen(await follow._interfaces(rt), gateway, await _dns())


async def _decide(rt: Runtime, asked: str) -> str:
    """One job for all nodes found elsewhere for long enough."""
    if follow._open(rt, asked):
        return "open"
    now = time.monotonic()
    fresh = {
        n: found
        for n, found in rt.moved_reports.items()
        if now - found[2] < STALE and not follow._open(rt, n)
    }
    if asked not in fresh or now - fresh[asked][1] < follow.SETTLED:
        return "settling"
    young = any(now - since < follow.SETTLED for _, since, _ in fresh.values())
    if young and now - min(since for _, since, _ in fresh.values()) < 2 * follow.SETTLED:
        return "settling"  # one job for all of them, in a moment
    seen = await _look_around(rt)
    moves = {
        n: (_recorded(rt, n), new)
        for n, (new, since, _) in fresh.items()
        if now - since >= follow.SETTLED and not follow._turned_down(rt, n, new)
    }
    refused: dict[str, str] = {}
    # A node that moved frees its old address; one that may not be followed does not.
    while True:
        found = {n: seen.why_not(rt, n, old, new, moves) for n, (old, new) in moves.items()}
        bad = {n: why for n, why in found.items() if why in ("never", "taken")}
        if not bad:
            break
        for n, why in bad.items():
            refused[n] = why
            _refuse(rt, n, why, moves.pop(n)[1])
    if not moves:
        return refused.get(asked, "settling")
    flapping = sorted(n for n in moves if follow._flapping(rt, n))
    elsewhere = sorted(n for n in moves if found[n])
    safe = not flapping and not elsewhere
    first = sorted(moves)[0]
    old, new = moves[first]
    params = {
        "node": first,
        "old": old,
        "new": new,
        "moves": {n: list(m) for n, m in sorted(moves.items())},
    }
    for n in moves:
        rt.moved_why.pop(n, None)
    reason = follow.why_a_person(rt, flapping, elsewhere)
    await follow._propose(rt, first, params, safe=safe, then=_deploys(rt, moves), reason=reason)
    return refused.get(asked, "proposed")


def _hosts(rt: Runtime, node_ids: Iterable[str]) -> set[str]:
    return {str(h) for n in node_ids if (h := (rt.store.get("node", n) or {}).get("host_id"))}


def _deploys(rt: Runtime, node_ids: Iterable[str]) -> list[Step]:
    """Running applications there that listen on the machine's address and not on every
    one: their ports stay at the old address until they are set up again."""
    hosts = _hosts(rt, node_ids)
    return [
        Step(action="workload.deploy", params={"workload": w["id"], "host": w["host_id"]})
        for w in rt.store.list("workload")
        if w.get("host_id") in hosts
        and w.get("state") == "running"
        and not w.get("address")
        and not w.get("listen_all")
        and any(s.get("ports") for s in w.get("services") or [])
    ]


async def apply(rt: Runtime, params: dict[str, Any], approved_by: str) -> None:
    """The job's one step for reported nodes; safe to run again."""
    moves = {str(n): (str(m[0]), str(m[1])) for n, m in params["moves"].items()}
    todo = {}
    for node_id, (old, new) in moves.items():
        now = _recorded(rt, node_id)
        if rt.store.get("node", node_id) is None or now not in (old, new):
            raise JobError(tr("The machine changed since this was proposed."))
        if now == old:
            todo[node_id] = (old, new)
    seen = await _look_around(rt)
    for node_id, (old, new) in todo.items():
        why = seen.why_not(rt, node_id, old, new, moves)
        if why in ("never", "taken"):
            raise JobError(tr("The new address may not be taken over; nothing changed."))
        if why and approved_by == "policy":
            raise JobError(tr("A person has to approve this change of address."))
        if await _proven(rt, node_id, old):
            raise JobError(tr("The node answers at its old address again; nothing changed."))
        if not await _proven(rt, node_id, new):
            raise JobError(tr("The node does not answer at the new address; nothing changed."))
    for node_id, (old, new) in todo.items():
        await follow._remember(rt, node_id, old, new)
    urls = {n: _url(rt, n, new) for n, (_, new) in moves.items()}
    for node_id, (_, new) in moves.items():
        await follow._record(rt, node_id, new)
    recorded = json.loads(rt.store.meta("peers") or "{}") | urls
    await rt.write({"op": "meta", "key": "peers", "value": json.dumps(recorded)})
    for node_id, (old, new) in moves.items():
        # The machine's record says it before its own next report, for what is set up next.
        for host_id in _hosts(rt, [node_id]):
            host = rt.store.get("host", host_id)
            if host and host.get("address") == old:
                data = {**host, "address": new}
                await rt.write({"op": "put", "kind": "host", "id": host_id, "data": data})
        for doc in rt.store.list("workload"):  # a machine OpsTend made: its record too
            guest = doc.get("guest") or {}
            if guest.get("node") == node_id and guest.get("address") == old:
                data = {**doc, "guest": {**guest, "address": new}}
                await rt.write({"op": "put", "kind": "workload", "id": doc["id"], "data": data})
        rt.moved_reports.pop(node_id, None)
        rt.audit.record(
            approved_by,
            "cluster.address_followed",
            f"node/{node_id}",
            detail={"old": old, "new": new},
        )


# -- nobody leads and nobody answers ----------------------------------------


async def _search_when_lost(rt: Runtime, shown: list[tuple[str, int, str]]) -> None:
    now = time.monotonic()
    me = rt.config.node.id
    if rt.raft.leader_id == me:
        led = rt.raft.has_quorum
    else:
        led = rt.raft.clock() - rt.raft.leader_heard_at() < LOST
    if led:
        rt.moved_lost = 0.0
        return
    rt.moved_lost = rt.moved_lost or now
    if now - rt.moved_lost < LOST or now - rt.moved_searched < PAUSE:
        return
    others = {n: url for n, url in peers(rt).items() if n != me}
    reached = await asyncio.gather(
        *(guest_door._gets_through(rt, n, url) for n, url in others.items())
    )
    if not others or any(reached):
        return
    rt.moved_searched = now
    await search(rt, shown, sorted(others))


def _searched(shown: list[tuple[str, int, str]], route: str) -> list[ipaddress.IPv4Network]:
    """This node's own private networks on the card the default route leaves by."""
    found = []
    for address, prefix, card in shown:
        ip = ipaddress.IPv4Address(address)
        if card == route and any(ip in n for n in _PRIVATE):
            net = ipaddress.IPv4Network(f"{address}/{max(prefix, WIDEST)}", strict=False)
            if net not in found:
                found.append(net)
    return found


async def _open_port(address: str, port: int, limit: asyncio.Semaphore) -> str:
    async with limit:
        try:
            async with asyncio.timeout(1):
                _, writer = await asyncio.open_connection(address, port)
        except (OSError, TimeoutError):
            return ""
        writer.close()
        return address


async def search(rt: Runtime, shown: list[tuple[str, int, str]], missing: list[str]) -> None:
    """Which addresses of the own network answer on the cluster port with the certificate
    of a node that is missing."""
    own = {a for a, _, _ in shown}
    limit = asyncio.Semaphore(AT_ONCE)
    for net in _searched(shown, await follow._route_card(rt)):
        log.warning("no leader and no node answers: looking for the others in %s", net)
        ports = {n: urlsplit(_url(rt, n, "0.0.0.0")).port or CLUSTER_PORT for n in missing}  # noqa: S104
        for port in sorted(set(ports.values())):
            answering = await asyncio.gather(
                *(_open_port(str(a), port, limit) for a in net.hosts() if str(a) not in own)
            )
            for address in filter(None, answering):
                for node_id in [n for n in missing if ports[n] == port]:
                    if await _proven(rt, node_id, address):
                        log.warning("found %s at %s", one_line(node_id), one_line(address))
                        _hint(rt, node_id, address)
                        missing.remove(node_id)
                        break


# -- a person says where (`opstend node-address`) ----------------------------

SAID_FOR = 3600.0  # seconds a person's hint lasts


def command(config_path: str, node: str, address: str) -> int:
    """On one machine, as root: where this node dials another one for the next hour. The
    address counts only if that node answers there; the fleet's records stay as they are."""
    from opstend.cluster.node import Identity
    from opstend.config import Config
    from opstend.workloads.going_back import Reader

    if os.geteuid() != 0:
        print(tr("must run as root"), file=sys.stderr)
        return 1
    if not _ipv4(address):
        print(tr("Give an IPv4 address."), file=sys.stderr)
        return 1
    try:
        cfg = Config.load(config_path)
        data = Path(cfg.data_dir)
        nodes = Reader(data / "state.db").list("node")
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"{type(exc).__name__}: {one_line(exc)}", file=sys.stderr)
        return 1
    found = next((n for n in nodes if node in (n["id"], n.get("name"))), None)
    if found is None or found["id"] == cfg.node.id:
        names = ", ".join(str(n.get("name")) for n in nodes if n["id"] != cfg.node.id)
        print(tr("No other node has this name. There are: {names}", names=names), file=sys.stderr)
        return 1
    name = found.get("name") or found["id"]
    print(
        tr(
            "This machine asks {address} whether it is {node}. If it is, this machine alone "
            "dials it there for one hour. The fleet's records stay as they are: the new "
            "address is a job that you approve.",
            address=address,
            node=name,
        )
    )
    holder: Any = SimpleNamespace(identity=Identity(data))
    url = f"https://{address}:{cfg.listen.cluster.rpartition(':')[2]}"
    if not asyncio.run(guest_door._gets_through(holder, str(found["id"]), url)):
        print(tr("{node} does not answer at {address}.", node=name, address=address))
        return 1
    keep_hint(data, str(found["id"]), address, SAID_FOR)
    print(
        tr("{node} answers at {address}; this machine dials it there.", node=name, address=address)
    )
    return 0
