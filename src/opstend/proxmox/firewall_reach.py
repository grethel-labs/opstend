"""Who reaches a Proxmox host today, so that turning its firewall on does not cut them off.

Before the first enabling of a datacenter or node firewall, management access (SSH, the
web interface, VNC, OpsTend's own ports) must stay open for everybody who uses it - not
only for the network the person approving the job happens to sit in. Seen live: the
owner, working from another VLAN, was cut off; so were the lab and guest networks behind
the host. This module finds them from what OpsTend knows itself, read-only:

* the addresses people signed in to OpsTend from in the last 30 days (`session.login` in
  the audit log). Each node keeps its own log of who signed in on it, so every node is
  asked (`sign_ins`), and one that does not answer is named;
* the addresses somebody signed in to the hosts from over SSH in the last 30 days (their
  journal), so that it does not matter who is connected at this moment;
* the peers connected to a management port of the hosts right now (`ss -Htn`);
* the networks the hosts are attached to, and what they route through them (guest, lab
  and container bridges, OpsTend's VPN, a Directory behind a guest router).

An address inside a network a network source knows (a UniFi VLAN, say) stands for that
network, unless the network is isolated (a guest network): there only the address. Each
`Reach` says why it is there; the preview shows it. A public address (`public`) is found
as well, but gets no management access by itself (`firewall_job.build`): who opens OpsTend
under its public name arrives at the host from the entry's tunnel, and the address of a
home line or a phone belongs to somebody else tomorrow.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from opstend.i18n import tr

log = logging.getLogger("opstend.proxmox.firewall.reach")

CONNECTIONS = ["ss", "-Htn"]
INTERFACES = ["ip", "-j", "-4", "addr"]
ROUTES = ["ip", "-j", "-4", "route"]
# What Proxmox and OpsTend's people use on a host: SSH, the web interface, its proxy, VNC.
MANAGEMENT = ((22, 22), (8006, 8006), (3128, 3128), (5900, 5999))
LOGINS = 2000  # how many audit entries about users are looked at
DAYS = 30  # how long a sign-in counts
# Who signed in over SSH: only what sshd's own unit wrote, not what a user could log.
SSH_LOGINS = ["journalctl", "-q", "--no-pager", "-u", "ssh.service", "--since", f"-{DAYS}days",
              "-g", "^Accepted ", "-o", "cat"]  # fmt: skip
_ACCEPTED = re.compile(r"^Accepted \S+ for .* from (\S+) port \d+(?: |$)")
TIMEOUT = 20.0
SIGN_INS = "/cluster/sign-ins"  # what a node answers another one: `signed_in_from`
ASK = httpx.Timeout(5.0, connect=2.0)  # the page asks again with every network added

Net = ipaddress.IPv4Network | ipaddress.IPv6Network


@dataclass(frozen=True)
class Reach:
    network: str
    why: str
    seen: str | None = None  # when somebody last signed in to OpsTend from there
    signed: bool = False  # somebody signed in from there, to OpsTend or a host


def ports(own: Iterable[int]) -> list[tuple[int, int]]:
    """The management ports: Proxmox's and OpsTend's own (`own`)."""
    return sorted({*MANAGEMENT, *((p, p) for p in own)})


def known_networks(docs: Iterable[dict[str, Any]]) -> list[tuple[Net, str, bool]]:
    """(network, name, isolated) of what network sources report (`network` documents);
    UniFi gives a subnet as the gateway's address with the prefix."""
    out = []
    for doc in docs:
        try:
            net = ipaddress.ip_network(str(doc.get("subnet") or ""), strict=False)
        except ValueError:
            continue
        out.append((net, str(doc.get("name") or net), bool(doc.get("isolated"))))
    return sorted(out, key=lambda n: -n[0].prefixlen)  # the narrowest first


