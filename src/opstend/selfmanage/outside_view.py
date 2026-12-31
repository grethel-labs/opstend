"""Whether a published port answers from outside the computer it is on (#1239).

Every check of an application runs inside its own network, and a computer that asks its
own address takes another way through its firewall than anybody else. So each node asks
for the published TCP ports of applications on *other* computers whose address is on one
of its own wires, as a person there would. Where an application runs in a container or
machine of its own, that is where its ports are offered: the server that passes them on, or
the machine's own address (`_offered`). What it found it writes down; the node that
checks the application reads it. UDP cannot be asked this way and is never said to be.
"""

from __future__ import annotations

import asyncio
import ipaddress
import random
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from opstend import i18n
from opstend.core.models import Health, Service
from opstend.deploy.spec import Exposure
from opstend.i18n import tr
from opstend.workloads.backends import RUNTIMES, publishes_on_host, traits_of
from opstend.workloads.models import Environment, Workload, WorkloadState

KIND = "outside_view"  # id: "<application>:<node>"
FAILURES = 3  # rounds without an answer before a port is called closed
WAIT_S = 2.0
# A port that answered is left alone for about this long: every connection is a line in the
# log of what listens there, and reason enough for a guard (fail2ban) to shut us out.
AGAIN_S = 300.0
_ETHERNET = "1"  # ARPHRD_ETHER: not a tunnel

Port = tuple[str, int]
# app: (its computer, ports). Whether a port may be asked: None where nobody can tell.
Wanted = dict[str, tuple[Port, list[tuple[str, int, bool | None]]]]
Guards = Mapping[str, Sequence[tuple[str, int, Sequence[str]]]]


def directly_connected(
    address: str, routes: Path = Path("/proc/net/route"), devices: Path = Path("/sys/class/net")
) -> bool:
    """Whether an address is in a network this computer has a wire in (no gateway, no
    tunnel): where it has not, a silence says nothing about what people there get."""
    try:
        wanted = int(ipaddress.IPv4Address(address))
        lines = routes.read_text().splitlines()[1:]
    except (ValueError, OSError):
        return False
    for line in lines:
        fields = line.split()
        if len(fields) < 8 or fields[2] != "00000000" or fields[7] == "00000000":
            continue
        # The kernel writes these as numbers of its own byte order.
        net = int.from_bytes(bytes.fromhex(fields[1]), "little")
        mask = int.from_bytes(bytes.fromhex(fields[7]), "little")
        if wanted & mask != net:
            continue
        try:
            return (devices / fields[0] / "type").read_text().strip() == _ETHERNET
        except OSError:
            return False
    return False


def may_ask(
    guards: Iterable[tuple[str, int, Sequence[str]]], address: str, port: int, asker: str
) -> bool:
    """Whether the asking address may open a port by what OpsTend set up: where a port is
    kept to some addresses, a silence toward the others is meant."""
    try:
        who = ipaddress.ip_address(asker)
    except ValueError:
        return False
    for held, number, sources in guards:
        if (held, number) != (address, port):
            continue
        if not any(who in ipaddress.ip_network(s, strict=False) for s in sources):
            return False
    return True


async def connects(address: str, port: int) -> bool:
    try:
        async with asyncio.timeout(WAIT_S):
            _, writer = await asyncio.open_connection(address, port)
    except OSError:  # a timeout is one too
        return False
    writer.close()
    return True


