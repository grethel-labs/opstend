"""The public entry at work: from the publications to what runs on the hosts.

Everything an entry does is derived from what the cluster stores: the entry
applications, the publications and where the applications run. `desired()` is that
derivation, a pure function; `sync()` makes the hosts match it. A change is therefore
always "change what is stored, then sync", and its way back is "restore what was
stored, then sync".

`sync()` in order:

1. Firewall rules on the hosts involved (`opstend entry-apply`): the single addresses
   an entry may reach, and which addresses may open an application's public port.
2. Ways through the VPN hub for an entry on a node at another site.
3. A network shared by the entry and an application on the same host.
4. Caddy checks the new configuration and, only then, loads it. A configuration Caddy
   refuses changes nothing: the one in use stays.
5. Shared networks nobody needs any more are removed.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import re
import time
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from opstend import directory_resolver, i18n, webtls
from opstend.adapters.runner import Runner
from opstend.core.host_names import name_of, named
from opstend.core.jobs import JobError
from opstend.core.models import Finding, Host, Publication, PublicationState, PublicationStatus
from opstend.core.store import Store
from opstend.deploy.spec import Exposure
from opstend.entry import caddy, callers, forward, guard, passed, paths, preflight, seen_from, trust
from opstend.entry import image as own_image
from opstend.entry.endpoint import Endpoint, PathRule, Problem, SignIn, resolve
from opstend.entry.hostside import UDP_GUARD, Guard, HostRules, Reach
from opstend.i18n import in_one_line, tr, trn
from opstend.system_services import Slot
from opstend.workloads import comeback, guest_forward, ingress, isolation
from opstend.workloads.backends import Can, lacks, publishes_on_host, why_not
from opstend.workloads.isolation import PRIVATE_4
from opstend.workloads.models import ENTRY_LINK as LINK_REASON
from opstend.workloads.models import Connection, Egress, Workload, WorkloadState

log = logging.getLogger("opstend.entry")

OPSTEND = "/opt/opstend/current/bin/opstend"
PROVIDER = "entry.provider"  # store meta: "external" while a reverse proxy of your own is used
APPLIED = "entry.applied"  # store meta: digests of what the hosts confirmed last
# store meta: entry -> the names it confirmed last, and those it may have been sent since.
SERVES = "entry.serves"
# store meta: host -> the guards it was given last, or may have been.
GUARDED = "entry.guarded"
COUNTED = "entry.counted"  # store meta: per entry, where the last count of its log stopped
# store meta: the private addresses a certificate authority's host name leads to
AUTHORITY = "entry.authority"
VERSIONS = "entry.versions"  # store meta: per entry, the version Caddy in it reports
# store meta: per host, the TCP and UDP forwards its table held when it was last given them
FORWARDED = "entry.forwarded"
# store meta: host -> what it may still hold ("rules", "forwards") because it left the
# fleet and could not be told. The oldest is dropped beyond LEFT_KEPT hosts.
LEFT = "entry.left"
LEFT_KEPT = 100
# store meta: what a job of a publication went on without, tried again until confirmed
OPEN = "entry.open"
ADAPTER = callers.ADAPTER
SERVICE = "server"
MAX_ENTRIES = 2
GONE = ("removed", "expired", "draft")
CADDY_ISSUER = "Caddy Local Authority"
CHECK_EVERY = timedelta(minutes=5)


def _changed() -> str:
    return tr(
        "The target shows another certificate than the confirmed one, so the entry sends "
        "nothing there."
    )


class EntryError(RuntimeError):
    """Something a person can act on; the text is shown as it is."""


@dataclass
class Ctx:
    """What the entry needs from the node it runs on."""

    store: Store
    write: Callable[[dict[str, Any]], Awaitable[Any]]
    runner: Callable[[str], Runner]  # host id -> the agent of that host
    adapters: Callable[[], dict[str, Any]]
    vpn: Callable[[], Any] | None = None  # () -> SiteVpn
    live: bool = True  # False: the demo, where no host exists
    probe_image: str = ""
    wait: float = 90.0  # how long a certificate may take
    resolver: preflight.Resolver = preflight.resolve
    # (entry, image) -> switch the entry to this image on the careful path of an update:
    # tried on a copy of its data first, the old image again if the new one fails.
    use_image: Callable[[str, str], Awaitable[Any]] | None = None
    # (action, arguments) -> what the guard provider's action answered (see entry.guard).
    ask: Callable[[str, list[str]], Awaitable[Any]] | None = None
    own_certificate: Path | None = None  # the web app's certificate on this node
    # Names in the Directory's zone, which OpsTend enters itself (`directory_dns.Published`).
    names: Any = None
    # application -> (why its published ports are not kept to the entry, what else to say);
    # fits the rules of its containers to what is published (`workloads.entry_ports`).
    guest_ports: Callable[[str], Awaitable[tuple[list[str], list[str]]]] | None = None
    # An entry in a machine: its server passes its ports on anew (`callers.can_be_told`).
    pass_on: Callable[[str], Awaitable[None]] | None = None


# --- what is stored ---------------------------------------------------------------------


def entries(store: Store, adapters: dict[str, Any], without: str | None = None) -> list[Workload]:
    """The applications that fill the slot, oldest first. `without` leaves one out:
    the entry that is about to be removed. Only OpsTend's own adapter fills the slot:
    what OpsTend writes is Caddy's configuration, loaded through Caddy's admin socket,
    so an adapter of your own could only repeat it. What may differ is the image.
    """
    out = []
    for doc in store.list("workload"):
        adapter = adapters.get(doc.get("adapter") or "")
        if adapter is None or Slot.PUBLIC_ENTRY not in adapter.provides:
            continue
        if adapter.id != ADAPTER or adapter.status != "curated":
            continue
        if doc["id"] == without:
            continue
        if doc.get("state") in GONE or doc.get("environment") == "sandbox":
            continue
        out.append(Workload.model_validate(doc))
    return sorted(out, key=lambda w: (w.created_at, w.id))


def provider(store: Store, adapters: dict[str, Any]) -> str:
    if entries(store, adapters):
        return "managed"
    return "external" if store.meta(PROVIDER) == "external" else "none"


def publications(store: Store) -> list[Publication]:
    return sorted(
        (Publication.model_validate(d) for d in store.list("publication")),
        key=lambda p: p.hostname,
    )


def of_workload(store: Store, workload_id: str) -> list[Publication]:
    return [p for p in publications(store) if p.workload_id == workload_id]


def live_for(store: Store, workload_id: str) -> list[Publication]:
    return [p for p in of_workload(store, workload_id) if p.state == PublicationState.LIVE]


def live_by_workload(store: Store) -> dict[str, list[str]]:
    """Application -> its public entries that are live."""
    out: dict[str, list[str]] = {}
    for p in publications(store):
        if p.state == PublicationState.LIVE and p.workload_id:
            out.setdefault(p.workload_id, []).append(p.id)
    return out


def certificates_changed(store: Store) -> datetime | None:
    """When the newest name went live: the entries' certificates (their data) changed then.
    Their backup is due again at once, not at the next night, because a replacement host
    can then use the certificates instead of asking the authority again."""
    times = [p.created_at for p in publications(store) if p.state == PublicationState.LIVE]
    return max(times) if times else None


def options_of(entry: Workload) -> caddy.Options:
    s = entry.settings
    return caddy.Options(
        acme_directory=str(s.get("acme_directory") or caddy.LETS_ENCRYPT),
        acme_email=str(s.get("acme_email") or ""),
        acme_roots=bool(str(s.get("acme_root") or "").strip()),
    )


def public_addresses(entry: Workload) -> list[str]:
    out = []
    for part in re.split(r"[,\s]+", str(entry.settings.get("public_addresses") or "")):
        try:
            out.append(str(ipaddress.IPv4Address(part)))
        except ValueError:
            continue
    return out


def record_address(store: Store, adapters: dict[str, Any]) -> tuple[str, list[str]] | None:
    """Where a name of the entry OpsTend runs is to lead, and every address that counts
    as leading there: the entry node's own address in the local network, else its public
    one. None when there is no such entry, or only an address inside the VPN is known."""
    found = entries(store, adapters)
    if not found:
        return None
    host = _hosts(store).get(found[0].host_id or "")
    tunnel, _ = _tunnel_sources(store, found[0].host_id or "", "")
    own = "" if host is None or (tunnel and host.address == tunnel) else host.address
    public = public_addresses(found[0])
    address = own if own and _private(own) else (public[0] if public else own)
    if not address:
        return None
    return address, [a for a in [address, own, *public] if a]


def _hosts(store: Store) -> dict[str, Host]:
    """Hosts by id, a node's host under the node's name."""
    found = named([Host.model_validate(d) for d in store.list("host")], store.list("node"))
    return {h.id: h for h in found}


def _port(w: Workload, service: str | None, port: int | None, protocol: str = "tcp") -> Any:
    for s in w.services:
        if s.name == service:
            for p in s.ports:
                if p.container == port and p.protocol == protocol:
                    return p
    return None


def offered(w: Workload) -> list[dict[str, Any]]:
    """Ports of an application that can get a public entry: those it offers outside."""
    return [
        {
            "service": s.name,
            "port": p.container,
            "exposure": str(p.exposure),
            "hostname": p.hostname,
        }
        for s in w.services
        for p in s.ports
        if p.protocol == "tcp" and p.exposure in (Exposure.LAN, Exposure.PUBLIC)
    ]


def target_of(w: Workload, host: Host | None, port: int, protocol: str = "tcp") -> str:
    """Where a reverse proxy sends requests for this port: the port it is published on
    at its host, which beside the public entry is not its own (`Workload.host_ports`)."""
    return f"{w.bind(host.address) if host else '?'}:{w.host_port(port, protocol)}"


def new_id(store: Store, hostname: str) -> str:
    base = "pub-" + re.sub(r"[^a-z0-9]+", "-", hostname).strip("-")[:50]
    taken = {d["id"] for d in store.list("publication")}
    return next(c for n in range(1000) if (c := base if not n else f"{base}-{n}") not in taken)


async def checks(
    ctx: Ctx,
    hostname: str,
    certificate: str = "acme",
    exclude: str | None = None,
    protocol: str = "http",
) -> list[preflight.Check]:
    """The preflight for a host name, with what this installation knows. For a TCP or
    UDP publication the name is for people only: it may also lead to a web application,
    and no certificate depends on it, so its DNS record is a warning, not a condition."""
    names = {d["id"]: d.get("name", d["id"]) for d in ctx.store.list("workload")}
    layer4 = protocol != "http"
    taken = {
        p.hostname: names.get(p.workload_id or "", p.workload_id or "") or target_name(ctx.store, p)
        for p in publications(ctx.store)
        if p.id != exclude and p.protocol == "http" and not layer4
    }
    if layer4:
        certificate = "internal"
        found_checks = await _checks(ctx, hostname, certificate, taken)
        return [c for c in found_checks if c.id != "ports"]
    return await _checks(ctx, hostname, certificate, taken)


async def _checks(
    ctx: Ctx, hostname: str, certificate: str, taken: dict[str, str]
) -> list[preflight.Check]:
    adapters = ctx.adapters()
    found = entries(ctx.store, adapters)
    if not found and provider(ctx.store, adapters) == "external":
        # A reverse proxy of your own: only what OpsTend can know is checked.
        problem = preflight.hostname_problem(hostname)
        out = [
            preflight.Check(
                "name",
                problem is None,
                problem or tr("{name} is a valid host name.", name=hostname),
            )
        ]
        if hostname in taken:
            out.append(
                preflight.Check(
                    "unique",
                    False,
                    tr("{name} already leads to {app}.", name=hostname, app=taken[hostname]),
                    tr("Choose another name, or remove that entry first."),
                )
            )
        return out
    entry = None
    if found:
        first = found[0]
        host = _hosts(ctx.store).get(first.host_id or "")
        tunnel, _ = _tunnel_sources(ctx.store, first.host_id or "", "")
        entry = preflight.Entry(
            name=host.name if host else first.id,
            address=host.address if host else "",
            public=public_addresses(first),
            # A backup stops it for a moment and an update makes it anew: the job that
            # publishes waits for either, so it is not refused while they last.
            running=first.state in ("running", "deploying", "backing-up", "updating"),
            tunnel=bool(host and tunnel and host.address == tunnel),
        )
    if ctx.live:
        return await preflight.run(
            hostname,
            certificate=certificate,
            entry=entry,
            taken=taken,
            resolver=ctx.resolver,
            kept=await ctx.names.look(hostname) if ctx.names else None,
        )

    async def resolver(_name: str) -> tuple[list[str], list[str]]:
        return ([entry.wanted()] if entry else []), []

    async def prober(_address: str, _port: int) -> bool:
        return True

    return await preflight.run(
        hostname,
        certificate=certificate,
        entry=entry,
        taken=taken,
        resolver=resolver,
        prober=prober,
        kept=await ctx.names.look(hostname) if ctx.names else None,
    )


def service_id(endpoint: Endpoint) -> str:
    """The id that names what a publication leads to (for audit and job targets)."""
    if endpoint.kind == "workload":
        return f"wl-{endpoint.workload}"
    return f"{endpoint.kind}-{getattr(endpoint, endpoint.kind)}"


def job_target(pub: Publication) -> str:
    """What a job about a publication is about: its application, guest or host."""
    e = pub.endpoint
    if e.kind == "workload":
        return f"workload/{e.workload}"
    if e.kind in ("guest", "host"):
        return f"{e.kind}/{getattr(e, e.kind)}"
    return "entry/public"


def document(
    store: Store,
    target: Workload | Endpoint,
    *,
    service: str | None = None,
    port: int | None = None,
    hostname: str,
    access: list[str],
    certificate: str,
    max_upload_mb: int,
    user: str,
    upstream_https: bool = False,
    protocol: Literal["http", "tcp", "udp"] = "http",
    public_port: int | None = None,
    sign_in: SignIn | None = None,
    path_rules: list[PathRule] | None = None,
    path_groups: list[str] | None = None,
) -> dict[str, Any]:
    """A new publication as it is stored, or ValueError with what is wrong. `target` is
    an endpoint, or an application with `service` and `port` (as before endpoints).
    `protocol` tcp or udp: the entry's host forwards `public_port` to it as it is."""
    layer4 = protocol in ("tcp", "udp")
    sign_in = sign_in or SignIn()
    if isinstance(target, Workload):
        if port is None:
            raise ValueError(tr("The application does not offer this port."))
        endpoint = Endpoint(kind="workload", workload=target.id, service=service, port=port)
        workload: Workload | None = target
    else:
        endpoint = target
        workload = None
        if endpoint.kind == "workload":
            doc = store.get("workload", endpoint.workload or "")
            if doc is None or doc.get("state") in GONE:
                raise ValueError(tr("Application not found"))
            workload = Workload.model_validate(doc)
    if workload is not None:
        offered_as = protocol if layer4 else "tcp"
        if _port(workload, endpoint.service, endpoint.port, offered_as) is None:
            raise ValueError(tr("The application does not offer this port."))
        if workload.environment == "sandbox":
            raise ValueError(tr("A sandbox is never published. Take it into operation first."))
        if workload.listen_all:
            raise ValueError(tr("The public entry itself cannot be published."))
    if problem := preflight.ranges_problem(access):
        raise ValueError(problem)
    if layer4:
        if sign_in.mode != "none":
            raise ValueError(
                tr(
                    "Nobody can be asked to sign in in front of a TCP or UDP port. Limit it "
                    "to address ranges instead."
                )
            )
        if any(ipaddress.ip_network(r, strict=False).version != 4 for r in access):
            raise ValueError(tr("A TCP or UDP port can be limited to IPv4 address ranges only."))
        if public_port is None:
            raise ValueError(tr("A TCP or UDP publication needs a public port."))
        if path_rules:
            raise ValueError(tr("A TCP or UDP port has no paths that could be closed."))
        upstream_https = False
    else:
        public_port = None
    if workload is not None:
        # Where an application's port is reached from another host; on the entry's own
        # host the entry reaches it over a network of their own.
        host = _hosts(store).get(workload.reached_on() or "")
        target_text = target_of(workload, host, endpoint.port, offered_as)
    else:
        found = resolve(store, endpoint)
        if isinstance(found, Problem):
            raise ValueError(found.text)
        target_text = f"{found.address}:{found.port}"
    ranges = preflight.normal_ranges(access)
    pub = Publication(
        id=new_id(store, hostname),
        hostname=hostname,
        service_id=service_id(endpoint),
        proxy_host="",
        target=target_text,
        public=not ranges,
        endpoint=endpoint,
        protocol=protocol,
        public_port=public_port,
        upstream_https=upstream_https,
        sign_in=sign_in,
        paths=path_rules or [],
        path_groups=path_groups or [],
        access=ranges,
        certificate=certificate,
        max_upload_mb=max_upload_mb,
        created_by=user,
    )
    if layer4 and (problem := taken_problem(store, pub)):
        raise ValueError(problem)
    return pub.model_dump(mode="json")


async def steps_for(
    ctx: Ctx, workload: Workload, user: str
) -> tuple[list[dict[str, Any]], list[str]]:
    """For an application that declares ports for the public with a host name: the
    steps that publish them, and plain sentences about what is not published and why.
    Without an entry nothing is published, and the sentence says so.
    """
    wanted = [o for o in offered(workload) if o["exposure"] == "public" and o["hostname"]]
    if not wanted or workload.environment == "sandbox" or workload.listen_all:
        return [], []
    if provider(ctx.store, ctx.adapters()) == "none":
        return [], [
            tr(
                "There is no public entry: {names} is not published, and the port is "
                "reachable in the local network only.",
                names=", ".join(str(o["hostname"]) for o in wanted),
            )
        ]
    steps: list[dict[str, Any]] = []
    notes: list[str] = []
    for o in wanted:
        name = str(o["hostname"]).strip().lower()
        failed = preflight.blocking(await checks(ctx, name))
        if failed:
            notes.append(
                tr(
                    "{name} is not published yet: {why} {todo} Then add the public "
                    "entry on the application's page.",
                    name=name,
                    why=failed[0].text,
                    todo=failed[0].todo,
                )
            )
            continue
        closed = paths.closed_by_adapter(ctx.adapters(), workload.adapter, o["service"], o["port"])
        if closed and ctx.live and (old := paths.old_nodes(ctx.store)):
            notes.append(
                tr(
                    "{name} is not published yet: {why} {todo} Then add the public "
                    "entry on the application's page.",
                    name=name,
                    why=paths.wait_text(old),
                    todo="",
                )
            )
            continue
        doc = document(
            ctx.store,
            workload,
            service=o["service"],
            port=o["port"],
            hostname=name,
            access=[],
            certificate="acme",
            max_upload_mb=1024,
            user=user,
            path_rules=paths.completed([], closed),
        )
        step = {"publication": doc["id"], "document": doc}
        if ctx.names and (dns := await ctx.names.planned(name)):
            step["dns"] = dns
        steps.append(step)
        notes.append(tr("{name} is published: open to everyone who knows the name.", name=name))
    return steps, notes


# --- what should be -------------------------------------------------------------------


