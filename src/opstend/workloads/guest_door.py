"""A node inside a virtual machine on libvirt is behind NAT: only its server reaches it.
The server passes a port of its own on to the node's cluster port (`host_forward`,
`node-open`), and the fleet reaches the node there (#926).

Who may come through is built from what the fleet itself knows: the addresses the nodes are
recorded with, and the addresses their heartbeats really arrive from. A node in such a
machine only counts with the address its server gave it. Who a caller is, the cluster port
still decides by the certificate alone."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from opstend.cluster.consensus import Role
from opstend.cluster.peers import peer_from_der
from opstend.core import inflight
from opstend.logtext import one_line
from opstend.workloads import guest_reach
from opstend.workloads.backends import traits_of
from opstend.workloads.host_forward import NODE_PORTS

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.guests")

META = "node_doors"
FEATURE = "guest-door"  # in a node's feature list: it passes cluster ports on to its machines
RECHECK_S = 300.0  # how often a way that works, or one known to be shut, is looked at again
MISSES = 3  # probes in a row that do not get through before a working way counts as broken
KEPT_ADDRESSES = 8  # per name: what it has resolved to lately
_now = time.monotonic


@dataclass
class Doors:
    """What a leader keeps in mind about the ways; nothing that another one needs."""

    saving: asyncio.Lock = field(default_factory=asyncio.Lock)
    # One thing at a time per server, which alone knows its free ports; a server that
    # hangs holds up only its own machines.
    servers: dict[str, asyncio.Lock] = field(default_factory=dict)
    tasks: set[asyncio.Task[None]] = field(default_factory=set)
    missed: dict[str, int] = field(default_factory=dict)  # node -> probes in a row
    looked: dict[str, float] = field(default_factory=dict)  # node -> when last settled

    def server(self, node_id: str) -> asyncio.Lock:
        return self.servers.setdefault(node_id, asyncio.Lock())


def guests_behind_nat(store: Any) -> dict[str, dict[str, Any]]:
    """The nodes that run in a virtual machine on libvirt: node id -> its server's node and
    its address there. From the port it has, and, newer, from its application's record."""
    nodes = {n["id"] for n in store.list("node")}
    found = {
        node_id: {"server": record["server"], "address": record["target"]}
        for node_id, record in _records(store).items()
    }
    for doc in store.list("workload"):
        guest = doc.get("guest") or {}
        behind = traits_of(guest.get("kind") or "").behind_server
        if behind and guest.get("node") and guest.get("address"):
            found[str(guest["node"])] = guest
    return {
        node_id: guest
        for node_id, guest in found.items()
        if node_id in nodes and guest.get("server") in nodes and guest["server"] != node_id
    }


def _ip(address: str) -> str:
    try:
        return str(ipaddress.ip_address(address))
    except ValueError:
        return ""


async def _lookup(name: str) -> list[str]:
    async with asyncio.timeout(2):  # a DNS server that hangs must not hold the leader
        found = await asyncio.get_running_loop().getaddrinfo(name, None)
    return sorted({str(one[4][0]) for one in found})


async def _resolve(names: Iterable[str], known: dict[str, list[str]]) -> dict[str, list[str]]:
    """The addresses behind the names nodes are recorded with. A name keeps what it had
    before: DNS may be away for a while, or give one of several addresses at a time."""
    found: dict[str, list[str]] = {}
    for name in sorted({n for n in names if n and not _ip(n)}):
        try:
            answer = await _lookup(name)
        except (OSError, UnicodeError, TimeoutError):
            answer = []
        had = known.get(name) or []
        found[name] = [*had, *(a for a in answer if a not in had)][-KEPT_ADDRESSES:]
    return found


def _addresses(name: str, resolved: dict[str, list[str]]) -> list[str]:
    return [_ip(name)] if _ip(name) else resolved.get(name, [])


async def _listen(address: str, had: str) -> str:
    """The server's address to listen on; the forwarder's rules are for IPv4. The one in
    use stays while the server's name still gives it, or gives nothing."""
    if _ip(address):
        answer = [_ip(address)]
    else:
        try:
            answer = await _lookup(address) if address else []
        except (OSError, UnicodeError, TimeoutError):
            return had
    found = [a for a in answer if "." in a]
    return had if had in found else next(iter(found), "")