class Observer:
    """One node's look at the others, with what it needs to remember between rounds."""

    def __init__(
        self,
        probe: Callable[[str, int], Awaitable[bool]] = connects,
        clock: Callable[[], float] = time.monotonic,
        chance: Callable[[], float] = random.random,
    ) -> None:
        self.probe, self.clock, self.chance = probe, clock, chance
        self.misses: dict[tuple[str, str], int] = {}
        self.again: dict[tuple[str, str], float] = {}  # answered: when to ask next

    async def look(
        self,
        wanted: Wanted,
        known: frozenset[tuple[str, str]] = frozenset(),
        heard: frozenset[tuple[str, str]] = frozenset(),
    ) -> dict[str, dict[str, str]]:
        """Per application: "address:port" -> "open", "closed", "restricted" or "unsure". `known`:
        what was written as closed before, so that a restart here does not take it back.
        `heard`: what another computer gets an answer from (`heard_before`): not asked."""
        now = self.clock()

        def due(app: str, name: str) -> bool:
            return (app, name) not in heard and now >= self.again.get((app, name), now)

        hosts = sorted(
            {
                host
                for app, (host, ports) in wanted.items()
                if any(may and due(app, f"{a}:{p}") for a, p, may in ports)
            }
        )
        up = dict(zip(hosts, await self._all(hosts), strict=True))
        asked = sorted(
            {
                (a, p)
                for app, (host, ports) in wanted.items()
                for a, p, may in ports
                if may and due(app, f"{a}:{p}") and up[host]
            }
        )
        answered = dict(zip(asked, await self._all(asked), strict=True))
        found: dict[str, dict[str, str]] = {}
        for app, (host, ports) in wanted.items():
            said = found[app] = {}
            for address, port, may in ports:
                key = (app, name) = (app, f"{address}:{port}")
                if not may:
                    said[name] = "unsure" if may is None else "restricted"
                elif key in heard:
                    self.misses.pop(key, None)
                    self.again.pop(key, None)
                elif not due(app, name):
                    said[name] = "open"
                elif not up[host]:  # the computer itself is not reached: another matter
                    self.misses.pop(key, None)
                    self.again.pop(key, None)
                elif answered[address, port]:
                    self.misses.pop(key, None)
                    self.again[key] = now + AGAIN_S * (0.8 + 0.4 * self.chance())
                    said[name] = "open"
                else:
                    before = FAILURES - 1 if key in known else 0
                    count = self.misses[key] = self.misses.get(key, before) + 1
                    if count >= FAILURES:
                        self.again.pop(key, None)
                        said[name] = "closed"
                    elif key in self.again:  # it answered before: no verdict yet
                        said[name] = "open"
        return found

    async def _all(self, ports: Sequence[Port]) -> list[bool]:
        return list(await asyncio.gather(*(self.probe(a, p) for a, p in ports)))


def _offered(w: Workload, addresses: dict[str, str]) -> tuple[str, list[int], bool] | None:
    """Where the published ports of `w` are offered to others: the computer, the ports, and
    whether that is a machine of the application's own at its own address. None where there
    is nowhere to ask."""
    known = not w.runtime or w.runtime in RUNTIMES
    if not known:
        return None
    traits, host = traits_of(w.runtime), w.host_id or ""
    # On its server, also where the server only passes them on to containers of its own.
    if traits.shares_host_ports or (not traits.own_machine and not publishes_on_host(w)):
        return host, published(w), False
    if not traits.own_machine or not w.guest:
        return None
    if forwarded := w.guest.get("forwarded"):
        passed = set(forwarded.get("ports") or [])
        ports = [
            w.host_port(p.container, p.protocol)
            for s in w.services
            for p in s.ports
            if p.container in passed
            and p.exposure in (Exposure.LAN, Exposure.PUBLIC)
            and p.protocol == "tcp"
        ]
        return str(forwarded.get("host") or ""), ports, False
    # Behind its server nobody else gets to the machine itself.
    if traits.behind_server or w.bind(addresses.get(host, "")) != w.guest.get("address"):
        return None  # or the address the fleet knows is not the machine's any more
    return host, published(w), True