@dataclass
class Desired:
    configs: dict[str, dict[str, Any]] = field(default_factory=dict)  # entry id -> Caddy
    rules: dict[str, HostRules] = field(default_factory=dict)  # host id -> firewall
    links: dict[str, list[Connection]] = field(default_factory=dict)  # entry id -> paths
    passages: list[tuple[str, str, int]] = field(default_factory=list)  # peer, target, port
    problems: dict[str, str] = field(default_factory=dict)  # publication id -> why not
    # publication id -> address:port it leads to now (guests, hosts, addresses)
    targets: dict[str, str] = field(default_factory=dict)
    udp_passages: list[tuple[str, str, int]] = field(default_factory=list)  # peer, target, port
    forwards: dict[str, list[forward.Forward]] = field(default_factory=dict)  # host id -> L4
    # entry id -> what it serves (not part of the digests: `configs` holds the same)
    routes: dict[str, list[caddy.Route]] = field(default_factory=dict)
    # "host/application" -> forwarders that follow publications (`entry.passed`)
    forwarders: passed.Wanted = field(default_factory=dict)
    # entry id -> its configuration with the limited names closed, for an entry whose node
    # went back a version (`callers.went_back`) and that has what `configs` holds, loaded
    # before: Caddy keeps that, also over a restart. Loaded again, it gets this one.
    still: dict[str, dict[str, Any]] = field(default_factory=dict)

    def digests(self) -> dict[str, Any]:
        # Named only where there are any, so that what was applied before TCP and UDP
        # publications existed still counts as up to date.
        passages: list[Any] = sorted(self.passages)
        passages += [("udp", *p) for p in sorted(self.udp_passages)]
        out = self._digests(passages)
        # A record without this was written when it did not say what each entry had
        # confirmed: it counts as out of date.
        out["confirmed"] = 1
        if self.forwards:
            out["forwards"] = {
                k: caddy.digest(
                    [f.model_dump(mode="json") for f in sorted(v, key=forward.Forward.key)]
                )
                for k, v in sorted(self.forwards.items())
            }
        if self.forwarders:
            out["forwarders"] = {
                k: caddy.digest(passed.spec(v)) for k, v in sorted(self.forwarders.items())
            }
        return out

    def _digests(self, passages: list[Any]) -> dict[str, Any]:
        return {
            "configs": {k: caddy.digest(v) for k, v in sorted(self.configs.items())},
            "hosts": {
                k: caddy.digest(v.model_dump(mode="json"))
                for k, v in sorted(self.rules.items())
                if not v.empty()
            },
            "links": {
                k: caddy.digest([c.model_dump(mode="json") for c in v])
                for k, v in sorted(self.links.items())
                if v
            },
            "passages": caddy.digest(passages) if passages else "",
        }


def _compared(digests: dict[str, Any]) -> dict[str, Any]:
    out = {k: digests.get(k) for k in ("confirmed", "configs", "hosts", "links", "passages")}
    for part in ("forwards", "forwarders"):
        if digests.get(part):
            out[part] = digests[part]
    return out


def _private(address: str) -> bool:
    try:
        return not ipaddress.ip_address(address).is_global
    except ValueError:
        return False


_CLOSED = [ipaddress.ip_network(n.strip()) for n in PRIVATE_4.split(",")]


def _closed_to_containers(address: str) -> bool:
    """Whether the firewall keeps a sealed-in container from this address: then the
    entry needs a way of its own to it."""
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return False
    # Its own loopback is the container itself: no way out leads there.
    return not ip.is_loopback and not ip.is_unspecified and any(ip in n for n in _CLOSED)


def authority_addresses(store: Store) -> dict[str, list[str]]:
    """Host name of a certificate authority -> the private addresses it leads to, as
    looked up last (`look_up_authority`)."""
    try:
        found = json.loads(store.meta(AUTHORITY) or "{}")
        return {str(name): [str(a) for a in addresses] for name, addresses in found.items()}
    except (ValueError, AttributeError, TypeError):
        return {}


async def look_up_authority(ctx: Ctx) -> bool:
    """A certificate authority of your own usually has a name that leads into a private
    network, where a sealed-in container may not go. OpsTend looks the name up on this
    node and keeps the private addresses, so that the entry gets exactly this way out.
    A name that cannot be looked up now keeps what was known. Returns whether it changed.
    """
    if not ctx.live:
        return False
    known = authority_addresses(ctx.store)
    now: dict[str, list[str]] = {}
    for e in entries(ctx.store, ctx.adapters()):
        name = urlsplit(options_of(e).acme_directory).hostname or ""
        if not name or name in now:
            continue
        with contextlib.suppress(ValueError):
            ipaddress.ip_address(name)
            continue  # an address needs no looking up
        try:
            v4, _ = await ctx.resolver(name)
        except Exception:
            v4 = []
        closed = sorted(a for a in v4 if _closed_to_containers(a))[:4]
        if not v4 and name in known:
            now[name] = known[name]
        elif closed:
            now[name] = closed
    if now == known:
        return False
    await ctx.write({"op": "meta", "key": AUTHORITY, "value": json.dumps(now, sort_keys=True)})
    return True


async def look_up_seen_from(ctx: Ctx) -> None:
    """The addresses servers have toward their published virtual machines (`seen_from`)."""
    ids = {p.workload_id for p in publications(ctx.store)}
    docs = [ctx.store.get("workload", i) for i in ids if i]
    published = [Workload.model_validate(d) for d in docs if d]
    moving = [v for w in published for v in _moving(ctx.store, w)]
    # Also a server that passes a port on beside the publication, or will: its forwarder
    # comes from that address.
    passing = [w for w in published if (w.guest or {}).get("forwarded")]
    await seen_from.look_up(
        ctx,
        {str(e.host_id) for e in entries(ctx.store, ctx.adapters())}
        | {seen_from.server_of(ctx.store, w) for w in [*passing, *moving] if w.guest},
        [*published, *moving],
    )


def _tunnel_sources(store: Store, entry_host: str, app_host: str) -> tuple[str | None, list[str]]:
    """For an entry on a VPN peer: its tunnel address, and the addresses its requests
    arrive from at an application's host.
    """
    vpn = store.get("vpn", "site")
    if not vpn:
        return None, []
    nodes = {n["id"]: n for n in store.list("node")}
    node = next((n for n in nodes.values() if n.get("host_id") == entry_host), None)
    if node is None:
        return None, []
    peers = vpn.get("peers", [])
    peer = next((p for p in peers if p.get("node_id") == node["id"]), None)
    if peer is None:
        # A node outside is known by its tunnel address, also where its peer lost the
        # node it belongs to (the VPN heals that, see `SiteVpn.link_nodes`).
        peer = next(
            (p for p in peers if not p.get("node_id") and p.get("address") == node.get("address")),
            None,
        )
    if peer is None:
        return None, []
    sources = [str(peer["address"])]
    hub = nodes.get(vpn.get("hub_node") or "")
    if hub and hub.get("host_id") != app_host:
        # Through the hub into the local network: the hub's own address is what arrives.
        with contextlib.suppress(ValueError):
            sources.append(str(ipaddress.IPv4Address(hub.get("address"))))
    return str(peer["address"]), sources


def tunnel_addresses(store: Store) -> frozenset[str]:
    """The tunnel addresses requests of the public entries arrive from, at OpsTend
    itself: the people's own addresses are in X-Forwarded-For only on those.
    """
    found = set()
    for e in store_entries(store):
        tunnel, _ = _tunnel_sources(store, e.host_id or "", "")
        if tunnel:
            found.add(tunnel)
    return frozenset(found)


def _restricted(store: Store, tunnel: str) -> bool:
    vpn = store.get("vpn", "site") or {}
    peer = next((p for p in vpn.get("peers", []) if p.get("address") == tunnel), None)
    return peer is not None and peer.get("access", "cluster") == "cluster"


def _in_vpn(store: Store, address: str) -> bool:
    """Whether the VPN leads to this address: its own network or a local network of the
    hub that peers route into the tunnel."""
    vpn = store.get("vpn", "site") or {}
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return False
    for net in [vpn.get("subnet"), *(vpn.get("networks") or [])]:
        with contextlib.suppress(ValueError, TypeError):
            if ip in ipaddress.IPv4Network(str(net), strict=False):
                return True
    return False


def _hub_routes(store: Store, address: str) -> bool:
    """Whether the VPN hub reaches this address itself, without the tunnel: a network of
    one of its interfaces (an internal bridge it is the gateway of) or a route it has, as
    the hub last said (`Vpn.hub_routes`; unknown counts as no)."""
    vpn = store.get("vpn", "site") or {}
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return False
    for net in vpn.get("hub_routes") or []:
        with contextlib.suppress(ValueError, TypeError):
            if ip in ipaddress.IPv4Network(str(net), strict=False):
                return True
    return False


def _beyond_vpn(store: Store, tunnel: str, address: str) -> str | None:
    """Why an entry at another site (its peer: `tunnel`) cannot reach `address`, or None.
    A peer limited to OpsTend is also led to an address the hub reaches itself: exactly
    that address, through the passage of the publication (`manager.routed`). A peer with
    access to the local networks is never widened."""
    if _in_vpn(store, address):
        return None
    if _restricted(store, tunnel) and _hub_routes(store, address):
        return None
    return tr(
        "The entry is at another site, and OpsTend's VPN does not lead to "
        "{address}. Add its network to the networks of the VPN, or run the "
        "entry where it reaches {address}.",
        address=address,
    )


def _asked_paths(p: Publication) -> tuple[str, ...]:
    """The paths that alone ask for sign-in; none where the whole name does."""
    return () if guard.guarded(p) else tuple(paths.after_sign_in(p.paths))


def _toward(
    store: Store,
    p: Publication,
    found: list[Workload],
    hosts: dict[str, Host],
    out: Desired,
    routes: dict[str, list[caddy.Route]],
    reach: dict[str, set[Reach]],
    passages: set[tuple[str, str, int]],
    guards: dict[str, caddy.Guard | None] | None = None,
) -> None:
    """A publication of a guest, a host or an address: every entry reaches the address
    through one way out of its network, through the VPN hub where the entry is at
    another site. OpsTend does not manage the target's firewall, so nothing is guarded
    there."""
    target = resolve(store, p.endpoint)
    if isinstance(target, Problem):
        out.problems[p.id] = target.text
        return
    ways: list[tuple[str, Reach, tuple[str, str, int] | None]] = []
    for e in found:
        entry_host = hosts.get(e.host_id or "")
        if entry_host is None:
            continue
        passage = None
        tunnel, _ = _tunnel_sources(store, entry_host.id, target.node_host or "")
        if tunnel and target.node_host != entry_host.id:
            if why := _beyond_vpn(store, tunnel, target.address):
                out.problems[p.id] = why
                return
            if _restricted(store, tunnel):
                passage = (tunnel, target.address, target.port)
        ways.append(
            (e.id, Reach(network=e.network_name, address=target.address, port=target.port), passage)
        )
    out.targets[p.id] = f"{target.address}:{target.port}"
    for entry_id, way, passage in ways:
        entry = next(e for e in found if e.id == entry_id)
        reach.setdefault(str(entry.host_id), set()).add(way)
        if passage:
            passages.add(passage)
        routes[entry_id].append(
            caddy.Route(
                hostname=p.hostname,
                upstream=f"{target.address}:{target.port}",
                ranges=tuple(p.access),
                certificate=p.certificate,
                hsts=p.hsts and p.certificate != "internal",
                max_upload_mb=p.max_upload_mb,
                upstream_tls=p.upstream_https,
                trust=p.upstream_trust,
                guard=(guards or {}).get(entry_id),
                blocked=tuple(paths.blocked(p.paths)),
                sign_in_paths=_asked_paths(p),
            )
        )


def _beside(w: Workload, entry_host: str, port: int, service: str) -> str:
    """How an entry on `entry_host` reaches `w` beside it: the container `<id>-<this>` that
    joins a network with it (the service's own, or for an application in a Proxmox
    container its forwarder), "" when the way goes to an address like from any other
    host."""
    if entry_host != w.host_id:
        return ""
    return service if publishes_on_host(w) else f"in-{port}"


def _passes(out: Desired, w: Workload, port: int, sources: set[str] | None = None) -> None:
    """A publication asks for the forwarder of this port; `sources`: an entry elsewhere,
    so the server listens for it."""
    ports = out.forwarders.setdefault(f"{w.host_id}/{w.id}", {})
    before = ports.get(port, guest_forward.Passed())
    ports[port] = guest_forward.Passed(
        publish=before.publish or sources is not None,
        beside=before.beside or sources is None,
        sources=tuple(sorted({*before.sources, *(sources or ())})),
    )


def _taken(
    store: Store,
    w: Workload,
    server: Host,
    port: int,
    workloads: dict[str, Workload],
    out: Desired,
) -> str:
    """Why `server` cannot listen for port `port` of `w`: another application does. Where
    a forwarder was made already, it stays with its application: a new publication never
    takes a port from a running one."""
    outside = w.host_port(port)
    held = passed.made(store)
    mine = held.get(f"{server.id}/{w.id}", {}).get("ports", {}).get(str(port))
    for other in workloads.values():
        if other.id == w.id or other.reached_on() != server.id or other.state in GONE:
            continue
        if passed.follows_publication(other):
            noted = held.get(f"{server.id}/{other.id}", {}).get("ports", {})
            listens = [other.host_port(int(c)) for c, v in noted.items() if v[0]]
            if not (mine and mine[0]):
                asked = out.forwarders.get(f"{server.id}/{other.id}", {})
                listens += [other.host_port(c) for c, p in asked.items() if p.publish]
        else:
            listens = [other.host_port(spec.container) for _, spec in ingress.ports(other)]
        if outside in listens:
            return tr(
                "Port {port} of {host} is used by {application}, so the entry cannot reach "
                "{name} there.",
                port=outside,
                host=server.name,
                application=other.name,
                name=w.name,
            )
    return ""


def passed_on_from(hosts: dict[str, Host], w: Workload, port: int) -> tuple[str, str] | None:
    """The virtual machine's server that passes port `port` of `w` on as well, as (host,
    address): what is kept for the entry in the machine is kept for it there too."""
    kept = (w.guest or {}).get("forwarded") or {}
    server = hosts.get(str(kept.get("host") or ""))
    # A libvirt server is where the port is published (`reached_on`), guarded already.
    if server is None or kept.get("way") == "host" or port not in (kept.get("ports") or []):
        return None
    # The address its forwarder is bound to (`guest_reach.reach`).
    return server.id, w.bind(server.address)


def _moving(store: Store, w: Workload) -> list[Workload]:
    """The other places a change of runtime under way has `w` at: the one it leaves or
    the one it goes to. Something may listen there before `w` is stored as being there."""
    found = store.get(comeback.RUNTIME, w.id)
    if not found:
        return []
    mark = comeback.Mark.model_validate(found)
    places = [Workload.model_validate(d) for d in (mark.before, mark.after)]
    return [v for v in places if v.host_id != w.host_id]


def _keep_while_moving(
    store: Store,
    p: Publication,
    w: Workload,
    found: list[Workload],
    hosts: dict[str, Host],
    guards: dict[str, dict[tuple[str, int, str], set[str]]],
) -> None:
    for v in _moving(store, w):
        protocol = "udp" if p.protocol == "udp" else "tcp"
        port = _port(v, p.endpoint.service, p.endpoint.port, protocol)
        host = hosts.get(v.reached_on() or "")
        if port is None or host is None or port.exposure != Exposure.PUBLIC:
            continue
        bind = v.bind(host.address)
        # The server's forwarder to a new machine is checked before the change is over.
        sources = seen_from.toward(store, seen_from.server_of(store, v), v, bind)
        for e in found:
            if entry_host := hosts.get(e.host_id or ""):
                sources.add(entry_host.address)
                sources.update(seen_from.toward(store, entry_host.id, v, bind))
                sources.update(_tunnel_sources(store, entry_host.id, host.id)[1])
        key = (bind, v.host_port(int(p.endpoint.port or 0)), protocol)
        guards.setdefault(host.id, {}).setdefault(key, set()).update(_guard_sources(sources))


def _guard_sources(addresses: set[str]) -> set[str]:
    valid = set()
    for a in addresses:
        with contextlib.suppress(ValueError):
            valid.add(str(ipaddress.IPv4Address(a)))
    return valid


def reserved_ports(store: Store) -> set[int]:
    """Public ports of the entry's host that are never forwarded."""
    vpn = store.get("vpn", "site") or {}
    return set(forward.RESERVED) | {int(vpn.get("listen_port") or 51820)}


def _forward(
    store: Store,
    p: Publication,
    found: list[Workload],
    hosts: dict[str, Host],
    out: Desired,
    guards: dict[str, dict[tuple[str, int, str], set[str]]],
    passages: set[tuple[str, str, int]],
    udp: set[tuple[str, str, int]],
) -> None:
    """A TCP or UDP publication: every entry's host forwards its public port to the
    target, through the VPN hub where the entry is at another site."""
    target = resolve(store, p.endpoint, p.protocol)
    if isinstance(target, Problem):
        out.problems[p.id] = target.text
        return
    nodes = {n.get("host_id"): n for n in store.list("node")}
    plans = []
    for e in found:
        entry_host = hosts.get(e.host_id or "")
        if entry_host is None or p.public_port is None:
            continue
        if forward.FEATURE not in (nodes.get(entry_host.id) or {}).get("features", []):
            out.problems[p.id] = tr(
                "OpsTend on {node} cannot forward TCP or UDP yet. It can once it runs "
                "the current version.",
                node=entry_host.name,
            )
            return
        if p.endpoint.kind == "workload" and target.node_host == entry_host.id:
            out.problems[p.id] = tr(
                "The entry cannot forward TCP or UDP to an application on its own host. "
                "Run the application on another host."
            )
            return
        passage = None
        tunnel, arriving = _tunnel_sources(store, entry_host.id, target.node_host or "")
        if tunnel and target.node_host != entry_host.id:
            if why := _beyond_vpn(store, tunnel, target.address):
                out.problems[p.id] = why
                return
            if _restricted(store, tunnel):
                passage = (tunnel, target.address, target.port)
        if passage and p.protocol == "udp" and not _all_read_udp(store):
            out.problems[p.id] = tr(
                "Not every node of OpsTend can pass UDP through the VPN yet. It works "
                "once every node runs the current version."
            )
            return
        plans.append((entry_host, passage, {entry_host.address, *arriving}))
    opened: Workload | None = None
    if p.endpoint.kind == "workload" and p.protocol == "tcp" and target.node_host:
        w = Workload.model_validate(store.get("workload", p.endpoint.workload or ""))
        if passed.follows_publication(w) and plans:
            let_in = _guard_sources({s for _, _, sources in plans for s in sources})
            workloads = {d["id"]: Workload.model_validate(d) for d in store.list("workload")}
            server = hosts.get(target.node_host)
            why = guest_forward.unknown_entry()
            if let_in and server:
                why = _taken(store, w, server, int(p.endpoint.port), workloads, out)
            if why:
                out.problems[p.id] = why
                return
            opened = w
            _passes(out, w, int(p.endpoint.port), let_in)
    ranges = []
    for r in p.access:
        with contextlib.suppress(ValueError):
            ranges.append(str(ipaddress.IPv4Network(r, strict=False)))
    out.targets[p.id] = f"{target.address}:{target.port}"
    for entry_host, passage, sources in plans:
        out.forwards.setdefault(entry_host.id, []).append(
            forward.Forward(
                protocol="udp" if p.protocol == "udp" else "tcp",
                public_port=int(p.public_port or 0),
                target=target.address,
                port=target.port,
                sources=tuple(ranges),
            )
        )
        if passage:
            (udp if p.protocol == "udp" else passages).add(passage)
        if p.endpoint.kind == "workload" and target.node_host:
            w = Workload.model_validate(store.get("workload", p.endpoint.workload or ""))
            port = _port(w, p.endpoint.service, p.endpoint.port, p.protocol)
            if (
                port is not None
                and (opened is not None or port.exposure == Exposure.PUBLIC)
                and (p.protocol != "udp" or _takes_udp_guards(store, target.node_host))
            ):
                # Meant for the entry: nobody else opens this port while it is forwarded.
                beside = seen_from.toward(store, entry_host.id, w, target.address)
                admitted = _guard_sources(sources | beside)
                guards.setdefault(target.node_host, {}).setdefault(
                    (target.address, target.port, p.protocol), set()
                ).update(admitted)
                inside = int(p.endpoint.port or 0)
                if p.protocol == "tcp" and (passed_by := passed_on_from(hosts, w, inside)):
                    server_id, address = passed_by
                    key = (address, w.host_port(inside), "tcp")
                    guards.setdefault(server_id, {}).setdefault(key, set()).update(admitted)


