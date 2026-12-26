"""What is checked before an application gets a public entry.

Each check says what is wrong and what to do about it. Checks that block stop the
publication before a job exists; the others are warnings shown with the job, because
OpsTend cannot tell from inside a network what the internet sees (a router that does
not route its own public address back in, for instance).
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from opstend.i18n import tr

LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
PORTS = (80, 443)

Resolver = Callable[[str], Awaitable[tuple[list[str], list[str]]]]
Prober = Callable[[str, int], Awaitable[bool]]


@dataclass
class Check:
    id: str
    ok: bool
    text: str
    todo: str = ""  # what to do when it is not ok
    blocking: bool = True

    def dump(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "ok": self.ok,
            "text": self.text,
            "todo": self.todo,
            "blocking": self.blocking and not self.ok,
        }


@dataclass
class Kept:
    """What the Directory says about a name in its own zone (`directory_dns.Published.look`),
    where OpsTend can enter the name itself."""

    address: str  # what OpsTend would enter
    records: list[str] | None = None  # what the name leads to now; None: nothing
    own: bool = False  # the record is one OpsTend made
    error: str = ""  # why the Directory could not be asked
    reserved: bool = False  # the name of a node or of the Directory itself


@dataclass
class Entry:
    """What a preflight needs to know about the entry."""

    name: str  # of the entry node
    address: str  # the node's own address
    public: list[str] = field(default_factory=list)  # entered by a person
    running: bool = True
    # The node's own address is the one inside OpsTend's VPN (a host at another site):
    # no name can point to it, and no router forwards to it.
    tunnel: bool = False

    def accepted(self) -> list[str]:
        """Addresses a host name may point to."""
        own = [] if self.tunnel else [self.address]
        return list(dict.fromkeys([*self.public, *own]))

    def wanted(self) -> str:
        """The address to name in a DNS record: the public one when it is known."""
        if self.public:
            return self.public[0]
        return "" if self.tunnel else self.address

    def record(self, text_with_address: str, name: str) -> str:
        """What to do about a DNS record: with the address when OpsTend knows it."""
        if self.wanted():
            return text_with_address
        return tr(
            "Create a DNS record of type A for {name} that points to the public "
            "address of {node}, and enter that address in the settings of the "
            "public entry.",
            name=name,
            node=self.name,
        )


def hostname_problem(name: str) -> str | None:
    """Why `name` cannot be published, or None. Names are lowercase DNS names."""
    if name != name.strip().lower():
        return tr("Write the host name in lowercase letters, without spaces.")
    if "*" in name:
        return tr(
            "A name with * stands for many names. Publish each name on its own, "
            "so that every application has exactly one."
        )
    if len(name) > 253 or "." not in name.strip("."):
        return tr("A full host name is needed, such as media.example.org.")
    try:
        ipaddress.ip_address(name)
    except ValueError:
        pass
    else:
        return tr("An address is not a host name. Certificates are issued for names.")
    if name.endswith(".") or not all(LABEL.fullmatch(label) for label in name.split(".")):
        return tr(
            "{name} is not a valid host name: letters, digits and dashes, separated by dots.",
            name=name,
        )
    if name.split(".")[-1].isdigit():
        return tr("A full host name is needed, such as media.example.org.")
    return None


def ranges_problem(ranges: list[str]) -> str | None:
    for value in ranges:
        try:
            ipaddress.ip_network(value, strict=False)
        except ValueError:
            return tr(
                "{value} is not an address range. Write it like 192.168.1.0/24 or 10.8.0.5.",
                value=value,
            )
    return None


def normal_ranges(ranges: list[str]) -> list[str]:
    return sorted({str(ipaddress.ip_network(v, strict=False)) for v in ranges})


RESOLVE_SECONDS = 8.0


async def resolve(name: str) -> tuple[list[str], list[str]]:
    """IPv4 and IPv6 addresses of a name, as this node's resolver sees them."""
    loop = asyncio.get_running_loop()
    v4: list[str] = []
    v6: list[str] = []
    for family, found in ((socket.AF_INET, v4), (socket.AF_INET6, v6)):
        try:
            infos = await loop.getaddrinfo(name, None, family=family, type=socket.SOCK_STREAM)
        except (socket.gaierror, OSError):
            continue
        found.extend(sorted({str(info[4][0]) for info in infos}))
    return v4, v6


async def answers(address: str, port: int, timeout: float = 4.0) -> bool:
    """Whether something accepts TCP connections there."""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(address, port), timeout)
    except (OSError, TimeoutError):
        return False
    writer.close()
    return True


