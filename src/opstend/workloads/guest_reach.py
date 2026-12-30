"""An application in a virtual machine keeps its ports on the host that runs the machine:
that host passes each one on, and only to an address it has seen on the machine's own
network card. What the machine says about itself is not enough: a taken-over one could
point the host's port at anything (#921).

On a Proxmox VE server the forwarder is a container on a network of its own
(`guest_forward`). A machine on libvirt is behind NAT and only the server's own processes
reach it: there the forwarder runs in the server's network (`host_forward`), also for an
application installed into such a machine directly (#926)."""

from __future__ import annotations

import contextlib
import ipaddress
import json
import logging
from typing import TYPE_CHECKING, Any

from opstend.core import inflight
from opstend.core.host_names import name_of, shown
from opstend.core.jobs import JobError
from opstend.core.models import Host
from opstend.core.store import Store
from opstend.deploy.spec import Exposure, PortSpec, ServiceSpec
from opstend.i18n import tr
from opstend.workloads import guest_forward, guests, ingress, manager
from opstend.workloads.backends import CALLERS_FEATURE, backend_for, publishes_on_host, traits_of
from opstend.workloads.models import Workload
from opstend.workloads.move import Side
from opstend.workloads.plan import OPSTEND

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.guests")


def side_of(rt: Runtime, host_id: str) -> tuple[Side, Host]:
    """The host an application runs on: its node, its address and its agent."""
    from opstend import directory_resolver

    node = next((n for n in rt.store.list("node") if n.get("host_id") == host_id), None)
    runner = rt.host_runner(host_id)
    doc = rt.store.get("host", host_id)
    if node is None or runner is None or doc is None:
        raise JobError(tr("This needs hosts that run OpsTend themselves (add them as hosts)."))
    host = shown(rt.store, Host.model_validate(doc))
    dns = tuple(directory_resolver.container_dns(rt.store, host_id))
    return Side(host_id, node["id"], host.address, runner, dns), host


def through_host(w: Workload) -> bool:
    """Whether its guest is only reached through the server's own network (libvirt)."""
    return traits_of(w.runtime).behind_server


def server_passes_on(w: Workload) -> bool:
    """Whether its server passes ports on to its machine: always for one behind its server,
    for another where that was set up."""
    return bool(w.guest) and (bool((w.guest or {}).get("forwarded")) or through_host(w))


def passed_on(w: Workload) -> list[tuple[ServiceSpec, PortSpec]]:
    """The TCP ports the server passes on to the guest of `w`. For libvirt also those of an
    application with internet access, which publishes them itself inside the machine; none
    for one with an address of its own, which the server does not hold."""
    if not through_host(w):
        return ingress.ports(w)
    if w.address:
        return []
    return [
        (service, port)
        for service in w.services
        for port in service.ports
        if port.exposure in (Exposure.LAN, Exposure.PUBLIC) and port.protocol == "tcp"
    ]


async def ask(side: Side, **request: Any) -> dict[str, Any]:
    """`opstend guest-forward` on the server (`workloads.host_forward`)."""
    done = await side.runner.run(
        [OPSTEND, "guest-forward"], input_data=json.dumps(request).encode(), timeout=900
    )
    found: dict[str, Any] = json.loads(done.stdout or "{}")
    return found


def _tcp_ports(w: Workload) -> list[int]:
    return [w.host_port(port.container) for _, port in passed_on(w)]


async def kept_closed(rt: Runtime, w: Workload, server_host: str) -> dict[str, Any]:
    """The server's firewall and the ports that rules of its own keep closed (libvirt);
    {} where it cannot be asked, which the deployment itself then shows."""
    if not through_host(w) or not (ports := _tcp_ports(w)):
        return {}
    try:
        side, _host = side_of(rt, server_host)
        return await ask(side, action="look", workload=w.id, ports=ports)
    except Exception as exc:  # no agent here (demo), an earlier version, or silent
        log.info("could not read the firewall of %s: %s", server_host, exc)
        return {}