def _recorded(rt: Runtime, guests: dict[str, dict[str, Any]], node_id: str) -> list[str]:
    """What the other nodes are recorded with, as an address or a name. A node in a machine
    comes with its server's address, except to a machine on the same server."""
    server = guests[node_id]["server"]
    peers = json.loads(rt.store.meta("peers") or "{}")
    found: list[str] = []
    for other in rt.store.list("node"):
        if other["id"] == node_id:
            continue
        if other["id"] in guests:
            if guests[other["id"]]["server"] == server:
                found.append(str(guests[other["id"]]["address"]))
            continue
        url_host = urlsplit(peers.get(other["id"], "")).hostname
        found += [str(a) for a in (other.get("address"), url_host) if a]
    return found


def record(store: Any, node_id: str) -> dict[str, Any]:
    """What is known of the port that leads to this node; {} without one."""
    return _records(store).get(node_id) or {}


def state(store: Any, node_id: str, leader: str = "") -> dict[str, Any] | None:
    """What stands in the way to that node's port; None while nothing does. `unreached`:
    the leader does not get through. A leader on the server itself always does, past its
    firewall: then a shut one counts for the other nodes. `shut`: a firewall of the server
    is in the way; `open`: and a job can open it."""
    found = record(store, node_id)
    unreached = bool(found.get("unreached"))
    refused = bool(found.get("refused"))  # by a rule of a person: theirs to change
    shut = refused or bool(found.get("shut"))
    others = (
        shut
        and leader == found["server"]
        and any(n["id"] not in (node_id, leader) for n in store.list("node"))
    )
    if not (unreached or others):
        return None
    return {
        "server": found["server"],
        "shut": shut,
        "open": shut and not refused,
        "unreached": unreached,
    }


def can(store: Any, server: str) -> bool:
    return FEATURE in ((store.get("node", server) or {}).get("features") or [])


def _records(store: Any) -> dict[str, dict[str, Any]]:
    """By node id; a way left behind on an earlier server as "node@server"."""
    found: dict[str, dict[str, Any]] = json.loads(store.meta(META) or "{}")
    return found


async def _ask(rt: Runtime, server: str, **request: Any) -> dict[str, Any]:
    node = rt.store.get("node", server) or {}
    side, _host = guest_reach.side_of(rt, str(node.get("host_id") or ""))
    return await guest_reach.ask(side, **request)


async def _save(rt: Runtime, changes: dict[str, dict[str, Any] | None]) -> None:
    async with rt.doors.saving:  # read and written as one: servers answer at any time
        records = _records(rt.store)
        for key, found in changes.items():
            if found is None:
                records.pop(key, None)
            else:
                records[key] = found
        value = json.dumps(records, sort_keys=True)
        await rt.write({"op": "meta", "key": META, "value": value})


async def _set(rt: Runtime, node_id: str, **fields: Any) -> None:
    current = _records(rt.store).get(node_id)
    if current and any(current.get(k) != v for k, v in fields.items()):
        await _save(rt, {node_id: {**current, **fields}})


async def _gets_through(rt: Runtime, node_id: str, url: str) -> bool:
    """Whether the leader reaches that node there: a TLS connection that answers with the
    node's own certificate."""
    if rt.identity is None:
        return False
    found = urlsplit(url)
    writer = None
    try:
        async with asyncio.timeout(3):
            _reader, writer = await asyncio.open_connection(
                found.hostname, found.port, ssl=rt.identity.client_context(node_id)
            )
        der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
        return peer_from_der(der).node_id == node_id
    except (OSError, TimeoutError, ValueError):
        return False
    finally:
        if writer is not None:
            writer.close()


def _url(found: dict[str, Any]) -> str:
    return f"https://{found['listen']}:{found['port']}"


async def _point(rt: Runtime, node_id: str, url: str) -> None:
    async with rt.doors.saving:
        peers = json.loads(rt.store.meta("peers") or "{}")
        if peers.get(node_id) != url:
            peers[node_id] = url
            await rt.write({"op": "meta", "key": "peers", "value": json.dumps(peers)})


async def _through(rt: Runtime, node_id: str, found: dict[str, Any]) -> None:
    """It gets through: point the fleet there, and look again later."""
    rt.doors.missed.pop(node_id, None)
    rt.doors.looked[node_id] = _now()
    await _set(rt, node_id, unreached=False)
    await _point(rt, node_id, _url(found))


