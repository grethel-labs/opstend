"""Whether an entry sees which address a request comes from.

A publication can be limited to address ranges. The entry checks that against the address
the connection comes from (`remote_ip` in `opstend.entry.caddy`), so it only works where
that is the person's own address. An application in a machine of its own is reached through
a forwarder on its server: every request then has an address of the server, inside a range
or outside it whoever asks. There a limited name answers nobody, and the publication says why.

This is decided where the configuration is made, and once more on the node that runs the
entry (`kept_closed`): a leader of an earlier version makes configurations without it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from opstend.core.models import Finding, FindingKind, Publication, PublicationState, Severity
from opstend.entry import caddy
from opstend.i18n import joined, tr
from opstend.workloads.backends import Can, why_not
from opstend.workloads.models import Workload

if TYPE_CHECKING:
    from opstend.core.store import Store

ADAPTER = "caddy"
OWN_PORT = 8443  # OpsTend's web app, on every node


def blind(entry: Workload) -> bool:
    """Whether this entry cannot tell who asks."""
    try:
        return bool(why_not(entry, Can.SEE_CALLERS))
    except ValueError:
        return True  # a runtime of a later version: nothing is known of it


def _blind_one(found: list[Workload]) -> str:
    return next((e.name for e in found if blind(e)), "")


def problem(store: Store, p: Publication, found: list[Workload], target: str) -> str:
    """Why the address ranges of `p` do not work with these entries, "" when they do.
    `target`: address:port it leads to, where that is known."""
    entry = next((e for e in found if blind(e)), None)
    if entry is None or not p.access or p.protocol != "http":
        return ""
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


def notices(store: Store, found: list[Workload]) -> list[Finding]:
    """The published names that are closed because an entry cannot tell who asks."""
    live = [Publication.model_validate(d) for d in store.list("publication")]
    return [
        Finding(
            id=f"closed-name:{p.id}",
            target=found[0].host_id or p.id,
            kind=FindingKind.CONFIGURATION,
            severity=Severity.HIGH,
            title=tr(
                "Nobody can open {name} through {entry}", name=p.hostname, entry=_blind_one(found)
            ),
            detail=why,
        )
        for p in live
        if p.state == PublicationState.LIVE and (why := problem(store, p, found, p.target))
    ]


def move_problem(store: Store, w: Workload, runtime: str) -> str:
    """Why the public entry `w` cannot move to this runtime, "" when it can or when it is
    no entry."""
    if w.adapter != ADAPTER:
        return ""
    there = w.model_copy(update={"runtime": runtime})
    if why := why_not(there, Can.SERVE_ENTRY):
        return why
    limited = sorted(
        str(d.get("hostname"))
        for d in store.list("publication")
        if d.get("access") and d.get("state") == "live" and d.get("protocol", "http") == "http"
    )
    if not limited or not blind(there):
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
    entry that cannot tell who asks is closed where it has address ranges."""
    if data is None or argv[1:3] != ["exec", "-i"] or argv[4:5] != ["caddy"]:
        return data
    for doc in store.list("workload"):
        if doc.get("adapter") != ADAPTER:
            continue
        entry = Workload.model_validate(doc)
        if argv[3] in {entry.container(s.name) for s in entry.services} and blind(entry):
            try:
                return caddy.text(caddy.closed(json.loads(data))).encode()
            except ValueError:
                return data  # no configuration: Caddy refuses it
    return data