def _public(rt: Runtime, w: Workload, server_host: str) -> bool:
    """Whether what listens on the server is reached at a public address of it."""
    doc = rt.store.get("host", server_host) or {}
    bind = w.bind(str(doc.get("address") or ""))
    every = bind == "0.0.0.0"  # noqa: S104 - compared, not bound
    found = str(doc.get("address") or "") if every else bind
    try:
        return ipaddress.ip_address(found).is_global
    except ValueError:
        return False


def pending_text(store: Store, w: Workload) -> str:
    """For a deployment that will pass ports on that nothing passes on yet (a machine from
    before OpsTend did): what opens on the server, "" otherwise."""
    guest = w.guest or {}
    if not through_host(w) or guest.get("forwarded"):
        return ""
    server = store.get("node", str(guest.get("server") or "")) or {}
    if not (host_id := str(server.get("host_id") or "")):
        return ""
    served = _published(store, w)
    ports = [
        w.host_port(port.container)
        for _, port in passed_on(w)
        if not (port.exposure == Exposure.PUBLIC and port.container in served)
    ]
    if not ports:
        return ""
    return tr(
        "From now on {host} passes these TCP ports on to {name}, for everyone who reaches "
        "{host}: {ports}. An active firewalld or ufw there is opened for them.",
        host=name_of(store, host_id),
        name=w.name,
        ports=", ".join(map(str, ports)),
    )


def _published(store: Store, w: Workload) -> set[int]:
    """The ports of `w` that the public entry serves now: the host keeps them for it."""
    return {
        int(doc.get("port") or 0)
        for doc in store.list("publication")
        if doc.get("workload_id") == w.id and doc.get("state", "live") == "live"
    }


def closed_text(w: Workload, host: str, ports: list[int]) -> str:
    return tr(
        "Rules of their own on {host} drop what arrives at these TCP ports, and OpsTend "
        "does not change them: {ports}. Add a rule that accepts them, or other computers "
        "do not reach {name} there.",
        host=host,
        ports=", ".join(map(str, ports)),
        name=w.name,
    )