def _guard_of(
    store: Store,
    e: Workload,
    found: guard.GuardProvider | None,
    adapters: dict[str, Any],
    hosts: dict[str, Host],
    out: Desired,
    reach: dict[str, set[Reach]],
    passages: set[tuple[str, str, int]],
) -> caddy.Guard:
    """How entry `e` asks the guard provider: over a network of their own on one host,
    else one way out to its published port (through the VPN hub where needed). Without
    a provider it can reach, nothing passes (`dial` empty)."""
    if found is None:
        # Nobody is there to say who is signed in, so no client may say it either.
        known = [a.forward_auth for a in adapters.values() if getattr(a, "forward_auth", None)]
        names = tuple(sorted({name for fa in known for name in fa.copy_headers}))
        return caddy.Guard(dial="", path="/", prefix="/", copy_headers=names)
    w, fa = found.workload, found.forward_auth
    names = tuple(fa.copy_headers)
    closed = caddy.Guard(dial="", path=fa.path, prefix=fa.prefix, copy_headers=names)
    port = _port(w, fa.service, fa.port)
    host = hosts.get(w.reached_on() or "")
    entry_host = hosts.get(e.host_id or "")
    if port is None or host is None or entry_host is None or w.closed_off:
        return closed
    if e.host_id == w.host_id:
        dial = f"{w.container(fa.service)}:{fa.port}"
        out.links[e.id].append(
            Connection(to_workload=w.id, to_service=fa.service, port=fa.port, reason=LINK_REASON)
        )
    elif port.exposure == Exposure.INTERNAL:
        return closed
    else:
        bind, outside = w.bind(host.address), w.host_port(fa.port)
        dial = f"{bind}:{outside}"
        reach.setdefault(entry_host.id, set()).add(
            Reach(network=e.network_name, address=bind, port=outside)
        )
        tunnel, _ = _tunnel_sources(store, entry_host.id, host.id)
        if tunnel and _restricted(store, tunnel):
            passages.add((tunnel, bind, outside))
    return caddy.Guard(dial=dial, path=fa.path, prefix=fa.prefix, copy_headers=names)


def _all_read_udp(store: Store) -> bool:
    from opstend.vpn.manager import REACH_FEATURE

    return all(
        REACH_FEATURE in (n.get("features") or [])
        for n in store.list("node")
        if n.get("state") != "left"
    )


def desired(
    store: Store,
    adapters: dict[str, Any],
    without: str | None = None,
    extra: Workload | None = None,
    adding: Publication | None = None,
    only: str | None = None,
) -> Desired:
    """What every entry serves and what the hosts must allow for it. `extra` is an
    entry that is not stored yet: what it would serve is worked out before it exists.
    `adding` is a publication that is not stored yet, planned as if it were live.
    `only` plans for that publication alone: what it needs of the hosts.
    """
    out = Desired()
    found = [e for e in entries(store, adapters, without) if e.host_id]
    if extra is not None and extra.host_id:
        found = [e for e in found if e.id != extra.id] + [extra]
    hosts = _hosts(store)
    workloads = {d["id"]: Workload.model_validate(d) for d in store.list("workload")}
    routes: dict[str, list[caddy.Route]] = {e.id: [] for e in found}
    reach: dict[str, set[Reach]] = {}
    guards: dict[str, dict[tuple[str, int, str], set[str]]] = {}
    passages: set[tuple[str, str, int]] = set()
    udp: set[tuple[str, str, int]] = set()
    looked_up = authority_addresses(store)
    provider = guard.provider(store, adapters, running=False)
    signs_in: dict[str, caddy.Guard] = {}  # entry -> how it asks the provider, once needed

    def guards_for(p: Publication) -> dict[str, caddy.Guard | None]:
        if not guard.needs_guard(p) or (
            provider is not None
            and p.endpoint.kind == "workload"
            and p.endpoint.workload == provider.workload.id
        ):
            return {}  # the identity service's own names never ask it: nobody could sign in
        for e in found:
            if e.id not in signs_in:
                signs_in[e.id] = _guard_of(
                    store, e, provider, adapters, hosts, out, reach, passages
                )
        return {e.id: signs_in[e.id] for e in found}

    for e in found:
        out.links[e.id] = []
        # A certificate authority in a private network is a single way out as well:
        # named by its address, or by a name that was looked up.
        url = urlsplit(options_of(e).acme_directory)
        name = url.hostname or ""
        for address in [name] if _closed_to_containers(name) else looked_up.get(name, []):
            if not e.host_id or not _closed_to_containers(address):
                continue
            reach.setdefault(e.host_id, set()).add(
                Reach(network=e.network_name, address=address, port=url.port or 443)
            )
            tunnel, _ = _tunnel_sources(store, e.host_id, "")
            if tunnel and _restricted(store, tunnel):
                passages.add((tunnel, address, url.port or 443))
    every = publications(store)
    if adding is not None:
        live = adding.model_copy(update={"state": PublicationState.LIVE})
        every = [x for x in every if x.id != adding.id] + [live]
    if only is not None:
        every = [x for x in every if x.id == only]
    for p in every:
        if p.state != PublicationState.LIVE or not found:
            continue
        if moved := workloads.get(p.workload_id or ""):
            _keep_while_moving(store, p, moved, found, hosts, guards)
        if p.protocol != "http":
            _forward(store, p, found, hosts, out, guards, passages, udp)
            continue
        if p.endpoint.kind != "workload":
            _toward(store, p, found, hosts, out, routes, reach, passages, guards_for(p))
            continue
        w = workloads.get(p.workload_id or "")
        port = _port(w, p.service, p.port) if w else None
        host = hosts.get((w.reached_on() if w else None) or "")
        if w is None or port is None or host is None or w.state in GONE:
            out.problems[p.id] = tr("The application or its port no longer exists.")
            continue
        if w.closed_off or port.exposure == Exposure.INTERNAL:
            out.problems[p.id] = tr("The application is closed off.")
            continue
        bind = w.bind(host.address)
        outside = w.host_port(int(p.port or 0))  # where it is published on its host
        sources: set[str] = set()
        signs = guards_for(p)
        for e in found:
            entry_host = hosts.get(e.host_id or "")
            if entry_host is None:
                continue
            member = _beside(w, e.host_id or "", int(p.port or 0), str(p.service))
            if member:
                # Same host: a network of their own, nothing passes the host.
                if passed.follows_publication(w):
                    _passes(out, w, int(p.port or 0))
                upstream = f"{w.id}-{member}:{p.port}"
                out.links[e.id].append(
                    Connection(
                        to_workload=w.id,
                        to_service=member,
                        forwarder=not publishes_on_host(w),
                        port=int(p.port or 0),
                        reason=LINK_REASON,
                    )
                )
            else:
                if passed.follows_publication(w):
                    let_in = _guard_sources({entry_host.address, *_tunnel_sources(
                        store, entry_host.id, host.id)[1]})  # fmt: skip
                    why = (
                        _taken(store, w, host, int(p.port or 0), workloads, out)
                        if let_in
                        else guest_forward.unknown_entry()
                    )
                    if why:
                        out.problems[p.id] = why
                        continue
                    _passes(out, w, int(p.port or 0), let_in)
                upstream = f"{bind}:{outside}"
                reach.setdefault(entry_host.id, set()).add(
                    Reach(network=e.network_name, address=bind, port=outside)
                )
                sources.add(entry_host.address)
                sources.update(seen_from.toward(store, entry_host.id, w, bind))
                tunnel, arriving = _tunnel_sources(store, entry_host.id, host.id)
                sources.update(arriving)
                if tunnel and _restricted(store, tunnel):
                    passages.add((tunnel, bind, outside))
            routes[e.id].append(
                caddy.Route(
                    hostname=p.hostname,
                    upstream=upstream,
                    ranges=tuple(p.access),
                    certificate=p.certificate,
                    hsts=p.hsts and p.certificate != "internal",
                    max_upload_mb=p.max_upload_mb,
                    upstream_tls=p.upstream_https,
                    trust=p.upstream_trust,
                    guard=signs.get(e.id),
                    blocked=tuple(paths.blocked(p.paths)),
                    sign_in_paths=_asked_paths(p),
                )
            )
        # Meant for the entry: nobody else opens this port while the entry serves it.
        # A port opened for the entry alone is kept to it whatever it is meant for, and
        # where nothing listens on the host there is nothing to keep.
        keep = port.exposure == Exposure.PUBLIC
        if passed.follows_publication(w):
            keep = bool(sources)
        if keep:
            valid = set()
            for s in sources:
                try:
                    valid.add(str(ipaddress.IPv4Address(s)))
                except ValueError:
                    continue
            guards.setdefault(host.id, {}).setdefault((bind, outside, "tcp"), set()).update(valid)
            if passed_by := passed_on_from(hosts, w, int(p.port or 0)):
                server_id, address = passed_by
                # The machine lets that server's forwarder in; the server keeps its own
                # port to the entry below, so it leads nobody else there.
                forwarder = seen_from.toward(store, server_id, w, bind)
                guards[host.id][(bind, outside, "tcp")].update(forwarder)
                key = (address, outside, "tcp")
                guards.setdefault(server_id, {}).setdefault(key, set()).update(valid)
    for e in found:
        # Unique per (application, service): one path carries every port of it.
        seen: set[tuple[str, str]] = set()
        unique = []
        for c in sorted(out.links[e.id], key=lambda c: (c.to_workload, c.to_service, c.port)):
            if (c.to_workload, c.to_service) not in seen:
                seen.add((c.to_workload, c.to_service))
                unique.append(c)
        out.links[e.id] = unique
        document = caddy.config(routes[e.id], options_of(e))
        out.configs[e.id] = callers.fitted(e, document)
        if callers.went_back(store, e):
            has = applied(store).get("configs", {}).get(e.id)
            if has == caddy.digest(out.configs[e.id]):
                out.still[e.id] = caddy.closed(document)
            else:
                out.configs[e.id] = caddy.closed(document)
    for p in every:
        if p.state == PublicationState.LIVE and found and p.id not in out.problems:
            if why := callers.problem(store, p, found, p.target, out.still):
                out.problems[p.id] = why
    for host_id in set(reach) | set(guards):
        out.rules[host_id] = HostRules(
            reach=sorted(reach.get(host_id, set()), key=lambda r: (r.network, r.address, r.port)),
            guards=[
                Guard(
                    address=address,
                    port=port,
                    protocol="udp" if protocol == "udp" else "tcp",
                    sources=tuple(sorted(allowed)),
                )
                for (address, port, protocol), allowed in sorted(guards.get(host_id, {}).items())
            ],
        )
    out.passages = sorted(passages)
    out.udp_passages = sorted(udp)
    out.routes = routes
    return out


def plan_problem(store: Store, adapters: dict[str, Any], pub: Publication) -> str | None:
    """Why the entries could not serve this publication, as planning finds it (the VPN
    does not lead to its target, the target is gone, ...), before anything is stored."""
    return desired(store, adapters, adding=pub).problems.get(pub.id) or _udp_problem(store, pub)


def _takes_udp_guards(store: Store, host_id: str) -> bool:
    return all(
        UDP_GUARD in (n.get("features") or [])
        for n in store.list("node")
        if n.get("host_id") == host_id
    )


def _udp_problem(store: Store, pub: Publication) -> str | None:
    """Why a UDP publication is not to be made now: nothing would listen, or its
    application's server could not keep the port for the entry. One that is published
    already stays in operation."""
    if pub.protocol != "udp" or pub.endpoint.kind != "workload":
        return None
    if any(p.id == pub.id and p.state == PublicationState.LIVE for p in publications(store)):
        return None
    target = resolve(store, pub.endpoint, pub.protocol)
    doc = store.get("workload", pub.endpoint.workload or "")
    if isinstance(target, Problem) or not doc or not target.node_host:
        return None
    w = Workload.model_validate(doc)
    port = _port(w, pub.endpoint.service, pub.endpoint.port, "udp")
    if port is None:
        return None
    # A server passes only TCP on to what it runs in a container or machine of its own.
    if why := why_not(w, Can.PUBLISH_UDP):
        return why
    if publishes_on_host(w) and Egress(w.network.egress) != Egress.INTERNET:
        return tr(
            "{name} has no internet access, so its UDP port is not open on its server. "
            "Give it internet access under its network rules, then publish.",
            name=w.name,
        )
    if port.exposure != Exposure.PUBLIC:
        return None
    if _takes_udp_guards(store, target.node_host):
        return None
    return tr(
        "Update OpsTend on {node} first: it cannot keep a UDP port for the public entry alone yet.",
        node=name_of(store, target.node_host),
    )


def applied(store: Store) -> dict[str, Any]:
    try:
        return dict(json.loads(store.meta(APPLIED) or "{}"))
    except ValueError:
        return {}


def left(store: Store) -> dict[str, list[str]]:
    try:
        return {str(k): list(v) for k, v in json.loads(store.meta(LEFT) or "{}").items()}
    except (ValueError, AttributeError, TypeError):
        return {}


def _returned(store: Store) -> dict[str, list[str]]:
    """The hosts noted in `LEFT` that joined the fleet again: an agent is there to be told."""
    if not (noted := left(store)):
        return {}
    nodes = {str(n.get("host_id")) for n in store.list("node")}
    return {h: what for h, what in noted.items() if h in nodes and store.get("host", h) is not None}


async def _note_left(ctx: Ctx, host_id: str, what: str) -> None:
    """Written before the host is forgotten elsewhere, so that a stop in between loses
    nothing."""
    known = left(ctx.store)
    if what in known.get(host_id, []):
        return
    known[host_id] = [*known.pop(host_id, []), what]
    while len(known) > LEFT_KEPT:
        del known[next(iter(known))]
    await ctx.write({"op": "meta", "key": LEFT, "value": json.dumps(known)})


async def _told_again(ctx: Ctx, done: set[tuple[str, str]]) -> None:
    """Hosts that confirmed what they were given are noted no more."""
    known = left(ctx.store)
    after = {h: [w for w in what if (h, w) not in done] for h, what in known.items()}
    after = {h: what for h, what in after.items() if what}
    if after != known:
        await ctx.write({"op": "meta", "key": LEFT, "value": json.dumps(after)})


def stale(store: Store, adapters: dict[str, Any]) -> bool:
    """Whether the hosts were given something else than what is stored now."""
    if _returned(store):
        return True
    if not entries(store, adapters) and not applied(store):
        return False
    want = desired(store, adapters)
    if passed.pending(store, want.forwarders):
        return True  # a forwarder that could not be taken away, on a host that was away
    return _compared(want.digests()) != _compared(applied(store))


def _unmet(store: Store, adapters: dict[str, Any], about: str | None) -> list[str]:
    """What the hosts and entries were not given as wanted, by name. With `about`, only
    what that publication needs: every entry, the hosts its own rules are on, its
    forwarders and, where it takes one, the way through the VPN."""
    want = desired(store, adapters)
    planned, was = _compared(want.digests()), _compared(applied(store))
    own = desired(store, adapters, only=about) if about else None
    entry_hosts = {e.host_id for e in entries(store, adapters)}
    hosts = None if own is None else {*own.rules, *own.forwards, *entry_hosts}

    def differing(part: str) -> list[str]:
        return _differing(planned, was, part)

    out = {name_of(store, h) for part in ("hosts", "forwards") for h in differing(part)
           if hosts is None or h in hosts}  # fmt: skip
    out |= {name_of(store, h) for h in _returned(store) if hosts is None or h in hosts}
    ids = {*differing("configs"), *differing("links")}
    if planned.get("confirmed") != was.get("confirmed"):
        ids |= {e.id for e in entries(store, adapters)}
    out |= {str((store.get("workload", i) or {}).get("name") or i) for i in ids}
    forwarders = None if own is None else set(own.forwarders)
    open_keys = {*differing("forwarders"), *passed.unfinished(store, want.forwarders)}
    out |= {name_of(store, k.partition("/")[0]) for k in open_keys
            if forwarders is None or k in forwarders}  # fmt: skip
    if planned.get("passages") != was.get("passages") and (
        own is None or own.passages or own.udp_passages
    ):
        out.add("VPN")
    return sorted(out)


def _differing(planned: dict[str, Any], was: dict[str, Any], part: str) -> list[str]:
    new, old = planned.get(part) or {}, was.get(part) or {}
    return sorted(k for k in {*new, *old} if new.get(k) != old.get(k))


def _open_keys(store: Store) -> set[str]:
    try:
        return set(json.loads(store.meta(OPEN) or "[]"))
    except (ValueError, TypeError):
        return set()


# The parts of the record that are kept per host or forwarder; "vpn" stands for the passages.
_PER_KEY = ("hosts", "forwards", "forwarders")


def _off(store: Store, want: Any, planned: dict[str, Any], was: dict[str, Any]) -> set[str]:
    """The hosts, forwarders and "vpn" that are not as wanted."""
    off = {k for part in _PER_KEY for k in _differing(planned, was, part)}
    off |= set(passed.unfinished(store, want.forwarders))
    if planned.get("passages") != was.get("passages"):
        off.add("vpn")
    return off


def _still_open(store: Store, adapters: dict[str, Any]) -> list[str]:
    """What a job went on without and is still not as wanted."""
    if not (noted := _open_keys(store)):
        return []
    want = desired(store, adapters)
    planned, was = _compared(want.digests()), _compared(applied(store))
    return sorted(noted & _off(store, want, planned, was))


def _left_to_the_background(store: Store, adapters: dict[str, Any]) -> bool:
    """Whether all that is out of date is what a job left open: the background sets that,
    so no other job is proposed for it."""
    if not (noted := _open_keys(store)):
        return False
    want = desired(store, adapters)
    planned, was = _compared(want.digests()), _compared(applied(store))
    rest = {*planned, *was} - {*_PER_KEY, "passages"}
    if any(planned.get(part) != was.get(part) for part in rest):
        return False
    return _off(store, want, planned, was) <= noted


async def _note_open(ctx: Ctx, synced: dict[str, Any]) -> None:
    if more := set(synced.get("failed") or ()) - _open_keys(ctx.store):
        value = json.dumps(sorted(_open_keys(ctx.store) | more))
        await ctx.write({"op": "meta", "key": OPEN, "value": value})


def serves(store: Store) -> dict[str, list[str]]:
    """Entry -> the names it may serve, as far as its own answers say."""
    try:
        return {str(k): list(v) for k, v in json.loads(store.meta(SERVES) or "{}").items()}
    except (ValueError, AttributeError, TypeError):
        return {}


def _legacy(was: dict[str, Any]) -> bool:
    return bool(was) and "confirmed" not in was


def lingering(store: Store, adapters: dict[str, Any]) -> dict[str, list[str]]:
    """What is not published and may still be served: the name (or the TCP or UDP port)
    -> the entries, or the hosts, that have not confirmed that they let go of it."""
    out: dict[str, set[str]] = {}
    every = publications(store)
    live = [p for p in every if p.state == PublicationState.LIVE]
    names = {p.hostname for p in live if p.protocol == "http"}
    ports = {(p.protocol, p.public_port) for p in live if p.protocol != "http"}
    legacy, known = _legacy(applied(store)), serves(store)
    found = entries(store, adapters)
    for e in found:
        had = [p.hostname for p in every if p.protocol == "http"] if legacy else known.get(e.id, [])
        for name in set(had) - names:
            out.setdefault(name, set()).add(e.id)
    for host_id, table in held(store).items():
        for f in table:
            port = (f.get("protocol"), f.get("public_port"))
            if port in ports:
                continue
            name = next(
                (p.hostname for p in every if (p.protocol, p.public_port) == port),
                f"{str(port[0]).upper()} {port[1]}",
            )
            out.setdefault(name, set()).update(e.id for e in found if e.host_id == host_id)
    return {name: sorted(by) for name, by in sorted(out.items()) if by}


def _unconfirmed(store: Store, adapters: dict[str, Any]) -> list[Workload]:
    """The entries that may serve what they should not, or of which it is not known."""
    was, known = applied(store), serves(store)
    named = {e for by in lingering(store, adapters).values() for e in by}
    return [
        e
        for e in entries(store, adapters)
        if _legacy(was) or e.id in named or (e.id in known and e.id not in was.get("configs", {}))
    ]


# The pause between two tries that did not work: doubled from the first up to the longest.
RETRY_FIRST, RETRY_LONGEST = 5.0, 60.0
_clock = time.monotonic


@dataclass
class _Retry:
    seen: str = ""  # what was found: another one is tried at once
    delay: float = 0.0
    after: float = 0.0
    said: str = ""  # why it did not work, as logged last


_RETRIES: weakref.WeakKeyDictionary[Store, _Retry] = weakref.WeakKeyDictionary()