def address_of(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    text = text.strip().strip("[]")
    try:
        found = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(found, ipaddress.IPv6Address) and found.ipv4_mapped:
        found = found.ipv4_mapped
    return found


def widen(address: str, networks: list[tuple[Net, str, bool]]) -> tuple[str, str] | None:
    """The network that stays open for `address`, and its name ("" for the address alone).
    None for what is no source (loopback, unspecified)."""
    found = address_of(address)
    if found is None or found.is_loopback or found.is_unspecified:
        return None
    for net, name, isolated in networks:
        if found.version == net.version and found in net and not isolated:
            return str(net), name
    return str(ipaddress.ip_network(found)), ""


def public(network: str) -> bool:
    """Whether this is an address (or network) of the internet."""
    return ipaddress.ip_network(network, strict=False).is_global


def only_attached(why: str) -> bool:
    """Whether a network is there only because the host is in it, not for a person."""
    return why == tr("a network of the host")


def ssh_logins(text: str) -> list[str]:
    """The addresses sshd accepted a sign-in from (`SSH_LOGINS`), in order, once each."""
    found = (m.group(1) for m in map(_ACCEPTED.match, text.splitlines()) if m)
    return list(dict.fromkeys(found))


def endpoint(text: str) -> tuple[str, int] | None:
    host, _, port = text.rpartition(":")
    try:
        return host, int(port)
    except ValueError:
        return None


def management_peers(text: str, management: list[tuple[int, int]]) -> list[str]:
    """The addresses connected to a management port (`ss -Htn`), in order, once each."""
    out: list[str] = []
    for line in text.splitlines():
        cols = line.split()
        if len(cols) < 5:
            continue
        local, peer = endpoint(cols[3]), endpoint(cols[4])
        if local is None or peer is None or not any(a <= local[1] <= b for a, b in management):
            continue
        found = address_of(peer[0])
        if found is not None and not found.is_loopback and str(found) not in out:
            out.append(str(found))
    return out


def attached(links: str, routes: str) -> list[str]:
    """The networks of the host's interfaces (not loopback), and the networks it routes
    through them to a gateway in one of them - collapsed."""
    nets: list[ipaddress.IPv4Network] = []
    try:
        for link in json.loads(links or "[]"):
            for a in link.get("addr_info") or []:
                iface = ipaddress.ip_interface(f"{a['local']}/{a.get('prefixlen', 32)}")
                if not iface.ip.is_loopback and iface.version == 4:
                    nets.append(iface.network)
        for route in json.loads(routes or "[]"):
            dst, via = route.get("dst"), route.get("gateway")
            if not dst or dst == "default" or not via:
                continue
            gateway = ipaddress.ip_address(via)
            if any(gateway in n for n in nets):
                nets.append(ipaddress.ip_network(dst, strict=False))  # type: ignore[arg-type]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        log.info("could not read the host's networks: %s", exc)
    return [str(n) for n in ipaddress.collapse_addresses(nets)]


async def _ask(runner: Any, argv: list[str]) -> str:
    seen = await asyncio.wait_for(runner.run(argv, check=False, timeout=TIMEOUT), TIMEOUT)
    if seen.code != 0:
        raise OSError(f"{argv[0]} failed")
    return str(seen.stdout)


async def _history(runner: Any) -> list[str]:
    """Who signed in to one host over SSH lately; nothing if its journal does not say."""
    try:
        return ssh_logins(await _ask(runner, SSH_LOGINS))
    except (OSError, TimeoutError) as exc:  # also when nothing matched
        log.info("could not read who signed in to a host over SSH: %s", exc)
        return []


async def _host(
    runner: Any, management: list[tuple[int, int]]
) -> tuple[list[str], list[str], list[str]]:
    """(peers of management ports, SSH sign-ins lately, attached networks) of one host;
    nothing if it cannot be asked."""
    logins = await _history(runner)
    try:
        connected, links, routes = await asyncio.gather(
            _ask(runner, CONNECTIONS), _ask(runner, INTERFACES), _ask(runner, ROUTES)
        )
    except (OSError, TimeoutError) as exc:
        log.info("could not ask a host who reaches it: %s", exc)
        return [], logins, []
    return management_peers(connected, management), logins, attached(links, routes)


def signed_in_from(audit: Any) -> dict[str, str]:
    """The addresses people signed in to OpsTend from in the last `DAYS`, newest first,
    each with the last time."""
    out: dict[str, str] = {}
    oldest = (datetime.now(UTC) - timedelta(days=DAYS)).isoformat()
    try:
        entries = audit.entries(limit=LOGINS, target="user")
    except Exception as exc:  # the audit log is a help here, never a reason to fail
        log.info("could not read the sign-ins: %s", exc)
        return out
    for entry in entries:
        if entry.get("action") != "session.login" or entry.get("outcome") != "ok":
            continue
        if str(entry.get("at") or oldest) < oldest:
            continue
        address = str((entry.get("detail") or {}).get("from") or "")
        if address and address not in out:
            out[address] = str(entry.get("at") or "")
    return out


async def sign_ins(rt: Any) -> tuple[dict[str, str], list[str]]:
    """Where people signed in to OpsTend from, on any of its nodes: address -> last time;
    and the nodes that did not say (switched off, or of an earlier version)."""
    found = signed_in_from(rt.audit)
    if rt.identity is None:  # alone, or the demo
        return found, []
    me = rt.config.node.id
    peers = json.loads(rt.store.meta("peers") or "{}")
    others = {str(n["id"]): str(n.get("name") or n["id"]) for n in rt.store.list("node")}
    others.pop(me, None)

    async def ask(node: str) -> dict[str, Any] | None:
        try:
            context = rt.identity.client_context(node)
            async with httpx.AsyncClient(verify=context, timeout=ASK) as client:
                answer = await client.post(f"{peers[node]}{SIGN_INS}")
            answer.raise_for_status()
            said = answer.json()["addresses"]
        except (KeyError, TypeError, ValueError, OSError, httpx.HTTPError) as exc:
            log.info("%s did not say who signed in there: %s", node, exc)
            return None
        return said if isinstance(said, dict) else None

    answers = await asyncio.gather(*(ask(node) for node in others))
    for said in answers:
        for address, at in (said or {}).items():
            found[str(address)] = max(str(at), found.get(str(address), ""))
    silent = [name for name, said in zip(others.values(), answers, strict=True) if said is None]
    return found, sorted(silent)


async def reaching(
    rt: Any,
    runners: list[Any],
    *,
    web_ports: Iterable[int],
    cluster_port: int | None,
    signed_in: dict[str, str],
) -> list[Reach]:
    """Everybody who reaches the hosts behind `runners` (their agents) today, as networks
    with the reason, sorted. `signed_in`: who signed in to OpsTend (`sign_ins`)."""
    management = ports([*web_ports, *([cluster_port] if cluster_port else [])])
    networks = known_networks(rt.store.list("network"))
    why: dict[str, list[str]] = {}
    seen: dict[str, str] = {}
    signed: set[str] = set()

    def add(network: str, reason: str) -> None:
        have = why.setdefault(network, [])
        if reason not in have:
            have.append(reason)

    def person(address: str, how: str, at: str = "", sign_in: bool = True) -> None:
        found = widen(address, networks)
        if found is not None:
            add(found[0], f"{found[1]}: {how}" if found[1] else how)
            if sign_in:
                signed.add(found[0])
            if at:
                seen[found[0]] = max(at, seen.get(found[0], ""))

    for address, at in signed_in.items():
        person(address, tr("signed in to OpsTend"), at)
    for peers, logins, nets in await asyncio.gather(*(_host(r, management) for r in runners)):
        for address in peers:
            person(address, tr("connected to a management port"), sign_in=False)
        for address in logins:
            person(address, tr("signed in over SSH"))
        for net in nets:
            add(net, tr("a network of the host"))
    return sorted(
        (Reach(n, ", ".join(w), seen.get(n), n in signed) for n, w in why.items()),
        key=lambda r: (ipaddress.ip_network(r.network).version, ipaddress.ip_network(r.network)),
    )
