"""What an earlier version of OpsTend would not keep of what is stored here (#709).

`holdback` keeps a setting out of the store until every node knows it. Nothing protects the
other direction: a version from before a setting reads the stored object without it. This
lists what that concerns, where the loss makes something more open or readable, or an
application unreadable. The installer asks before it goes back, and the updater after it went
back by itself. Only names are told, never a value.

A new node feature in `holdback` needs an entry in `SINCE` (the version that brought it) and,
where it is not an adapter or application that becomes unreadable, a finder below.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from opstend.core.jobs import ASKS
from opstend.entry import guard, paths, trust
from opstend.i18n import joined, tr
from opstend.updates.selfupdate import newer
from opstend.workloads import (
    engines,
    holdback,
    ingress,
    panel,
    pending,
    porting,
    requirements,
    sizing,
    uses,
)
from opstend.workloads.catalog import (
    APPLY_FEATURE,
    HASH_FEATURE,
    PROGRAMS_FEATURE,
    SUBSCRIPTION_FEATURE,
    WEB_FEATURE,
)
from opstend.workloads.subscribed import BINDING_FEATURE, HIDDEN_NAMES_FEATURE

# Node feature (or a name of its own) -> the first version that knows it.
SINCE: dict[str, str] = {
    uses.FEATURE: "1.11.0",
    requirements.FEATURE: "1.17.0",
    engines.FEATURE: "1.21.0",
    uses.DIRECTORY_FEATURE: "1.54.0",
    guard.FEATURE: "1.54.0",
    PROGRAMS_FEATURE: "1.73.0",
    APPLY_FEATURE: "1.94.0",
    SUBSCRIPTION_FEATURE: "1.94.0",
    BINDING_FEATURE: "1.100.0",
    ingress.PROXY_FEATURE: "1.116.2",
    paths.FEATURE: "1.120.0",
    HASH_FEATURE: "1.120.0",
    panel.FEATURE: "1.121.0",
    trust.FEATURE: "1.124.0",
    WEB_FEATURE: "1.142.0",
    HIDDEN_NAMES_FEATURE: "1.159.2",
    "settings-job-proof": "1.162.0",  # `settings_change.PROOF_FEATURE`
    # Not held back by a feature: stored by the version that brought it, ignored before.
    "local-network": "0.7.1",
    "second-factor": "0.14.0",
    "closed-off": "0.30.0",
    "name-access": "0.41.0",
    "name-sign-in": "1.50.0",
    sizing.FEATURE: "1.215.0",
    porting.FEATURE: "1.219.0",
    "caller-unseen": "1.213.6",
}


CODES = (
    "paths",
    "certificate",
    "sign-in",
    "access",
    "caller",
    "closed-off",
    "local-network",
    "second-factor",
    "unreadable",
    "proof",
    "memory",
    "ports",
)


def what(code: str) -> str:
    """One kind of loss in words, in the reader's language."""
    return {
        "paths": tr("the blocked and sign-in paths of the name would be open to anyone"),
        "certificate": tr("the certificate of the target would no longer be checked"),
        "sign-in": tr("the name would open without signing in"),
        "access": tr("the name would open from any network"),
        "caller": tr(
            "the name would let in everyone who reaches the public entry, whatever its limit "
            "says. Bring the public entry back to its server first, or ask people to sign in "
            "instead of the limit"
        ),
        "closed-off": tr("the application closed off from the internet could be reached again"),
        "local-network": tr("the application could reach this machine and your local network"),
        "second-factor": tr("sign-in would no longer ask for the second factor"),
        "unreadable": tr("that version cannot read it or run it as it is meant"),
        "proof": tr("the waiting change would be approved without the proof it asks for"),
        "memory": tr("the chosen memory limit would be forgotten at its next update"),
        "ports": tr("the chosen port would be forgotten, and it would be published as before"),
    }[code]