async def _started(ctx: Ctx, entry: Workload) -> str:
    """When the entry's container was started; empty when it does not run or its host
    does not answer."""
    if not entry.host_id:
        return ""
    try:
        res = await ctx.runner(entry.host_id).run(
            ["podman", "container", "inspect", "--format",
             "{{.State.Running}} {{.State.StartedAt}}", _container(entry)],
            check=False, timeout=60,
        )  # fmt: skip
    except Exception:
        return ""
    said = res.stdout.strip()
    return "" if res.code != 0 or said.startswith("false") else said or "running"


async def retract(ctx: Ctx, term: int = 0) -> None:
    """The background's part, every few seconds: taking away what is not published,
    asking again where an entry's answer was lost, and setting what an approved job went
    on without (a server that was away) waits for nobody. An entry that does
    not run serves nothing; it is loaded as soon as it does. A try that does not work
    waits longer each time; a started entry, a changed publication or a new leader
    (`term`) is tried at once.
    """
    behind = _unconfirmed(ctx.store, ctx.adapters())
    left = _still_open(ctx.store, ctx.adapters())
    if not left and _open_keys(ctx.store):
        await ctx.write({"op": "meta", "key": OPEN, "value": "[]"})
    if not behind and not left:
        _RETRIES.pop(ctx.store, None)
        return
    # A host forwards its TCP and UDP ports whether or not the entry's container runs.
    ports = {p.public_port for p in publications(ctx.store) if p.state == PublicationState.LIVE}
    forwards = any(
        f.get("public_port") not in ports for table in held(ctx.store).values() for f in table
    )
    started = [await _started(ctx, e) for e in behind] if ctx.live else []
    if ctx.live and not left and not forwards and not any(started):
        _RETRIES.pop(ctx.store, None)
        return
    stored = sorted(
        (p.id, p.model_dump_json(exclude={"status", "hsts"})) for p in publications(ctx.store)
    )
    seen = json.dumps([term, stored, [(e.id, e.state) for e in behind], started, left])
    retry = _RETRIES.setdefault(ctx.store, _Retry())
    if seen == retry.seen and _clock() < retry.after:
        return
    if seen != retry.seen:
        retry.seen, retry.delay = seen, 0.0
    held_for = lingering(ctx.store, ctx.adapters())
    waiting = {p.workload_id for p in publications(ctx.store) if p.hostname in held_for}
    # An entry that has to be asked again is loaded with everything; otherwise only
    # what a job left open is set, so that nothing else goes without its approval.
    why = await _again(ctx, None if behind else set(left))
    adapters = ctx.adapters()
    if not _unconfirmed(ctx.store, adapters) and not _still_open(ctx.store, adapters):
        _RETRIES.pop(ctx.store, None)
    else:
        retry.delay = min(max(retry.delay * 2, RETRY_FIRST), RETRY_LONGEST)
        retry.after = _clock() + retry.delay
        if why and why != retry.said:
            log.warning("the public entry could not be brought up to date: %s", why)
        retry.said = why
    if ctx.guest_ports and not lingering(ctx.store, ctx.adapters()):
        for workload_id in filter(None, waiting):
            try:
                await ctx.guest_ports(workload_id)
            except Exception as exc:  # the round in the background tries again
                log.warning("the rules of %s are not yet as before: %s", workload_id, exc)


async def _again(ctx: Ctx, only: set[str] | None = None) -> str:
    """Make the hosts match what is stored once more; what does not work stays recorded.
    Gives why it did not."""
    try:
        result = await sync(ctx, strict=False, behind=True, only=only)
    except Exception as exc:
        return str(exc) or type(exc).__name__
    return "; ".join(f"{k}: {v}" for k, v in sorted(result["failed"].items()))


async def _doubt(ctx: Ctx, entry: Workload, hostname: str) -> None:
    """The entry was seen to answer for a name it should not: what it confirmed does not
    count, and it is loaded again."""
    record = applied(ctx.store)
    record.get("configs", {}).pop(entry.id, None)
    known = serves(ctx.store)
    known[entry.id] = sorted({*known.get(entry.id, []), hostname})
    await ctx.write({"op": "meta", "key": SERVES, "value": json.dumps(known, sort_keys=True)})
    await ctx.write({"op": "meta", "key": APPLIED, "value": json.dumps(record)})


async def _still_served(ctx: Ctx, hostname: str) -> str:
    """Who may still serve a name that is not published, asked after taking it away: the
    entries are looked at as well, not only their answers to the loading."""
    if any(p.hostname == hostname and p.state == PublicationState.LIVE
           for p in publications(ctx.store)):  # fmt: skip
        return ""
    found = entries(ctx.store, ctx.adapters())
    if ctx.live:
        for e in found:
            with contextlib.suppress(Exception):
                if (await probe(ctx, e, hostname)).serving:
                    await _doubt(ctx, e, hostname)
    by = lingering(ctx.store, ctx.adapters()).get(hostname, [])
    return ", ".join(e.name for e in found if e.id in by)


async def _switched_off(ctx: Ctx, hostname: str) -> bool:
    """Whether the node of every entry that may still serve the name says that it does
    not run. No answer, or one that says neither, counts as running."""
    by = lingering(ctx.store, ctx.adapters()).get(hostname, [])
    for e in entries(ctx.store, ctx.adapters()):
        if e.id not in by:
            continue
        if not e.host_id:
            return False
        try:
            res = await ctx.runner(e.host_id).run(
                ["podman", "container", "inspect", "--format", "{{.State.Running}}",
                 _container(e)],
                check=False, timeout=60,
            )  # fmt: skip
        except Exception:
            return False
        stopped = res.code == 0 and res.stdout.strip() == "false"
        if not stopped and not (res.code == 125 and "no such container" in res.stderr):
            return False
    return True


def _may_still(hostname: str, by: str) -> str:
    return tr(
        "{name} is not published, but may still be served by {entries}. OpsTend keeps "
        "trying to take it away.",
        name=hostname,
        entries=by,
    )


def closed_names(store: Store, adapters: dict[str, Any]) -> list[Finding]:
    """What a person should know about names limited to address ranges."""
    found = entries(store, adapters)
    back = any(callers.went_back(store, e) for e in found)
    return callers.notices(store, found, desired(store, adapters).still if back else ())


def due(store: Store, adapters: dict[str, Any]) -> bool:
    """Whether the entry should be brought up to date now: it is out of date, and every
    entry runs, and it is more than what the background sets by itself. One that is being set up, moved, updated or restored has no container to
    load anything into, and the job that does that looks at the entry when it is done;
    one that is stopped or failed has to run again first.
    """
    if any(e.state != WorkloadState.RUNNING for e in entries(store, adapters)):
        return False
    if any(callers.awaits(store, e) for e in entries(store, adapters)):
        return True
    return stale(store, adapters) and not _left_to_the_background(store, adapters)


# --- making the hosts match -------------------------------------------------------------


def _container(entry: Workload) -> str:
    return entry.container(SERVICE)


