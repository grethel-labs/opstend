"""The host firewall that keeps workloads away from the host and the local network.

A compromised application must not reach the system around it. For every network
OpsTend created for a workload:

* towards **this host** only DNS is allowed (the resolver of the container network);
  SSH, OpsTend and every other service of the host are closed, over IPv4 and IPv6;
* towards **private networks** (your LAN, VPNs, other containers' published ports)
  everything is dropped unless the workload was explicitly allowed to reach the
  local network. Even then, the host itself stays closed.

Connections that start outside (people using the application) come in through the
published ports only: a connection routed straight to a container's address is dropped.
A port that the public entry serves is open to the entry only (see
`opstend.entry.hostside`, which also names the single addresses an entry may reach).
The table is rebuilt from Podman's network list: before any container starts, at
boot before containers come back, whenever the agent starts (after a reboot, after an
update to a new release, after a restart; a release may build the rules differently),
whenever the node starts, and by the agent if something removed it. Loading the table
replaces the previous one in one step, so rebuilding is safe to repeat; one rebuild at a
time (a lock), so that one that read the networks earlier cannot load its older table
over a newer one. Run as root (``opstend isolate``).
"""

from __future__ import annotations

import fcntl
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from opstend.entry import hostside
from opstend.workloads import app_rules, container_dns, hostprep

TABLE = "opstend_isolation"
LABEL = "opstend.workload"
LAN_LABEL = "opstend.lan"  # "yes": may reach the local network
PUBLISHED_LABEL = "opstend.published"  # "yes": see `Network.published`
WAYS_LABEL = "opstend.ways"  # "yes": see `Network.ways_only`
INTERFACE = re.compile(r"[A-Za-z0-9_.-]{1,15}")
# "address/port,…": the only places inside the local network a closed network may reach,
# for the forwarders that pass ports on to an application in a guest of its own.
REACH_LABEL = "opstend.reach"
PRIVATE_4 = (
    "0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, "
    "172.16.0.0/12, 192.168.0.0/16, 224.0.0.0/4, 240.0.0.0/4"
)
PRIVATE_6 = "::1/128, fc00::/7, fe80::/10, ff00::/8"
# Arriving from no container network: beside OpsTend's own bridges (whatever their names),
# Podman's (`podman0`, a person's own `podman3`; `cni-podman0` with the older CNI backend)
# and Docker's default one keep what they could do before.
OTHERS = ("podman*", "cni-podman*", "docker0")
LOCK = Path("/run/opstend-isolation.lock")  # root's: one rebuild at a time


@dataclass(frozen=True)
class Network:
    interface: str
    lan: bool  # allowed to reach the local network
    name: str = ""
    # Published ports only, and not isolated by Podman: this table closes it.
    published: bool = False
    # Leads only to the single addresses and ports of its reach rules (LDAPS to the
    # Directory): everything else from it is dropped, the internet too.
    ways_only: bool = False
    reach: tuple[tuple[str, int], ...] = ()  # see `REACH_LABEL`
    subnets: tuple[str, ...] = ()  # IPv4


def _reach(label: str) -> tuple[tuple[str, int], ...]:
    """The places a reach label names. What is not an address and a port opens nothing."""
    found = []
    for place in label.split(","):
        address, _, port = place.rpartition("/")
        try:
            if 0 < int(port) < 65536:
                found.append((str(ipaddress.ip_address(address)), int(port)))
        except ValueError:
            continue
    return tuple(found)