async def notes(rt: Runtime, w: Workload, server_host: str) -> list[str]:
    """What a person should know before `w` goes into a virtual machine on libvirt: what
    changes on the server, and what other computers will not reach."""
    if not through_host(w):
        return []
    if w.guest:  # an existing machine is the application's host; its server is meant here
        server = rt.store.get("node", str(w.guest.get("server") or "")) or {}
        server_host = str(server.get("host_id") or server_host)
    host = name_of(rt.store, server_host)
    said = [
        tr(
            "The virtual machine always keeps the same address in libvirt's network "
            "default; the network starts with the host from now on."
        )
    ]
    if not w.guest:
        said.append(
            tr(
                "The virtual machine joins the fleet as a node of its own. {host} passes one "
                "port from 47500 to 47599 on to it, for the addresses of your nodes only; an "
                "active firewalld or ufw there is opened for it.",
                host=host,
            )
        )
    if ports := _tcp_ports(w):
        meant = [
            (w.host_port(port.container), port.container)
            for _, port in passed_on(w)
            if port.exposure == Exposure.PUBLIC
        ]
        served = _published(rt.store, w)
        open_to_all = [
            p for p in ports if p not in {out for out, inside in meant if inside in served}
        ]
        lan = [p for p in ports if p not in {out for out, _ in meant}]
        one = len(ports) == 1
        if lan:
            listed = ", ".join(map(str, lan))
            said.append(
                tr(
                    "Port {ports} of {host} leads to this application, for everyone who "
                    "reaches {host}.",
                    ports=listed,
                    host=host,
                )
                if len(lan) == 1
                else tr(
                    "Ports of {host} that lead to this application, for everyone who "
                    "reaches {host}: {ports}.",
                    ports=listed,
                    host=host,
                )
            )
        for outside, inside in meant:
            said.append(
                tr(
                    "Port {port} of {host} is meant for the public entry: only the entry "
                    "and the VPN reach it.",
                    port=outside,
                    host=host,
                )
                if inside in served
                else tr(
                    "Port {port} of {host} is meant for the public entry. Until a name is "
                    "published for it, it is open for everyone who reaches {host}; after "
                    "that only the entry and the VPN reach it.",
                    port=outside,
                    host=host,
                )
            )
        if open_to_all and _public(rt, w, server_host):
            said.append(
                tr(
                    "{host} has a public address, so this is also for everyone on the internet.",
                    host=host,
                )
            )
        found = await kept_closed(rt, w, server_host)
        if found.get("unsure"):
            said.append(
                tr(
                    "Rules of their own on {host} may drop what arrives at these TCP ports; "
                    "OpsTend cannot tell from them and does not change them: {ports}.",
                    host=host,
                    ports=", ".join(map(str, found["unsure"])),
                )
            )
        if found.get("blocked"):
            said.append(closed_text(w, host, found["blocked"]))
        elif found.get("firewall") in ("firewalld", "ufw"):
            said.append(
                tr(
                    "The firewall {firewall} is opened for it and closed again when the "
                    "application is removed.",
                    firewall=found["firewall"],
                )
                if one
                else tr(
                    "The firewall {firewall} is opened for them and closed again when the "
                    "application is removed.",
                    firewall=found["firewall"],
                )
            )
    udp = [
        w.host_port(p.container, "udp")
        for s in w.services
        for p in s.ports
        if p.protocol == "udp" and p.exposure in (Exposure.LAN, Exposure.PUBLIC)
    ]
    if udp:
        said.append(
            tr(
                "These UDP ports are reached from {host} only, because the virtual machine "
                "is behind libvirt's network: {ports}. For other computers, run {name} as "
                "a container.",
                host=host,
                ports=", ".join(map(str, udp)),
                name=w.name,
            )
        )
    if w.address:
        said.append(
            tr(
                "{name} keeps its own address {address} inside the virtual machine, where "
                "other computers do not reach it. Without that address, {host} passes its "
                "ports on.",
                name=w.name,
                address=w.address.split("/")[0],
                host=host,
            )
        )
    return said


async def _run(side: Side, steps: list[Any]) -> None:
    for cmd in steps:
        data = cmd.stdin_text.encode() if cmd.stdin_text is not None else None
        await side.runner.run(cmd.argv, check=cmd.check, input_data=data, timeout=300)


async def _close(side: Side, w: Workload, port: int) -> None:
    if through_host(w):
        await ask(side, action="close", workload=w.id, port=port)
        return
    for argv in guest_forward.close_plan(w, port):
        await side.runner.run(argv, check=False)


async def _confirm(side: Side, w: Workload, address: str, port: int) -> None:
    """The host talks to the address and then says which card answered."""
    if through_host(w):
        await ask(side, action="knock", workload=w.id, target=address, target_port=port)
    else:
        for argv in guest_forward.knock_plan(w, address, port, side.dns):
            await side.runner.run(argv, check=False, timeout=600)
    found = await side.runner.run(["ip", "-4", "-j", "neigh", "show", address], timeout=20)
    mac = str((w.guest or {}).get("mac") or "").lower()
    seen = {str(e.get("lladdr", "")).lower() for e in json.loads(found.stdout or "[]")}
    if not mac or seen != {mac}:
        if not through_host(w):
            # The knock's network is gone, the host's rules still name it. Where the
            # address is right, making the forwarders brings them up to date.
            await side.runner.run([OPSTEND, "isolate"], check=False)
        raise JobError(
            tr(
                "The host could not confirm that {address} belongs to the virtual machine "
                "of {name}, so none of its ports were passed on to it.",
                address=address,
                name=w.name,
            )
        )