def _is_private(address: str) -> bool:
    try:
        return not ipaddress.ip_address(address).is_global
    except ValueError:
        return False


def _hidden(entry: Entry, addresses: list[str]) -> str:
    """Why OpsTend cannot judge where a name leads: `tunnel` (the entry is at another
    site), `router` (a public address in front of the network) or empty."""
    if not entry.public and entry.tunnel:
        return "tunnel"
    if not entry.public and _is_private(entry.address) and not all(map(_is_private, addresses)):
        return "router"
    return ""


def _kept(hostname: str, kept: Kept, entry: Entry, acme: bool) -> list[Check]:
    accepted = entry.accepted()
    leads = kept.records or []
    # A record OpsTend leaves alone blocks only where the same address would have without
    # the Directory: a certificate authority has to find the entry there.
    blocks = acme and not _hidden(entry, leads)
    points = bool(leads) and all(a in accepted for a in leads)
    if kept.reserved and not points:
        return [
            Check(
                "dns",
                False,
                tr(
                    "{name} is the name of a node or of the Directory itself. OpsTend leaves "
                    "its record as it is.",
                    name=hostname,
                ),
                tr("Choose another name."),
                blocking=blocks,
            )
        ]
    out: list[Check] = []
    if kept.records is None or kept.own:
        out.append(
            Check(
                "dns",
                True,
                tr(
                    "OpsTend enters {name} in the Directory's DNS: {address}.",
                    name=hostname,
                    address=kept.address,
                ),
            )
        )
    elif points:
        return [
            Check(
                "dns",
                True,
                tr(
                    "{name} points to the entry ({addresses}).",
                    name=hostname,
                    addresses=", ".join(kept.records),
                ),
            )
        ]
    else:
        return [
            Check(
                "dns",
                False,
                tr(
                    "{name} has a record in the Directory that OpsTend did not make "
                    "({addresses}). OpsTend does not change it.",
                    name=hostname,
                    addresses=", ".join(kept.records) or tr("not an address"),
                ),
                tr(
                    "Point it to {address} or remove it, or choose another name.",
                    address=kept.address,
                ),
                blocking=blocks,
            )
        ]
    if acme:
        out.append(
            Check(
                "dns-public",
                False,
                tr(
                    "A public certificate needs {name} in public DNS as well: OpsTend only "
                    "enters it in the Directory.",
                    name=hostname,
                ),
                blocking=False,
            )
        )
    return out