def said(lost: Any) -> str:
    """The sentences for what a way back no longer keeps; "" without any."""
    lines = [
        tr("{name}: {what}.", name=name, what=what(code))
        for name, code in (lost or [])
        if code in CODES
    ]
    if not lines:
        return ""
    return tr("The earlier version no longer keeps: {list}", list=joined(lines, " "))


class Reader:
    """The replicated store of this node, read only: beside a running service, it writes
    nothing and starts nothing."""

    def __init__(self, path: Path) -> None:
        self._db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)

    def list(self, kind: str) -> list[dict[str, Any]]:
        rows = self._db.execute("SELECT data FROM docs WHERE kind=? ORDER BY id", (kind,))
        return [json.loads(r[0]) for r in rows]


def _lacking(target: str, feature: str) -> bool:
    return newer(SINCE[feature], target)


def _entry_in_a_machine(store: Reader) -> bool:
    """Whether a public entry runs behind a forwarder of its server. Before "caller-unseen"
    it took the server's address for that of whoever asks."""
    return any(d.get("adapter") == "caddy" and d.get("guest") for d in store.list("workload"))


def _publications(store: Reader, target: str) -> Iterator[tuple[str, str]]:
    unseen = _lacking(target, "caller-unseen") and _entry_in_a_machine(store)
    for doc in store.list("publication"):
        name = str(doc.get("hostname") or doc.get("id"))
        if doc.get("paths") and _lacking(target, paths.FEATURE):
            yield name, "paths"
        checked = (doc.get("upstream_trust") or {}).get("check", "none") != "none"
        if checked and _lacking(target, trust.FEATURE):
            yield name, "certificate"
        if (doc.get("sign_in") or {}).get("mode") == "required" and _lacking(
            target, "name-sign-in"
        ):
            yield name, "sign-in"
        if doc.get("access") and not doc.get("public") and _lacking(target, "name-access"):
            yield name, "access"
        elif doc.get("access") and unseen and doc.get("protocol", "http") == "http":
            yield name, "caller"


def _unreadable(data: dict[str, Any], target: str) -> bool:
    """Whether an adapter or an application's definition says something `target` does not
    know, by the same rules that hold it back from older nodes."""
    return any(says(data) and _lacking(target, feature) for says, feature, _ in holdback._kept())


def lost(store: Reader, target: str) -> list[tuple[str, str]]:
    """(name, code) of everything stored that `target` would not keep; see `what`."""
    found = list(_publications(store, target))
    for doc in store.list("workload"):
        name = str(doc.get("name") or doc.get("id"))
        if doc.get("closed_off") and _lacking(target, "closed-off"):
            found.append((name, "closed-off"))
        if doc.get("memory") and _lacking(target, sizing.FEATURE):
            found.append((name, "memory"))
        if doc.get("chosen_ports") and _lacking(target, porting.FEATURE):
            found.append((name, "ports"))
        # Allowed applications keep what they have; the others were never kept away before.
        if not (doc.get("network") or {}).get("lan") and _lacking(target, "local-network"):
            found.append((name, "local-network"))
        bound = doc.get("subscriptions") and _lacking(target, BINDING_FEATURE)
        if bound or _unreadable(doc.get("definition") or {}, target):
            found.append((name, "unreadable"))
    for kind in ("adapter", pending.KIND):
        for doc in store.list(kind):
            if _unreadable(doc, target):
                found.append((str(doc.get("name") or doc.get("id")), "unreadable"))
    if _lacking(target, "settings-job-proof"):
        found += [
            (str(doc["id"]), "proof")
            for doc in store.list("job")
            if doc.get("state") == "awaiting_approval"
            and any(step.get("params", {}).get(ASKS) for step in doc.get("steps", []))
        ]
    if _lacking(target, "second-factor"):
        found += [
            (str(doc.get("name") or doc.get("id")), "second-factor")
            for doc in store.list("user")
            if doc.get("second_factor")
        ]
    return list(dict.fromkeys(found))