async def reach(rt: Runtime, w: Workload, *, backend_ready: bool = True) -> dict[str, Any]:
    """Pass the ports on; safe to run again. Returns (and keeps in `w.guest`) what was
    opened where, {} for an application without ports."""
    guest = w.guest or {}
    ports = [port.container for _, port in passed_on(w)]
    if not ports:
        await unreach(rt, w)
        return {}
    side, _host = side_of(rt, guests.server_host(rt, guest))
    address = str(guest.get("address") or "")
    # The mark is what `_ways` goes by, also when the forwarders are made again later.
    callers = await _comes_from(rt, side, w, address)
    w.guest = {**guest, "forwarded": {**(guest.get("forwarded") or {}), "callers": callers}}
    ways = _ways(w, address)
    w.guest = guest
    await _confirm(side, w, address, ways[0].target_port)
    before = guest.get("forwarded") or {}
    given_up = set(before.get("ports") or []) - set(ports)
    if not through_host(w):
        for gone in given_up:
            await _close(side, w, gone)
    kept: dict[str, Any] = {"host": side.host_id, "ports": ports}
    if through_host(w):
        kept["way"] = "host"
    if callers is not None:
        kept["callers"] = callers
    w.guest = {**guest, "forwarded": kept}
    # Probed where it was opened, as the application's ports on this host always were.
    here = w.model_copy(update={"runtime": "", "guest": None, "host_id": side.host_id})
    if not through_host(w):
        bind = w.bind(side.address)
        await manager.make_forwarders(w, side.runner, bind, ways, side.dns)
        await manager.verify_ingress(here, side.runner, bind, backend_ready=backend_ready)
        return kept
    bind = w.bind(side.address)
    here.network = here.network.model_copy(update={"egress": "none"})  # probe every port
    kept["ways"] = [
        {
            "port": way.port,
            "listen": bind,
            "listen_port": w.host_port(way.port),
            "target": way.address,
            "target_port": way.target_port,
        }
        | ({"callers": True} if way.callers else {})  # an earlier version refuses the word
        for way in ways
    ]
    try:
        for opening in kept["ways"]:
            await ask(side, action="open", workload=w.id, **opening)
        await manager.verify_ingress(here, side.runner, bind, backend_ready=backend_ready)
    except BaseException:
        if before:  # it answered before: a change that fails is not to become an outage
            w.guest = {**guest, "forwarded": before}
            await inflight.to_the_end(_as_before(side, w, before, ports))
        else:
            await inflight.to_the_end(unreach(rt, w))
        raise
    for gone in given_up:
        await _close(side, w, gone)
    return kept


GIVEN_UP = "forwarders-gave-up"  # store kind: by application, noted by the carrying node


class Patience:
    """Forwarders that do not stay up are made again ever more rarely: each time takes
    their network and rebuilds the host's firewall."""

    FIRST, LONGEST, SETTLED, TRIES = 30.0, 3600.0, 600.0, 3

    def __init__(self) -> None:
        self._made: dict[str, tuple[int, float]] = {}  # how often, and when last

    def waits(self, key: str, now: float) -> bool:
        tries, at = self._made.get(key, (0, 0.0))
        return tries > 0 and now - at < min(self.LONGEST, self.FIRST * 2 ** min(tries - 1, 12))

    def made(self, key: str, now: float) -> None:
        self._made[key] = (self._made.get(key, (0, 0.0))[0] + 1, now)

    def fine(self, key: str, now: float) -> None:
        """Nothing to do now; only after a while does that mean they stay."""
        if key in self._made and now - self._made[key][1] > self.SETTLED:
            del self._made[key]

    def gave_up(self, key: str) -> bool:
        return self._made.get(key, (0, 0.0))[0] >= self.TRIES