async def _load(
    ctx: Ctx,
    entry: Workload,
    document: dict[str, Any],
    sending: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Caddy checks the configuration, then loads it. Its own answer decides."""
    if not entry.host_id:
        raise EntryError(tr("The public entry has no host."))
    runner = ctx.runner(entry.host_id)
    text = caddy.text(document).encode()
    name = _container(entry)
    for step, argv in (
        ("validate", ["caddy", "validate", "--config", "-"]),
        ("reload", ["caddy", "reload", "--config", "-", "--address", caddy.ADMIN]),
    ):
        if step == "reload" and sending:
            # From here on only the answer says what the entry has.
            await sending()
        res = await runner.run(
            ["podman", "exec", "-i", name, *argv], input_data=text, check=False, timeout=120
        )
        if res.code != 0:
            if await _down(runner, name):
                raise EntryError(
                    tr(
                        "The public entry is not running at the moment (it stops briefly "
                        "while it is backed up or updated), so the new configuration was "
                        "not loaded. The one in use stays. Try again once it runs."
                    )
                )
            reason = _last_error(res.stderr or res.stdout)
            if step == "validate":
                raise EntryError(
                    tr(
                        "Caddy refused the new configuration; the one in use stays: {reason}",
                        reason=reason,
                    )
                )
            raise EntryError(
                tr(
                    "Caddy could not load the new configuration; the one in use stays: {reason}",
                    reason=reason,
                )
            )


async def _down(runner: Runner, container: str) -> bool:
    """Whether podman says the container is not up: a command in a stopped one fails without
    an answer. Only then is that said instead of what the command answered."""
    res = await runner.run(
        ["podman", "container", "inspect", "--format", "{{.State.Running}}", container],
        check=False,
        timeout=60,
    )
    return res.code != 0 or res.stdout.strip() == "false"


async def _networks(runner: Runner, container: str) -> set[str]:
    """The networks a container is connected to."""
    res = await runner.run(
        ["podman", "container", "inspect", "--format",
         "{{range $name, $_ := .NetworkSettings.Networks}}{{$name}} {{end}}", container],
        check=False,
        timeout=60,
    )  # fmt: skip
    return set(res.stdout.split()) if res.code == 0 else set()


def _last_error(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    for line in reversed(lines):
        if line.startswith("Error:") or '"level":"error"' in line:
            return line[:400]
    return (lines[-1] if lines else "no answer")[:400]


def _link(entry: Workload, c: Connection) -> str:
    return f"opstend-link-{entry.id}-{c.to_workload}"


async def _unmarked(runner: Runner, network: str) -> bool:
    """Whether a link network lacks the label that forwarders are made by."""
    label = '{{index .Labels "' + guest_forward.LINK_LABEL + '"}}'
    said = await runner.run(
        ["podman", "network", "inspect", "--format", label, network], check=False, timeout=30
    )
    return said.code == 0 and said.stdout.strip() in ("", "<no value>")


async def _link_networks(ctx: Ctx, entry: Workload, links: list[Connection]) -> None:
    """The networks the entry shares with an application beside it, closed to this host."""
    if not entry.host_id:
        return
    runner = ctx.runner(entry.host_id)
    # A host that asks the Directory first: Podman's DNS forwards to the servers it had.
    dns = [x for s in directory_resolver.container_dns(ctx.store, entry.host_id)
           for x in ("--dns", s)]  # fmt: skip
    for c in links:
        # Not `network create --ignore`: Podman 4.3 (Debian 12) does not know it.
        create = [
            "podman", "network", "create", "--internal", "--label",
            f"opstend.workload={entry.id}", "--label",
            f"{guest_forward.LINK_LABEL}={c.to_workload}", *dns, _link(entry, c),
        ]  # fmt: skip
        made = await runner.run(create, check=False, timeout=60)
        if made.code != 0 and "already exists" in made.stderr:
            # Only a forwarder is made by the label; other links stay as they are.
            if c.forwarder and await _unmarked(runner, _link(entry, c)):
                # Left by an earlier release: a forwarder made again would not know it
                # belongs there. Both leave it (never `rm -f`, which removes them), then
                # it is made anew.
                for container in (_container(entry), f"{c.to_workload}-{c.to_service}"):
                    await runner.run(
                        ["podman", "network", "disconnect", "-f", _link(entry, c), container],
                        check=False, timeout=60,
                    )  # fmt: skip
                await runner.run(
                    ["podman", "network", "rm", _link(entry, c)], check=False, timeout=60
                )
                made = await runner.run(create, check=False, timeout=60)
        if made.code != 0 and "already exists" not in made.stderr:
            raise EntryError(
                tr(
                    "The network between the entry and {target} could not be created: {reason}",
                    target=f"{c.to_workload}/{c.to_service}",
                    reason=(made.stderr or made.stdout).strip()[-300:],
                )
            )
    if links:
        # Before anything is connected: the new networks are closed to this host like
        # every application's network.
        res = await runner.run([OPSTEND, "isolate"], check=False, timeout=120)
        if res.code != 0:
            raise EntryError(
                tr(
                    "The firewall of {host} could not be set: {reason}",
                    host=entry.host_id,
                    reason=(res.stderr or res.stdout).strip()[-300:],
                )
            )


async def _attach(ctx: Ctx, entry: Workload, links: list[Connection]) -> None:
    if not entry.host_id:
        return
    await _link_networks(ctx, entry, links)
    runner = ctx.runner(entry.host_id)
    for c in links:
        link = _link(entry, c)
        for argv in (
            ["podman", "network", "connect", "--alias", f"{c.to_workload}-{c.to_service}",
             link, f"{c.to_workload}-{c.to_service}"],
            ["podman", "network", "connect", link, _container(entry)],
        ):  # fmt: skip
            res = await runner.run(argv, check=False, timeout=60)
            if res.code != 0 and "already" not in (res.stderr or "").lower():
                raise EntryError(
                    tr(
                        "The entry could not be connected to {target}: {reason}",
                        target=f"{c.to_workload}/{c.to_service}",
                        reason=(res.stderr or "").strip()[-300:],
                    )
                )


async def _detach(
    ctx: Ctx, entry: Workload, before: list[Connection], now: list[Connection]
) -> None:
    if not entry.host_id:
        return
    keep = {_link(entry, c) for c in now}
    runner = ctx.runner(entry.host_id)
    gone = [c for c in before if _link(entry, c) not in keep]
    for c in gone:
        link = _link(entry, c)
        # Never `network rm -f`: Podman would remove the containers that use the network,
        # the entry and the application. Both leave it first; then it goes if it is empty.
        for container in (_container(entry), f"{c.to_workload}-{c.to_service}"):
            await runner.run(
                ["podman", "network", "disconnect", "-f", link, container], check=False, timeout=60
            )
        await runner.run(["podman", "network", "rm", link], check=False, timeout=60)
    if gone:  # the host's rules still name those networks
        await runner.run([OPSTEND, "isolate"], check=False, timeout=120)


def _note_rules(digests: dict[str, Any], host_id: str, rules: HostRules) -> None:
    digests["hosts"].pop(host_id, None)
    if not rules.empty():
        digests["hosts"][host_id] = caddy.digest(rules.model_dump(mode="json"))


def _publication_hosts(store: Store) -> set[str]:
    """The hosts of everything a publication leads to, published or not."""
    out = set()
    for p in publications(store):
        doc = store.get("workload", p.workload_id or "")
        if doc and doc.get("host_id"):
            out.add(str(doc["host_id"]))
    return out


async def _note_sending(ctx: Ctx, host_id: str, rules: HostRules) -> None:
    """Before a host is given other rules than it confirmed: should the job stop on the
    way, the record says that it is not known what this host has."""
    record = applied(ctx.store)
    if rules.empty() or record.get("hosts", {}).get(host_id) == caddy.digest(
        rules.model_dump(mode="json")
    ):
        return
    record.setdefault("confirmed", 1)
    record.setdefault("hosts", {})[host_id] = ""
    await ctx.write({"op": "meta", "key": APPLIED, "value": json.dumps(record)})


async def _host_rules(ctx: Ctx, host_id: str, rules: HostRules) -> None:
    res = await ctx.runner(host_id).run(
        [OPSTEND, "entry-apply"],
        input_data=rules.model_dump_json().encode(),
        check=False,
        timeout=120,
    )
    if res.code != 0:
        raise EntryError((res.stderr or res.stdout).strip()[-300:] or "entry-apply failed")


def guarded(store: Store) -> dict[str, list[Guard]]:
    try:
        return {
            str(h): [Guard.model_validate(g) for g in v]
            for h, v in json.loads(store.meta(GUARDED) or "{}").items()
        }
    except (ValueError, AttributeError, TypeError):
        return {}


async def _note_guards(ctx: Ctx, host_id: str, guards: list[Guard]) -> None:
    known = guarded(ctx.store)
    if known.get(host_id, []) == guards:
        return
    known[host_id] = guards
    data = {h: [g.model_dump(mode="json") for g in v] for h, v in sorted(known.items()) if v}
    await ctx.write({"op": "meta", "key": GUARDED, "value": json.dumps(data, sort_keys=True)})


def _holding(rules: HostRules, before: list[Guard]) -> HostRules:
    """`rules` without opening anything yet that `before` kept closed: an entry may
    still serve what the guards were for."""
    out = {(g.address, g.port, g.protocol): g for g in rules.guards}
    for old in before:
        key = (old.address, old.port, old.protocol)
        new = out.get(key)
        out[key] = (
            old
            if new is None
            else new.model_copy(update={"sources": tuple(sorted({*old.sources, *new.sources}))})
        )
    return HostRules(reach=rules.reach, guards=[out[k] for k in sorted(out)])


def held(store: Store) -> dict[str, list[dict[str, Any]]]:
    """Host -> the TCP and UDP forwards its table held when it was last given them."""
    try:
        return {str(k): list(v) for k, v in json.loads(store.meta(FORWARDED) or "{}").items()}
    except (ValueError, AttributeError, TypeError):
        return {}


def is_forwarded(store: Store, pub: Publication) -> bool:
    """Whether every entry's host forwards this publication's public port, as read back
    from its table last time."""
    hosts = [e.host_id for e in store_entries(store) if e.host_id]
    if not hosts or pub.public_port is None:
        return False
    tables = held(store)
    return all(
        any(
            f.get("protocol") == pub.protocol and f.get("public_port") == pub.public_port
            for f in tables.get(h, [])
        )
        for h in hosts
    )


def forwarded_anywhere(store: Store, pub: Publication) -> bool:
    return any(
        f.get("protocol") == pub.protocol and f.get("public_port") == pub.public_port
        for table in held(store).values()
        for f in table
    )


def store_entries(store: Store) -> list[Workload]:
    """The entries, from what is stored alone (the adapter is OpsTend's own)."""
    return [
        Workload.model_validate(d)
        for d in store.list("workload")
        if d.get("adapter") == ADAPTER and d.get("state") not in GONE
        and d.get("environment") != "sandbox"
    ]  # fmt: skip


async def _forwards(ctx: Ctx, host_id: str, wanted: list[forward.Forward]) -> list[dict[str, Any]]:
    """Give a host its TCP and UDP forwards and read back what its table holds."""
    res = await ctx.runner(host_id).run(
        [OPSTEND, "entry-forward-apply"],
        input_data=forward.given(wanted).encode(),
        check=False,
        timeout=120,
    )
    if res.code != 0:
        raise EntryError((res.stderr or res.stdout).strip()[-300:] or "entry-forward-apply failed")
    try:
        holds = list(json.loads(res.stdout)["forwards"])
    except (ValueError, KeyError, TypeError) as exc:
        raise EntryError(tr("The host gave no readable answer.")) from exc
    expected = [f.applied() for f in sorted(wanted, key=forward.Forward.key)]
    if holds != expected:
        raise EntryError(
            tr(
                "The table of {host} holds other forwards than it was given: {held}",
                host=host_id,
                held=json.dumps(holds)[:200],
            )
        )
    return holds


async def out_of_reach(
    ctx: Ctx, pub: Publication, asked: dict[str, list[str]] | None = None
) -> str:
    """Why this forwarded port does not answer from the local network of an entry's host
    ("" where it does, or where the host cannot tell). `asked`: what the hosts said
    already, so that a round asks each only once."""
    asked = {} if asked is None else asked
    if not ctx.live or pub.protocol == "http":
        return ""
    want = desired(ctx.store, ctx.adapters())
    nodes = {n.get("host_id"): n for n in ctx.store.list("node")}
    for host_id, forwards in sorted(want.forwards.items()):
        if forward.LOOK_FEATURE not in (nodes.get(host_id) or {}).get("features", []):
            continue
        if host_id not in asked:
            try:
                res = await ctx.runner(host_id).run(
                    [OPSTEND, "entry-forward-apply"],
                    input_data=forward.given(forwards, look=True).encode(),
                    check=False,
                    timeout=60,
                )
                asked[host_id] = json.loads(res.stdout)["bridged"] if res.code == 0 else []
            except Exception as exc:  # a host that does not answer is named elsewhere
                log.info("could not ask %s how it forwards: %s", host_id, exc)
                asked[host_id] = []
        if f"{pub.protocol} {pub.public_port}" in asked[host_id]:
            return tr(
                "From the local network of {host}, {protocol} port {port} does not answer: "
                "{host} has its address on a bridge and filters bridged traffic "
                "(br_netfilter, as the Proxmox firewall needs it), so what it forwards "
                "within that network is lost. Through the VPN it answers.",
                host=name_of(ctx.store, host_id),
                protocol=pub.protocol.upper(),
                port=pub.public_port,
            )
    return ""


_SYNCING: weakref.WeakKeyDictionary[Store, asyncio.Lock] = weakref.WeakKeyDictionary()


def _left_open(store: Store, synced: dict[str, Any]) -> str:
    """The sentence of a job about hosts it went on without."""
    ids = sorted({key.partition("/")[0] for key in synced.get("open", [])})
    if not ids:
        return ""
    names = ["VPN" if i == "vpn" else name_of(store, i) for i in ids]
    return tr(
        "The rules for public access are not yet set on {hosts}; OpsTend keeps "
        "trying until they are confirmed.",
        hosts=", ".join(names),
    )


async def keep_while_moving(ctx: Ctx, workload_id: str) -> None:
    """Before a change of runtime starts anything: a published application's ports are
    kept to the entry at both places, and the hosts say so themselves. Raises else."""
    if not any(
        p.workload_id == workload_id and p.state == PublicationState.LIVE
        for p in publications(ctx.store)
    ):
        return
    doc = ctx.store.get("workload", workload_id)
    if not doc:
        return
    w = Workload.model_validate(doc)
    places = [w, *_moving(ctx.store, w)]
    hosts = {v.reached_on() or "" for v in places}
    await look_up_seen_from(ctx)
    rules = desired(ctx.store, ctx.adapters()).rules
    await sync(ctx, strict=True, only=hosts & set(rules))
    if not ctx.live:
        return  # the demo has no hosts to read back from
    for host_id in hosts & set(rules):
        shown = await ctx.runner(host_id).run(
            ["nft", "list", "table", "inet", isolation.TABLE], check=False
        )
        for g in rules[host_id].guards:
            line = f"ip daddr {g.address} {g.protocol} dport {g.port} "
            if g.protocol == "tcp" and (shown.code != 0 or line not in shown.stdout):
                raise EntryError(
                    tr(
                        "Port {port} of {host} is not seen to be kept to the public entry.",
                        port=g.port,
                        host=name_of(ctx.store, host_id),
                    )
                )


async def keep_server_guards(ctx: Ctx) -> None:
    """A port a virtual machine's server passes on beside a publication is kept there
    without waiting for a job: it only closes, also for what an earlier version published."""
    passing = {
        str((d.get("guest") or {}).get("forwarded", {}).get("host"))
        for d in ctx.store.list("workload")
        if (d.get("guest") or {}).get("forwarded", {}).get("way", "") != "host"
        and (d.get("guest") or {}).get("forwarded")
    }
    if not passing:
        return
    want = desired(ctx.store, ctx.adapters())
    given = guarded(ctx.store)
    # Not there yet, or there with other sources than are meant now.
    missing = {
        host_id
        for host_id in passing & set(want.rules)
        if set(want.rules[host_id].guards) - set(given.get(host_id, []))
    }
    if missing:
        await sync(ctx, strict=False, only=missing)


async def sync(
    ctx: Ctx,
    strict: bool = True,
    without: str | None = None,
    behind: bool = False,
    about: str | None = None,
    only: set[str] | None = None,
) -> dict[str, Any]:
    """Make the hosts match what is stored. With `strict` off, a host that cannot be
    given its firewall rules does not stop the entry from loading its configuration
    (withdrawing must work while an application's host is away).

    Recorded as applied is only what was confirmed. An entry that fails does not keep
    the others from being loaded (with `strict` on, publishing, it stops there: the name
    is taken back anyway), and nothing is opened on a host before every entry has let go.
    With `behind`, only the entries that have not confirmed what is stored are loaded.
    A strict change of one publication names it as `about`: it is stopped only by what
    that publication needs, on its application's host, the entries' hosts and the way
    through the VPN. Everything else is noted as failed and tried again.
    With `only` (hosts, forwarders, "vpn"), nothing else is touched and no entry loaded.
    """
    # One at a time: a slower one must not load what a newer one has taken away.
    async with _SYNCING.setdefault(ctx.store, asyncio.Lock()):
        return await _sync(ctx, strict, without, behind, about, only)


async def _sync(
    ctx: Ctx,
    strict: bool,
    without: str | None,
    behind: bool,
    about: str | None,
    only: set[str] | None,
) -> dict[str, Any]:
    adapters = ctx.adapters()
    await look_up_authority(ctx)
    await look_up_seen_from(ctx)
    want = desired(ctx.store, adapters, without)
    if only is None and not behind:
        want.configs |= want.still  # every entry is loaded: the node closes these names
    digests = want.digests()
    was = applied(ctx.store)
    found = {e.id: e for e in entries(ctx.store, adapters, without)}
    failed: dict[str, str] = {}
    own = desired(ctx.store, adapters, without, only=about) if about else None
    needed = (
        None if own is None else {*own.rules, *own.forwards, *(e.host_id for e in found.values())}
    )

    def stops(host_id: str) -> bool:
        return strict and (needed is None or host_id in needed)

    legacy = _legacy(was)
    if legacy:
        # Nothing says what the entries have: any name stored may be served by each.
        all_names = sorted(p.hostname for p in publications(ctx.store) if p.protocol == "http")
        await ctx.write(
            {"op": "meta", "key": SERVES, "value": json.dumps({e: all_names for e in found})}
        )
        await ctx.write(
            {"op": "meta", "key": APPLIED, "value": json.dumps({**was, "confirmed": 1,
                                                                "configs": {}})}
        )  # fmt: skip
    names = sorted(
        p.hostname for p in publications(ctx.store)
        if p.protocol == "http" and p.state == PublicationState.LIVE
    )  # fmt: skip
    # Hosts whose rules would open something: given only once every entry has let go.
    later: list[str] = []
    # What each host's table holds now; the demo has no hosts and holds what it is given.
    forwarded = {
        h: [f.applied() for f in sorted(v, key=forward.Forward.key)]
        for h, v in want.forwards.items()
        if not ctx.live
    }
    # Hosts that joined again after they were forgotten, and what of them was confirmed.
    back = _returned(ctx.store) if ctx.live else {}
    done: set[tuple[str, str]] = set()
    if ctx.live:
        given = guarded(ctx.store)
        hosts = set(want.rules) | set(was.get("hosts", {})) | set(given)
        hosts |= {h for h, what in back.items() if "rules" in what}
        if legacy:
            hosts |= _publication_hosts(ctx.store)
        for host_id in sorted(hosts if only is None else hosts & only):
            if host_id not in want.rules and ctx.store.get("host", host_id) is None:
                # Removed from the fleet: nobody can be told there, and nothing waits for it.
                await _note_left(ctx, host_id, "rules")
                await _note_guards(ctx, host_id, [])
                continue
            wanted_rules = want.rules.get(host_id, HostRules())
            rules = _holding(wanted_rules, given.get(host_id, []))
            if legacy and not rules.guards:
                later.append(host_id)
                continue
            if rules != wanted_rules:
                later.append(host_id)
            await _note_guards(ctx, host_id, rules.guards)
            await _note_sending(ctx, host_id, rules)
            try:
                await _host_rules(ctx, host_id, rules)
                done.add((host_id, "rules"))
            except Exception as exc:
                # A host that only is to lose old rules stops no job.
                if stops(host_id) and not (host_id in back and host_id not in want.rules):
                    raise EntryError(
                        tr(
                            "The firewall of {host} could not be set: {reason}",
                            host=host_id,
                            reason=i18n.said(exc, 300),
                        )
                    ) from exc
                failed[host_id] = i18n.said(exc, 300)
                # What this host has is what it was given before: the entry counts as
                # out of date until the host could be told.
                digests["hosts"].pop(host_id, None)
                if host_id in was.get("hosts", {}):
                    digests["hosts"][host_id] = was["hosts"][host_id]
                continue
            _note_rules(digests, host_id, rules)
        # A host that still holds a forward is given its table, whatever was recorded.
        holding = {h for h, table in held(ctx.store).items() if table}
        tables = set(want.forwards) | set(was.get("forwards") or {}) | holding
        tables |= {h for h, what in back.items() if "forwards" in what}
        if only is not None:
            forwarded = dict(held(ctx.store))
            tables &= only
        for host_id in sorted(tables):
            if host_id not in want.forwards and ctx.store.get("host", host_id) is None:
                await _note_left(ctx, host_id, "forwards")
                forwarded.pop(host_id, None)
                continue
            try:
                forwarded[host_id] = await _forwards(ctx, host_id, want.forwards.get(host_id, []))
                done.add((host_id, "forwards"))
            except Exception as exc:
                if stops(host_id) and not (host_id in back and host_id not in want.forwards):
                    raise EntryError(
                        tr(
                            "The forwarding on {host} could not be set: {reason}",
                            host=host_id,
                            reason=i18n.said(exc, 300),
                        )
                    ) from exc
                failed[host_id] = i18n.said(exc, 300)
                if host_id in held(ctx.store):
                    forwarded[host_id] = held(ctx.store)[host_id]
                digests.setdefault("forwards", {}).pop(host_id, None)
                if host_id in (was.get("forwards") or {}):
                    digests["forwards"][host_id] = was["forwards"][host_id]
        if (
            ctx.vpn is not None
            and (only is None or "vpn" in only)
            and (want.passages or want.udp_passages or was.get("passages"))
        ):
            from opstend.vpn.manager import Passage

            wanted = [Passage(peer=a, target=b, port=c) for a, b, c in want.passages]
            wanted += [
                Passage(peer=a, target=b, port=c, protocol="udp") for a, b, c in want.udp_passages
            ]
            try:
                await ctx.vpn().set_passages(wanted)
            except Exception as exc:
                if strict and (own is None or own.passages or own.udp_passages):
                    raise EntryError(
                        tr(
                            "The way through the VPN could not be set: {reason}",
                            reason=i18n.said(exc, 300),
                        )
                    ) from exc
                failed["vpn"] = i18n.said(exc, 300)
                digests["passages"] = was.get("passages", "")
    if ctx.live and (want.forwarders or passed.made(ctx.store)):
        # Before the entry joins a network with one, and after the host's rules: a port
        # is closed to everyone else before anything listens on it.
        for entry in found.values() if only is None or only & set(want.forwarders) else []:
            # A forwarder is made in the networks it belongs in: they come first.
            beside = [c for c in want.links.get(entry.id, []) if c.forwarder]
            if beside:
                # An entry that cannot be reached is found and named below, where the
                # others are still loaded.
                with contextlib.suppress(Exception):
                    await _link_networks(ctx, entry, beside)
        for key, why in (await passed.converge(ctx, want.forwarders, only=only)).items():
            its_own = own is None or key in own.forwarders
            if strict and key in want.forwarders and its_own:
                raise EntryError(
                    tr(
                        "The forwarding on {host} could not be set: {reason}",
                        host=key.partition("/")[0],
                        reason=why,
                    )
                )
            failed[key] = why
            digests.get("forwarders", {}).pop(key, None)
    loaded: set[str] = set()
    errors: list[Exception] = []
    for entry in found.values() if only is None else []:
        before = [c for c in entry.connections if c.reason == LINK_REASON]
        now = want.links.get(entry.id, [])
        confirmed_now = applied(ctx.store).get("configs", {}).get(entry.id)
        current = behind and confirmed_now == digests["configs"].get(entry.id)
        if ctx.live and not current:

            async def sending(entry_id: str = entry.id) -> None:
                record = applied(ctx.store)
                record.setdefault("confirmed", 1)
                record.get("configs", {}).pop(entry_id, None)
                known = serves(ctx.store)
                known[entry_id] = sorted({*known.get(entry_id, []), *names})
                await ctx.write({"op": "meta", "key": SERVES, "value": json.dumps(known)})
                await ctx.write({"op": "meta", "key": APPLIED, "value": json.dumps(record)})

            try:
                await _attach(ctx, entry, now)
                await _load(ctx, entry, want.configs[entry.id], sending)
                loaded.add(entry.id)
                await _detach(ctx, entry, before, now)
            except Exception as exc:
                errors.append(exc)
                failed[entry.id] = i18n.said(exc, 300)
                if strict:
                    break
                continue
        loaded.add(entry.id)
        if before != now:
            doc = ctx.store.get("workload", entry.id)
            if doc is not None:
                others = [c for c in entry.connections if c.reason != LINK_REASON]
                doc["connections"] = [c.model_dump(mode="json") for c in [*others, *now]]
                await ctx.write({"op": "put", "kind": "workload", "id": entry.id, "data": doc})
    known = serves(ctx.store)
    kept = {e: names if e in loaded else known.get(e, []) for e in found}
    kept = {e: v for e, v in kept.items() if e in loaded or e in known}
    if kept != known:
        await ctx.write({"op": "meta", "key": SERVES, "value": json.dumps(kept)})
    confirmed = applied(ctx.store).get("configs", {})
    for entry_id in set(found) - loaded:
        # What it confirmed before still counts; nothing does if it was sent another.
        digests["configs"].pop(entry_id, None)
        if entry_id in confirmed:
            digests["configs"][entry_id] = confirmed[entry_id]
        digests["links"].pop(entry_id, None)
        if entry_id in was.get("links", {}):
            digests["links"][entry_id] = was["links"][entry_id]
    if only is None:
        let_go = set(found) <= loaded
    else:  # no entry was loaded: they must all have what is stored already
        let_go = _compared(want.digests()).get("configs") == _compared(was).get("configs")
    if ctx.live and let_go:
        for host_id in later:
            rules = want.rules.get(host_id, HostRules())
            try:
                await _host_rules(ctx, host_id, rules)
                done.add((host_id, "rules"))
            except Exception as exc:
                failed[host_id] = i18n.said(exc, 300)
                continue
            await _note_guards(ctx, host_id, rules.guards)
            _note_rules(digests, host_id, rules)
    else:
        for host_id in later:
            if legacy and host_id not in digests["hosts"]:
                digests["hosts"][host_id] = ""
    if only is not None:
        _keep_rest(digests, was, only)
    for part in ("forwards", "forwarders"):
        if digests.get(part) == {}:
            del digests[part]
    # Against the record as it is now: sending took out what was about to be confirmed.
    if _compared(digests) != _compared(applied(ctx.store)):
        await ctx.write({"op": "meta", "key": APPLIED, "value": json.dumps(digests)})
    if forwarded != held(ctx.store):
        await ctx.write({"op": "meta", "key": FORWARDED, "value": json.dumps(forwarded)})
    if done:
        await _told_again(ctx, done)
    for pub_id, target in want.targets.items() if only is None else ():
        # A guest that got another address: what is shown is where it leads now.
        doc = ctx.store.get("publication", pub_id)
        if doc is not None and doc.get("target") != target:
            await _put(ctx, {**doc, "target": target})
    if only is None:
        await note_versions(ctx, list(found.values()))
    if errors:
        raise errors[0]
    # What failed and is not as wanted; a host that only kept what it confirmed is not.
    planned = want.digests()
    unset = [
        key
        for key in failed
        if key in back
        or (key == "vpn" and planned.get("passages") != digests.get("passages"))
        or any(
            planned.get(part, {}).get(key) != digests.get(part, {}).get(key)
            for part in ("hosts", "forwards")
        )
        or key in want.forwarders
    ]
    return {"entries": sorted(found), "failed": failed, "open": unset, "problems": want.problems}


def _keep_rest(digests: dict[str, Any], was: dict[str, Any], only: set[str]) -> None:
    """After a run over `only`: what is recorded of everything else stays as it was."""
    for part in ("hosts", "forwards", "forwarders"):
        new, old = dict(digests.get(part) or {}), was.get(part) or {}
        for key in {*new, *old} - only:
            new.pop(key, None)
            if key in old:
                new[key] = old[key]
        digests[part] = new
    if "vpn" not in only:
        digests["passages"] = was.get("passages", "")


# --- the image an entry runs ---------------------------------------------------------------


def versions(store: Store) -> dict[str, str]:
    """Entry -> the version Caddy in it reported last."""
    try:
        return {str(k): str(v) for k, v in json.loads(store.meta(VERSIONS) or "{}").items()}
    except (ValueError, AttributeError, TypeError):
        return {}


async def note_versions(ctx: Ctx, found: list[Workload]) -> None:
    """Ask Caddy in every entry for its version and keep it: what is shown is what
    runs, whichever image it came from. An entry that does not answer keeps what was
    known."""
    known = versions(ctx.store)
    now = {e.id: known[e.id] for e in found if e.id in known}
    adapter = ctx.adapters().get(ADAPTER)
    for e in found:
        if not ctx.live:
            # The demo: the default image's version, or the one its check "found".
            now.setdefault(e.id, own_image.default_version(adapter) if adapter else "")
            continue
        if not e.host_id:
            continue
        try:
            seen = await ctx.runner(e.host_id).run(
                ["podman", "exec", "-i", _container(e), "caddy", "version"],
                check=False, timeout=60,
            )  # fmt: skip
        except Exception:  # noqa: S112 - the host is away: what was known stays
            continue
        version = own_image.version_of(seen.stdout) if seen.code == 0 else None
        if version is not None:
            now[e.id] = ".".join(map(str, version))
    if now != known:
        await ctx.write({"op": "meta", "key": VERSIONS, "value": json.dumps(now, sort_keys=True)})


def candidate(
    adapters: dict[str, Any], workload_id: str, host_id: str, settings: dict[str, Any], image: str
) -> Workload:
    """The entry as it would be installed, to work out what it would serve."""
    adapter = adapters[ADAPTER]
    w: Workload = adapter.instantiate(workload_id, tr("Public entry"), settings, {})
    w.host_id = host_id
    if image:
        w.services[0].image = image
    return w


async def check_image(ctx: Ctx, entry: Workload, image: str) -> str:
    """Before an entry is installed with an image of your own, or switched to one:
    the checks of `opstend.entry.image`, on the entry's host, with the configuration
    this entry would get. Returns Caddy's version in the image; raises `Refused`.
    """
    adapters = ctx.adapters()
    adapter = adapters[ADAPTER]
    if wrong := own_image.problem(image):
        raise own_image.Refused(wrong)
    if not ctx.live:
        return own_image.default_version(adapter)
    if not entry.host_id:
        raise own_image.Refused(tr("The public entry has no host."))
    config = desired(ctx.store, adapters, extra=entry).configs[entry.id]
    try:
        runner = ctx.runner(entry.host_id)
    except ConnectionError as exc:
        raise own_image.Refused(i18n.said(exc)) from exc
    return await own_image.check(runner, entry, image, config, adapter)


def external_routes(store: Store, adapters: dict[str, Any]) -> list[dict[str, Any]]:
    """For a reverse proxy of your own: every name it should serve and where to send
    its requests, as things are now (not as they were when the entry was added).
    A name that is withdrawn, or whose application is gone, stopped being offered or
    closed off, is not in the list: the proxy must stop serving it.
    """
    if provider(store, adapters) == "none":
        # Nothing serves a name: public entries that are still stored wait for an entry.
        return []
    hosts = _hosts(store)
    workloads = {d["id"]: Workload.model_validate(d) for d in store.list("workload")}
    out = []
    for p in sorted(publications(store), key=lambda p: p.hostname):
        if p.state != PublicationState.LIVE or p.protocol != "http":
            continue  # forwarding TCP and UDP needs the entry OpsTend runs
        if p.endpoint.kind != "workload":
            target = resolve(store, p.endpoint)
            if isinstance(target, Problem):
                continue
            out.append(
                {
                    "hostname": p.hostname,
                    "upstream": f"{target.address}:{target.port}",
                    "scheme": "https" if p.upstream_https else "http",
                    "application": None,
                    "access": list(p.access),
                    "max_upload_mb": p.max_upload_mb,
                    "blocked_paths": paths.blocked(p.paths),
                }
            )
            continue
        w = workloads.get(p.workload_id or "")
        port = _port(w, p.service, p.port) if w else None
        host = hosts.get((w.reached_on() if w else None) or "")
        if p.state != PublicationState.LIVE or w is None or port is None or host is None:
            continue
        if w.state in GONE or w.closed_off or port.exposure == Exposure.INTERNAL:
            continue
        out.append(
            {
                "hostname": p.hostname,
                "upstream": target_of(w, host, int(p.port or 0)),
                "scheme": "http",
                "application": w.id,
                "access": list(p.access),
                "max_upload_mb": p.max_upload_mb,
                "blocked_paths": paths.blocked(p.paths),
            }
        )
    return out


# --- looking from the entry node ----------------------------------------------------------


@dataclass
class Probe:
    serving: bool  # the entry answers for the name with something of an application
    code: int = 0
    until: datetime | None = None
    issuer: str = ""
    error: str = ""

    @property
    def reached(self) -> bool:
        """Whether the entry got an answer from the application: Caddy answers 502 when
        it cannot connect to it and 504 when it waits for it in vain."""
        return self.serving and self.code not in UNREACHED


UNREACHED = (502, 504)


def _unreached(code: int) -> str:
    return tr(
        "The entry does not reach the application behind it (HTTP {code}): the way from the entry's host to the application is closed, or the application does not answer on its port.",
        code=code,
    )


def parse_probe(stdout: str, stderr: str, exit_code: int) -> Probe:
    """What curl saw (`-v`, with the status code as the last line of its output)."""
    code_text = stdout.strip().rpartition("\n")[2].strip()
    code = int(code_text) if code_text.isdigit() else 0
    until, issuer = None, ""
    for line in stderr.splitlines():
        line = line.strip().removeprefix("*").strip()
        if line.lower().startswith("expire date:"):
            raw = line.partition(":")[2].strip()
            try:
                until = datetime.strptime(raw, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
            except ValueError:
                until = None
        elif line.lower().startswith("issuer:"):
            issuer = line.partition(":")[2].strip()
    if exit_code != 0 and code == 0:
        last = next(
            (x.strip() for x in reversed(stderr.splitlines()) if x.strip().startswith("curl:")),
            "",
        )
        return Probe(False, 0, until, issuer, last[:300] or f"curl exit {exit_code}")
    return Probe(code != caddy.NO_ROUTE and code != 0, code, until, issuer)


def _probe_argv(entry: Workload, image: str, hostname: str) -> list[str]:
    return [
        "podman", "run", "--rm", "--network", entry.network_name, "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--userns=auto", image,
        "-sS", "-k", "-v", "--max-time", "10", "-o", "/dev/null", "-w", "\n%{http_code}",
        "--connect-to", f"{hostname}:{caddy.HTTPS_PORT}:{SERVICE}:{caddy.HTTPS_PORT}",
        f"https://{hostname}/",
    ]  # fmt: skip


def _upstream_argv(
    entry: Workload, image: str, route: caddy.Route, links: list[Connection]
) -> list[str]:
    """Ask the target itself, from a container in the entry's own networks: the way Caddy
    takes to it, through the same rules, with nothing opened for the probe, and with the
    same check of its certificate. An application on the entry's host is named by its
    container, which resolves only in the network the two share (`links`)."""
    shared = [
        x
        for c in links
        if route.upstream == f"{c.to_workload}-{c.to_service}:{c.port}"
        for x in ("--network", _link(entry, c))
    ]
    run = [
        "podman", "run", "--rm", "--network", entry.network_name, *shared, "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--userns=auto",
    ]  # fmt: skip
    ask = ["-sS", "--max-time", "10", "-o", "/dev/null", "-w", "\n%{http_code}"]
    scheme = "https" if route.upstream_tls else "http"
    known = route.trust
    if not route.upstream_tls or known is None or not known.checked:
        return [*run, image, *ask, "-k", f"{scheme}://{route.upstream}/"]
    port = route.upstream.rpartition(":")[2]
    ask += ["--connect-to", f"::{route.upstream}", f"https://{known.name}:{port}/"]
    if known.check == "public":
        return [*run, image, *ask]
    # curl reads the certificate from a file only: written inside the container.
    write = 'printf %s "$TARGET_CA" > /tmp/ca.pem && exec curl --cacert /tmp/ca.pem "$@"'
    return [
        *run, "--env", f"TARGET_CA={known.pem}", "--entrypoint", "/bin/sh", image,
        "-c", write, "curl", *ask,
    ]  # fmt: skip


Unreached = Literal["", "timeout", "refused", "no_route"]
REACH_WAIT = "5"  # seconds to connect, like Caddy's own limit (`caddy.DIAL_TIMEOUT`)
REACH_AT_ONCE = 4  # probes side by side: an unreachable target must not hold up the others


def _reach_argv(
    entry: Workload, image: str, route: caddy.Route, links: list[Connection]
) -> list[str]:
    """Only whether a connection to the target opens, the way `_upstream_argv` goes to it."""
    scheme = "https" if route.upstream_tls else "http"
    plain = replace(route, trust=None)
    run = _upstream_argv(entry, image, plain, links)
    run = run[: run.index(image) + 1]
    return [
        *run, "-sS", "-k", "-v", "--connect-timeout", REACH_WAIT, "--max-time", "8",
        "-o", "/dev/null", "-w", "%{time_connect}\n%{http_code}", f"{scheme}://{route.upstream}/",
    ]  # fmt: skip


def parse_reach(stdout: str, stderr: str, exit_code: int) -> tuple[bool | None, Unreached]:
    """Whether curl got a connection. What happened after it is not asked here: a target
    that is slow or answers nonsense was reached."""
    first = stdout.strip().partition("\n")[0].strip()
    with contextlib.suppress(ValueError):
        if float(first) > 0:
            return True, ""
    if exit_code == 0:
        return True, ""
    if exit_code == 28:
        return False, "timeout"
    if exit_code == 7:
        said = stderr.lower()
        if "refused" in said:
            return False, "refused"
        if "no route" in said or "unreachable" in said:
            return False, "no_route"
        return False, "timeout" if "timed out" in said else "no_route"
    return None, ""  # the probe itself did not run: nothing is known about the target


async def reach(ctx: Ctx, entry: Workload, pub: Publication) -> tuple[bool | None, Unreached]:
    """Whether the entry's host connects to the target of a publication, asked directly:
    a request through the entry may be answered before the target is asked (by the sign-in,
    or a range check), and a forwarded port says nothing about what is behind it. UDP has
    no connection to ask for. One lost connection is tried once more."""
    if pub.protocol == "udp":
        return None, ""
    if not ctx.live:
        return True, ""
    if not entry.host_id:
        return None, ""
    want = desired(ctx.store, ctx.adapters())
    if pub.protocol != "http":
        return await _connects(ctx, entry.host_id, want.targets.get(pub.id, ""))
    served = want.routes.get(entry.id, [])
    route = next((r for r in served if r.hostname == pub.hostname), None)
    if route is None or not route.upstream:
        return None, ""
    try:
        runner = ctx.runner(entry.host_id)
        links = want.links.get(entry.id, [])
        if links:
            joined = await _networks(runner, _container(entry))
            links = [c for c in links if _link(entry, c) in joined]
        argv = _reach_argv(entry, _image(ctx), route, links)
        for _ in range(2):
            res = await runner.run(argv, check=False, timeout=30)
            found = parse_reach(res.stdout, res.stderr, res.code)
            if found[0] is not False:
                break
    except Exception as exc:  # the host is away
        log.info("the way to the target of %s could not be asked: %s", pub.id, exc)
        return None, ""
    return found


async def _connects(ctx: Ctx, host_id: str, target: str) -> tuple[bool | None, Unreached]:
    """A forwarded TCP target, asked from the entry's host itself: the entry's container
    has no way of its own to it, and nothing is opened for a question."""
    address, _, port = target.rpartition(":")
    if not address:
        return None, ""
    asked = json.dumps({"targets": [{"address": address, "port": int(port)}]}).encode()
    try:
        runner = ctx.runner(host_id)
        for _ in range(2):
            res = await runner.run(
                [OPSTEND, "reach-probe"], input_data=asked, check=False, timeout=30
            )
            if res.code != 0:  # an agent of an earlier version does not know the question
                return None, ""
            why = json.loads(res.stdout)[target]
            if not why:
                return True, ""
    except Exception as exc:  # the host is away
        log.info("the forwarded target %s could not be asked: %s", target, exc)
        return None, ""
    return False, why


async def _reaches(
    ctx: Ctx, entry: Workload, pubs: list[Publication]
) -> dict[str, tuple[bool | None, Unreached]]:
    free = asyncio.Semaphore(REACH_AT_ONCE)

    async def one(pub: Publication) -> tuple[str, tuple[bool | None, Unreached]]:
        async with free:
            return pub.id, await reach(ctx, entry, pub)

    return dict(await asyncio.gather(*(one(p) for p in pubs)))


def _cannot_reach(why: Unreached, target: str) -> str:
    if why == "refused":
        return tr(
            "The entry's host cannot reach the target at {target}: the connection was "
            "refused. Check that the application is running there and listens on this port.",
            target=target,
        )
    if why == "no_route":
        return tr(
            "The entry's host cannot reach the target at {target}: there is no way to that "
            "address. Check the address, and the network or tunnel between the two hosts.",
            target=target,
        )
    return tr(
        "The entry's host cannot reach the target at {target}: the connection timed out, "
        "nothing answers. Check that the target is switched on and that no firewall between "
        "them drops the traffic.",
        target=target,
    )


def _near(store: Store, pub: Publication, found: list[Workload]) -> list[str]:
    """Hosts to read the target's certificate from. For a live name the entry's: that is the
    way the requests take. Before, that way may still be closed, and the target's own host
    sees the certificate without a network between."""
    e = pub.endpoint
    if e.kind == "workload":
        near = (store.get("workload", e.workload or "") or {}).get("host_id")
    else:
        target = resolve(store, e)
        near = None if isinstance(target, Problem) else target.node_host
    nodes = [n.get("host_id") for n in store.list("node") if n.get("state") != "left"]
    stored = store.get("publication", pub.id) or {}
    live = stored.get("state") == PublicationState.LIVE
    own = [w.host_id for w in found]
    every = [*own, near, *nodes] if live else [near, *own, *nodes]
    return [str(h) for h in dict.fromkeys(every) if h][:4]


async def read_target(
    ctx: Ctx, pub: Publication, known: trust.TargetTrust | None = None, authority: str = ""
) -> trust.Seen:
    """Whether the target of a publication passes the check `known`, and otherwise how its
    certificate can be checked, read through the agent of a host near it."""
    if not ctx.live:
        shown = trust.TargetTrust(check="public", name="target.example.org", subject="Example CA")
        return trust.Seen(ok=True) if known and known.checked else trust.Seen(found=shown)
    address, _, port = str(_fill(ctx, pub.model_dump(mode="json"))["target"]).rpartition(":")
    if not trust.reachable(address):
        return trust.Seen(why="not_private")
    asked = trust.Look(address=address, port=int(port), trust=known, authority=authority)
    seen = trust.Seen(why="old")
    for host_id in _near(ctx.store, pub, entries(ctx.store, ctx.adapters())):
        try:
            res = await ctx.runner(host_id).run(
                [OPSTEND, trust.COMMAND],
                input_data=asked.model_dump_json().encode(),
                check=False,
                timeout=trust.LIMIT + 15,
            )
            if res.code != 0:
                continue  # an older version there, or it took too long
            seen = trust.Seen.model_validate_json(res.stdout)
        except Exception as exc:
            log.info("%s could not read the certificate of %s: %s", host_id, pub.id, exc)
            continue
        if seen.why != "unreachable":
            break
    if seen.found is not None and (authority_of_ours := trust.ours(ctx.store, seen.found, address)):
        seen.found = authority_of_ours
    elif seen.found is not None and seen.found.fingerprint and ctx.own_certificate is not None:
        with contextlib.suppress(OSError, ValueError):
            own = webtls.fingerprint(ctx.own_certificate.read_bytes())
            seen.found.own = seen.found.fingerprint == own
    return seen


def _image(ctx: Ctx) -> str:
    if ctx.probe_image:
        return ctx.probe_image
    from opstend.workloads.manager import PROBE_IMAGE

    return PROBE_IMAGE


async def probe(ctx: Ctx, entry: Workload, hostname: str) -> Probe:
    """Ask the entry for `hostname`, from a container in the entry's own network."""
    if not ctx.live:
        doc = next((p for p in publications(ctx.store) if p.hostname == hostname), None)
        if doc is None or doc.state != PublicationState.LIVE:
            return Probe(False, caddy.NO_ROUTE)
        internal = doc.certificate == "internal"
        return Probe(
            True,
            200,
            datetime.now(UTC) + (timedelta(days=5) if internal else timedelta(days=61)),
            "CN=Caddy Local Authority - ECC Intermediate" if internal else "C=US, O=Let's Encrypt, CN=E7",
        )  # fmt: skip
    if not entry.host_id:
        return Probe(False, error="no host")
    res = await ctx.runner(entry.host_id).run(
        _probe_argv(entry, _image(ctx), hostname), check=False, timeout=90
    )
    seen = parse_probe(res.stdout, res.stderr, res.code)
    if not seen.serving:
        return seen
    want = desired(ctx.store, ctx.adapters())
    served = want.routes.get(entry.id, [])
    route = next((r for r in served if r.hostname == hostname), None)
    if route is None or not route.ranges:
        return seen
    # Limited to address ranges: the probe is outside them, and what it gets is the range
    # check's 403, which says nothing about the target. The way to the target is asked
    # directly; Caddy's range check stays without an exception for anyone.
    runner = ctx.runner(entry.host_id)
    links = want.links.get(entry.id, [])
    if links:
        # Only where the entry itself is: the application answering in a network the
        # entry's container is not part of says nothing about the entry's way to it.
        joined = await _networks(runner, _container(entry))
        links = [c for c in links if _link(entry, c) in joined]
    way = await runner.run(
        _upstream_argv(entry, _image(ctx), route, links),
        check=False,
        timeout=90,
    )
    behind = parse_probe(way.stdout, way.stderr, way.code)
    if behind.code == 0:  # no answer of the target at all: Caddy answers 502 then
        return replace(seen, code=502, error=behind.error)
    return seen


async def new_requests(ctx: Ctx) -> dict[str, int]:
    """Requests per host name since the last count, read from the access log of every
    entry by its host. Where each count stopped is kept, so nothing is counted twice.
    """
    found = [e for e in entries(ctx.store, ctx.adapters()) if e.host_id]
    names = sorted(
        {
            p.hostname
            for p in publications(ctx.store)
            if p.state == PublicationState.LIVE and p.protocol == "http"
        }
    )
    if not ctx.live or not found or not names:
        return {}
    try:
        marks = dict(json.loads(ctx.store.meta(COUNTED) or "{}"))
    except ValueError:
        marks = {}
    out: dict[str, int] = {}
    now: dict[str, Any] = {}
    for e in found:
        mark = marks.get(e.id) or {}
        now[e.id] = mark
        ask = {
            "workload": e.id,
            "inode": int(mark.get("inode", 0)),
            "offset": int(mark.get("offset", 0)),
            "names": names,
        }
        try:
            res = await ctx.runner(str(e.host_id)).run(
                [OPSTEND, "entry-requests"],
                input_data=json.dumps(ask).encode(),
                check=False,
                timeout=120,
            )
            seen = json.loads(res.stdout) if res.code == 0 else None
        except Exception:
            seen = None
        if not isinstance(seen, dict):
            continue  # a host that is away: counted when it is back
        for name, n in (seen.get("counts") or {}).items():
            out[str(name)] = out.get(str(name), 0) + int(n)
        now[e.id] = {"inode": int(seen.get("inode", 0)), "offset": int(seen.get("offset", 0))}
    if now != marks:
        await ctx.write({"op": "meta", "key": COUNTED, "value": json.dumps(now)})
    return out


async def _why_no_certificate(ctx: Ctx, entry: Workload, hostname: str) -> str:
    """Caddy's last complaint about a name, from its log."""
    if not ctx.live or not entry.host_id:
        return ""
    res = await ctx.runner(entry.host_id).run(
        ["podman", "logs", "--tail", "300", _container(entry)], check=False, timeout=60
    )
    for line in reversed((res.stdout + "\n" + res.stderr).splitlines()):
        if hostname in line and '"level":"error"' in line:
            try:
                doc = json.loads(line)
            except ValueError:
                return line[:400]
            said = str(doc.get("error") or doc.get("problem") or doc.get("msg"))
            return _cannot_reach_authority(said[:400], said)
    return ""


def _cannot_reach_authority(said: str, whole: str) -> str:
    """Caddy's words, led by a plain sentence when the request to the certificate
    authority itself got nowhere (no answer, refused, no such name)."""
    at = re.search(r"\(ca=(\S+?)\)", whole)
    if not at or "performing request:" not in whole:
        return said
    return tr(
        "The entry cannot reach the certificate authority {url}. Check the entry's network and "
        "its way out; a name that was taken back can then be published again. {said}",
        url=at.group(1),
        said=said,
    )


async def _serving(ctx: Ctx, hostname: str, want: bool, wait: float) -> tuple[bool, str]:
    """Whether every entry does (or does no longer) serve the name, looked at from the
    entry node. Waits for a certificate when the name should be served.
    """
    found = entries(ctx.store, ctx.adapters())
    if not found:
        return True, ""
    last = ""
    deadline = asyncio.get_running_loop().time() + (wait if ctx.live else 0)
    unreached = False
    while True:
        results = [await probe(ctx, e, hostname) for e in found]
        if all(r.serving == want and (r.reached or not want) for r in results):
            return True, ""
        # Served with its certificate, but without the application behind it: the way
        # from the entry to the application is what is missing.
        unreached = want and all(r.serving for r in results)
        if unreached:
            last = _unreached(next(r.code for r in results if not r.reached))
        else:
            last = next((r.error for r in results if r.error), "")
        if asyncio.get_running_loop().time() >= deadline:
            break
        await asyncio.sleep(3)
    if want and not unreached:
        last = await _why_no_certificate(ctx, found[0], hostname) or last
    return False, last


# --- the jobs -------------------------------------------------------------------------


def _doc(ctx: Ctx, pub_id: str) -> dict[str, Any]:
    doc = ctx.store.get("publication", pub_id)
    if doc is None:
        raise EntryError(tr("This public entry no longer exists."))
    return doc


async def _put(ctx: Ctx, doc: dict[str, Any]) -> None:
    await ctx.write({"op": "put", "kind": "publication", "id": doc["id"], "data": doc})


async def _restore(ctx: Ctx, pub_id: str, before: dict[str, Any] | None) -> None:
    if before is None:
        await ctx.write({"op": "delete", "kind": "publication", "id": pub_id})
    else:
        await _put(ctx, before)


def _fill(ctx: Ctx, doc: dict[str, Any]) -> dict[str, Any]:
    """Where a publication leads, from where its application is now."""
    adapters = ctx.adapters()
    found = entries(ctx.store, adapters)
    pub = Publication.model_validate(doc)
    endpoint, offered_as = pub.endpoint, "udp" if pub.protocol == "udp" else "tcp"
    if endpoint.kind == "workload":
        w_doc = ctx.store.get("workload", endpoint.workload or "")
        if w_doc is None:
            raise EntryError(tr("The application no longer exists."))
        w = Workload.model_validate(w_doc)
        if _port(w, endpoint.service, endpoint.port, offered_as) is None:
            raise EntryError(tr("The application does not offer this port."))
        host = _hosts(ctx.store).get(w.reached_on() or "")
        doc["target"] = target_of(w, host, endpoint.port, offered_as)
    else:
        target = resolve(ctx.store, endpoint, offered_as)
        if isinstance(target, Problem):
            raise EntryError(target.text)
        doc["target"] = f"{target.address}:{target.port}"
    doc["service_id"] = service_id(endpoint)
    doc["proxy_host"] = (found[0].host_id if found else None) or ""
    doc["public"] = not doc.get("access")
    doc["tls"] = True
    return doc


async def _nothing_serves(ctx: Ctx) -> None:
    """The last entry goes: what was seen of each name through it is no longer true.
    The public entries stay stored and are served again by the next entry.
    """
    now = datetime.now(UTC)
    for pub in publications(ctx.store):
        doc = ctx.store.get("publication", pub.id)
        if doc is None or pub.state != PublicationState.LIVE:
            continue
        doc["status"] = PublicationStatus(checked_at=now, requests=pub.status.requests).model_dump(
            mode="json"
        )
        await _put(ctx, doc)


def taken_problem(store: Store, pub: Publication) -> str | None:
    """Whether another live publication has this one's host name (web) or public port
    (TCP, UDP). A name can lead to a web application and to forwarded ports at once."""
    others = [x for x in publications(store) if x.id != pub.id and x.state == PublicationState.LIVE]
    if pub.protocol == "http":
        if pub.hostname in {x.hostname for x in others if x.protocol == "http"}:
            return tr("{name} is used by another entry.", name=pub.hostname)
        return None
    if pub.public_port is None:
        return tr("A TCP or UDP publication needs a public port.")
    return forward.problem(
        (pub.protocol, pub.public_port),
        [(x.protocol, x.public_port) for x in others if x.public_port is not None],
        reserved_ports(store),
    )


# --- sign-in in front of names (see opstend.entry.guard) -------------------------------


def _guard_of_pub(ctx: Ctx, doc: dict[str, Any] | None) -> tuple[str, list[str]] | None:
    """(host name, groups) of the guard a stored publication needs; None for none."""
    if not doc:
        return None
    pub = Publication.model_validate(doc)
    if pub.state != PublicationState.LIVE or not guard.needs_guard(pub):
        return None
    if guard.is_provider_target(ctx.store, ctx.adapters(), pub):
        return None
    return pub.hostname, guard.groups_of(pub)


def sign_in_problem(store: Store, adapters: dict[str, Any], pub: Publication) -> str | None:
    """Why this publication cannot require sign-in, or None."""
    asked = paths.after_sign_in(pub.paths)
    if pub.sign_in.mode != "required" and not asked:
        return None
    if pub.sign_in.mode == "required" and asked:
        # One name has one set of groups at the sign-in service: those of the paths would
        # give way to those of the name.
        return tr(
            "{name} asks for sign-in as a whole, so its paths cannot ask for it on their "
            "own: block {paths} or leave them to the sign-in of the name.",
            name=pub.hostname,
            paths=", ".join(asked),
        )
    if asked and provider(store, adapters) == "external":
        return tr(
            "Only the entry OpsTend runs can ask for sign-in in front of a path. Block "
            "the path instead."
        )
    if pub.protocol != "http":
        return tr(
            "Nobody can be asked to sign in in front of a TCP or UDP port. Limit it "
            "to address ranges instead."
        )
    found = guard.provider(store, adapters, running=False)
    if found is None:
        return tr(
            "Sign-in needs the service Users and sign-in: an application that checks "
            "sign-in for the public entry, such as authentik (identity). Install it "
            "under System services, then ask for sign-in here."
        )
    if pub.endpoint.kind == "workload" and pub.endpoint.workload == found.workload.id:
        return tr(
            "{name} is where people sign in; it is published without sign-in in front, "
            "or nobody could reach it.",
            name=found.workload.name,
        )
    if not guard.can_guard(found.adapter):
        return tr(
            "{name} needs an update before it can protect published names: its adapter "
            "lacks the actions guard-add, guard-remove and guard-list.",
            name=found.workload.name,
        )
    return None


async def _ask(ctx: Ctx, action: str, args: list[str]) -> Any:
    if ctx.ask is None:
        raise EntryError(tr("Sign-in in front of names cannot be changed on this node."))
    try:
        return await ctx.ask(action, args)
    except EntryError:
        raise
    except Exception as exc:
        raise EntryError(
            tr(
                "The sign-in service did not take the change: {reason}",
                reason=in_one_line(exc, 300),
            )
        ) from exc


async def _noted(ctx: Ctx, hostname: str, groups: list[str] | None) -> None:
    """What the provider holds now, after a guard was added (`groups`) or removed (None),
    so that the reconciler does not propose it again."""
    found = guard.seen(ctx.store)
    if not found:
        return
    held = dict(found.get("guards") or {})
    if groups is None:
        held.pop(hostname, None)
    else:
        held[hostname] = groups
    await ctx.write(
        {"op": "meta", "key": guard.SEEN, "value": json.dumps({**found, "guards": held})}
    )


async def guard_add(ctx: Ctx, hostname: str, groups: list[str]) -> None:
    """The provider protects `hostname`; a failure stops the job."""
    await _ask(ctx, guard.ADD, guard.arguments(guard.ADD, hostname, groups))
    await _noted(ctx, hostname, sorted(set(groups)))


async def guard_remove(ctx: Ctx, hostname: str, strict: bool = False) -> str:
    """The provider no longer protects `hostname`. A failure is said and left to the
    reconciler unless `strict`: the name no longer leads anywhere through the entry."""
    try:
        await _ask(ctx, guard.REMOVE, guard.arguments(guard.REMOVE, hostname))
    except EntryError as exc:
        if strict:
            raise
        log.warning("the guard of %s stays for now: %s", hostname, exc)
        return str(exc)
    await _noted(ctx, hostname, None)
    return ""


async def _guards_before(ctx: Ctx, old: dict[str, Any] | None, new: dict[str, Any] | None) -> bool:
    """Before the entry changes: the guard the new state needs is there. Returns whether
    one was added that the old state did not have (to take it back on failure)."""
    wanted = _guard_of_pub(ctx, new)
    if wanted is None:
        return False
    if wanted == _guard_of_pub(ctx, old):
        return False
    await guard_add(ctx, *wanted)
    return True


async def _guards_after(ctx: Ctx, old: dict[str, Any] | None, new: dict[str, Any] | None) -> str:
    """After the entry changed: a guard the new state no longer needs goes."""
    had, wanted = _guard_of_pub(ctx, old), _guard_of_pub(ctx, new)
    if had is None or (wanted is not None and wanted[0] == had[0]):
        return ""
    return await guard_remove(ctx, had[0])


async def _apply_guards(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    """`entry.guards`: the provider's guards as the publications need them."""
    add = {guard.check_hostname(str(n)): guard.check_groups(list(g)) for n, g in
           dict(p.get("add") or {}).items()}  # fmt: skip
    remove = [guard.check_hostname(str(n)) for n in p.get("remove") or []]
    for hostname, groups in sorted(add.items()):
        await guard_add(ctx, hostname, groups)
    for hostname in remove:
        await guard_remove(ctx, hostname, strict=True)
    return {"added": sorted(add), "removed": remove}


async def look_at_guards(ctx: Ctx, force: bool = False) -> bool:
    """Ask the provider which names it protects (`guard-list`), at most every ten
    minutes, and keep the answer for the reconciler. False when it could not be asked."""
    found = guard.provider(ctx.store, ctx.adapters())
    if found is None or not guard.can_guard(found.adapter) or ctx.ask is None:
        return False
    if not force and not guard.due_to_look(ctx.store, found.workload.id):
        return True
    try:
        held = guard.listed(await ctx.ask(guard.LIST, []))
    except Exception as exc:
        log.info("the guards of %s could not be read: %s", found.workload.name, exc)
        return False
    value = {"provider": found.workload.id, "at": datetime.now(UTC).isoformat(), "guards": held}
    await ctx.write({"op": "meta", "key": guard.SEEN, "value": json.dumps(value, sort_keys=True)})
    return True


async def _kept(ctx: Ctx, exc: Exception) -> EntryError:
    """A change did not work: the job says that it does not apply, and where an entry may
    not have gone back yet."""
    said = tr(
        "{reason} The change does not apply: what was set before is still in force.",
        reason=i18n.said(exc, 300),
    )
    if behind := _unconfirmed(ctx.store, ctx.adapters()):
        said = tr(
            "{reason} {rest}",
            reason=said,
            rest=tr(
                "{entries} may not have gone back to it yet; OpsTend keeps trying.",
                entries=", ".join(e.name for e in behind),
            ),
        )
    return EntryError(said)


async def _sign_in(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    """`publication.sign_in`: another sign-in in front of a live web publication."""
    from opstend.entry.endpoint import SignIn

    before = dict(_doc(ctx, p["publication"]))
    doc = {**before, "sign_in": SignIn.model_validate(p["sign_in"]).model_dump(mode="json")}
    return await _behind_sign_in(ctx, before, doc)


async def _behind_sign_in(ctx: Ctx, before: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
    """Store and serve a publication whose need for sign-in changed: the provider knows of
    it before the entry does, and forgets it only afterwards."""
    pub = Publication.model_validate(doc)
    if problem := sign_in_problem(ctx.store, ctx.adapters(), pub):
        raise EntryError(problem)
    added = await _guards_before(ctx, before, doc)
    await _put(ctx, doc)
    left = ""
    if entries(ctx.store, ctx.adapters()):
        try:
            synced = await sync(ctx, about=pub.id)
            await _note_open(ctx, synced)
            left = _left_open(ctx.store, synced)
        except Exception as exc:
            await _put(ctx, before)
            await _again(ctx)
            if added:
                await guard_remove(ctx, pub.hostname)
            raise await _kept(ctx, exc) from exc
    note = await _guards_after(ctx, before, doc)
    note = " ".join(filter(None, [note, left]))
    return {"before": before, "hostname": pub.hostname, "added": added, "note": note}


async def _paths(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    """`publication.paths`: other rules for the paths of a web publication."""
    before = dict(_doc(ctx, p["publication"]))
    doc = {
        **before,
        "paths": [PathRule.model_validate(r).model_dump(mode="json") for r in p["paths"]],
        "path_groups": guard.check_groups(list(p.get("path_groups") or [])),
    }
    return await _behind_sign_in(ctx, before, doc)


async def _access(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    """`publication.access`: other address ranges that may open a publication (none:
    everyone). The sign-in in front stays as it is."""
    before = dict(_doc(ctx, p["publication"]))
    wanted = list(p["access"])
    if problem := preflight.ranges_problem(wanted):
        raise EntryError(problem)
    ranges = preflight.normal_ranges(wanted)
    doc = {**before, "access": ranges, "public": not ranges}
    pub = Publication.model_validate(doc)
    if pub.protocol != "http" and any(
        ipaddress.ip_network(r, strict=False).version != 4 for r in ranges
    ):
        raise EntryError(tr("A TCP or UDP port can be limited to IPv4 address ranges only."))
    if why := plan_problem(ctx.store, ctx.adapters(), pub):
        raise EntryError(why)
    await _put(ctx, doc)
    left = ""
    if entries(ctx.store, ctx.adapters()):
        try:
            synced = await sync(ctx, about=pub.id)
            await _note_open(ctx, synced)
            left = _left_open(ctx.store, synced)
        except Exception as exc:
            await _put(ctx, before)
            await _again(ctx)
            raise await _kept(ctx, exc) from exc
    return {"before": before, "hostname": pub.hostname, **({"note": left} if left else {})}


async def _target_certificate(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    """`publication.target_certificate`: check the target against what a person confirmed.
    Refused when the target shows something else by now."""
    before = dict(_doc(ctx, p["publication"]))
    pub = Publication.model_validate(before)
    wanted = trust.TargetTrust.model_validate(p["trust"])
    if wanted.checked:
        seen = await read_target(ctx, pub, wanted)
        if seen.ok is None:
            raise EntryError(trust.reason(seen.why, seen.detail))
        if not seen.ok:
            raise EntryError(
                tr("The target shows another certificate than the one in this job by now.")
            )
    await _put(ctx, {**before, "upstream_trust": wanted.model_dump(mode="json")})
    left = ""
    if entries(ctx.store, ctx.adapters()):
        try:
            synced = await sync(ctx, about=pub.id)
            await _note_open(ctx, synced)
            left = _left_open(ctx.store, synced)
        except Exception as exc:
            await _put(ctx, before)
            await _again(ctx)
            raise await _kept(ctx, exc) from exc
    return {
        "before": before,
        "hostname": pub.hostname,
        "from": trust.described(pub.upstream_trust),
        "to": trust.described(wanted),
        **({"note": left} if left else {}),
    }


async def run(ctx: Ctx, action: str, p: dict[str, Any]) -> dict[str, Any]:
    """Carry out one step of a job. Each change is: store it, then sync."""
    managed = bool(entries(ctx.store, ctx.adapters()))
    if action == "publication.publish" and ctx.names:
        doc = dict(p.get("document") or ctx.store.get("publication", p["publication"]) or {})
        hostname = str(doc.get("hostname") or "")
        # The name first, so that it leads to the entry when the certificate is asked for.
        # Where the check would not block without it, the publication does without.
        back, unnamed = None, ""
        try:
            back = await ctx.names.hold(hostname)
        except JobError as exc:
            found = await checks(
                ctx,
                hostname,
                str(doc.get("certificate") or "acme"),
                exclude=str(p["publication"]),
                protocol=str(doc.get("protocol") or "http"),
            )
            if any(c.id.startswith("dns") for c in preflight.blocking(found)):
                raise
            log.warning("%s is published without a record in the Directory: %s", hostname, exc)
            unnamed = str(exc)
        try:
            result = await _run(ctx, action, p, managed)
        except Exception:
            if back:
                await back()
            raise
        if unnamed:
            result["note"] = " ".join(filter(None, [result.get("note"), unnamed]))
        await _note_silent_target(ctx, str(p["publication"]), result)
        return result
    taken = ctx.store.get("publication", str(p.get("publication") or "")) or {}
    try:
        out = await _run(ctx, action, p, managed)
    except Exception:
        now = ctx.store.get("publication", str(p.get("publication") or ""))
        gone = not now or now.get("state") != PublicationState.LIVE
        if action in ("publication.withdraw", "publication.remove") and ctx.names and gone:
            await ctx.names.let_go(str(taken.get("hostname") or ""))
        raise
    if action == "publication.publish":
        await _note_silent_target(ctx, str(p["publication"]), out)
    if action in ("publication.withdraw", "publication.remove") and ctx.names:
        await ctx.names.let_go(str(out.get("hostname") or ""))
    return out


async def _note_silent_target(ctx: Ctx, publication_id: str, result: dict[str, Any]) -> None:
    """Say in the job that a forwarded TCP port was opened and nothing takes the
    connection. It stays published: the application may only be starting."""
    doc = ctx.store.get("publication", publication_id)
    found = entries(ctx.store, ctx.adapters())
    if not found or not doc or doc.get("protocol") not in ("tcp", "udp"):
        return
    pub = Publication.model_validate(doc)
    if lost := await out_of_reach(ctx, pub):
        result["note"] = " ".join(filter(None, [result.get("note"), lost]))
    if pub.protocol != "tcp":
        return
    reached, why = await reach(ctx, found[0], pub)
    if reached is False:
        silent = _cannot_reach(why, pub.target)
        result["note"] = " ".join(filter(None, [result.get("note"), silent]))


async def _tell_callers(ctx: Ctx) -> str:
    """Have the ports of an entry passed on anew where its server can now say who asks;
    why that failed. The configuration that takes it comes after: until then a forwarder
    goes on without."""
    if ctx.pass_on is None or not ctx.live:
        return ""
    for entry in entries(ctx.store, ctx.adapters()):
        if not callers.can_be_told(ctx.store, entry):
            continue
        try:
            await ctx.pass_on(entry.id)
        except Exception as exc:
            return tr(
                "The configuration is loaded, but the ports of {entry} could not be passed on "
                "anew, so names limited to address ranges stay closed: {reason}",
                entry=entry.name,
                reason=i18n.said(exc, 300),
            )
    return ""


async def _run(ctx: Ctx, action: str, p: dict[str, Any], managed: bool) -> dict[str, Any]:
    if action == "entry.apply":
        # One host that cannot be told keeps neither the entries nor the other hosts from
        # what is stored; `verify` names it, and it is told as soon as it answers.
        why = await _tell_callers(ctx)
        result = await sync(ctx, strict=False)
        if why:
            raise EntryError(why)
        return result
    if action == "entry.guards":
        result = await _apply_guards(ctx, p)
        await look_at_guards(ctx, force=True)
        return result
    if action == "publication.sign_in":
        return await _sign_in(ctx, p)
    if action == "publication.access":
        return await _access(ctx, p)
    if action == "publication.paths":
        return await _paths(ctx, p)
    if action == "publication.target_certificate":
        return await _target_certificate(ctx, p)
    if action == "entry.release":
        # Before an entry is removed: nothing on the hosts keeps pointing at it.
        result = await sync(ctx, strict=False, without=p["workload"])
        if not entries(ctx.store, ctx.adapters(), without=p["workload"]):
            await _nothing_serves(ctx)
        return result
    if action == "entry.image":
        return await _use_image(ctx, p["workload"], str(p.get("image") or ""))
    pub_id = p["publication"]
    before = ctx.store.get("publication", pub_id)
    added = False
    waiting = ""  # what still happens by itself after this step
    if action == "publication.publish":
        doc = dict(p["document"]) if p.get("document") else dict(_doc(ctx, pub_id))
        doc["id"] = pub_id
        doc["state"] = PublicationState.LIVE
        doc["status"] = {}
        doc["hsts"] = False
        doc = Publication.model_validate(_fill(ctx, doc)).model_dump(mode="json")
        if provider(ctx.store, ctx.adapters()) == "none":
            raise EntryError(
                tr("There is no public entry. Set one up under Settings, Public access.")
            )
        if problem := taken_problem(ctx.store, Publication.model_validate(doc)):
            raise EntryError(problem)
        if problem := sign_in_problem(ctx.store, ctx.adapters(), Publication.model_validate(doc)):
            raise EntryError(problem)
        if managed and (
            problem := plan_problem(ctx.store, ctx.adapters(), Publication.model_validate(doc))
        ):
            # Planning knows why the entries cannot serve it: say that, not what a probe
            # of a name that was never served would find.
            raise EntryError(problem)
        # The guard comes first: a name that requires sign-in is never served without.
        added = await _guards_before(ctx, before, doc)
        await _put(ctx, doc)
    elif action == "publication.withdraw":
        doc = dict(_doc(ctx, pub_id))
        doc["state"] = PublicationState.WITHDRAWN
        await _put(ctx, doc)
    elif action == "publication.remove":
        _doc(ctx, pub_id)
        await ctx.write({"op": "delete", "kind": "publication", "id": pub_id})
    else:
        raise RuntimeError(f"unknown action {action}")
    target = str((ctx.store.get("publication", pub_id) or before or {}).get("workload_id") or "")
    said: list[str] = []
    left = ""
    if managed:
        hostname = str((before or doc if action != "publication.publish" else doc)["hostname"])
        try:
            synced = await sync(ctx, strict=action == "publication.publish", about=pub_id)
            await _note_open(ctx, synced)
            if action == "publication.publish":
                left = _left_open(ctx.store, synced)
            # Published only once the containers keep the port to the entry, read back.
            if action == "publication.publish" and target and ctx.guest_ports:
                off, said = await ctx.guest_ports(target)
                if off:
                    from opstend.workloads import entry_ports  # it imports this module

                    raise EntryError(entry_ports.cannot_keep(" ".join(off)))
        except Exception as exc:
            if action == "publication.publish":
                # Nothing half done: what was stored before counts again, at every entry.
                await _restore(ctx, pub_id, before)
                if any(hostname in names for names in serves(ctx.store).values()):
                    await _again(ctx)
                by = await _still_served(ctx, hostname)
                if added and not by:
                    await guard_remove(ctx, hostname)
            else:
                # Taking away is never taken back: it stays withdrawn.
                by = await _still_served(ctx, hostname)
            if by and action != "publication.publish" and await _switched_off(ctx, hostname):
                # What does not run serves nothing now, and the rest happens by itself.
                waiting = tr(
                    "{name} is withdrawn. {entries} is not running just now and may still "
                    "serve the name for a moment when it starts; OpsTend takes it away there "
                    "as soon as it runs. You need do nothing.",
                    name=hostname,
                    entries=by,
                )
                by = ""
            # The containers' rules follow what may still be served (`entry_ports`).
            if ctx.guest_ports and target:
                with contextlib.suppress(Exception):
                    await ctx.guest_ports(target)
            if by:
                raise EntryError(
                    tr("{reason} {rest}", reason=i18n.said(exc, 300), rest=_may_still(hostname, by))
                ) from exc
            if action == "publication.publish":
                raise
            log.warning("%s is withdrawn; an entry is out of date: %s", hostname, exc)
        # Withdrawn or removed: the entry let go first, then the port opens again.
        if action != "publication.publish" and target and ctx.guest_ports:
            try:
                await ctx.guest_ports(target)
            except Exception as exc:  # the round in the background tries again
                log.warning("the rules of %s are not yet as before: %s", target, exc)
    after = ctx.store.get("publication", pub_id)
    out = {"before": before, "hostname": (before or {}).get("hostname") or p.get("hostname")}
    if said or left:
        out["note"] = " ".join(filter(None, [*said, left]))
    if waiting:
        # The sign-in service keeps protecting the name until the entry has let go.
        out["note"] = " ".join(str(x) for x in (out.get("note"), waiting) if x)
    elif note := await _guards_after(ctx, before, after):
        later = tr(
            "The sign-in service still protects {name}; OpsTend removes that later: {reason}",
            name=out["hostname"],
            reason=note,
        )
        out["note"] = " ".join(str(x) for x in (out.get("note"), later) if x)
    return out


async def _use_image(ctx: Ctx, workload_id: str, image: str) -> dict[str, Any]:
    """Switch an entry to another image; empty means OpsTend's default. The image was
    checked when the job was prepared; what can be checked without a host is checked
    again here, because this is what decides what runs."""
    adapters = ctx.adapters()
    entry = next((e for e in entries(ctx.store, adapters) if e.id == workload_id), None)
    if entry is None:
        raise EntryError(tr("This is not a public entry."))
    wanted = image or own_image.default(adapters[ADAPTER])
    if image and (wrong := own_image.problem(image)):
        raise EntryError(wrong)
    before = entry.services[0].image
    if before == wanted:
        return {"before": before, "image": wanted}
    if ctx.use_image is None:
        raise EntryError(tr("The image of the entry cannot be changed on this node."))
    await ctx.use_image(workload_id, wanted)
    return {"before": before, "image": wanted}


async def verify(ctx: Ctx, action: str, p: dict[str, Any], result: dict[str, Any]) -> bool:
    adapters = ctx.adapters()
    if action == "entry.image":
        doc = ctx.store.get("workload", p["workload"]) or {}
        services = doc.get("services") or [{}]
        return bool(services[0].get("image") == result.get("image"))
    if action == "entry.release":
        return True
    if action in ("publication.sign_in", "publication.access", "publication.paths"):
        # Only what this publication needs: a server that is away is not this job's.
        if not entries(ctx.store, adapters) and not applied(ctx.store):
            return True
        return not _unmet(ctx.store, adapters, str(p["publication"]))
    if action == "entry.apply":
        if not stale(ctx.store, adapters):
            return True
        if not (unmet := _unmet(ctx.store, adapters, None)):
            return False
        raise EntryError(
            tr(
                "The rules for public access are not yet set on {hosts}; OpsTend keeps "
                "trying until they are confirmed.",
                hosts=", ".join(unmet),
            )
        )
    if action == "entry.guards":
        held = dict(guard.seen(ctx.store).get("guards") or {})
        added = dict(p.get("add") or {})
        return all(held.get(n) == sorted(set(g)) for n, g in added.items()) and not (
            set(p.get("remove") or []) & set(held)
        )
    doc = ctx.store.get("publication", p["publication"]) or result.get("before") or {}
    hostname = str(doc.get("hostname") or "")
    if not entries(ctx.store, adapters):
        # A reverse proxy of your own: OpsTend only keeps the list.
        return True
    pub = Publication.model_validate(doc) if doc else None
    want = action in ("publication.publish", "publication.target_certificate")
    if action == "publication.target_certificate" and pub and pub.state != PublicationState.LIVE:
        return True  # kept for when the name is published again
    if pub is not None and pub.protocol != "http":
        # Forwarded by the entry's host: its table was read back when it was given it.
        # Published: every entry's host forwards it. Withdrawn: none of them does.
        ok = (
            is_forwarded(ctx.store, pub)
            if want
            else action == "publication.remove" or not forwarded_anywhere(ctx.store, pub)
        )
        if not ok and want:
            with contextlib.suppress(Exception):
                await undo(ctx, action, p, result)
            raise EntryError(
                tr(
                    "{protocol} port {port} is not forwarded by the entry's host and was "
                    "taken back: {reason}",
                    protocol=pub.protocol.upper(),
                    port=pub.public_port,
                    reason=desired(ctx.store, adapters).problems.get(pub.id)
                    or tr("its table does not hold it"),
                )
            )
        if not ok:
            raise EntryError(
                tr(
                    "{protocol} port {port} is still forwarded by the entry's host.",
                    protocol=pub.protocol.upper(),
                    port=pub.public_port,
                )
            )
        if want:
            await observe(ctx, only=p["publication"])
        return ok
    problem = desired(ctx.store, adapters).problems.get(pub.id) if want and pub else None
    if problem:
        # Planning knows why the entries cannot serve it: no probe is waited for, and
        # what it would find (a name without a route) is not what is wrong.
        ok, why = False, problem
    else:
        ok, why = await _serving(ctx, hostname, want, ctx.wait if want else 20.0)
        if not ok and want and pub and pub.upstream_trust and pub.upstream_trust.checked:
            seen = await read_target(ctx, pub, pub.upstream_trust)
            if seen.ok is False:
                why = str(_changed())
    if not ok and want:
        # The job engine takes back the steps before a failed one, not the failed one:
        # a name that does not answer is taken back here, so nothing half done stays.
        with contextlib.suppress(Exception):
            await undo(ctx, action, p, result)
        said = tr(
            "{name} does not answer through the entry and was taken back: {reason}",
            name=hostname,
            reason=why or tr("no certificate yet"),
        )
        if by := await _still_served(ctx, hostname):
            said = tr("{reason} {rest}", reason=said, rest=_may_still(hostname, by))
        raise EntryError(said)
    if not ok:
        # It stays withdrawn in what is stored; OpsTend keeps trying to make the entry match.
        await _still_served(ctx, hostname)
        raise EntryError(tr("{name} still answers through the entry.", name=hostname))
    if ok and want:
        await observe(ctx, only=p["publication"])
        if stale(ctx.store, adapters):
            # The certificate was seen working, which turns on HSTS for the name: it is
            # loaded now, as part of this job. If that fails, the name stays published
            # and the entry counts as out of date.
            try:
                await sync(ctx, strict=False)
            except Exception as exc:
                log.warning("HSTS for %s is not loaded yet: %s", hostname, exc)
    return ok


async def undo(ctx: Ctx, action: str, p: dict[str, Any], result: dict[str, Any]) -> None:
    if action == "entry.image":
        before = str(result.get("before") or "")
        if before and before != result.get("image") and ctx.use_image is not None:
            await ctx.use_image(p["workload"], before)
        return
    if not action.startswith("publication."):
        return
    now = ctx.store.get("publication", p["publication"])
    was: dict[str, Any] | None = result.get("before")
    with contextlib.suppress(EntryError):
        await _guards_before(ctx, now, was)
    await _restore(ctx, p["publication"], was)
    if entries(ctx.store, ctx.adapters()):
        await _again(ctx)
    name = str((now or was or {}).get("hostname") or "")
    if not lingering(ctx.store, ctx.adapters()).get(name):
        await _guards_after(ctx, now, was)
    if ctx.names:
        if was and was.get("state") == PublicationState.LIVE:
            with contextlib.suppress(Exception):
                await ctx.names.hold(str(was["hostname"]))
        elif hostname := str((now or was or {}).get("hostname") or ""):
            await ctx.names.let_go(hostname)


async def follow(ctx: Ctx, workload_id: str) -> dict[str, Any]:
    """After an application was built again, moved or removed: the entry looks at where
    it is now. Never fails the job it follows: if it does not work, the entry counts as
    out of date and OpsTend brings it up to date by itself.
    """
    adapters = ctx.adapters()
    found = entries(ctx.store, adapters)
    # An entry removed by any way lets go of its rules on the hosts.
    removed = workload_id in serves(ctx.store) or workload_id in applied(ctx.store).get(
        "configs", {}
    )
    if not found and not removed:
        return {}
    if (
        not removed
        and not of_workload(ctx.store, workload_id)
        and all(e.id != workload_id for e in found)
    ):
        return {}
    try:
        result = await sync(ctx, strict=False)
        if removed and not entries(ctx.store, adapters):
            await _nothing_serves(ctx)
        return result
    except Exception as exc:
        log.warning("the public entry could not follow %s: %s", workload_id, exc)
        record = {**applied(ctx.store), "confirmed": 0, "failed": str(exc)[:300]}
        await ctx.write({"op": "meta", "key": APPLIED, "value": json.dumps(record)})
        return {}


async def moved(ctx: Ctx, entry_id: str, wait: float = 60.0) -> dict[str, str]:
    """After the entry itself moved: the hosts and the entry get what belongs to its new
    place. Returns the names that answered before and do not now, each with the reason:
    asked at the entry, down to the application, and at the port of its server."""
    before = [
        p.hostname
        for p in publications(ctx.store)
        if p.state == PublicationState.LIVE and p.protocol == "http" and p.status.serving
    ]
    await sync(ctx, strict=False)
    until = asyncio.get_running_loop().time() + wait
    out = {}
    for name in sorted(before):
        left = max(0.0, until - asyncio.get_running_loop().time())
        ok, why = await _serving(ctx, name, True, left)
        while ok and (why := await _silent_at_server(ctx, entry_id, name)):
            if ok := asyncio.get_running_loop().time() < until:
                await asyncio.sleep(3)
        if not ok:
            out[name] = why
    if out:
        await observe(ctx, force=True)  # each publication says it at once
    return out


async def _silent_at_server(ctx: Ctx, entry_id: str, name: str) -> str:
    """Why nothing answers for this name at the port people come to: that of the server,
    also where the entry runs in a machine behind it. "" when something does, or when it
    cannot be asked there (a public address, a node of an earlier version)."""
    doc = ctx.store.get("workload", entry_id)
    entry = Workload.model_validate(doc) if doc else None
    host = _hosts(ctx.store).get((entry.reached_on() if entry else None) or "")
    if not ctx.live or entry is None or host is None:
        return ""
    address = entry.address.split("/")[0] if entry.address else host.address
    if not trust.reachable(address or ""):
        return ""
    asked = trust.Look(
        address=address,
        port=caddy.HTTPS_PORT,
        trust=trust.TargetTrust(check="public", name=name),
    )
    try:
        res = await ctx.runner(host.id).run(
            [OPSTEND, trust.COMMAND],
            input_data=asked.model_dump_json().encode(),
            check=False,
            timeout=trust.LIMIT + 15,
        )
        seen = trust.Seen.model_validate_json(res.stdout) if res.code == 0 else trust.Seen()
    except Exception as exc:
        log.info("%s could not ask for %s: %s", host.id, name, exc)
        return ""
    # A certificate, right or wrong, comes from the entry. A connection that is closed
    # without a word comes from a forwarder with nothing behind it.
    if seen.why != "unreachable" and "EOF" not in seen.detail:
        return ""
    return tr("Nothing answers at {address}.", address=f"{address}:{caddy.HTTPS_PORT}")


# --- watching -------------------------------------------------------------------------


async def observe(ctx: Ctx, only: str | None = None, force: bool = False) -> int:
    """Look at every live publication from the entry node and keep what was seen.
    A certificate from the entry's authority seen working turns on HSTS for that name
    (the next sync loads it). Returns how many publications changed.
    """
    adapters = ctx.adapters()
    found = entries(ctx.store, adapters)
    now = datetime.now(UTC)
    changed = 0
    if only is None and found:
        # Where the certificate authority's name leads may have changed: the entry then
        # counts as out of date and is brought up to date like after any other change.
        await look_up_authority(ctx)
        await look_up_seen_from(ctx)

    def due(pub: Publication) -> bool:
        if pub.state != PublicationState.LIVE or (only is not None and pub.id != only):
            return False
        last = pub.status.checked_at
        # Never seen through an entry (it was set up a moment ago): look at once.
        unknown = bool(found) and pub.status.serving is None
        return bool(force or only is not None or not last or unknown or now - last >= CHECK_EVERY)

    every = publications(ctx.store)
    if not any(due(pub) for pub in every):
        return 0
    if only is None:
        await note_versions(ctx, found)
    counts = await new_requests(ctx)
    asked: dict[str, list[str]] = {}  # entry hosts, how they forward
    reached = (
        await _reaches(ctx, found[0], [p for p in every if due(p) and p.protocol != "udp"])
        if found
        else {}
    )
    for pub in every:
        counted = (pub.status.requests or 0) + counts.get(pub.hostname, 0)
        if not due(pub):
            doc = ctx.store.get("publication", pub.id)
            if doc is not None and pub.hostname in counts and pub.state == PublicationState.LIVE:
                # Not looked at this time, but its requests were counted with the others.
                doc["status"] = {**(doc.get("status") or {}), "requests": counted}
                await _put(ctx, doc)
            continue
        status = PublicationStatus(checked_at=now)
        if not found:
            status.serving = None
        else:
            entry = found[0]
            v4, _v6 = await ctx.resolver(pub.hostname) if ctx.live else ([], [])
            host = _hosts(ctx.store).get(entry.host_id or "")
            accepted = [*public_addresses(entry), *([host.address] if host else [])]
            status.addresses = v4
            if ctx.live and not v4 and ctx.names:
                await ctx.names.free(pub.hostname)
            if not ctx.live:
                status.addresses = public_addresses(entry)[:1] or accepted[:1]
                status.dns_ok = True
            elif v4:
                known = bool(public_addresses(entry)) or not (host and _private(host.address))
                # A public address in front of the network cannot be judged; one of the
                # local network that is not the entry's leads elsewhere.
                elsewhere = known or all(map(_private, v4))
                status.dns_ok = (
                    True if all(a in accepted for a in v4) else (False if elsewhere else None)
                )
            else:
                status.dns_ok = False
            if pub.protocol != "http":
                # Forwarded by the entry's host as it is: what its table held when it was
                # read back is what is known (no certificate, no requests counted).
                status.serving = is_forwarded(ctx.store, pub)
                status.target_reached, status.target_unreached = reached.get(pub.id, (None, ""))
                if not status.serving:
                    status.error = tr("The entry's host does not forward this port.")
                elif status.target_reached is False:
                    status.error = _cannot_reach(status.target_unreached, pub.target)
                status.note = await out_of_reach(ctx, pub, asked)
                status.remember_texts("note")
                problem = desired(ctx.store, adapters).problems.get(pub.id)
                if problem:
                    status.error = problem
                doc = ctx.store.get("publication", pub.id)
                if doc is not None:
                    doc["status"] = status.model_dump(mode="json")
                    await _put(ctx, doc)
                    changed += 1
                continue
            seen = await probe(ctx, entry, pub.hostname)
            status.serving = seen.serving
            status.certificate_until = seen.until
            status.certificate_issuer = seen.issuer
            if not seen.serving:
                # What the certificate authority said tells more than a failed connection.
                why = await _why_no_certificate(ctx, entry, pub.hostname) or seen.error
                status.error = why or tr("The entry does not answer for this name.")
            elif seen.until and seen.until <= now:
                # Caddy goes on serving what it has; the probe does not check it (`-k`).
                why = await _why_no_certificate(ctx, entry, pub.hostname)
                said = tr(
                    "The certificate expired on {date}: browsers refuse this name until it "
                    "is renewed.",
                    date=seen.until.date().isoformat(),
                )
                status.error = tr("{said} Cause: {cause}", said=said, cause=why) if why else said
            elif not seen.reached:
                status.error = _unreached(seen.code)
            status.target_reached, status.target_unreached = reached.get(pub.id, (None, ""))
            if status.target_reached is False and seen.serving:
                status.error = _cannot_reach(status.target_unreached, pub.target)
            agreed = pub.upstream_trust
            if pub.upstream_https and (agreed is None or agreed.checked):
                looked = await read_target(ctx, pub, agreed)
                status.target_ok, status.target_found = looked.ok, looked.found
                status.target_why = looked.why
                if looked.ok is False:
                    status.error = _changed()
            status.requests = counted if ctx.live else pub.status.requests
        problem = desired(ctx.store, adapters).problems.get(pub.id)
        if problem:
            status.error = problem
        status.remember_texts("error")
        doc = ctx.store.get("publication", pub.id)
        if doc is None:
            continue
        hsts = pub.hsts or bool(
            pub.certificate != "internal"
            and status.serving
            and status.certificate_until
            and status.certificate_until > now
            and CADDY_ISSUER not in status.certificate_issuer
        )
        doc["status"] = status.model_dump(mode="json")
        doc["hsts"] = hsts
        await _put(ctx, doc)
        changed += 1
    return changed


# --- what the pages show ----------------------------------------------------------------


def overview(store: Store, adapters: dict[str, Any]) -> dict[str, Any]:
    hosts = _hosts(store)
    found = entries(store, adapters)
    adapter = adapters.get(ADAPTER)
    running = versions(store)
    return {
        "provider": provider(store, adapters),
        "default_image": own_image.default(adapter) if adapter else "",
        "entries": [
            {
                "workload": e.id,
                "name": e.name,
                "host": e.host_id,
                "host_name": hosts[e.host_id].name if e.host_id in hosts else e.host_id,
                "address": hosts[e.host_id].address if e.host_id in hosts else "",
                "state": e.state,
                # An entry set up where none can run (an earlier version let one).
                "never_loads": lacks(e.runtime, Can.SERVE_ENTRY),
                "acme_directory": options_of(e).acme_directory,
                "lets_encrypt": options_of(e).acme_directory == caddy.LETS_ENCRYPT,
                "acme_email": options_of(e).acme_email,
                "own_root": options_of(e).acme_roots,
                "public_addresses": public_addresses(e),
                # What it runs: OpsTend's default image or one of your own, and the
                # version Caddy in it reports.
                "image": e.services[0].image if e.services else "",
                "own_image": bool(adapter) and own_image.own(e, adapter),
                "caddy_version": running.get(e.id, ""),
            }
            for e in found
        ],
        "can_add": len(found) < MAX_ENTRIES,
        "stale": due(store, adapters),
        "lingering": [
            {"name": name, "entries": [e.name for e in found if e.id in by]}
            for name, by in lingering(store, adapters).items()
        ],
        "publications": len(store.list("publication")),
    }


def slot_state(store: Store, adapters: dict[str, Any]) -> tuple[Any, str, str]:
    """The slot as the list of system services shows it."""
    from opstend.system_services import Provider

    link = "/settings?tab=entry"
    count = sum(1 for p in publications(store) if p.state == PublicationState.LIVE)
    found = entries(store, adapters)
    if found:
        hosts = _hosts(store)
        names = ", ".join(hosts[e.host_id].name if e.host_id in hosts else e.id for e in found)
        return (
            Provider.MANAGED,
            trn(
                "Caddy on {nodes}; {count} application published.",
                "Caddy on {nodes}; {count} applications published.",
                nodes=names,
                count=count,
            ),
            link,
        )
    if provider(store, adapters) == "external":
        return (
            Provider.EXTERNAL,
            trn(
                "Your own reverse proxy; OpsTend lists {count} route for it.",
                "Your own reverse proxy; OpsTend lists {count} routes for it.",
                count=count,
            ),
            link,
        )
    return (
        Provider.NONE,
        tr("Nothing is published: applications are reachable in the local network only."),
        link,
    )


def target_name(store: Store, pub: Publication) -> str:
    """What a publication leads to, for people: e.g. "office-pc (VM 4242), port 8080"."""
    found = resolve(store, pub.endpoint, "udp" if pub.protocol == "udp" else "tcp")
    if not isinstance(found, Problem):
        return found.name
    e = pub.endpoint
    return f"{getattr(e, e.kind) or '?'}:{e.port}"


def shown(
    store: Store, pub: Publication, names: dict[str, str], adapters: dict[str, Any] | None = None
) -> dict[str, Any]:
    out = pub.model_dump(mode="json")
    out["url"] = f"https://{pub.hostname}" if pub.protocol == "http" else ""
    out["workload_name"] = names.get(pub.workload_id or "", pub.workload_id or pub.service_id)
    out["target_name"] = target_name(store, pub)
    out["target_check"] = trust.described(pub.upstream_trust) if pub.upstream_https else ""
    # What the adapter wants closed under this name and nobody decided about yet.
    out["undecided_paths"] = paths.told(paths.undecided(store, adapters or {}, pub))
    by = lingering(store, adapters or {}).get(pub.hostname, [])
    out["still_served_by"] = [e.name for e in entries(store, adapters or {}) if e.id in by]
    return out