def _taken(rt: Runtime, server: str, node_id: str) -> list[int]:
    """Ports on that server the node must not get: other nodes' ways, and what
    applications there publish, also while stopped."""
    records = _records(rt.store)
    found = {
        int(v["port"])
        for k, v in records.items()
        if k != node_id and v.get("server") == server and v.get("port")
    }
    host = (rt.store.get("node", server) or {}).get("host_id")
    for doc in rt.store.list("workload"):
        if host and doc.get("host_id") == host:
            moved = doc.get("host_ports") or {}
            found.update(int(p) for p in moved.values())
            for service in doc.get("services") or []:
                for port in service.get("ports") or []:
                    own = port.get("container")
                    found.add(int(moved.get(f"{own}/{port.get('protocol', 'tcp')}", own)))
    return sorted(p for p in found if p in NODE_PORTS)


def _still(rt: Runtime, key: str, was: dict[str, Any] | None) -> bool:
    """Whether what was read before a wait may still be acted on: this node still leads,
    and nobody wrote that way meanwhile. A later leader's word counts."""
    return rt.raft.role == Role.LEADER and _records(rt.store).get(key) == was


async def _probe(rt: Runtime, node_id: str, url: str, guard: bool) -> bool | None:
    """`_gets_through`; None where the answer is no longer this round's to act on."""
    was = _records(rt.store).get(node_id)
    found = await _gets_through(rt, node_id, url)
    return found if not guard or _still(rt, node_id, was) else None


async def _keep(
    rt: Runtime, guests: dict[str, dict[str, Any]], node_id: str, approved: bool
) -> None:
    """With the server's lock held. `approved` calls are a job's, which finishes what it
    began also when the lead moved (as before); the leader's own round gives up then."""
    guest = guests[node_id]
    server = str(guest["server"])
    if not can(rt.store, server):  # an earlier version, until it is updated
        return
    records = _records(rt.store)
    old = records.get(node_id) or {}
    if old and old["server"] != server:  # the way through the old server is closed
        await _save(rt, {f"{node_id}@{old['server']}": old, node_id: None})
        old = {}
    if f"{node_id}@{server}" in records:  # back where it was: that way is wanted again
        old = old or records[f"{node_id}@{server}"]
        await _save(rt, {f"{node_id}@{server}": None})
    address = str((rt.store.get("node", server) or {}).get("address") or "")
    listen = await _listen(address, str(old.get("listen") or ""))
    if not listen:
        log.warning("no IPv4 address for the server of %s", one_line(node_id))
        return
    # What a node was seen from stays until it leaves: a new leader has seen nobody yet.
    nodes = {n["id"] for n in rt.store.list("node")}
    seen = {**old.get("seen", {}), **rt.seen_from}
    seen = {k: v for k, v in seen.items() if k in nodes and k not in guests}
    recorded = _recorded(rt, guests, node_id)
    resolved = await _resolve(recorded, old.get("resolved") or {})
    sources = {a for name in recorded for a in _addresses(name, resolved)}
    sources.update(a for v in seen.values() if (a := _ip(v)))
    wanted = {
        "server": server,
        "listen": listen,
        "target": str(guest["address"]),
        "sources": sorted(sources),
        "approved": approved or bool(old.get("approved")),
    }
    memory = {"seen": seen, "resolved": resolved}
    if all(old.get(k) == v for k, v in wanted.items()):
        if any(old.get(k) != v for k, v in memory.items()):
            await _set(rt, node_id, **memory)
        # Now and then, and at the third miss, the server is asked again: it puts back a
        # forwarder or a rule that is gone, also one the leader itself does not need.
        peers = json.loads(rt.store.meta("peers") or "{}")
        works = not old.get("unreached") and peers.get(node_id) == _url(old)
        if _now() - rt.doors.looked.setdefault(node_id, _now()) < RECHECK_S:
            # One a firewall keeps shut is tried every round: the leader may be another now.
            if works and not old.get("shut") and not rt.doors.missed.get(node_id):
                return
            through = await _probe(rt, node_id, _url(old), not approved)
            if through is None:
                return
            if through:
                await _through(rt, node_id, old)
                return
            missed = rt.doors.missed[node_id] = rt.doors.missed.get(node_id, 0) + 1
            if not works or missed > MISSES:
                await _set(rt, node_id, unreached=True)
            if missed != MISSES:
                return
    was = _records(rt.store).get(node_id)
    found = await _ask(
        rt,
        server,
        action="node-open",
        workload=node_id,
        listen=listen,
        listen_port=int(old.get("port") or 0),
        target=wanted["target"],
        sources=wanted["sources"],
        taken=_taken(rt, server, node_id),
        open_port=wanted["approved"],
    )
    if not approved and not _still(rt, node_id, was):
        return
    there = bool(found.get("firewall"))
    made = {
        **wanted,
        **memory,
        "port": int(found["port"]),
        "unreached": bool(old.get("unreached")),
        # Nothing of ours or of the person's was opened in a firewall that is there, or a
        # rule of the person's refuses.
        "shut": there and not found.get("opened") and not wanted["approved"],
        "refused": there and bool(found.get("refused")),
    }
    await _save(rt, {node_id: made})
    rt.doors.looked[node_id] = _now()
    through = await _probe(rt, node_id, _url(made), not approved)
    if through is None:
        return
    if through:
        await _through(rt, node_id, made)
        return
    missed = rt.doors.missed[node_id] = rt.doors.missed.get(node_id, 0) + 1
    pointed = json.loads(rt.store.meta("peers") or "{}").get(node_id) == _url(made)
    if not pointed or missed >= MISSES:  # one miss of a working way says nothing yet
        await _set(rt, node_id, unreached=True)