def parse_networks(data: list[dict[str, Any]]) -> list[Network]:
    """OpsTend's workload networks from `podman network ls --format json`."""
    out = []
    for net in data:
        labels = net.get("labels") or {}
        interface = str(net.get("network_interface") or "")
        if LABEL not in labels:
            continue
        if not INTERFACE.fullmatch(interface):
            # Never skip a workload network silently: that would leave it open.
            raise RuntimeError(f"network {net.get('name')} has no usable interface name")
        name = str(net.get("name") or "")
        published = labels.get(PUBLISHED_LABEL) == "yes"
        ways_only = labels.get(WAYS_LABEL) == "yes"
        lan = labels.get(LAN_LABEL) == "yes" and not ways_only
        reach = _reach(labels.get(REACH_LABEL, ""))
        v4 = tuple(
            str(s["subnet"]) for s in net.get("subnets") or [] if ":" not in str(s["subnet"])
        )
        out.append(Network(interface, lan, name, published, ways_only, reach, v4))
    return sorted(out, key=lambda n: n.interface)


def _set(names: list[str]) -> str:
    return "{ " + ", ".join(f'"{n}"' for n in names) + " }"


def rules(networks: list[Network], entry: hostside.HostRules | None = None) -> str:
    """The complete table; loading it replaces the previous one in one step."""
    head = f"table inet {TABLE}\ndelete table inet {TABLE}\n"
    entry = entry or hostside.HostRules()
    guards = hostside.guard_lines(entry, {n.name: n.interface for n in networks if n.name})
    # What may use a port watched for elsewhere: the forwarders made for it, the entry's ways and
    # those of applications to their services, loaded in one step with what they are an
    # exception from.
    subnets = {n.name: n.subnets for n in networks if n.name}
    approved: dict[tuple[str, int], tuple[str, ...]] = {}
    for n in networks:
        for place in n.reach:
            approved[place] = (*approved.get(place, ()), *n.subnets)
    for r in entry.reach:
        place = (r.address, r.port)
        approved[place] = (*approved.get(place, ()), *subnets.get(r.network, ()))
    watched = hostside.watch_lines(entry, approved)
    if not networks and not guards and not watched:
        return head

    def chain(name: str, lines: list[str], hook: str = "", priority: int = -10) -> str:
        body = "".join(f"    {line}\n" for line in lines)
        kind = f"type filter hook {hook or name} priority {priority}; policy accept;"
        return f"  chain {name} {{\n    {kind}\n{body}  }}\n"

    chains = ""
    if networks:
        every = _set([n.interface for n in networks])
        # The public entry reaches the single addresses its publications need, and its
        # certificate authority. One of them may be this host itself (an authority that
        # runs next to the entry): then the packet arrives here and is not passed on.
        ways = hostside.reach_lines(
            entry, {n.name: n.interface for n in networks if not n.lan and n.name}
        )
        inward = [
            f"iifname {every} ct state established,related accept",
            f"iifname {every} meta l4proto {{ tcp, udp }} th dport 53 accept",
            *ways,
            f"iifname {every} drop",
        ]
        # A machine that routes to a container network through this host would pass the
        # published ports by, and with them whatever guards them: from outside the
        # containers a new connection gets in only when it was forwarded to a port (`dnat`).
        outside = " ".join(f'iifname != "{name}"' for name in OTHERS)
        through = [
            f"{outside} iifname != {every} oifname {every} ct state new ct status & dnat == 0 drop",
        ]
        # Nothing starts a connection into such a network from another one, except to a
        # published port (the packet was forwarded on: `dnat`). This comes first.
        for n in networks:
            others = [o.interface for o in networks if o.interface != n.interface]
            if n.published and others:
                through.append(
                    f'iifname {_set(others)} oifname "{n.interface}" '
                    "ct state new ct status & dnat == 0 drop"
                )
        closed = [n.interface for n in networks if not n.lan]
        if closed:
            limited = _set(closed)
            through.append(f"iifname {limited} ct state established,related accept")
            # Containers of one network talk to each other, also if bridged traffic is filtered.
            through += [f'iifname "{name}" oifname "{name}" accept' for name in closed]
            through += hostside.reach_lines(
                entry, {n.name: n.interface for n in networks if not n.lan and n.name}, True
            )
            through += [
                f'iifname "{n.interface}" {"ip6" if ":" in address else "ip"} daddr {address} '
                f"tcp dport {port} accept"
                for n in networks
                if not n.lan
                for address, port in n.reach
            ]
            if only := [n.interface for n in networks if n.ways_only]:
                through.append(f"iifname {_set(only)} drop")
            through += [
                f"iifname {limited} ip daddr {{ {PRIVATE_4} }} drop",
                f"iifname {limited} ip6 daddr {{ {PRIVATE_6} }} drop",
            ]
        chains = chain("input", inward) + chain("forward", through)
    if guards:
        # Before port forwarding (-100): the packet still names the published port.
        chains += chain("guard", guards, hook="prerouting", priority=-150)
    if watched:
        # After the addresses were changed on the way out (100).
        chains += chain("watched", watched, hook="postrouting", priority=200)
    return f"{head}table inet {TABLE} {{\n{chains}}}\n"


