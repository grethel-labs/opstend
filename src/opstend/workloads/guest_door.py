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
import socket
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from opstend.cluster.peers import peer_from_der
from opstend.logtext import one_line
from opstend.workloads import guest_reach

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.guests")

META = "node_doors"
FEATURE = "guest-door"  # in a node's feature list: it passes cluster ports on to its machines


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
        if guest.get("kind") == "libvirt-vm" and guest.get("node") and guest.get("address"):
            found[str(guest["node"])] = guest
    return {
        node_id: guest
        for node_id, guest in found.items()
        if node_id in nodes and guest.get("server") in nodes and guest["server"] != node_id
    }


def _resolved(address: str) -> list[str]:
    """The IP addresses behind what a node is recorded with."""
    try:
        return [str(ipaddress.ip_address(address))]
    except ValueError:
        pass
    try:
        return sorted({str(found[4][0]) for found in socket.getaddrinfo(address, None)})
    except (OSError, UnicodeError):
        return []


def _listen(address: str) -> str:
    """The server's address to listen on; the forwarder's rules are for IPv4."""
    return next((a for a in _resolved(address) if "." in a), "")


def _sources(
    rt: Runtime, guests: dict[str, dict[str, Any]], node_id: str, seen: dict[str, str]
) -> list[str]:
    server = guests[node_id]["server"]
    peers = json.loads(rt.store.meta("peers") or "{}")
    found: set[str] = set()
    for other in rt.store.list("node"):
        if other["id"] == node_id:
            continue
        if other["id"] in guests:
            # It comes with its server's address, except to a machine on the same server.
            if guests[other["id"]]["server"] == server:
                found.update(_resolved(str(guests[other["id"]]["address"])))
            continue
        for address in (other.get("address"), urlsplit(peers.get(other["id"], "")).hostname):
            found.update(_resolved(str(address)) if address else [])
        found.update(_resolved(seen[other["id"]]) if other["id"] in seen else [])
    return sorted(found)


def record(store: Any, node_id: str) -> dict[str, Any]:
    """What is known of the port that leads to this node; {} without one."""
    return _records(store).get(node_id) or {}


def state(store: Any, node_id: str) -> dict[str, Any] | None:
    """Why the leader does not get through to that node's port; None while it does."""
    found = record(store, node_id)
    if not found.get("unreached"):
        return None
    return {"server": found["server"], "shut": bool(found.get("shut"))}


def can(store: Any, server: str) -> bool:
    return FEATURE in ((store.get("node", server) or {}).get("features") or [])


def _records(store: Any) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = json.loads(store.meta(META) or "{}")
    return found


def kept_shut(store: Any) -> dict[str, str]:
    """Nodes whose port a firewall of the server still keeps shut: node id -> server."""
    return {k: v["server"] for k, v in _records(store).items() if v.get("shut")}


async def _ask(rt: Runtime, server: str, **request: Any) -> dict[str, Any]:
    node = rt.store.get("node", server) or {}
    side, _host = guest_reach.side_of(rt, str(node.get("host_id") or ""))
    return await guest_reach.ask(side, **request)


async def _save(rt: Runtime, node_id: str, record: dict[str, Any] | None) -> None:
    records = _records(rt.store)  # read again: others were written while the server worked
    if record is None:
        records.pop(node_id, None)
    else:
        records[node_id] = record
    await rt.write({"op": "meta", "key": META, "value": json.dumps(records, sort_keys=True)})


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
                found.hostname, found.port, ssl=rt.identity.client_context()
            )
        der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
        return peer_from_der(der).node_id == node_id
    except (OSError, TimeoutError, ValueError):
        return False
    finally:
        if writer is not None:
            writer.close()


async def _point(rt: Runtime, node_id: str, record: dict[str, Any]) -> None:
    """Point the fleet at the port, once it is known to lead to the node. Until then the
    address it had stays, so that it runs on as before."""
    url = f"https://{record['listen']}:{record['port']}"
    peers = json.loads(rt.store.meta("peers") or "{}")
    through = peers.get(node_id) == url and not record.get("unreached")
    through = through or await _gets_through(rt, node_id, url)
    if through == bool(record.get("unreached")):
        current = _records(rt.store).get(node_id)
        if current:
            await _save(rt, node_id, {**current, "unreached": not through})
    if not through:
        return
    peers = json.loads(rt.store.meta("peers") or "{}")  # read again after the wait
    if peers.get(node_id) != url:
        peers[node_id] = url
        await rt.write({"op": "meta", "key": "peers", "value": json.dumps(peers)})


async def _keep(
    rt: Runtime, guests: dict[str, dict[str, Any]], node_id: str, approved: bool
) -> None:
    guest, old = guests[node_id], _records(rt.store).get(node_id) or {}
    server = str(guest["server"])
    if not can(rt.store, server):  # an earlier version, until it is updated
        return
    listen = _listen(str((rt.store.get("node", server) or {}).get("address") or ""))
    if not listen:
        log.warning("no IPv4 address for the server of %s", one_line(node_id))
        return
    # What a node was seen from stays until it leaves: a new leader has seen nobody yet.
    nodes = {n["id"] for n in rt.store.list("node")}
    seen = {**old.get("seen", {}), **rt.seen_from}
    seen = {k: v for k, v in seen.items() if k in nodes and k not in guests}
    wanted = {
        "server": server,
        "listen": listen,
        "target": str(guest["address"]),
        "sources": _sources(rt, guests, node_id, seen),
        "approved": approved or bool(old.get("approved")),
    }
    if all(old.get(k) == v for k, v in wanted.items()):
        await _point(rt, node_id, old)
        return
    taken = [int(v["port"]) for k, v in _records(rt.store).items() if k != node_id]
    found = await _ask(
        rt,
        server,
        action="node-open",
        workload=node_id,
        listen=listen,
        listen_port=int(old.get("port") or 0),
        target=wanted["target"],
        sources=wanted["sources"],
        taken=taken,
        open_port=wanted["approved"],
    )
    record = {
        **wanted,
        "seen": seen,
        "port": int(found["port"]),
        # A firewall is there and nothing of ours or of the person's was opened in it.
        "shut": bool(found.get("firewall")) and not found.get("opened") and not wanted["approved"],
    }
    await _save(rt, node_id, record)
    await _point(rt, node_id, record)


async def open_new(rt: Runtime, node_id: str, server: str, address: str) -> None:
    """The port of a machine just made, before the fleet first needs to reach it. The job
    that makes it was approved with what it opens."""
    guests = guests_behind_nat(rt.store)
    guests[node_id] = {"server": server, "address": address}
    await _keep(rt, guests, node_id, approved=True)


async def reconcile(rt: Runtime, approved: frozenset[str] = frozenset()) -> None:
    """Every such node has its port, with the addresses of today; one that is gone loses it.
    A server that cannot be asked now is asked again next time. `approved`: nodes whose port
    a person, or the job that made their machine, allowed to be opened in a firewall."""
    guests = guests_behind_nat(rt.store)
    for node_id, record in _records(rt.store).items():
        if node_id not in guests:
            try:
                await _ask(rt, record["server"], action="node-close", workload=node_id)
            except Exception as exc:
                if rt.store.get("node", record["server"]) is not None:
                    log.info("closing the port of %s: %s", one_line(node_id), one_line(exc))
                    continue  # its server is in the fleet: try again
            await _save(rt, node_id, None)
    for node_id in guests:
        try:
            await _keep(rt, guests, node_id, node_id in approved)
        except Exception as exc:
            log.info("the port of %s: %s", one_line(node_id), one_line(exc))