async def open_new(rt: Runtime, node_id: str, server: str, address: str) -> None:
    """The port of a machine just made, before the fleet first needs to reach it. The job
    that makes it was approved with what it opens."""
    # Also when another leader has the job by now: without it nobody reaches the machine,
    # and nothing is taken away but an earlier way to this same node.
    with inflight.apart():
        async with rt.doors.server(server):
            guests = guests_behind_nat(rt.store)
            guests[node_id] = {"server": server, "address": address}
            await _keep(rt, guests, node_id, approved=True)


async def _round(rt: Runtime, server: str, approved: frozenset[str]) -> None:
    """The ways through one server: every machine there has its own, with the addresses of
    today; a node that is gone, or went to another server, loses it."""
    async with rt.doors.server(server):
        guests = guests_behind_nat(rt.store)
        for key, found in _records(rt.store).items():
            if found["server"] != server or key in guests:
                continue
            try:
                node_id = key.partition("@")[0]
                await _ask(rt, server, action="node-close", workload=node_id)
            except Exception as exc:
                if rt.store.get("node", server) is not None:
                    log.info("closing the port of %s: %s", one_line(key), one_line(exc))
                    continue  # its server is in the fleet: try again
            if not _still(rt, key, found):
                continue
            rt.doors.missed.pop(key, None)
            await _save(rt, {key: None})
        for node_id, guest in guests.items():
            if guest["server"] != server:
                continue
            try:
                await _keep(rt, guests, node_id, node_id in approved)
            except Exception as exc:
                log.info("the port of %s: %s", one_line(node_id), one_line(exc))


def _servers(rt: Runtime) -> list[str]:
    found = {str(g["server"]) for g in guests_behind_nat(rt.store).values()}
    return sorted(found | {str(v["server"]) for v in _records(rt.store).values()})


async def reconcile(rt: Runtime, approved: frozenset[str] = frozenset()) -> None:
    """A round over every server, waited for. A server that cannot be asked now is asked
    again next time. `approved`: nodes whose port a person, or the job that made their
    machine, allowed to be opened in a firewall."""
    only = {str(g["server"]) for n, g in guests_behind_nat(rt.store).items() if n in approved}
    await asyncio.gather(*(_round(rt, s, approved) for s in _servers(rt) if not only or s in only))


def tick(rt: Runtime) -> None:
    """The leader's round, beside its other work: a server that hangs may take minutes. One
    still at work is left to finish."""
    for server in _servers(rt):
        if rt.doors.server(server).locked():
            continue
        task = asyncio.create_task(_round(rt, server, frozenset()))
        rt.doors.tasks.add(task)
        task.add_done_callback(rt.doors.tasks.discard)