async def mend(rt: Runtime, w: Workload, own: set[str]) -> bool:
    """Look after the forwarders that pass the ports of `w` on to its guest, where one of
    this node's hosts `own` carries them; whether they were made again."""
    if not passed_on(w):
        return False
    if publishes_on_host(w):  # a virtual machine: only what was passed on before
        forwarded = (w.guest or {}).get("forwarded") or {}
        host_id = str(forwarded.get("host") or "")
        if host_id not in own or through_host(w) or forwarded.get("way") == "host":
            return False
        side, _host = side_of(rt, host_id)
        ways = _ways(w, str((w.guest or {}).get("address") or ""))
    else:  # a container of its own: its host passes the ports on
        if str(w.host_id) not in own:
            return False
        side, _host = side_of(rt, str(w.host_id))
        backend = backend_for(w)
        found = await backend.states(side.runner, backend.units(w), timeout=60, strict=True)
        addresses = {
            s.name: next(iter(unit.addresses.values()))
            for s in w.services
            if (unit := found.get(w.container(s.name))) is not None and unit.addresses
        }
        if any(s.name not in addresses for s, _ in passed_on(w)):
            return False  # its guest is not there: the health check says so
        ways = guest_forward.ways_for(w, addresses)
    return await manager.mend_forwarders(w, side.runner, w.bind(side.address), ways, side.dns)


async def _as_before(side: Side, w: Workload, before: dict[str, Any], tried: list[int]) -> None:
    """Close what a change that failed added, and open again what answered before. What
    cannot be done now is left to the next deployment, which does it again."""
    for added in set(tried) - set(before.get("ports") or []):
        with contextlib.suppress(Exception):
            await _close(side, w, added)
    for opening in before.get("ways") or []:
        with contextlib.suppress(Exception):
            await ask(side, action="open", workload=w.id, **opening)


def _ways(w: Workload, address: str) -> list[guest_forward.Way]:
    ipaddress.ip_address(address)
    tells = bool(((w.guest or {}).get("forwarded") or {}).get("callers"))
    return [
        guest_forward.Way(
            service.name,
            port.container,
            address,
            w.host_port(port.container),
            callers=tells and port.container == ENTRY_TLS,
        )
        for service, port in passed_on(w)
    ]


ENTRY, ENTRY_TLS = "caddy", 443  # the public entry, and its port with names and ranges


async def _comes_from(rt: Runtime, side: Side, w: Workload, address: str) -> str | None:
    """The server's own address towards the machine of a public entry, which its forwarder
    comes from there, "" where the server names none. None for any other application, and
    where the version of the server or of the node in the machine knows nothing of it."""
    if w.adapter != ENTRY:
        return None
    inside = str((w.guest or {}).get("host") or "")
    knows = {
        str(n.get("host_id"))
        for n in rt.store.list("node")
        if CALLERS_FEATURE in (n.get("features") or [])
    }
    if not {side.host_id, inside} <= knows:
        return None
    found = await side.runner.run(["ip", "-j", "-4", "route", "get", address], check=False)
    try:
        return str(ipaddress.IPv4Address(json.loads(found.stdout)[0]["prefsrc"]))
    except (ValueError, KeyError, IndexError, TypeError):
        return ""


async def unreach(rt: Runtime, w: Workload) -> None:
    """Close what `reach` opened; nothing for a machine that never had it. On libvirt the
    ports are closed also where the record of them was lost to a failure."""
    guest = w.guest or {}
    kept = guest.get("forwarded") or {}
    ports = set(kept.get("ports") or [])
    if through_host(w):
        ports |= {port.container for _, port in passed_on(w)}
    host = str(kept.get("host") or "") or (guests.server_host(rt, guest) if ports else "")
    if not ports or not host:
        return
    # Without a record there may be nothing at all: then a server that cannot do it (an
    # earlier version) holds nothing back.
    with contextlib.suppress(Exception) if not kept else contextlib.nullcontext():
        side, _host = side_of(rt, host)
        for gone in sorted(ports):
            await _close(side, w, gone)
        if not through_host(w):
            for argv in guest_forward.drop_network(w):
                await side.runner.run(argv, check=False)
    if "forwarded" in guest:
        w.guest = {k: v for k, v in guest.items() if k != "forwarded"}
