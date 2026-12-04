"""Which OpsTend release is the newest, and which nodes lag behind it.

The leader asks GitHub now and then. What it learns is kept as one note; the offers to
update are worked out from it and from what each node runs, so they disappear by
themselves once a node is up to date, and the inventory of the hosts, which is read
and replaced on its own, never overwrites them.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

import httpx

from opstend.core.models import Node, Update
from opstend.updates.selfupdate import Layout, SelfUpdater, newer

META = "releases"  # {"latest": "1.2.3" | "", "checked_at": iso, "error": str, "channel": str}
# From this feature on, a node can be updated from the web app.
FEATURE = "self-update"


def look(channel: str = "stable", client: httpx.Client | None = None) -> dict[str, Any]:
    """Ask for the newest release. Never raises: a failed look is a fact to show."""
    record = {"latest": "", "error": "", "channel": channel,
              "checked_at": datetime.now(UTC).isoformat()}  # fmt: skip
    try:
        found = SelfUpdater(Layout(), "0.0.0", client=client).check(channel)
        record["latest"] = found.version if found else ""
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"[:300]
    return record


def known(meta: str | None) -> dict[str, Any]:
    return dict(json.loads(meta or "{}"))


def behind(version: str, latest: str) -> bool:
    try:
        return bool(version) and bool(latest) and newer(latest, version)
    except ValueError:  # a build whose version is not SemVer: nothing to offer
        return False


def offers(meta: str | None, nodes: Iterable[Node]) -> list[Update]:
    latest = str(known(meta).get("latest", ""))
    return [
        Update(
            id=f"opstend:{node.id}",
            target=node.id,
            kind="opstend",
            current=node.version,
            available=latest,
        )
        for node in nodes
        if behind(node.version, latest)
    ]