async def run(
    hostname: str,
    *,
    certificate: str,
    entry: Entry | None,
    taken: dict[str, str],
    resolver: Resolver = resolve,
    prober: Prober = answers,
    kept: Kept | None = None,
) -> list[Check]:
    """Every check for publishing `hostname`. `taken` maps the host names in use to
    the application each belongs to.
    """
    checks: list[Check] = []
    problem = hostname_problem(hostname)
    checks.append(
        Check("name", problem is None, problem or tr("{name} is a valid host name.", name=hostname))
    )
    if hostname in taken:
        checks.append(
            Check(
                "unique",
                False,
                tr("{name} already leads to {app}.", name=hostname, app=taken[hostname]),
                tr("Choose another name, or remove that entry first."),
            )
        )
    if entry is None:
        checks.append(
            Check(
                "entry",
                False,
                tr("There is no public entry."),
                tr("Set one up under Settings, Public access."),
            )
        )
        return checks
    if not entry.running:
        checks.append(
            Check(
                "entry",
                False,
                tr("The public entry on {node} is not running.", node=entry.name),
                tr("Start it on its page under Applications."),
            )
        )
    if problem is not None:
        return checks
    acme = certificate != "internal"
    accepted = entry.accepted()
    asked = kept is not None and not kept.error
    v4: list[str] = []
    v6: list[str] = []
    if asked and kept is not None:
        # The Directory is asked, not the resolver: a resolver asked about a name that is
        # not there yet keeps saying so for a while after it is.
        checks.extend(_kept(hostname, kept, entry, acme))
        if blocking(checks):
            return checks
        v4 = [kept.address]
    else:
        # Bounded: a resolver whose server is away (the Directory's zone, when it is down)
        # can otherwise hold the check for minutes. No answer is not "there is no name".
        try:
            v4, v6 = await asyncio.wait_for(resolver(hostname), RESOLVE_SECONDS)
        except TimeoutError:
            text = tr(
                "OpsTend cannot tell where {name} leads: the name server did not answer in time.",
                name=hostname,
            )
            if kept is not None and kept.error:
                text = tr(
                    "OpsTend cannot ask the Directory about {name}: {reason}",
                    name=hostname,
                    reason=kept.error,
                )
            checks.append(Check("dns", False, text, tr("Try again later."), blocking=acme))
            return checks
    if asked:
        pass
    elif not v4:
        checks.append(
            Check(
                "dns",
                False,
                tr("{name} does not lead anywhere yet.", name=hostname),
                entry.record(
                    tr(
                        "Create a DNS record of type A for {name} that points to {address}.",
                        name=hostname,
                        address=entry.wanted(),
                    ),
                    hostname,
                ),
                blocking=acme,
            )
        )
    elif all(a in accepted for a in v4):
        checks.append(
            Check(
                "dns",
                True,
                tr(
                    "{name} points to the entry ({addresses}).",
                    name=hostname,
                    addresses=", ".join(v4),
                ),
            )
        )
    elif _hidden(entry, v4) == "tunnel":
        # At another site, known only by its address inside the VPN.
        checks.append(
            Check(
                "dns",
                False,
                tr(
                    "{name} points to {addresses}. OpsTend cannot tell whether that is the "
                    "public address of {node}.",
                    name=hostname,
                    addresses=", ".join(v4),
                    node=entry.name,
                ),
                tr(
                    "Check that this is the public address of {node}, and enter it in "
                    "the settings of the public entry so that OpsTend can check it.",
                    node=entry.name,
                ),
                blocking=False,
            )
        )
    elif _hidden(entry, v4) == "router":
        # Behind a router: the name points to an address OpsTend cannot see from inside.
        checks.append(
            Check(
                "dns",
                False,
                tr(
                    "{name} points to {addresses}. OpsTend cannot tell whether that is the "
                    "public address of the network {node} is in.",
                    name=hostname,
                    addresses=", ".join(v4),
                    node=entry.name,
                ),
                tr(
                    "Check that this is your router's public address, and enter it in "
                    "the settings of the public entry so that OpsTend can check it."
                ),
                blocking=False,
            )
        )
    else:
        checks.append(
            Check(
                "dns",
                False,
                tr(
                    "{name} points to {addresses}, not to the entry.",
                    name=hostname,
                    addresses=", ".join(v4),
                ),
                tr(
                    "Change the DNS record of type A for {name} so that it points to {address}.",
                    name=hostname,
                    address=entry.wanted(),
                ),
                blocking=acme,
            )
        )
    if kept is not None and kept.error and not (v4 and all(a in accepted for a in v4)):
        checks.append(
            Check(
                "dns-directory",
                False,
                tr(
                    "OpsTend cannot ask the Directory about {name}: {reason}",
                    name=hostname,
                    reason=kept.error,
                ),
                tr("Try again later, or set the record in the Directory by hand."),
                blocking=False,
            )
        )
    if v6:
        checks.append(
            Check(
                "dns6",
                False,
                tr(
                    "{name} also has an IPv6 address ({addresses}). The entry answers over "
                    "IPv4 only, and a certificate authority may try IPv6 first.",
                    name=hostname,
                    addresses=", ".join(v6),
                ),
                tr("Remove the DNS record of type AAAA for {name}.", name=hostname),
                blocking=acme,
            )
        )
    for target in v4[:1]:
        closed = [port for port in PORTS if not await prober(target, port)]
        if closed:
            checks.append(
                Check(
                    "ports",
                    False,
                    tr(
                        "From here, {address} does not answer on port {ports}.",
                        address=target,
                        ports=" / ".join(str(p) for p in closed),
                    ),
                    tr(
                        "Check that TCP ports 80 and 443 of {node} are open to the "
                        "internet. Some networks do not let this node reach that address; "
                        "then this check cannot tell.",
                        node=entry.name,
                    )
                    if entry.tunnel
                    else tr(
                        "If a router is in front of {node}: forward TCP ports 80 and 443 to "
                        "{address}. Some routers do not answer their own public address "
                        "from inside; then this check cannot tell.",
                        node=entry.name,
                        address=entry.address,
                    ),
                    blocking=False,
                )
            )
        else:
            checks.append(
                Check(
                    "ports",
                    True,
                    tr("Ports 80 and 443 answer at {address}.", address=target),
                )
            )
    return checks


def blocking(checks: list[Check]) -> list[Check]:
    return [c for c in checks if not c.ok and c.blocking]


def listeners(ss_output: str) -> set[int]:
    """TCP ports something listens on, from `ss -Htln`."""
    out = set()
    for line in ss_output.splitlines():
        fields = line.split()
        if len(fields) >= 4 and fields[0] == "LISTEN":
            port = fields[3].rpartition(":")[2]
            if port.isdigit():
                out.add(int(port))
    return out
