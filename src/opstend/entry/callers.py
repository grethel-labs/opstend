"""Whether an entry sees which address a request comes from.

A publication can be limited to address ranges. The entry checks that against the address
the connection comes from (`remote_ip` in `opstend.entry.caddy`), so it only works where
that is the person's own address. An application in a machine of its own is reached through
a forwarder on its server: every request then has an address of the server, inside a range
or outside it whoever asks. The forwarder of an entry in a virtual machine says who asks,
where the server's version can do it (`forwarder`). Anywhere else a limited name answers
nobody, and the publication says why.

This is decided where the configuration is made, and once more on the node that runs the
entry (`kept_closed`): a leader of an earlier version makes configurations without it.
"""

from __future__ import annotations

import ipaddress
import json
import logging
from typing import TYPE_CHECKING, Any

from opstend.core.host_names import name_of
from opstend.core.models import Finding, FindingKind, Publication, PublicationState, Severity
from opstend.entry import caddy
from opstend.i18n import joined, tr
from opstend.workloads.backends import CALLERS_FEATURE, Can, traits_of, why_not
from opstend.workloads.models import Workload

if TYPE_CHECKING:
    from collections.abc import Collection

    from opstend.core.store import Store

log = logging.getLogger("opstend.entry")

ADAPTER = "caddy"
OWN_PORT = 8443  # OpsTend's web app, on every node


def forwarder(entry: Workload) -> str:
    """Where the forwarder of an entry in a machine comes from, if its server confirmed that
    it offers to say who asks (`guest_reach.reach`); "" otherwise."""
    passed = (entry.guest or {}).get("forwarded") or {}
    try:
        return str(ipaddress.IPv4Address(str(passed.get("callers")))) if _own_machine(entry) else ""
    except ValueError:
        return ""


def fitted(entry: Workload, document: dict[str, Any]) -> dict[str, Any]:
    """The configuration as this entry may have it: with address ranges checked only
    where it can tell who asks."""
    if address := forwarder(entry):
        return caddy.told(document, address)
    return caddy.closed(document) if blind(entry) else document


def blind(entry: Workload) -> bool:
    """Whether this entry cannot tell who asks."""
    if forwarder(entry):
        return False
    try:
        return bool(why_not(entry, Can.SEE_CALLERS))
    except ValueError:
        return True  # a runtime of a later version: nothing is known of it


def went_back(store: Store, entry: Workload) -> bool:
    """Whether the server tells this entry who asks, and the node in its machine has a
    version that does not know of it (any more). That one closes the limited names when it
    loads a configuration, whatever it is sent; what Caddy has loaded before goes on."""
    here = entry.host_id or ""
    known = any(n.get("host_id") == here for n in store.list("node"))
    return bool(forwarder(entry)) and known and not _knows(store, here)


def _shut(store: Store, entry: Workload, still: Collection[str]) -> bool:
    """Whether the limited names answer nobody at this entry. `still`: the entries that
    check them although their node went back (`service.Desired.still`)."""
    return blind(entry) or (entry.id not in still and went_back(store, entry))


def can_be_told(store: Store, entry: Workload) -> bool:
    """Whether the server of an entry that is not told who asks could tell it: its ports were
    passed on by an earlier version, and passing them on anew is all it takes. The node in
    its machine has to know of it too: an earlier one closes the limited names all the same,
    and nothing would load them again once it is updated."""
    both = _both(entry)
    return bool(both) and all(_knows(store, h) for h in both)


def _both(entry: Workload) -> set[str]:
    """The hosts that take part in telling an entry in a machine who asks, its server and the
    machine; none where it is told, or nothing is passed on to it."""
    passed = (entry.guest or {}).get("forwarded") or {}
    if not passed or forwarder(entry) or not _own_machine(entry):
        return set()
    return {str(passed.get("host") or ""), entry.host_id or ""}


def _behind(store: Store, entry: Workload) -> list[str]:
    """The nodes whose earlier version is all that keeps this entry from being told."""
    if went_back(store, entry):
        return [name_of(store, entry.host_id or "")]
    both = _both(entry)
    if not both <= {n.get("host_id") for n in store.list("node")}:
        return []
    return sorted(name_of(store, h) for h in both if not _knows(store, h))


def _own_machine(entry: Workload) -> bool:
    try:
        return traits_of(entry.runtime).own_machine
    except ValueError:
        return False  # a runtime of a later version


def awaits(store: Store, entry: Workload) -> bool:
    """Whether OpsTend passes the ports on anew by itself: names are closed for want of it,
    and it was not tried yet ("callers" is there, empty, where the server named no address)."""
    tried = "callers" in ((entry.guest or {}).get("forwarded") or {})
    return not tried and can_be_told(store, entry) and bool(_limited(store))


def _limited(store: Store) -> list[str]:
    return sorted(
        str(d.get("hostname"))
        for d in store.list("publication")
        if d.get("access") and d.get("state") == "live" and d.get("protocol", "http") == "http"
    )


def _knows(store: Store, host_id: str) -> bool:
    """Whether the node of this host has a version that can say, or be told, who asks."""
    return any(
        CALLERS_FEATURE in (n.get("features") or [])
        for n in store.list("node")
        if host_id and n.get("host_id") == host_id
    )


def _shut_one(store: Store, found: list[Workload], still: Collection[str]) -> str:
    return next((e.name for e in found if _shut(store, e, still)), "")