def wanted(
    applications: Iterable[Workload],
    addresses: dict[str, str],
    asker: str,
    guards: Guards,
    web_port: int,
    connected: Callable[[str], bool] | None = None,
    unsure: Callable[[Workload], bool] = lambda _w: False,
) -> Wanted:
    """What this node can ask: running production applications offered by other computers
    it has a wire to. `addresses`: of those computers, by host id. `unsure`: whether a
    firewall OpsTend cannot read stands before an application's own machine."""
    connected = connected or directly_connected
    found: Wanted = {}
    for w in applications:
        if w.state != WorkloadState.RUNNING or w.environment != Environment.PRODUCTION:
            continue
        where = _offered(w, addresses)
        if where is None or not (address := addresses.get(where[0])):
            continue
        computer, numbers, own = where
        bind = w.bind(address)
        if bind == "0.0.0.0":  # noqa: S104 - listening everywhere: asked at the address
            bind = address
        # What keeps the port where it is offered, and in the machine behind that.
        kept = [(g, bind) for g in guards.get(computer, [])]
        if not own and w.guest and (inner := str(w.guest.get("address") or "")):
            kept += [(g, inner) for g in guards.get(w.host_id or "", [])]
        hidden = own and unsure(w)
        ports = [
            (
                bind,
                number,
                None if hidden else all(may_ask([g], at, number, asker) for g, at in kept),
            )
            for number in numbers
        ]
        # A machine of its own is asked whether it is there at the very address.
        if ports and connected(bind):
            found[w.id] = ((bind if own else address, web_port), ports)
    return found


def published(w: Workload, protocol: str = "tcp") -> list[int]:
    """The ports of the computer under which the application is offered to others."""
    return [
        w.host_port(p.container, p.protocol)
        for s in w.services
        for p in s.ports
        if p.exposure in (Exposure.LAN, Exposure.PUBLIC) and p.protocol == protocol
    ]


def tell(entry: Service, names: dict[str, str], host: str, silent: bool) -> None:
    """Add to an application's service entry what was seen of it from outside. A warning
    at most: nothing is restarted for it. `silent`: the whole computer is (`all_silent`),
    which is said once for the computer, not here."""
    said = [
        tr(
            "{name} does not answer at {address} (checked from {node}). Check the firewall "
            "of {host} and the network in between.",
            name=entry.name,
            address=address,
            node=", ".join(names.get(n, n) for n in port["by"]),
            host=host,
        )
        for address, port in sorted(entry.outside.items())
        if port["state"] == "closed"
    ]
    if not said or silent:
        return
    if entry.health == Health.OK:
        entry.health = Health.WARNING
    entry.detail = i18n.joined([entry.detail, *said] if entry.detail else said, " ")
    entry.remember_texts("detail")


def heard_before(
    records: Iterable[dict[str, Any]], me: str, present: set[str]
) -> frozenset[tuple[str, str]]:
    """(application, "address:port") that a node before this one, by id, gets an answer
    from. One computer asking is enough; a second joins in once that one hears nothing."""
    return frozenset(
        (str(r.get("workload_id")), name)
        for r in records
        if str(r.get("node_id") or "") in present and str(r.get("node_id")) < me
        for name, state in (r.get("ports") or {}).items()
        if state == "open"
    )


def of_host(
    records: Sequence[dict[str, Any]], applications: Iterable[str], present: set[str]
) -> dict[str, dict[str, dict[str, Any]]]:
    """`judge` for each of these applications that somebody saw anything of."""
    seen = {}
    for app in applications:
        if ports := judge((r for r in records if r.get("workload_id") == app), present):
            seen[app] = ports
    return seen


def judge(records: Iterable[dict[str, Any]], present: set[str]) -> dict[str, dict[str, Any]]:
    """What the nodes that are there saw of one application's ports: one answer is
    enough to be open; closed only where somebody who may ask got none."""
    seen: dict[str, dict[str, list[str]]] = {}
    for record in records:
        node = str(record.get("node_id") or "")
        if node not in present:
            continue
        said = dict.fromkeys(record.get("unsure") or [], "unsure") | (record.get("ports") or {})
        for name, state in said.items():
            seen.setdefault(name, {}).setdefault(str(state), []).append(node)
    found = {}
    for name, states in seen.items():
        state = next(s for s in ("open", "closed", "restricted", "unsure") if s in states)
        found[name] = {"state": state, "by": sorted(states[state])}
    return found


def all_silent(applications: dict[str, dict[str, dict[str, Any]]]) -> bool:
    """Whether no port of any application of a computer answers: then it is the computer
    or the network, and one thing to say, not one for each application."""
    states = [{port["state"] for port in ports.values()} for ports in applications.values()]
    return len(states) > 1 and all(found == {"closed"} for found in states)