def current_networks() -> list[Network]:
    out = subprocess.run(
        ["podman", "network", "ls", "--format", "json", "--filter", f"label={LABEL}"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return parse_networks(json.loads(out or "[]"))


def subnets() -> list[str]:
    """The subnets of the networks OpsTend made (by their label)."""
    out = subprocess.run(
        ["podman", "network", "ls", "--format", "json", "--filter", f"label={LABEL}"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout
    return [s["subnet"] for n in json.loads(out or "[]") for s in n.get("subnets") or []]


@contextmanager
def locked() -> Iterator[None]:
    """Serialize firewall state changes and table rebuilds on this host."""
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def apply(install: bool = True) -> str:
    """Build the table from what is there now; the same input gives the same table."""
    if os.geteuid() != 0:
        raise PermissionError("must run as root")
    with locked():
        done = apply_locked(install)
    if install:  # not at boot: Proxmox may still be starting, the agent calls again
        container_dns.keep_up()
    return done


def apply_locked(install: bool = True) -> str:
    """Rebuild the table while the caller holds the firewall lock. Without `install`
    (at boot), a missing nft is an error instead of a package to install."""
    if shutil.which("podman") is None:
        return "no containers on this host"
    networks = current_networks()
    entry = hostside.stored()
    # What applications may reach of the services they use: more ways out of the same
    # kind, kept in a file of their own.
    used = hostside.stored_uses()
    entry = hostside.HostRules(
        reach=[*entry.reach, *used.reach],
        guards=[*entry.guards, *used.guards],
        watch=used.watch,
    )
    if shutil.which("nft") is None:
        if not networks and entry.empty():
            return "nothing to isolate"
        if not install:
            raise RuntimeError("nft is not installed; the agent installs it once it runs")
        # Raises PackagePreparationError (FIREWALL) when nft cannot be installed.
        hostprep.ensure_tools()
    subprocess.run(
        ["nft", "-f", "-"],  # noqa: S607
        input=rules(networks, entry),
        check=True,
        capture_output=True,
        text=True,
    )
    try:
        app_rules.sync()  # a ufw lets through what was approved, on the subnets of now
    except Exception as exc:  # the table above stands all the same
        print(f"ufw rules of applications could not be updated: {exc}", file=sys.stderr)
    if networks or not entry.empty():
        from opstend.vpn import system

        system._service(True)  # restores the rules at boot, before containers start
    closed = sum(not n.lan for n in networks)
    return (
        f"{len(networks)} workload network(s) isolated, {len(networks) - closed} may reach the LAN"
    )


def present() -> bool:
    return (
        subprocess.run(
            ["nft", "list", "table", "inet", TABLE],  # noqa: S607
            capture_output=True,
        ).returncode
        == 0
    )


def unprotected() -> bool:
    """Whether there are rules to load and no table of them; True where that cannot be
    told."""
    try:
        if not current_networks() and hostside.stored().empty() and hostside.stored_uses().empty():
            return False
        return not present()
    except Exception:
        return True


def repair() -> bool:
    """Called regularly by the agent: restore the table if something removed it."""
    if shutil.which("podman") is None or shutil.which("nft") is None or present():
        return False
    if not current_networks():
        return False
    apply()
    return True
