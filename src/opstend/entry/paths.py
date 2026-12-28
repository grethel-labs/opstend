"""Parts of an application that a published name closes, or opens only after sign-in.

A publication keeps one rule per path (`PathRule`): `blocked` (the entry answers 403 and
nothing reaches the application), `sign_in` (people sign in first, as in front of a whole
name) or `open` (a person chose to leave it open). A rule holds for the path and
everything below it; where two rules meet, the stricter one counts. In the local network
nothing changes: the rules belong to the name, not to the application.

An adapter names the paths of a port that should not be open to the internet by
themselves, such as an administration page (`closed_paths`). Publishing that port blocks
them unless a person chooses otherwise. A name published before stays as it is and is
shown with what its adapter suggests, until a person decides.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from opstend.entry.endpoint import PathRule
from opstend.i18n import joined, tr, translate

if TYPE_CHECKING:
    from opstend.core.models import Publication
    from opstend.core.store import Store
    from opstend.workloads.catalog import ClosedPath

# In a node's feature list: its entry keeps the rules. A node without it would serve the
# name without them, so no rule is stored before every node has it (`workloads.holdback`).
FEATURE = "entry-paths"

# Path parameters (";x=1") behind a segment: some applications (Java's, mostly) drop them.
_PARAMS = r"(?:;[^/\\]*)?"
# Spellings of one slash that applications treat as one: repeated, turned around, with "."
# or a segment of nothing but parameters between.
_SLASH = r"[/\\]+(?:\.?" + _PARAMS + r"[/\\]+)*"
# The path ends here or goes on below it. Anything that cannot be part of a plain segment
# ends it too: ";" (path parameters), "%" (encoded twice), a space, a control character.
_END = r"(?:$|[^A-Za-z0-9._~-])"


def pattern(path: str) -> str:
    """The expression (RE2, as Caddy reads it) for `path` and everything below it, on the
    decoded path of a request, whatever its case."""
    return "(?is)^" + _SLASH + (_PARAMS + _SLASH).join(_segments(path)) + _END


# A segment ".." in a path as it was sent. Browsers and apps resolve it before they ask.
UPWARDS = r"(?s)(?:^|[/\\])\.\.(?:$|[^A-Za-z0-9._~-])"


def loose(path: str) -> str:
    """The expression for a path that names the segments of `path` in this order, whatever
    is before and between them. For requests with `UPWARDS`: where "/x/..;/admin" or
    "/x\\..\\admin" leads depends on the application, so whatever may lead there counts."""
    between = _PARAMS + r"[/\\](?:.*[/\\])?"
    return r"(?is)(?:^|[/\\])" + between.join(_segments(path)) + _END


def _segments(path: str) -> list[str]:
    return [re.escape(s) for s in path.strip("/").split("/")]


def closed_by_adapter(
    adapters: dict[str, Any], adapter_id: str | None, service: str | None, port: Any
) -> list[ClosedPath]:
    """The paths of this port its adapter wants closed on a public name. Read from the
    catalog, so that an application installed before the adapter said so is covered."""
    adapter = adapters.get(adapter_id or "")
    return [
        c for c in getattr(adapter, "closed_paths", []) if c.service == service and c.port == port
    ]


def of(store: Store, adapters: dict[str, Any], pub: Publication) -> list[ClosedPath]:
    if pub.protocol != "http" or pub.endpoint.kind != "workload":
        return []
    e = pub.endpoint
    doc = store.get("workload", e.workload or "") or {}
    return closed_by_adapter(adapters, doc.get("adapter"), e.service, e.port)


def undecided(store: Store, adapters: dict[str, Any], pub: Publication) -> list[ClosedPath]:
    """What the adapter wants closed and nobody decided about for this name."""
    said = {r.path.lower() for r in pub.paths}
    return [c for c in of(store, adapters, pub) if c.path.lower() not in said]


def told(closed: list[ClosedPath]) -> list[dict[str, str]]:
    """For the forms: each path and what is there, in the reader's language."""
    return [{"path": c.path, "label": translate(c.label)} for c in closed]


def completed(rules: list[PathRule], closed: list[ClosedPath]) -> list[PathRule]:
    """The chosen rules, and `blocked` for each path of the adapter not among them."""
    said = {r.path.lower() for r in rules}
    out = [*rules, *(PathRule(path=c.path) for c in closed if c.path.lower() not in said)]
    return sorted(out, key=lambda r: r.path.lower())


def blocked(rules: list[PathRule]) -> list[str]:
    return [r.path for r in rules if r.mode == "blocked"]


def after_sign_in(rules: list[PathRule]) -> list[str]:
    return [r.path for r in rules if r.mode == "sign_in"]


def twice(rules: list[PathRule]) -> str | None:
    seen: set[str] = set()
    for r in rules:
        if r.path.lower() in seen:
            return tr("The path {path} is named twice.", path=r.path)
        seen.add(r.path.lower())
    return None


def old_nodes(store: Store) -> list[str]:
    """Nodes whose entry would leave the rules out."""
    from opstend.workloads import holdback

    resting = holdback.asleep(store)
    return sorted(
        str(n.get("name") or n["id"])
        for n in store.list("node")
        if n.get("state") != "left"
        and FEATURE not in (n.get("features") or [])
        and n.get("name") not in resting
    )


def wait_text(names: list[str]) -> str:
    return tr(
        "Update OpsTend on these nodes first: {names}. An older version would open the "
        "paths this name closes.",
        names=", ".join(names),
    )


def described(rules: list[PathRule], groups: list[str]) -> str:
    """The rules for a preview, for example "/admin blocked, /reports only after sign-in"."""
    out = []
    for r in rules:
        if r.mode == "blocked":
            out.append(tr("{path} blocked", path=r.path))
        elif r.mode == "open":
            out.append(tr("{path} open", path=r.path))
        elif groups:
            out.append(
                tr(
                    "{path} only after sign-in, for {groups}",
                    path=r.path,
                    groups=", ".join(groups),
                )
            )
        else:
            out.append(tr("{path} only after sign-in", path=r.path))
    return joined(out) or tr("no rule for a path")
