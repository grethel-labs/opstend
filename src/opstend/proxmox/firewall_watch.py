"""The watch after the first enabling of a datacenter or node firewall.

The proof before (`firewall_safe`) says what the rules will accept; OpsTend's own probe
(`FirewallWrite._probe`) says OpsTend still reaches what it uses. Neither sees a person
or a guest in another network: OpsTend cannot open a connection from there. So for a
while after the enabling OpsTend watches what the firewall really drops (its log, read by
the host's guard) and takes the change back as soon as a packet is dropped that must have
passed - management access from a network that keeps it, a service that stays open, the
VPN. A drop the change wanted (a port closed, a source not named) is counted, not acted on.

No drop in the window only means nobody was cut off who tried; it does not prove every
network gets through. What came through is listed: the networks new connections to a kept
port came from during the window.
"""

from __future__ import annotations

import ipaddress
from typing import Any

from opstend.proxmox.firewall_reach import address_of, endpoint
from opstend.proxmox.firewall_safe import Needs
from opstend.proxmox.firewall_services import Service, open_ones

WATCH = 120  # seconds the drops are watched after an enabling
POLL = 10  # seconds between two looks


# With `-a` also what closed a moment ago (TIME-WAIT): a short visit counts too, as far as
# the host's side closed it first.
CONNECTIONS = ["ss", "-Htna"]


def _within(address: str, networks: list[str]) -> str | None:
    """The first of `networks` that holds `address`."""
    found = address_of(address)
    if found is None:
        return None
    for net in networks:
        try:
            if found in ipaddress.ip_network(net, strict=False):
                return net
        except (ValueError, TypeError):
            continue
    return None


def _in(port: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= port <= b for a, b in spans)


def kept(src: str, proto: str, dport: int, needs: Needs, served: list[Service]) -> bool:
    """Whether a packet from `src` to `proto/dport` must pass after the change."""
    sources = needs.sources()
    if proto == "tcp" and _in(dport, needs.tcp()) and _within(src, sources):
        return True
    if proto == "udp" and _in(dport, needs.udp()) and _within(src, sources):
        return True
    if proto == "udp" and needs.vpn_port and dport == needs.vpn_port:
        return True
    for svc in open_ones(served):
        if svc.proto == proto and svc.port == dport:
            if not svc.networks or _within(src, svc.networks):
                return True
    return False


def unintended(
    drops: list[dict[str, Any]], needs: Needs, served: list[Service]
) -> list[dict[str, Any]]:
    """The drops that cut off what must stay reachable, once per source and port."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int]] = set()
    for d in drops:
        key = (str(d.get("src")), str(d.get("proto")), int(d.get("dport") or 0))
        if key in seen or not kept(*key, needs, served):
            continue
        seen.add(key)
        out.append(d)
    return out


def drops_text(drops: list[dict[str, Any]], limit: int = 5) -> str:
    shown = [f"{d['src']} → {d['proto']}/{d['dport']}" for d in drops[:limit]]
    more = len(drops) - len(shown)
    return ", ".join(shown) + (f" (+{more})" if more > 0 else "")


def _connections(text: str) -> set[tuple[str, int, str, int]]:
    out = set()
    for line in text.splitlines():
        cols = line.split()
        # SYN-RECV: half open, the answer may never have reached the other end.
        if len(cols) < 5 or cols[0] == "SYN-RECV":
            continue
        local, peer = endpoint(cols[3]), endpoint(cols[4])
        if local is None or peer is None:
            continue
        a, b = address_of(local[0]), address_of(peer[0])
        if a is not None and b is not None:
            out.add((str(a), local[1], str(b), peer[1]))
    return out


def _new_peers(
    before: str, after: str, needs: Needs, served: list[Service]
) -> list[tuple[str, str]]:
    """The other end of each new connection to a kept port, and its address: `ss -Htna`
    before the enabling and now."""
    out = []
    for _local, local_port, peer, _port in _connections(after) - _connections(before):
        found = address_of(peer)
        if found is None or found.is_loopback:
            continue
        if kept(peer, "tcp", local_port, needs, served):
            out.append((peer, str(ipaddress.ip_network(found))))
    return out


def came_from(before: str, after: str, needs: Needs, served: list[Service]) -> set[str]:
    """The networks (of `needs`, else the address) new connections came from."""
    peers = _new_peers(before, after, needs, served)
    return {_within(peer, needs.sources()) or alone for peer, alone in peers}


def _hosts(needs: Needs) -> set[Any]:
    return {address_of(n.split("/")[0]) for n in [*needs.nodes, *needs.members]}


def only_hosts(network: str, needs: Needs) -> bool:
    """Whether a network holds nothing but nodes of OpsTend or of the cluster: nobody
    there could be asked to sign in."""
    net = ipaddress.ip_network(network, strict=False)
    hosts = _hosts(needs)
    return net.num_addresses <= len(hosts) and all(address in hosts for address in net)


def reached_from(
    before: str, after: str, needs: Needs, served: list[Service], networks: list[str]
) -> set[str]:
    """Those of `networks` a new connection came from. One from a node of OpsTend or of
    the cluster says nothing about people."""
    hosts = _hosts(needs)
    peers = [p for p, _ in _new_peers(before, after, needs, served) if address_of(p) not in hosts]
    return {net for net in networks if any(_within(p, [net]) for p in peers)}
