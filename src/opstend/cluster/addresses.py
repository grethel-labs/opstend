"""Where a node is reached (#923). A node is installed with an address in its
configuration file. Once a change of address was confirmed and applied, the cluster's
record of it counts instead, on every node and after every restart."""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Collection, Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

META = "followed_addresses"  # node id -> the confirmed address
HISTORY = "address_moves"  # node id -> [[time, old, new], …]
PUSH = "push_subscription"  # documents: the browsers that are sent messages (`webpush`)


def of(store: Any, node_id: str, configured: str) -> str:
    found: dict[str, str] = json.loads(store.meta(META) or "{}")
    return found.get(node_id) or configured


def forgotten(store: Any, node_id: str) -> dict[str, str]:
    """What has to be written so that nothing followed counts for `node_id` any more: it
    was restored, removed or joined anew, and says itself where it is reached."""
    changed = {}
    for key in (META, HISTORY):
        found = json.loads(store.meta(key) or "{}")
        if found.pop(node_id, None) is not None:
            changed[key] = json.dumps(found)
    return changed


# Documents whose addresses belong to something else than the node that moved. What is
# configured there (a router's or hypervisor's management, VPN addresses) is read from
# whatever text holds it: better one address too many than one too few.
_WHOLE = ("network", "device", "guest", "workload", "vpn", "integration", "network_source")
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")


def _inside(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield from _IPV4.findall(value)
    elif isinstance(value, dict):
        for one in value.values():
            yield from _inside(one)
    elif isinstance(value, list):
        for one in value:
            yield from _inside(one)


def taken(
    store: Any,
    node_id: str,
    *,
    gateway: str = "",
    dns: Iterable[str] = (),
    gone: Collection[str] = (),
) -> set[str]:
    """Addresses the node `node_id` must never be pointed at: everything else the fleet
    knows of, and the gateway and DNS servers its server uses. `gone`: nodes proven to
    have moved, whose recorded addresses are free again."""
    nodes = store.list("node")
    own = next((n.get("host_id") for n in nodes if n["id"] == node_id), None)
    found = {a for a in (gateway, *dns) if a}
    left = {node_id, *gone}
    found.update(str(n.get("address") or "") for n in nodes if n["id"] not in left)
    peers: dict[str, str] = json.loads(store.meta("peers") or "{}")
    found.update(urlsplit(url).hostname or "" for n, url in peers.items() if n not in left)
    hosts = {own, *(n.get("host_id") for n in nodes if n["id"] in gone)}
    found.update(str(h.get("address") or "") for h in store.list("host") if h["id"] not in hosts)
    for kind in _WHOLE:
        found.update(_inside(store.list(kind)))
    return found - {""}


def refusal(new: str, old: str, network: str, taken: set[str]) -> str:
    """Why `new` is not taken over by itself; "" where it may. `network`: the one the old
    address is in, as the server sees it. "never": no node can have it. "taken": it is
    something else's. "other-network": a person says whether it is meant."""
    try:
        ip = ipaddress.IPv4Address(new)
        lan = ipaddress.IPv4Network(network, strict=False)
    except ValueError:
        return "never"
    special = ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified
    if special or (ip in lan and ip in (lan.network_address, lan.broadcast_address)):
        return "never"
    if new in taken:
        return "taken"
    if ip not in lan or ipaddress.IPv4Address(old) not in lan:
        return "other-network"
    return ""


def _ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def repointed(
    docs: Iterable[dict[str, Any]], moves: Mapping[str, str], held: Iterable[str] = ()
) -> list[dict[str, Any]]:
    """The subscriptions whose `origin` is the IP address a node left (`moves`: old to new),
    with the new one; scheme and port stay. A name stays, and so does an address some node
    holds now (`held`)."""
    taken = {_ip(a) for a in held}
    wanted = {ip: new for old, new in moves.items() if (ip := _ip(old)) and ip not in taken}
    changed = []
    for doc in docs:
        try:
            parts = urlsplit(doc["origin"])
            ip, port = _ip(parts.hostname or ""), parts.port
        except (KeyError, TypeError, ValueError, AttributeError):
            continue  # one unreadable subscription stops neither a recovery nor a follow
        if ip is None or ip not in wanted:
            continue
        host = f"[{wanted[ip]}]" if ":" in wanted[ip] else wanted[ip]
        if port is not None:
            host = f"{host}:{port}"
        changed.append({**doc, "origin": f"{parts.scheme}://{host}"})
    return changed