def problem(
    store: Store, p: Publication, found: list[Workload], target: str, still: Collection[str] = ()
) -> str:
    """Why the address ranges of `p` do not work with these entries, "" when they do.
    `target`: address:port it leads to, where that is known."""
    entry = next((e for e in found if _shut(store, e, still)), None)
    if entry is None or not p.access or p.protocol != "http":
        return ""
    if can_be_told(store, entry):
        return tr(
            "{name} is limited to address ranges, and the public entry {entry} does not see "
            "yet which address a request comes from, so nobody can open {name} through it. "
            "Its server can tell it now: choose “Check and load the configuration again” "
            "under Public access. Connections through the entry break off for a few seconds.",
            name=p.hostname,
            entry=entry.name,
        )
    if behind := _behind(store, entry):
        return tr(
            "{name} is limited to address ranges, and the public entry {entry} does not see "
            "yet which address a request comes from, so nobody can open {name} through it. "
            "It will be told once OpsTend is updated on these nodes: {nodes}.",
            name=p.hostname,
            entry=entry.name,
            nodes=", ".join(behind),
        )
    said = tr(
        "The limit to address ranges does not work for {name}: where the public entry "
        "{entry} runs, it does not see which address a request comes from. While the limit "
        "is set, nobody can open {name} through {entry}. Run the entry on a server with Podman, ask people "
        "to sign in instead, or remove the limit.",
        name=p.hostname,
        entry=entry.name,
    )
    address, _, port = target.rpartition(":")
    if port == str(OWN_PORT) and any(n.get("address") == address for n in store.list("node")):
        direct = tr("OpsTend itself is still reached at {url}.", url=f"https://{target}")
        said = joined([said, direct], " ")
    return said


def notices(store: Store, found: list[Workload], still: Collection[str] = ()) -> list[Finding]:
    """The published names that are closed because an entry cannot tell who asks, and those
    that will be with the next change of its configuration."""
    live = [Publication.model_validate(d) for d in store.list("publication")]
    limited = _limited(store)
    soon = [
        Finding(
            id=f"limited-name:{p.id}",
            target=e.host_id or p.id,
            kind=FindingKind.CONFIGURATION,
            severity=Severity.MEDIUM,
            title=tr("{name} will be closed with the next change", name=p.hostname),
            detail=tr(
                "{name} is limited to address ranges, and that works. But OpsTend on {node}, "
                "where the public entry {entry} runs, went back to an earlier version. When "
                "the configuration of the entry is loaded the next time, nobody can open "
                "{name} through it until OpsTend is updated there.",
                name=p.hostname,
                node=name_of(store, e.host_id or ""),
                entry=e.name,
            ),
        )
        for e in found
        if e.id in still
        for p in live
        if p.hostname in limited and not problem(store, p, found, p.target, still)
    ]
    return soon + [
        Finding(
            id=f"closed-name:{p.id}",
            target=found[0].host_id or p.id,
            kind=FindingKind.CONFIGURATION,
            severity=Severity.HIGH,
            title=tr(
                "Nobody can open {name} through {entry}",
                name=p.hostname,
                entry=_shut_one(store, found, still),
            ),
            detail=why,
        )
        for p in live
        if p.state == PublicationState.LIVE and (why := problem(store, p, found, p.target, still))
    ]


def _will_be_told(store: Store, there: Workload) -> bool:
    """Whether the server of a machine made for this entry can say who asks."""
    return traits_of(there.runtime).own_machine and _knows(store, there.host_id or "")


def move_problem(store: Store, w: Workload, runtime: str) -> str:
    """Why the public entry `w` cannot move to this runtime, "" when it can or when it is
    no entry."""
    if w.adapter != ADAPTER:
        return ""
    there = w.model_copy(update={"runtime": runtime})
    if why := why_not(there, Can.SERVE_ENTRY):
        return why
    limited = _limited(store)
    if not limited or not blind(there) or _will_be_told(store, there):
        return ""
    return tr(
        "These names are limited to address ranges: {names}. After the move {name} would not "
        "see which address a request comes from, and nobody could open them through it. Leave it where "
        "it is, or ask people to sign in instead and remove the limits first.",
        names=", ".join(limited),
        name=w.name,
    )


def kept_closed(store: Store, argv: list[str], data: bytes | None) -> bytes | None:
    """What goes to the command `argv` on this node: a configuration for the Caddy of an
    entry is made to fit what that one can tell (`fitted`). A leader of an earlier version
    sends one that does not take the caller's address from the forwarder; here it is put in
    before Caddy sees it, so that there is no moment without. One of a form this version
    does not know is loaded with the limited names closed, never as it came."""
    if data is None or argv[1:3] != ["exec", "-i"] or argv[4:5] != ["caddy"]:
        return data
    for doc in store.list("workload"):
        if doc.get("adapter") != ADAPTER:
            continue
        entry = Workload.model_validate(doc)
        if argv[3] in {entry.container(s.name) for s in entry.services}:
            if not forwarder(entry) and not blind(entry):
                return data
            try:
                document = json.loads(data)
            except ValueError:
                return data  # no configuration: Caddy refuses it
            try:
                document = fitted(entry, document)
            except Exception as exc:
                log.warning("limited names of %s are closed: %r", entry.id, exc)
                document = caddy.closed(document)
            return caddy.text(document).encode()
    return data
